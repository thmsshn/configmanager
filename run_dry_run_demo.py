from __future__ import annotations

import json

from app.integrations.dry_run_cisco_connector import DryRunCiscoConnector


def print_result(title: str, result: dict) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(result, indent=2, ensure_ascii=False))


def main() -> None:
    connector = DryRunCiscoConnector()

    print_result(
        "CREATE_SUBINTERFACE",
        connector.create_subinterface(
            device_id="sw-1",
            parent_interface="GigabitEthernet0/0/1",
            vlan_id=30,
            ip_address="192.168.30.1/24",
        ),
    )

    print_result(
        "DELETE_SUBINTERFACE",
        connector.delete_subinterface(
            device_id="sw-1",
            parent_interface="GigabitEthernet0/0/1",
            vlan_id=30,
        ),
    )


if __name__ == "__main__":
    main()
