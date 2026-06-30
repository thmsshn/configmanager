"""
Тесты:
1. ensure_reconfiguration_task_status_schema не выполняет ALTER если nullable уже True.
2. DELETE_VLAN удаляет interface_vlan для ACCESS-порта (не оставляет NULL).
"""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import MagicMock, patch, call

try:
    from app.services.reconfiguration_status_schema import ensure_reconfiguration_task_status_schema
    from app.services.topology_sync_service import TopologySyncService
except ModuleNotFoundError as exc:  # pragma: no cover
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Фейки для schema tests
# ---------------------------------------------------------------------------

class _FakeInspector:
    def __init__(self, *, has_table: bool = True, columns: list | None = None) -> None:
        self._has_table = has_table
        self._columns = columns or []

    def has_table(self, name: str) -> bool:
        return self._has_table

    def get_columns(self, name: str) -> list[dict]:
        return self._columns


class _FakeSession:
    def __init__(self) -> None:
        self.executed_statements: list[str] = []
        self.committed = False
        self.rolled_back = False
        self.bind = MagicMock()

    def execute(self, stmt, params=None) -> MagicMock:
        self.executed_statements.append(str(stmt.text if hasattr(stmt, "text") else stmt))
        return MagicMock()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


# ---------------------------------------------------------------------------
# Тесты schema migration (DDL)
# ---------------------------------------------------------------------------

@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class SchemaIdempotencyTest(unittest.TestCase):

    @patch("app.services.reconfiguration_status_schema.settings")
    @patch("app.services.reconfiguration_status_schema.inspect")
    def test_no_alter_when_already_nullable(self, mock_inspect, mock_settings) -> None:
        """Если task_id уже nullable — ALTER TABLE не выполняется."""
        mock_settings.is_postgres = True

        inspector = _FakeInspector(
            has_table=True,
            columns=[
                {"name": "id", "nullable": False},
                {"name": "task_id", "nullable": True},  # уже nullable!
                {"name": "record_type", "nullable": False},
            ],
        )
        mock_inspect.return_value = inspector

        db = _FakeSession()
        ensure_reconfiguration_task_status_schema(db)

        # Не должно быть ALTER TABLE в выполненных запросах
        for stmt in db.executed_statements:
            self.assertNotIn("ALTER TABLE", stmt)

    @patch("app.services.reconfiguration_status_schema.settings")
    @patch("app.services.reconfiguration_status_schema.inspect")
    def test_alter_when_not_nullable(self, mock_inspect, mock_settings) -> None:
        """Если task_id NOT NULL — ALTER TABLE выполняется."""
        mock_settings.is_postgres = True

        inspector = _FakeInspector(
            has_table=True,
            columns=[
                {"name": "id", "nullable": False},
                {"name": "task_id", "nullable": False},  # NOT NULL
                {"name": "record_type", "nullable": False},
            ],
        )
        mock_inspect.return_value = inspector

        db = _FakeSession()
        ensure_reconfiguration_task_status_schema(db)

        alter_found = any("ALTER TABLE" in stmt and "DROP NOT NULL" in stmt for stmt in db.executed_statements)
        self.assertTrue(alter_found, f"ALTER TABLE not found in: {db.executed_statements}")

    @patch("app.services.reconfiguration_status_schema.settings")
    @patch("app.services.reconfiguration_status_schema.inspect")
    def test_no_alter_for_sqlite(self, mock_inspect, mock_settings) -> None:
        """SQLite: ALTER TABLE DROP NOT NULL не выполняется вообще."""
        mock_settings.is_postgres = False

        inspector = _FakeInspector(
            has_table=True,
            columns=[
                {"name": "id", "nullable": False},
                {"name": "task_id", "nullable": False},
                {"name": "record_type", "nullable": False},
            ],
        )
        mock_inspect.return_value = inspector

        db = _FakeSession()
        ensure_reconfiguration_task_status_schema(db)

        for stmt in db.executed_statements:
            self.assertNotIn("DROP NOT NULL", stmt)

    @patch("app.services.reconfiguration_status_schema.settings")
    @patch("app.services.reconfiguration_status_schema.inspect")
    def test_add_column_if_missing(self, mock_inspect, mock_settings) -> None:
        """Если record_type отсутствует — ADD COLUMN."""
        mock_settings.is_postgres = True

        inspector = _FakeInspector(
            has_table=True,
            columns=[
                {"name": "id", "nullable": False},
                {"name": "task_id", "nullable": True},
                # нет record_type
            ],
        )
        mock_inspect.return_value = inspector

        db = _FakeSession()
        ensure_reconfiguration_task_status_schema(db)

        add_found = any("ADD COLUMN record_type" in stmt for stmt in db.executed_statements)
        self.assertTrue(add_found, f"ADD COLUMN not found in: {db.executed_statements}")


