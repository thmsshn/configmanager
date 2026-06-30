from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.models import TopologySyncStatusModel
from app.utils.logger import get_logger, log_event


class TopologySyncStatusService:
    """
    Append-only запись статуса синхронизации топологии в таблицу
    ``topology_sync_status`` и NOTIFY по каналу ``topology_sync_changed``.

    Каждая запись изолирована в собственной короткой транзакции через
    отдельную сессию — aborted рабочая транзакция в основной сессии
    не блокирует запись статуса.
    """

    STATUS_IN_PROGRESS = "IN_PROGRESS"
    STATUS_OK = "OK"
    STATUS_FAILED = "FAILED"

    NOTIFY_CHANNEL = "topology_sync_changed"

    def __init__(self, db: Session, *, session_factory=None) -> None:
        self.db = db
        self._session_factory = session_factory
        self.logger = get_logger(__name__)

    # ------------------------------------------------------------------
    # Публичное API
    # ------------------------------------------------------------------

    def insert_in_progress(self) -> TopologySyncStatusModel:
        """Начало прохода синхронизации."""
        return self._insert(status=self.STATUS_IN_PROGRESS)

    def insert_finished(
        self,
        *,
        total: int,
        synced: int,
        failed: int,
    ) -> TopologySyncStatusModel:
        """
        Конец прохода синхронизации.

        status = OK если synced > 0, иначе FAILED.
        """
        status = self.STATUS_OK if synced > 0 else self.STATUS_FAILED
        return self._insert(
            status=status,
            devices_total=total,
            devices_synced=synced,
            devices_failed=failed,
            last_full_sync_at=datetime.now(timezone.utc),
        )

    # ------------------------------------------------------------------
    # Внутренние методы
    # ------------------------------------------------------------------

    def _insert(
        self,
        *,
        status: str,
        devices_total: int | None = None,
        devices_synced: int | None = None,
        devices_failed: int | None = None,
        last_full_sync_at: datetime | None = None,
    ) -> TopologySyncStatusModel:
        row = TopologySyncStatusModel(
            status=status,
            devices_total=devices_total,
            devices_synced=devices_synced,
            devices_failed=devices_failed,
            last_full_sync_at=last_full_sync_at,
            updated_at=datetime.now(timezone.utc),
        )

        if self._session_factory is not None:
            _create_session = self._session_factory
        else:
            from app.db import create_session as _create_session

        status_db = _create_session()
        try:
            status_db.add(row)
            status_db.flush()
            self._notify(row, status_db)
            status_db.commit()
            status_db.refresh(row)
            return row
        except Exception:
            status_db.rollback()
            raise
        finally:
            status_db.close()

    def _notify(self, row: TopologySyncStatusModel, db: Session) -> None:
        """
        Best-effort PostgreSQL NOTIFY для внешних слушателей (Decision Engine).
        Ошибка нотификации не ронит основной workflow.
        """
        if not settings.is_postgres:
            return

        payload = {
            "id": row.id,
            "status": row.status,
            "devices_total": row.devices_total,
            "devices_synced": row.devices_synced,
            "devices_failed": row.devices_failed,
            "last_full_sync_at": (
                row.last_full_sync_at.isoformat() if row.last_full_sync_at else None
            ),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

        try:
            db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {
                    "channel": self.NOTIFY_CHANNEL,
                    "payload": json.dumps(payload, ensure_ascii=False, default=str),
                },
            )
        except Exception:
            log_event(
                self.logger,
                "TOPOLOGY_SYNC_NOTIFY_FAILED",
                level=30,
                message="Failed to send NOTIFY topology_sync_changed; polling fallback remains.",
            )
