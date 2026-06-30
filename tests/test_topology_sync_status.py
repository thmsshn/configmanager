"""
Тесты статуса синхронизации топологии через таблицу topology_sync_status.

Проверяются:
1. Каждый переход добавляет новую строку (IN_PROGRESS -> OK / FAILED)
   с UUID, счётчиками и last_full_sync_at.
2. После каждой вставки отправляется NOTIFY topology_sync_changed.
3. В reconfiguration_task_status синхра больше не пишет.
4. Запись статуса изолирована в собственной короткой транзакции.
"""

from __future__ import annotations

import json
import unittest
import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

try:
    from app.models import TopologySyncStatusModel
    from app.services.topology_sync_status_service import TopologySyncStatusService
    from app.services.inventory_topology_sync_service import (
        InventoryTopologySyncService,
        TopologySyncResult,
    )
except ModuleNotFoundError as exc:  # pragma: no cover
    TopologySyncStatusModel = None  # type: ignore[assignment,misc]
    TopologySyncStatusService = None  # type: ignore[assignment,misc]
    InventoryTopologySyncService = None  # type: ignore[assignment,misc]
    TopologySyncResult = None  # type: ignore[assignment,misc]
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Вспомогательные фейки для SQLAlchemy Session
# ---------------------------------------------------------------------------

