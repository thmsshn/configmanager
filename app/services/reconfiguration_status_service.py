from __future__ import annotations

from datetime import datetime, timezone
import json
import time

from sqlalchemy import desc, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ReconfigurationTaskStatusModel
from app.utils.logger import get_logger, log_event


class ReconfigurationStatusService:
    """
    Сервис записи и чтения статусов выполнения внешних задач/батчей.

    Каждая запись статуса изолирована в собственной короткой транзакции
    через отдельную сессию — статус-журнал append-only и не должен делить
    транзакцию с рабочими SQL обработки задачи.

    Важно: набор статусов должен оставаться совместимым с SQL constraint из
    007-reconfig-task-status-confirm.sql. Поэтому для подтверждения во внешней
    таблице используются AWAITING_CONFIRMATION / CONFIRMED / CANCEL.
    """

    STATUS_PENDING = "PENDING"
    STATUS_IN_PROGRESS = "IN_PROGRESS"
    STATUS_SUCCESS = "SUCCESS"
    STATUS_FAILED = "FAILED"
    STATUS_ROLLED_BACK = "ROLLED_BACK"
    STATUS_CANCEL = "CANCEL"
    STATUS_AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    STATUS_CONFIRMED = "CONFIRMED"

    RECORD_TYPE_TASK = "TASK"

    # Алиасы бизнес-терминов к SQL-совместимым значениям.
    STATUS_PENDING_APPROVAL = STATUS_AWAITING_CONFIRMATION
    STATUS_APPROVED = STATUS_CONFIRMED
    STATUS_CANCELLED = STATUS_CANCEL
    DB_CONSTRAINT_STATUSES = {
        STATUS_IN_PROGRESS,
        STATUS_SUCCESS,
        STATUS_FAILED,
        STATUS_ROLLED_BACK,
        STATUS_CANCEL,
    }
    APP_STATUSES = DB_CONSTRAINT_STATUSES | {
        STATUS_AWAITING_CONFIRMATION,
        STATUS_CONFIRMED,
    }

    # Синонимы оставлены для совместимости с возможными UI-именами, но в БД
    # с текущим SQL constraint штатно должны попадать CONFIRMED и CANCEL.
    APPROVED_STATUSES = {STATUS_CONFIRMED, "APPROVED"}
    CANCELLED_STATUSES = {STATUS_CANCEL, "CANCELLED"}

    def __init__(self, db: Session, *, session_factory=None) -> None:
        self.db = db
        self._session_factory = session_factory
        self.logger = get_logger(__name__)

    def has_cancelled_task(self, task_id: str) -> bool:
        stmt = (
            select(ReconfigurationTaskStatusModel.id)
            .where(
                ReconfigurationTaskStatusModel.record_type == self.RECORD_TYPE_TASK,
                ReconfigurationTaskStatusModel.task_id == task_id,
                ReconfigurationTaskStatusModel.batch_id.is_(None),
                ReconfigurationTaskStatusModel.status.in_(tuple(self.CANCELLED_STATUSES)),
            )
            .limit(1)
        )
        return self.db.execute(stmt).scalar_one_or_none() is not None

    def has_confirmed_task(self, task_id: str) -> bool:
        stmt = (
            select(ReconfigurationTaskStatusModel.id)
            .where(
                ReconfigurationTaskStatusModel.record_type == self.RECORD_TYPE_TASK,
                ReconfigurationTaskStatusModel.task_id == task_id,
                ReconfigurationTaskStatusModel.batch_id.is_(None),
                ReconfigurationTaskStatusModel.status.in_(tuple(self.APPROVED_STATUSES)),
            )
            .limit(1)
        )
        return self.db.execute(stmt).scalar_one_or_none() is not None

    def add_status(
        self,
        *,
        task_id: str,
        status: str,
        batch_id: str | None = None,
        updated_by: str | None = "config_manager_worker",
        status_reason: str | None = None,
    ) -> ReconfigurationTaskStatusModel:
        """
        Запись статуса в отдельной короткой транзакции.

        Используется свежая сессия, чтобы aborted-транзакция рабочей
        сессии (self.db) не блокировала запись терминального статуса
        (FAILED, ROLLED_BACK и т.д.).
        """
        if status not in self.APP_STATUSES:
            raise ValueError(f"Unsupported status for reconfiguration_task_status: {status}")

        row = ReconfigurationTaskStatusModel(
            record_type=self.RECORD_TYPE_TASK,
            task_id=task_id,
            batch_id=batch_id,
            status=status,
            updated_at=datetime.now(timezone.utc),
            updated_by=updated_by,
            status_reason=status_reason,
        )

        if self._session_factory is not None:
            _create_session = self._session_factory
        else:
            from app.db import create_session as _create_session

        status_db = _create_session()
        try:
            status_db.add(row)
            status_db.flush()
            self._notify_status_changed(row, status_db)
            status_db.commit()
            status_db.refresh(row)
            return row
        except IntegrityError as exc:
            status_db.rollback()
            if self._is_status_constraint_violation(exc):
                log_event(
                    self.logger,
                    "STATUS_CONSTRAINT_VIOLATION",
                    level=40,
                    message="Status value violates DB check constraint for reconfiguration_task_status.",
                    status=status,
                    allowed_by_db=sorted(self.DB_CONSTRAINT_STATUSES),
                    hint="Gateway migration must allow AWAITING_CONFIRMATION and CONFIRMED when approval flow is enabled.",
                )
            raise
        finally:
            status_db.close()

    @staticmethod
    def _is_status_constraint_violation(exc: IntegrityError) -> bool:
        orig = getattr(exc, "orig", None)
        pgcode = getattr(orig, "pgcode", None)
        if pgcode == "23514":
            return True
        text_message = str(orig or exc).lower()
        return "ck_reconfiguration_task_status" in text_message or "check constraint" in text_message

    def add_awaiting_confirmation(self, task_id: str) -> ReconfigurationTaskStatusModel:
        return self.add_status(
            task_id=task_id,
            status=self.STATUS_AWAITING_CONFIRMATION,
            status_reason="Task is waiting for admin confirmation.",
        )

    def add_cancelled_by_worker(
        self,
        task_id: str,
        reason: str | None = None,
    ) -> ReconfigurationTaskStatusModel:
        return self.add_status(
            task_id=task_id,
            status=self.STATUS_CANCEL,
            status_reason=reason or "Task was cancelled before execution.",
        )

    def get_latest_task_status(self, task_id: str) -> ReconfigurationTaskStatusModel | None:
        stmt = (
            select(ReconfigurationTaskStatusModel)
            .where(
                ReconfigurationTaskStatusModel.record_type == self.RECORD_TYPE_TASK,
                ReconfigurationTaskStatusModel.task_id == task_id,
                ReconfigurationTaskStatusModel.batch_id.is_(None),
            )
            .order_by(
                desc(ReconfigurationTaskStatusModel.updated_at),
                desc(ReconfigurationTaskStatusModel.id),
            )
            .limit(1)
        )
        return self.db.execute(stmt).scalars().first()

    def wait_for_confirmation(self, task_id: str) -> str:
        """
        Блокирующее ожидание решения администратора.

        Возвращает:
        - CONFIRMED, если задача подтверждена;
        - CANCEL, если задача отменена.
        """
        while True:
            latest = self.get_latest_task_status(task_id)
            latest_status = latest.status if latest is not None else None

            if latest_status in self.APPROVED_STATUSES:
                return self.STATUS_CONFIRMED

            if latest_status in self.CANCELLED_STATUSES:
                return self.STATUS_CANCEL

            time.sleep(settings.approval_poll_interval_seconds)

    def _notify_status_changed(self, row: ReconfigurationTaskStatusModel, db: Session) -> None:
        """
        Best-effort PostgreSQL NOTIFY для внешних слушателей.
        Ошибка нотификации не должна ронять основной workflow:
        Decision Engine/UI всё равно могут использовать polling fallback.
        """
        if not settings.is_postgres:
            return

        payload = {
            "id": row.id,
            "record_type": row.record_type,
            "task_id": row.task_id,
            "batch_id": row.batch_id,
            "status": row.status,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "updated_by": row.updated_by,
            "status_reason": row.status_reason,
        }

        try:
            db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {
                    "channel": "reconfiguration_task_status_changed",
                    "payload": json.dumps(payload, ensure_ascii=False, default=str),
                },
            )
        except Exception:
            # Silent fallback: polling остается резервным механизмом.
            return
