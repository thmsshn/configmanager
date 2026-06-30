from __future__ import annotations

import unittest

from app.services.cisco_config_parser import parse_cisco_running_config


class CiscoConfigParserTest(unittest.TestCase):
    def test_ignores_vlan_internal_allocation_policy(self) -> None:
        config = """
        !
        vlan internal allocation policy ascending
        !
        interface Fa0/3
         switchport mode access
         switchport access vlan 20
        !
        """

        parsed = parse_cisco_running_config(config)

        self.assertEqual(sorted(parsed.vlans), [20])
        self.assertEqual(parsed.interfaces["FastEthernet0/3"].access_vlan_id, 20)

    def test_parses_vlans_interfaces_trunks_and_subinterfaces(self) -> None:
        config = """
        !
        vlan 10
         name USERS
        !
        interface Fa0/3
         switchport mode access
         switchport access vlan 10
        !
        interface Gi0/0/1
         switchport mode trunk
         switchport trunk allowed vlan 10,20,30-31
        !
        interface Gi0/0/1.998
         encapsulation dot1Q 998
         ip address 192.0.2.1 255.255.255.0
        !
        """

        parsed = parse_cisco_running_config(config)

        self.assertEqual(parsed.vlans[10].name, "USERS")
        self.assertEqual(parsed.interfaces["FastEthernet0/3"].mode, "ACCESS")
        self.assertEqual(parsed.interfaces["FastEthernet0/3"].access_vlan_id, 10)
        self.assertEqual(parsed.interfaces["GigabitEthernet0/0/1"].mode, "TRUNK")
        self.assertEqual(parsed.interfaces["GigabitEthernet0/0/1"].allowed_vlans, [10, 20, 30, 31])
        subif = parsed.interfaces["GigabitEthernet0/0/1.998"]
        self.assertEqual(subif.parent_name, "GigabitEthernet0/0/1")
        self.assertEqual(subif.dot1q_vlan_id, 998)
        self.assertEqual(subif.ip_address, "192.0.2.1/24")


if __name__ == "__main__":
    unittest.main()