class _FakeSession:
    """Минимальный фейк Session для unit-тестов."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.flushed = False
        self.committed = False
        self.closed = False
        self.rolled_back = False
        self.executed_statements: list[tuple[str, dict[str, Any] | None]] = []
        self.bind = None

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    def flush(self) -> None:
        self.flushed = True
        for item in self.added:
            if hasattr(item, "id") and item.id is None:
                item.id = str(uuid.uuid4())

    def commit(self) -> None:
        self.committed = True

    def refresh(self, instance: Any) -> None:
        pass

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        self.executed_statements.append((str(statement), params))
        return _FakeResult()


class _FakeResult:
    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list:
        return []

    def scalar_one_or_none(self) -> None:
        return None

    def scalar_one(self) -> str:
        return "fake-id"


# ---------------------------------------------------------------------------
# Тесты TopologySyncStatusService
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class TopologySyncStatusServiceTest(unittest.TestCase):

    def test_insert_in_progress_creates_row_with_uuid(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
        row = service.insert_in_progress()

        self.assertIsNotNone(row.id)
        self.assertEqual(len(row.id), 36)
        self.assertEqual(row.status, "IN_PROGRESS")
        self.assertIsNone(row.devices_total)
        self.assertIsNone(row.devices_synced)
        self.assertIsNone(row.devices_failed)
        self.assertIsNone(row.last_full_sync_at)
        self.assertIsNotNone(row.updated_at)
        self.assertTrue(status_db.committed)
        self.assertTrue(status_db.closed)

    def test_insert_finished_ok_creates_row_with_counters(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
        row = service.insert_finished(total=5, synced=4, failed=1)

        self.assertIsNotNone(row.id)
        self.assertEqual(row.status, "OK")
        self.assertEqual(row.devices_total, 5)
        self.assertEqual(row.devices_synced, 4)
        self.assertEqual(row.devices_failed, 1)
        self.assertIsNotNone(row.last_full_sync_at)
        self.assertIsInstance(row.last_full_sync_at, datetime)

    def test_insert_finished_failed_when_zero_synced(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
        row = service.insert_finished(total=3, synced=0, failed=3)

        self.assertEqual(row.status, "FAILED")
        self.assertEqual(row.devices_total, 3)
        self.assertEqual(row.devices_synced, 0)
        self.assertEqual(row.devices_failed, 3)
        self.assertIsNotNone(row.last_full_sync_at)

    def test_each_insert_creates_new_row(self) -> None:
        """Таблица append-only — каждый вызов создаёт НОВУЮ строку."""
        sessions_returned: list[_FakeSession] = []

        def _fresh_session() -> _FakeSession:
            s = _FakeSession()
            sessions_returned.append(s)
            return s

        work_db = _FakeSession()
        service = TopologySyncStatusService(work_db, session_factory=_fresh_session)  # type: ignore[arg-type]
        row1 = service.insert_in_progress()
        row2 = service.insert_finished(total=2, synced=2, failed=0)

        self.assertNotEqual(row1.id, row2.id)
        self.assertEqual(len(sessions_returned), 2)
        for s in sessions_returned:
            self.assertTrue(s.committed)
            self.assertTrue(s.closed)

    def test_notify_called_on_postgres(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        with patch("app.services.topology_sync_status_service.settings") as mock_settings:
            mock_settings.is_postgres = True
            service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
            service.insert_in_progress()

        notify_calls = [
            (stmt, params)
            for stmt, params in status_db.executed_statements
            if "pg_notify" in stmt
        ]
        self.assertEqual(len(notify_calls), 1)
        stmt, params = notify_calls[0]
        self.assertEqual(params["channel"], "topology_sync_changed")
        payload = json.loads(params["payload"])
        self.assertEqual(payload["status"], "IN_PROGRESS")

    def test_notify_not_called_on_sqlite(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        with patch("app.services.topology_sync_status_service.settings") as mock_settings:
            mock_settings.is_postgres = False
            service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
            service.insert_in_progress()

        notify_calls = [
            (stmt, params)
            for stmt, params in status_db.executed_statements
            if "pg_notify" in str(stmt)
        ]
        self.assertEqual(len(notify_calls), 0)

    def test_notify_on_finished(self) -> None:
        status_db = _FakeSession()
        work_db = _FakeSession()
        with patch("app.services.topology_sync_status_service.settings") as mock_settings:
            mock_settings.is_postgres = True
            service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
            service.insert_finished(total=10, synced=8, failed=2)

        notify_calls = [
            (stmt, params)
            for stmt, params in status_db.executed_statements
            if "pg_notify" in stmt
        ]
        self.assertEqual(len(notify_calls), 1)
        payload = json.loads(notify_calls[0][1]["payload"])
        self.assertEqual(payload["status"], "OK")
        self.assertEqual(payload["devices_total"], 10)
        self.assertEqual(payload["devices_synced"], 8)
        self.assertEqual(payload["devices_failed"], 2)
        self.assertIsNotNone(payload["last_full_sync_at"])

    def test_status_write_uses_isolated_session(self) -> None:
        """Запись статуса использует свою сессию, а не рабочую."""
        work_db = _FakeSession()
        status_db = _FakeSession()
        service = TopologySyncStatusService(work_db, session_factory=lambda: status_db)  # type: ignore[arg-type]
        service.insert_in_progress()

        self.assertEqual(len(work_db.added), 0)
        self.assertFalse(work_db.committed)
        self.assertEqual(len(status_db.added), 1)
        self.assertTrue(status_db.committed)
        self.assertTrue(status_db.closed)


# ---------------------------------------------------------------------------
# Тест: InventoryTopologySyncService больше не пишет в reconfiguration_task_status
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class InventoryTopologySyncNoLegacySyncStatusTest(unittest.TestCase):

    def test_no_reconfiguration_status_service_import(self) -> None:
        import importlib
        import app.services.inventory_topology_sync_service as mod

        source = importlib.util.find_spec(mod.__name__)
        self.assertIsNotNone(source)

        self.assertFalse(
            hasattr(mod, "ReconfigurationStatusService"),
            "InventoryTopologySyncService should no longer import ReconfigurationStatusService",
        )

    def test_uses_topology_sync_status_service(self) -> None:
        db = _FakeSession()
        service = InventoryTopologySyncService(db)  # type: ignore[arg-type]
        self.assertIsInstance(service.sync_status_service, TopologySyncStatusService)


# ---------------------------------------------------------------------------
# Тест: ReconfigurationStatusService больше не содержит SYNC-методов
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class ReconfigurationStatusServiceNoSyncTest(unittest.TestCase):

    def test_no_sync_methods(self) -> None:
        from app.services.reconfiguration_status_service import ReconfigurationStatusService

        self.assertFalse(hasattr(ReconfigurationStatusService, "add_sync_status"))
        self.assertFalse(hasattr(ReconfigurationStatusService, "add_sync_started"))
        self.assertFalse(hasattr(ReconfigurationStatusService, "add_sync_finished"))

    def test_no_record_type_sync(self) -> None:
        from app.services.reconfiguration_status_service import ReconfigurationStatusService

        self.assertFalse(hasattr(ReconfigurationStatusService, "RECORD_TYPE_SYNC"))


# ---------------------------------------------------------------------------
# Тест: полный цикл синхры через run_full_sync
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class FullSyncLifecycleTest(unittest.TestCase):

    def test_full_sync_writes_in_progress_then_ok(self) -> None:
        db = _FakeSession()
        all_status_sessions: list[_FakeSession] = []

        def _fresh_session() -> _FakeSession:
            s = _FakeSession()
            all_status_sessions.append(s)
            return s

        service = InventoryTopologySyncService(db)  # type: ignore[arg-type]
        service.sync_status_service._session_factory = _fresh_session
        with patch.object(service, "_load_inventory_devices", return_value=[]):
            result = service.run_full_sync(connector=MagicMock())

        self.assertEqual(len(all_status_sessions), 2)
        rows = [s.added[0] for s in all_status_sessions if s.added]
        self.assertEqual(rows[0].status, "IN_PROGRESS")
        self.assertEqual(rows[1].status, "FAILED")
        self.assertEqual(result.total, 0)

    def test_full_sync_with_successful_device(self) -> None:
        from app.services.inventory_topology_sync_service import InventoryDevice

        db = _FakeSession()
        all_status_sessions: list[_FakeSession] = []

        def _fresh_session() -> _FakeSession:
            s = _FakeSession()
            all_status_sessions.append(s)
            return s

        service = InventoryTopologySyncService(db)  # type: ignore[arg-type]
        service.sync_status_service._session_factory = _fresh_session
        device = InventoryDevice(device_id="dev-1", mgmt_ip="10.0.0.1")
        with (
            patch.object(service, "_load_inventory_devices", return_value=[device]),
            patch.object(service, "sync_device", return_value=None),
        ):
            result = service.run_full_sync(connector=MagicMock())

        self.assertEqual(len(all_status_sessions), 2)
        rows = [s.added[0] for s in all_status_sessions if s.added]
        self.assertEqual(rows[0].status, "IN_PROGRESS")
        self.assertEqual(rows[1].status, "OK")
        self.assertEqual(rows[1].devices_total, 1)
        self.assertEqual(rows[1].devices_synced, 1)
        self.assertEqual(rows[1].devices_failed, 0)
        self.assertIsNotNone(rows[1].last_full_sync_at)


if __name__ == "__main__":
    unittest.main()
