from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.utils.logger import get_logger, log_event


def ensure_topology_sync_status_schema(db: Session) -> None:
    """
    Идемпотентно создаёт таблицу ``topology_sync_status``, если её нет.

    На Postgres PK генерируется через ``gen_random_uuid()``,
    на SQLite — через Python-default в ORM-модели.
    """
    logger = get_logger(__name__)

    try:
        inspector = inspect(db.bind)
        if inspector.has_table("topology_sync_status"):
            return

        if settings.is_postgres:
            db.execute(
                text(
                    """
                    CREATE TABLE topology_sync_status (
                        id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        status          VARCHAR(32)  NOT NULL,
                        devices_total   INTEGER,
                        devices_synced  INTEGER,
                        devices_failed  INTEGER,
                        last_full_sync_at TIMESTAMPTZ,
                        updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
                    )
                    """
                )
            )
        else:
            db.execute(
                text(
                    """
                    CREATE TABLE topology_sync_status (
                        id              VARCHAR(36)  PRIMARY KEY,
                        status          VARCHAR(32)  NOT NULL,
                        devices_total   INTEGER,
                        devices_synced  INTEGER,
                        devices_failed  INTEGER,
                        last_full_sync_at DATETIME,
                        updated_at      DATETIME     NOT NULL DEFAULT (datetime('now'))
                    )
                    """
                )
            )

        db.commit()

        log_event(
            logger,
            "TOPOLOGY_SYNC_STATUS_SCHEMA_CREATED",
            message="Table topology_sync_status created successfully.",
        )

    except SQLAlchemyError as exc:
        db.rollback()
        log_event(
            logger,
            "TOPOLOGY_SYNC_STATUS_SCHEMA_FAILED",
            level=40,
            message="Failed to create topology_sync_status table.",
            error=str(exc),
        )
        raise
