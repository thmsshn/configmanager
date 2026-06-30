"""
Тесты изоляции транзакций записи статусов.

Проверяется:
1. При ошибке обработки задачи запись FAILED-статуса проходит успешно
   (не ловит InFailedSqlTransaction).
2. Запись статуса использует собственную транзакцию с commit.
3. Падение рабочей SQL не мешает записать терминальный статус.
4. ReconfigurationStatusService.add_status и TopologySyncStatusService._insert
   открывают отдельную сессию через session_factory / create_session().
"""

from __future__ import annotations

import unittest
import uuid
from datetime import datetime, timezone
from typing import Any

try:
    from app.models import ReconfigurationTaskStatusModel, TopologySyncStatusModel
    from app.services.reconfiguration_status_service import ReconfigurationStatusService
    from app.services.topology_sync_status_service import TopologySyncStatusService
except ModuleNotFoundError as exc:  # pragma: no cover
    ReconfigurationTaskStatusModel = None  # type: ignore[assignment,misc]
    TopologySyncStatusModel = None  # type: ignore[assignment,misc]
    ReconfigurationStatusService = None  # type: ignore[assignment,misc]
    TopologySyncStatusService = None  # type: ignore[assignment,misc]
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Фейк-сессии
# ---------------------------------------------------------------------------

