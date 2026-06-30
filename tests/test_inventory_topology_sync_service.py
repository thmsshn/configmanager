from __future__ import annotations

import unittest

try:
    from app.services.cisco_config_parser import ParsedCiscoConfig, ParsedInterface
    from app.services.inventory_topology_sync_service import InventoryTopologySyncService
except ModuleNotFoundError as exc:  # pragma: no cover - local sandbox may miss app deps
    ParsedCiscoConfig = None
    ParsedInterface = None
    InventoryTopologySyncService = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


class _ScalarResult:
    def __init__(self, params: dict | None) -> None:
        self.params = params or {}

    def scalar_one(self) -> str:
        name = str(self.params.get("name", "interface"))
        return f"id-{name.replace('/', '-').replace('.', '-')}"


class _RecordingSession:
    bind = None

    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        return _ScalarResult(params)


@unittest.skipIf(_IMPORT_ERROR is not None, f"Missing optional test dependency: {_IMPORT_ERROR}")
class InventoryTopologySyncServiceTest(unittest.TestCase):
    def test_apply_parsed_config_upserts_interfaces_without_device_interface_delete(self) -> None:
        db = _RecordingSession()
        service = InventoryTopologySyncService(db)  # type: ignore[arg-type]
        parsed = ParsedCiscoConfig(  # type: ignore[operator]
            interfaces={
                "GigabitEthernet0/0/1": ParsedInterface(name="GigabitEthernet0/0/1"),  # type: ignore[operator]
                "GigabitEthernet0/0/1.10": ParsedInterface(  # type: ignore[operator]
                    name="GigabitEthernet0/0/1.10",
                    parent_name="GigabitEthernet0/0/1",
                    dot1q_vlan_id=10,
                    ip_address="192.0.2.1/24",
                ),
            }
        )

        service.apply_parsed_config(device_id="00000000-0000-0000-0000-000000000001", parsed=parsed)

        sql = "\n".join(db.statements).lower()
        self.assertIn("insert into device_interface", sql)
        self.assertIn("on conflict (device_id, name)", sql)
        self.assertNotIn("delete from device_interface", sql)
        self.assertNotIn("insert into link", sql)
        self.assertNotIn("delete from link", sql)


if __name__ == "__main__":
    unittest.main()
