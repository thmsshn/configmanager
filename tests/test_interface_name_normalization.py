from __future__ import annotations

import unittest

from app.domain.actions import SetAccessAction
from app.integrations.fake_connector import FakeDeviceConnector
from app.utils.interface_names import interface_names_equal, normalize_interface_name


class InterfaceNameNormalizationTest(unittest.TestCase):
    def test_short_and_full_names_are_equal(self) -> None:
        pairs = [
            ("Fa0/3", "FastEthernet0/3"),
            ("Gi0/0/1", "GigabitEthernet0/0/1"),
            ("Vl998", "Vlan998"),
        ]
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                self.assertEqual(normalize_interface_name(left), normalize_interface_name(right))
                self.assertTrue(interface_names_equal(left, right))

    def test_unrelated_names_are_not_equal(self) -> None:
        self.assertFalse(interface_names_equal("Fa0/3", "FastEthernet0/4"))
        self.assertFalse(interface_names_equal("Gi0/1", "Vlan998"))

    def test_pre_execution_check_finds_interface_by_short_name(self) -> None:
        device_id = "device-short-name-test"
        FakeDeviceConnector._devices[device_id] = {
            "vlans": {998: {"name": "test-998"}},
            "interfaces": {
                "FastEthernet0/3": {
                    "mode": "ACCESS",
                    "access_vlan": 10,
                    "allowed_vlans": [],
                }
            },
            "subinterfaces": {},
        }
        connector = FakeDeviceConnector()
        action = SetAccessAction(
            device_id=device_id,
            params={"interface_name": "Fa0/3", "vlan_id": 998},
        )

        result, rollback_data = action.execute(connector)

        self.assertEqual(result["interface_name"], "FastEthernet0/3")
        self.assertEqual(rollback_data["interface_name"], "FastEthernet0/3")
        state = connector.get_device_state(device_id)
        self.assertEqual(state["interfaces"]["FastEthernet0/3"]["access_vlan"], 998)


if __name__ == "__main__":
    unittest.main()