# ---------------------------------------------------------------------------
# Тесты DELETE_VLAN
# ---------------------------------------------------------------------------

class _FakeDbForDeleteVlan:
    """
    Отслеживает SQL, который выполняет _delete_vlan,
    чтобы убедиться что ACCESS-порты удаляются, а не обнуляются.
    """

    def __init__(self) -> None:
        self.executed: list[str] = []

    def execute(self, stmt, params=None) -> MagicMock:
        sql_text = str(stmt.text if hasattr(stmt, "text") else stmt)
        self.executed.append(sql_text)
        result = MagicMock()
        result.scalar_one_or_none.return_value = "iface-uuid-1"
        return result


@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing dependency: {_IMPORT_ERROR}")
class DeleteVlanTest(unittest.TestCase):

    def test_delete_vlan_removes_access_interface_vlan(self) -> None:
        """
        DELETE_VLAN должен удалять interface_vlan для ACCESS-портов (DELETE),
        а не обнулять access_vlan_id (UPDATE SET NULL).
        """
        db = _FakeDbForDeleteVlan()
        service = TopologySyncService(db=db)

        service._delete_vlan(device_id="dev-1", vlan_id=50)

        # Должен быть DELETE FROM interface_vlan WHERE mode = 'ACCESS'
        delete_access_found = any(
            "DELETE FROM interface_vlan" in sql and "mode = 'ACCESS'" in sql
            for sql in db.executed
        )
        self.assertTrue(
            delete_access_found,
            f"DELETE FROM interface_vlan with mode='ACCESS' not found in: {db.executed}",
        )

        # НЕ должно быть UPDATE interface_vlan SET access_vlan_id = NULL
        update_null_found = any(
            "UPDATE interface_vlan" in sql and "access_vlan_id = NULL" in sql
            for sql in db.executed
        )
        self.assertFalse(
            update_null_found,
            f"Unexpected UPDATE SET access_vlan_id = NULL found in: {db.executed}",
        )

    def test_delete_vlan_nullifies_native_vlan(self) -> None:
        """DELETE_VLAN обнуляет native_vlan_id для TRUNK-портов."""
        db = _FakeDbForDeleteVlan()
        service = TopologySyncService(db=db)

        service._delete_vlan(device_id="dev-1", vlan_id=50)

        native_null_found = any(
            "native_vlan_id = NULL" in sql or "SET native_vlan_id = NULL" in sql
            for sql in db.executed
        )
        self.assertTrue(
            native_null_found,
            f"UPDATE SET native_vlan_id = NULL not found in: {db.executed}",
        )

    def test_delete_vlan_removes_trunk_allowed(self) -> None:
        """DELETE_VLAN удаляет из trunk_allowed_vlan."""
        db = _FakeDbForDeleteVlan()
        service = TopologySyncService(db=db)

        service._delete_vlan(device_id="dev-1", vlan_id=50)

        trunk_delete_found = any(
            "DELETE FROM trunk_allowed_vlan" in sql
            for sql in db.executed
        )
        self.assertTrue(
            trunk_delete_found,
            f"DELETE FROM trunk_allowed_vlan not found in: {db.executed}",
        )


if __name__ == "__main__":
    unittest.main()
