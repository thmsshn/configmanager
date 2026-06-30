"""
Тесты изоляции ошибок при выполнении batch-job.

Проверяется:
1. При DB-ошибке после успешного SSH-apply батч НЕ помечается «SSH failed».
2. Оригинальное исключение логируется с настоящим текстом (repr).
3. ExternalBatchExecutionService различает ошибку устройства и ошибку БД.
4. device_apply_succeeded=True если apply прошёл, даже если DB-sync упал.
5. Ошибка topology sync не маскируется как ConnectorError.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

try:
    from app.exceptions import ConnectorError, DeviceCommandError
    from app.services.external_batch_execution_service import (
        ExternalBatchExecutionResult,
        ExternalBatchExecutionService,
    )
except ModuleNotFoundError as exc:  # pragma: no cover
    ConnectorError = None  # type: ignore[assignment,misc]
    DeviceCommandError = None  # type: ignore[assignment,misc]
    ExternalBatchExecutionResult = None  # type: ignore[assignment,misc]
    ExternalBatchExecutionService = None  # type: ignore[assignment,misc]
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------

class _FakeSession:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def commit(self) -> None:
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

    def refresh(self, *args: Any) -> None:
        pass


class _FakeResult:
    def scalar_one_or_none(self) -> None:
        return None

    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list:
        return []


class _FakeConnector:
    """Коннектор, который всегда «успешно» применяет команды."""

    def get_device_state(self, device_id: str) -> dict:
        return {"device_id": device_id, "vlans": {}, "interfaces": {}}


class _FakeAction:
    def __init__(self, action_type: str, params: dict) -> None:
        self.action_type_value = action_type
        self.executed = False
        self.rolled_back = False

    def execute(self, connector: Any) -> tuple[dict, dict]:
        self.executed = True
        return {"ok": True}, {"rollback": "data"}

    def rollback(self, connector: Any, data: dict) -> None:
        self.rolled_back = True


class _FailingConnectorAction:
    """Action, чей execute бросает DeviceCommandError."""

    def execute(self, connector: Any) -> tuple[dict, dict]:
        raise DeviceCommandError("SSH command execution failed.", device_id="dev-1")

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


# ---------------------------------------------------------------------------
# Тесты ExternalBatchExecutionService
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class ExternalBatchExecutionServiceErrorTest(unittest.TestCase):

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_db_error_after_apply_does_not_report_ssh_failed(
        self, mock_topo_cls,
    ) -> None:
        """
        Apply прошёл, но topology sync упал с DB-ошибкой.
        Результат должен быть SUCCESS с db_sync_error, не FAILED.
        """
        mock_topo = MagicMock()
        mock_topo.apply_action_payload.side_effect = RuntimeError(
            "psycopg2.errors.UniqueViolation: duplicate key"
        )
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            result = service.execute(_FakeTaskRequest())

        self.assertEqual(result.status, "SUCCESS")
        self.assertTrue(result.device_apply_succeeded)
        self.assertIsNotNone(result.db_sync_error)
        self.assertIn("UniqueViolation", result.db_sync_error)
        self.assertNotIn("SSH", result.db_sync_error)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_ssh_error_reports_device_category(
        self, mock_topo_cls,
    ) -> None:
        """Реальная SSH-ошибка помечается как DEVICE."""
        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FailingConnectorAction()
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            result = service.execute(_FakeTaskRequest())

        self.assertIn(result.status, ("FAILED", "ROLLED_BACK"))
        self.assertFalse(result.device_apply_succeeded)
        self.assertIn("DEVICE", result.error_reason)
        self.assertIn("SSH command execution failed", result.error_reason)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_original_exception_repr_preserved(
        self, mock_topo_cls,
    ) -> None:
        """repr() оригинального исключения сохраняется, не теряется за обёрткой."""
        mock_topo = MagicMock()
        original_error = ValueError("constraint violation in device_vlan")
        mock_topo.apply_action_payload.side_effect = original_error
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            result = service.execute(_FakeTaskRequest())

        self.assertEqual(result.status, "SUCCESS")
        self.assertTrue(result.device_apply_succeeded)
        self.assertIn("constraint violation in device_vlan", result.db_sync_error)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_apply_success_topology_fail(
        self, mock_topo_cls,
    ) -> None:
        """Topology sync падает, но apply_succeeded=True."""
        mock_topo = MagicMock()
        mock_topo.apply_action_payload.side_effect = RuntimeError("topo DB error")
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            result = service.execute(_FakeTaskRequest())

        self.assertEqual(result.status, "SUCCESS")
        self.assertTrue(result.device_apply_succeeded)
        self.assertIsNotNone(result.db_sync_error)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_all_steps_succeed(
        self, mock_topo_cls,
    ) -> None:
        """Полный success — никаких ошибок."""
        mock_topo = MagicMock()
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            result = service.execute(_FakeTaskRequest())

        self.assertEqual(result.status, "SUCCESS")
        self.assertTrue(result.device_apply_succeeded)
        self.assertIsNone(result.db_sync_error)
        self.assertIsNone(result.error_reason)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_topology_sync_commits_work_db(
        self, mock_topo_cls,
    ) -> None:
        """После успешного topology sync work_db.commit() вызывается."""
        mock_topo = MagicMock()
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            service.execute(_FakeTaskRequest())

        self.assertTrue(work_db.committed)

    @patch("app.services.external_batch_execution_service.TopologySyncService")
    def test_topology_sync_failure_rollbacks_work_db(
        self, mock_topo_cls,
    ) -> None:
        """При ошибке topology sync work_db.rollback() вызывается."""
        mock_topo = MagicMock()
        mock_topo.apply_action_payload.side_effect = RuntimeError("DB down")
        mock_topo_cls.return_value = mock_topo

        work_db = _FakeSession()
        connector = _FakeConnector()

        with patch("app.services.external_batch_execution_service.build_action") as mock_build:
            mock_build.return_value = _FakeAction("ADD_VLAN", {"vlan_id": 100})
            service = ExternalBatchExecutionService(connector=connector, db=work_db)
            service.execute(_FakeTaskRequest())

        self.assertTrue(work_db.rolled_back)


if __name__ == "__main__":
    unittest.main()
