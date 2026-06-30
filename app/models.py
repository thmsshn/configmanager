from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.enums import ActionStatus, ActionType, BatchStatus, CheckpointType, LogLevel, RollbackPolicy, TaskStatus, TriggerSource


class Base(DeclarativeBase):
    """
    Базовый класс для всех ORM-моделей.
    """

    pass


def generate_uuid() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    """
    Общие поля времени создания и обновления записи.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ReconfigurationTaskModel(Base, TimestampMixin):
    """
    Верхнеуровневая задача реконфигурации.

    Одна задача относится к одному устройству в рамках MVP.
    Позже модель можно расширить до нескольких устройств.
    """

    __tablename__ = "reconfiguration_tasks"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    device_id: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=TaskStatus.PENDING.value,
        index=True,
    )

    rollback_policy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RollbackPolicy.TASK.value,
    )

    trigger_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=TriggerSource.SYSTEM.value,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    batches: Mapped[list["BatchModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="BatchModel.sequence",
    )

    checkpoints: Mapped[list["CheckpointModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="CheckpointModel.created_at",
    )

    execution_logs: Mapped[list["ExecutionLogModel"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="ExecutionLogModel.created_at",
    )


class BatchModel(Base, TimestampMixin):
    """
    Batch — группа действий, которые выполняются последовательно.
    """

    __tablename__ = "batches"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reconfiguration_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=BatchStatus.PENDING.value,
        index=True,
    )

    is_critical: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    task: Mapped["ReconfigurationTaskModel"] = relationship(
        back_populates="batches",
    )

    actions: Mapped[list["ActionExecutionModel"]] = relationship(
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="ActionExecutionModel.sequence",
    )


class ActionExecutionModel(Base, TimestampMixin):
    """
    Выполнение отдельного action в рамках batch.

    Здесь сохраняются:
    - тип действия,
    - его параметры,
    - статус,
    - ошибка,
    - данные для rollback.
    """

    __tablename__ = "action_executions"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    batch_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    action_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ActionStatus.PENDING.value,
        index=True,
    )

    is_critical: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    params_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    rollback_data_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    command_payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    result_payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    batch: Mapped["BatchModel"] = relationship(
        back_populates="actions",
    )


class CheckpointModel(Base):
    """
    Checkpoint состояния до применения изменений.

    Для MVP здесь удобно хранить логический snapshot в JSON.
    Позже можно добавить путь к файлу, raw running-config и т.д.
    """

    __tablename__ = "checkpoints"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reconfiguration_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    device_id: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        index=True,
    )

    checkpoint_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=CheckpointType.DEVICE_STATE.value,
    )

    snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    snapshot_text: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    task: Mapped["ReconfigurationTaskModel"] = relationship(
        back_populates="checkpoints",
    )


class ExecutionLogModel(Base):
    """
    Журнал выполнения задачи.

    Полезен для трассировки, отладки, UI и демонстрации диплома.
    """

    __tablename__ = "execution_logs"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reconfiguration_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    level: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=LogLevel.INFO.value,
    )

    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    context_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    task: Mapped["ReconfigurationTaskModel"] = relationship(
        back_populates="execution_logs",
    )


class ReconfigurationTaskStatusModel(Base):
    """
    Статус выполнения внешней задачи реконфигурации и ее батчей.
    """

    __tablename__ = "reconfiguration_task_status"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    record_type: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="TASK",
        server_default="TASK",
        index=True,
    )

    task_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )

    batch_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        index=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_by: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    status_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )


class TopologySyncStatusModel(Base):
    """
    Статус синхронизации инвентарной топологии (append-only).

    Каждый проход синхры создаёт две строки:
    1) IN_PROGRESS — начало прохода,
    2) OK / FAILED — конец прохода, со счётчиками устройств.

    PK генерируется БД (gen_random_uuid для Postgres, uuid4 для SQLite).
    """

    __tablename__ = "topology_sync_status"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=generate_uuid,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        index=True,
    )

    devices_total: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    devices_synced: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    devices_failed: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    last_full_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
