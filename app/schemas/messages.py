from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from app.enums import (
    ActionStatus,
    ActionType,
    BatchStatus,
    RollbackPolicy,
    TaskStatus,
    TriggerSource,
)
from app.schemas.common import BaseSchema, BatchCreateRequest, TaskCreateRequest


class TaskRequestMessage(BaseSchema):
    """
    Входящее сообщение с задачей реконфигурации.
    Это внешний контракт для получения задачи от другого сервиса.
    """

    request_id: str = Field(..., min_length=1, max_length=255)
    name: str = Field(..., min_length=3, max_length=255)
    description: str | None = Field(default=None, max_length=1000)
    device_id: str = Field(..., min_length=1, max_length=255)
    rollback_policy: RollbackPolicy = Field(default=RollbackPolicy.TASK)
    trigger_source: TriggerSource = Field(default=TriggerSource.QUEUE)
    batches: list[BatchCreateRequest] = Field(..., min_length=1)

    @field_validator("request_id")
    @classmethod
    def validate_request_id_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("request_id must not be blank.")
        return value

    def to_task_create_request(self) -> TaskCreateRequest:
        return TaskCreateRequest(
            name=self.name,
            description=self.description,
            device_id=self.device_id,
            rollback_policy=self.rollback_policy,
            trigger_source=TriggerSource.QUEUE,
            batches=self.batches,
        )


class TaskResultActionMessage(BaseSchema):
    """
    Результат выполнения одного действия.
    """

    sequence: int = Field(..., ge=1)
    action_type: ActionType
    status: ActionStatus
    is_critical: bool
    params: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    rollback_data: dict[str, Any] = Field(default_factory=dict)
    result_payload: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class TaskResultBatchMessage(BaseSchema):
    """
    Результат выполнения одного batch.
    """

    sequence: int = Field(..., ge=1)
    status: BatchStatus
    is_critical: bool
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    actions: list[TaskResultActionMessage] = Field(default_factory=list)


class TaskResultMessage(BaseSchema):
    """
    Исходящее сообщение с результатом выполнения задачи.
    """

    request_id: str = Field(..., min_length=1, max_length=255)
    task_id: str = Field(..., min_length=1, max_length=255)
    device_id: str = Field(..., min_length=1, max_length=255)
    status: TaskStatus
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    batches: list[TaskResultBatchMessage] = Field(default_factory=list)


class BatchResultMessage(BaseSchema):
    """
    Исходящее сообщение результата выполнения одного batch.
    """

    task_id: str = Field(..., min_length=1)
    batch_id: str = Field(..., min_length=1)
    status: str = Field(..., pattern="^(SUCCESS|FAILED|ROLLED_BACK)$")
    error_reason: str | None = None
    applied_at: str = Field(..., min_length=1)