class _FakeSession:
    """Здоровая сессия."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.committed = False
        self.closed = False
        self.rolled_back = False
        self.executed_statements: list[tuple[str, Any]] = []
        self.bind = None

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    def flush(self) -> None:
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

    def execute(self, statement: Any, params: Any = None) -> Any:
        self.executed_statements.append((str(statement), params))
        return _FakeResult()


class _AbortedSession:
    """
    Имитирует PostgreSQL-сессию в aborted state:
    любая операция кроме rollback/close бросает InFailedSqlTransaction.
    """

    def __init__(self) -> None:
        self.bind = None
        self.rolled_back = False
        self.closed = False

    def _raise(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError(
            "psycopg2.errors.InFailedSqlTransaction: "
            "current transaction is aborted, commands ignored until end of transaction block"
        )

    add = _raise
    flush = _raise
    commit = _raise
    refresh = _raise

    def execute(self, *args: Any, **kwargs: Any) -> None:
        self._raise()

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class _FakeResult:
    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list:
        return []

    def scalar_one_or_none(self) -> None:
        return None

    def scalars(self) -> "_FakeResult":
        return self

    def first(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Тесты: ReconfigurationStatusService пишет статус в изолированной транзакции
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class ReconfigurationStatusIsolationTest(unittest.TestCase):

    def test_add_status_uses_isolated_session(self) -> None:
        """add_status открывает отдельную сессию и коммитит в ней."""
        aborted_work_db = _AbortedSession()
        status_db = _FakeSession()

        service = ReconfigurationStatusService(
            aborted_work_db,  # type: ignore[arg-type]
            session_factory=lambda: status_db,
        )
        row = service.add_status(
            task_id="task-123",
            status="FAILED",
            status_reason="Something went wrong",
        )

        self.assertEqual(row.status, "FAILED")
        self.assertEqual(row.task_id, "task-123")
        self.assertIsNotNone(row.id)
        self.assertTrue(status_db.committed)
        self.assertTrue(status_db.closed)

    def test_failed_status_survives_aborted_work_transaction(self) -> None:
        """
        Главный сценарий бага: рабочая транзакция aborted,
        но FAILED-статус всё равно записывается.
        """
        aborted_db = _AbortedSession()
        fresh_status_db = _FakeSession()

        service = ReconfigurationStatusService(
            aborted_db,  # type: ignore[arg-type]
            session_factory=lambda: fresh_status_db,
        )
        row = service.add_status(
            task_id="task-456",
            status="FAILED",
            batch_id="batch-789",
            status_reason="SQL error in batch execution",
        )

        self.assertEqual(row.status, "FAILED")
        self.assertEqual(row.batch_id, "batch-789")
        self.assertTrue(fresh_status_db.committed)

    def test_success_status_also_isolated(self) -> None:
        """Даже SUCCESS-статус пишется через свою сессию."""
        work_db = _FakeSession()
        status_db = _FakeSession()

        service = ReconfigurationStatusService(
            work_db,  # type: ignore[arg-type]
            session_factory=lambda: status_db,
        )
        row = service.add_status(task_id="task-ok", status="SUCCESS")

        self.assertEqual(row.status, "SUCCESS")
        self.assertEqual(len(work_db.added), 0)
        self.assertFalse(work_db.committed)
        self.assertEqual(len(status_db.added), 1)
        self.assertTrue(status_db.committed)
        self.assertTrue(status_db.closed)

    def test_each_add_status_gets_fresh_session(self) -> None:
        """Каждый вызов add_status создаёт свою сессию."""
        sessions: list[_FakeSession] = []

        def _make() -> _FakeSession:
            s = _FakeSession()
            sessions.append(s)
            return s

        work_db = _FakeSession()

        service = ReconfigurationStatusService(
            work_db,  # type: ignore[arg-type]
            session_factory=_make,
        )
        service.add_status(task_id="t1", status="IN_PROGRESS")
        service.add_status(task_id="t1", status="SUCCESS")

        self.assertEqual(len(sessions), 2)
        for s in sessions:
            self.assertTrue(s.committed)
            self.assertTrue(s.closed)


# ---------------------------------------------------------------------------
# Тесты: TopologySyncStatusService пишет статус в изолированной транзакции
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class TopologySyncStatusIsolationTest(unittest.TestCase):

    def test_insert_uses_isolated_session(self) -> None:
        aborted_work_db = _AbortedSession()
        status_db = _FakeSession()

        service = TopologySyncStatusService(
            aborted_work_db,  # type: ignore[arg-type]
            session_factory=lambda: status_db,
        )
        row = service.insert_in_progress()

        self.assertEqual(row.status, "IN_PROGRESS")
        self.assertTrue(status_db.committed)
        self.assertTrue(status_db.closed)

    def test_failed_sync_status_survives_aborted_transaction(self) -> None:
        """
        Рабочая транзакция sync-сервиса aborted, но insert_finished
        всё равно записывает FAILED-статус.
        """
        aborted_db = _AbortedSession()
        fresh_status_db = _FakeSession()

        service = TopologySyncStatusService(
            aborted_db,  # type: ignore[arg-type]
            session_factory=lambda: fresh_status_db,
        )
        row = service.insert_finished(total=5, synced=0, failed=5)

        self.assertEqual(row.status, "FAILED")
        self.assertEqual(row.devices_total, 5)
        self.assertTrue(fresh_status_db.committed)
        self.assertTrue(fresh_status_db.closed)

    def test_work_session_not_used_for_status(self) -> None:
        """Рабочая сессия вообще не участвует в записи статуса."""
        work_db = _FakeSession()
        status_db = _FakeSession()

        service = TopologySyncStatusService(
            work_db,  # type: ignore[arg-type]
            session_factory=lambda: status_db,
        )
        service.insert_in_progress()

        self.assertEqual(len(work_db.added), 0)
        self.assertFalse(work_db.committed)
        self.assertEqual(len(status_db.added), 1)
        self.assertTrue(status_db.committed)


# ---------------------------------------------------------------------------
# Тест: сценарий end-to-end — ошибка в batch → FAILED записывается
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class EndToEndAbortedTransactionTest(unittest.TestCase):

    def test_sequential_status_writes_after_sql_error(self) -> None:
        """
        Имитация: IN_PROGRESS записался, потом рабочая сессия aborted,
        потом FAILED тоже записывается успешно.
        """
        sessions: list[_FakeSession] = []

        def _make() -> _FakeSession:
            s = _FakeSession()
            sessions.append(s)
            return s

        aborted_db = _AbortedSession()

        service = ReconfigurationStatusService(
            aborted_db,  # type: ignore[arg-type]
            session_factory=_make,
        )

        row1 = service.add_status(task_id="t1", status="IN_PROGRESS")
        self.assertEqual(row1.status, "IN_PROGRESS")

        row2 = service.add_status(
            task_id="t1",
            status="FAILED",
            status_reason="constraint violation in device_vlan",
        )
        self.assertEqual(row2.status, "FAILED")
        self.assertNotEqual(row1.id, row2.id)

        self.assertEqual(len(sessions), 2)
        for s in sessions:
            self.assertTrue(s.committed)
            self.assertTrue(s.closed)


if __name__ == "__main__":
    unittest.main()
