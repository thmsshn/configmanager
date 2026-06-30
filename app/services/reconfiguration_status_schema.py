from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.utils.logger import get_logger, log_event


def ensure_reconfiguration_task_status_schema(db: Session) -> None:
    """
    Идемпотентно доводит существующую таблицу статусов до схемы TASK/SYNC.

    Все DDL-проверки короткие и не требуют ACCESS EXCLUSIVE lock
    если миграция уже выполнена ранее. ALTER TABLE выполняется
    ТОЛЬКО если колонка действительно NOT NULL — предотвращает
    повторный ACCESS EXCLUSIVE lock на каждом вызове.
    """
    logger = get_logger(__name__)

    try:
        inspector = inspect(db.bind)
        if not inspector.has_table("reconfiguration_task_status"):
            return

        columns = {
            col["name"]: col
            for col in inspector.get_columns("reconfiguration_task_status")
        }

        # Добавить record_type если нет
        if "record_type" not in columns:
            db.execute(
                text(
                    """
                    ALTER TABLE reconfiguration_task_status
                    ADD COLUMN record_type TEXT NOT NULL DEFAULT 'TASK'
                    """
                )
            )
            db.commit()

        # Снять NOT NULL с task_id — только если сейчас nullable=False
        if settings.is_postgres:
            task_id_col = columns.get("task_id")
            if task_id_col is not None and task_id_col.get("nullable") is False:
                db.execute(
                    text(
                        """
                        ALTER TABLE reconfiguration_task_status
                        ALTER COLUMN task_id DROP NOT NULL
                        """
                    )
                )
                db.commit()

    except SQLAlchemyError as exc:
        db.rollback()
        log_event(
            logger,
            "RECONFIGURATION_STATUS_SCHEMA_MIGRATION_FAILED",
            level=40,
            message="Failed to update reconfiguration_task_status schema for TASK/SYNC records.",
            error=str(exc),
        )
        raise
