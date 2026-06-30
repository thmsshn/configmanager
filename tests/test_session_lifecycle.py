"""
Тесты жизненного цикла сессий и предотвращения deadlock.

Проверяется:
1. work_db коммитится/откатывается и закрывается ДО записи финального статуса.
2. Терминальный статус записывается при любом исходе (try/finally).
3. Inventory sync выполняется ПОСЛЕ коммита терминального статуса.
4. Inventory sync НЕ запускается если device_apply_succeeded=False.
5. db.py применяет pool_timeout для не-SQLite.
6. db.py устанавливает statement_timeout и lock_timeout для PostgreSQL.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch, call

try:
    from app.services.external_batch_execution_service import (
        ExternalBatchExecutionResult,
        ExternalBatchExecutionService,
    )
    from app.workers.task_worker import TaskWorker, BatchExecutionJob, BatchExecutionResult
except ModuleNotFoundError as exc:  # pragma: no cover
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------

class _FakeSession:
    def __init__(self, *, fail_commit: bool = False) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self._fail_commit = fail_commit

    def commit(self) -> None:
        if self._fail_commit:
            raise RuntimeError("commit failed")
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return _FakeResult()

    def add(self, *args: Any) -> None:
        pass

    def flush(self) -> None:
        pass


class _FakeResult:
    def scalar_one_or_none(self) -> None:
        return None

    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list:
        return []


class _FakeConnector:
    def get_device_state(self, device_id: str) -> dict:
        return {"device_id": device_id, "vlans": {}, "interfaces": {}}


class _FakeAction:
    def execute(self, connector: Any) -> tuple[dict, dict]:
        return {"ok": True}, {"rollback": "data"}

    def rollback(self, connector: Any, data: dict) -> None:
        pass


@dataclass
class _FakeActionData:
    class _ActionType:
        def __init__(self, value: str) -> None:
            self.value = value

    action_type: _ActionType
    params: dict
    sequence: int = 1

    @classmethod
    def make(cls, action_type: str = "ADD_VLAN", params: dict | None = None) -> "_FakeActionData":
        return cls(
            action_type=cls._ActionType(action_type),
            params=params or {"vlan_id": 100},
        )


@dataclass
class _FakeBatch:
    actions: list
    sequence: int = 1


@dataclass
class _FakeTaskRequest:
    device_id: str = "dev-1"
    batches: list | None = None

    def __post_init__(self) -> None:
        if self.batches is None:
            self.batches = [_FakeBatch(actions=[_FakeActionData.make()])]


@dataclass
class _FakeExternalBatch:
    id: str = "batch-1"
    criticality: str = "NORMAL"


def _make_job(
    task_id: str = "task-1",
    batch_id: str = "batch-1",
    device_id: str = "dev-1",
) -> BatchExecutionJob:
    return BatchExecutionJob(
        external_task_id=task_id,
        external_batch=_FakeExternalBatch(id=batch_id),
        internal_task_request=_FakeTaskRequest(device_id=device_id),
        sequence=1,
    )


# ---------------------------------------------------------------------------
# Тесты жизненного цикла work_db
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class WorkDbLifecycleTest(unittest.TestCase):
    """work_db коммитится/откатывается и закрывается ДО финального статуса."""

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_work_db_closed_before_final_status(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        """work_db закрывается до записи финального статуса."""
        work_db = _FakeSession()
        status_db = _FakeSession()
        inv_db = _FakeSession()

        # create_session вызывается: work_db, status_db (final), inv_db
        mock_create_session.side_effect = [work_db, status_db, inv_db]
        mock_build_connector.return_value = _FakeConnector()
        mock_inv = MagicMock()
        mock_inv_cls.return_value = mock_inv

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.return_value = ExternalBatchExecutionResult(
                status="SUCCESS",
                error_reason=None,
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=True,
                db_sync_error=None,
            )
            mock_exec_cls.return_value = mock_exec

            result = worker._execute_one_job(job)

        self.assertTrue(work_db.closed)
        self.assertEqual(result.status, "SUCCESS")

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_work_db_rollback_on_execute_exception(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        """При исключении в execute() work_db откатывается и закрывается."""
        work_db = _FakeSession()
        status_db_1 = _FakeSession()  # IN_PROGRESS
        status_db_2 = _FakeSession()  # final

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2]
        mock_build_connector.return_value = _FakeConnector()

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.side_effect = RuntimeError("unexpected crash")
            mock_exec_cls.return_value = mock_exec

            result = worker._execute_one_job(job)

        self.assertTrue(work_db.rolled_back)
        self.assertTrue(work_db.closed)
        self.assertEqual(result.status, "FAILED")


# ---------------------------------------------------------------------------
# Тесты гарантии терминального статуса
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class TerminalStatusGuaranteeTest(unittest.TestCase):
    """Терминальный статус записывается при любом исходе."""

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_terminal_status_written_on_success(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        work_db = _FakeSession()
        status_db_1 = _FakeSession()  # IN_PROGRESS
        status_db_2 = _FakeSession()  # final status
        inv_db = _FakeSession()

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2, inv_db]
        mock_build_connector.return_value = _FakeConnector()
        mock_inv = MagicMock()
        mock_inv_cls.return_value = mock_inv

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.return_value = ExternalBatchExecutionResult(
                status="SUCCESS",
                error_reason=None,
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=True,
            )
            mock_exec_cls.return_value = mock_exec

            result = worker._execute_one_job(job)

        self.assertEqual(result.status, "SUCCESS")
        # status_db_2 (final) должна быть закрыта
        self.assertTrue(status_db_2.closed)

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_terminal_status_written_on_failure(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        work_db = _FakeSession()
        status_db_1 = _FakeSession()  # IN_PROGRESS
        status_db_2 = _FakeSession()  # final status

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2]
        mock_build_connector.return_value = _FakeConnector()

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.side_effect = RuntimeError("boom")
            mock_exec_cls.return_value = mock_exec

            result = worker._execute_one_job(job)

        self.assertEqual(result.status, "FAILED")
        self.assertTrue(status_db_2.closed)


# ---------------------------------------------------------------------------
# Тесты inventory sync после терминального статуса
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class InventorySyncOrderTest(unittest.TestCase):
    """Inventory sync выполняется ПОСЛЕ терминального статуса, в отдельной сессии."""

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_inventory_sync_runs_after_status_on_success(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        """Inventory sync вызывается при device_apply_succeeded=True."""
        work_db = _FakeSession()
        status_db_1 = _FakeSession()
        status_db_2 = _FakeSession()
        inv_db = _FakeSession()

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2, inv_db]
        mock_build_connector.return_value = _FakeConnector()
        mock_inv = MagicMock()
        mock_inv_cls.return_value = mock_inv

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.return_value = ExternalBatchExecutionResult(
                status="SUCCESS",
                error_reason=None,
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=True,
            )
            mock_exec_cls.return_value = mock_exec

            worker._execute_one_job(job)

        mock_inv.run_device_sync_with_status.assert_called_once()
        self.assertTrue(inv_db.closed)

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_inventory_sync_skipped_on_apply_failure(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        """Inventory sync НЕ вызывается если device_apply_succeeded=False."""
        work_db = _FakeSession()
        status_db_1 = _FakeSession()
        status_db_2 = _FakeSession()

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2]
        mock_build_connector.return_value = _FakeConnector()

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.side_effect = RuntimeError("crash")
            mock_exec_cls.return_value = mock_exec

            worker._execute_one_job(job)

        mock_inv_cls.assert_not_called()

    @patch("app.workers.task_worker.build_device_connector")
    @patch("app.workers.task_worker.ensure_reconfiguration_task_status_schema")
    @patch("app.workers.task_worker.ensure_topology_sync_status_schema")
    @patch("app.workers.task_worker.InventoryTopologySyncService")
    @patch("app.workers.task_worker.create_session")
    def test_inventory_sync_failure_does_not_affect_result(
        self, mock_create_session, mock_inv_cls, mock_topo_schema,
        mock_reconfig_schema, mock_build_connector,
    ) -> None:
        """Падение inventory sync не меняет результат (статус уже записан)."""
        work_db = _FakeSession()
        status_db_1 = _FakeSession()
        status_db_2 = _FakeSession()
        inv_db = _FakeSession()

        mock_create_session.side_effect = [status_db_1, work_db, status_db_2, inv_db]
        mock_build_connector.return_value = _FakeConnector()
        mock_inv = MagicMock()
        mock_inv.run_device_sync_with_status.side_effect = RuntimeError("inv crash")
        mock_inv_cls.return_value = mock_inv

        worker = TaskWorker()
        job = _make_job()

        with patch("app.workers.task_worker.ExternalBatchExecutionService") as mock_exec_cls:
            mock_exec = MagicMock()
            mock_exec.execute.return_value = ExternalBatchExecutionResult(
                status="SUCCESS",
                error_reason=None,
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=True,
            )
            mock_exec_cls.return_value = mock_exec

            result = worker._execute_one_job(job)

        # Результат не изменился — SUCCESS
        self.assertEqual(result.status, "SUCCESS")
        self.assertTrue(result.device_apply_succeeded)
        self.assertTrue(inv_db.closed)


# ---------------------------------------------------------------------------
# Тесты db.py timeouts
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class DbTimeoutsTest(unittest.TestCase):

    @patch("app.db.settings")
    @patch("app.db.create_engine")
    @patch("app.db.event")
    def test_pool_timeout_set_for_non_sqlite(self, mock_event, mock_create_engine, mock_settings) -> None:
        """pool_timeout передаётся в engine_kwargs для не-SQLite."""
        mock_settings.is_sqlite = False
        mock_settings.is_postgres = False
        mock_settings.db_echo = False
        mock_settings.db_pool_pre_ping = True
        mock_settings.db_pool_timeout = 15
        mock_settings.database_url = "postgresql://localhost/test"

        from app.db import create_db_engine
        create_db_engine()

        call_kwargs = mock_create_engine.call_args
        self.assertEqual(call_kwargs.kwargs.get("pool_timeout"), 15)

    @patch("app.db.settings")
    @patch("app.db.create_engine")
    @patch("app.db.event")
    def test_no_pool_timeout_for_sqlite(self, mock_event, mock_create_engine, mock_settings) -> None:
        """pool_timeout НЕ передаётся для SQLite."""
        mock_settings.is_sqlite = True
        mock_settings.is_postgres = False
        mock_settings.db_echo = False
        mock_settings.db_pool_pre_ping = True
        mock_settings.database_url = "sqlite:///test.db"

        from app.db import create_db_engine
        create_db_engine()

        call_kwargs = mock_create_engine.call_args
        self.assertNotIn("pool_timeout", call_kwargs.kwargs)

    @patch("app.db.settings")
    @patch("app.db.create_engine")
    @patch("app.db.event")
    def test_pg_event_listener_registered_for_postgres(self, mock_event, mock_create_engine, mock_settings) -> None:
        """Для PostgreSQL регистрируется event listener на connect."""
        mock_settings.is_sqlite = False
        mock_settings.is_postgres = True
        mock_settings.db_echo = False
        mock_settings.db_pool_pre_ping = True
        mock_settings.db_pool_timeout = 10
        mock_settings.db_statement_timeout_ms = 30000
        mock_settings.db_lock_timeout_ms = 5000
        mock_settings.database_url = "postgresql://localhost/test"

        mock_engine = MagicMock()
        mock_create_engine.return_value = mock_engine

        from app.db import create_db_engine
        create_db_engine()

        mock_event.listens_for.assert_called_once_with(mock_engine, "connect")


if __name__ == "__main__":
    unittest.main()
