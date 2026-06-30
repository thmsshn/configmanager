from __future__ import annotations

import json

from app.db import engine
from app.models import Base
from app.workers.task_worker import TaskWorker


def print_result(title: str, result) -> None:
    print(f"\n=== {title} ===")
    print(
        json.dumps(
            [item.model_dump(mode="json") for item in result],
            indent=2,
            ensure_ascii=False,
        )
    )


def main() -> None:
    Base.metadata.create_all(bind=engine)

    worker = TaskWorker()

    success_message = {
        "id": "external-task-success-001",
        "batches": [
            {
                "id": "batch-success-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-success-1",
                        "device_id": "sw-1",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 20, "vlan_name": "users-20"},
                        "previous_state": {},
                        "target_state": {},
                    },
                    {
                        "id": "action-success-2",
                        "device_id": "sw-1",
                        "action_type": "SET_ACCESS",
                        "params": {"port": "Gi0/10", "vlan_id": 20},
                        "previous_state": {},
                        "target_state": {},
                    },
                ],
            }
        ],
    }
    print_result("ADD_VLAN + SET_ACCESS CASE", worker.process_message(success_message))

    fail_message = {
        "id": "external-task-fail-001",
        "batches": [
            {
                "id": "batch-fail-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-fail-1",
                        "device_id": "sw-1",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 999, "vlan_name": "broken"},
                        "previous_state": {},
                        "target_state": {},
                    }
                ],
            }
        ],
    }
    print_result("FAIL + ROLLBACK CASE", worker.process_message(fail_message))

    critical_fail_message = {
        "id": "external-task-critical-001",
        "batches": [
            {
                "id": "batch-critical-fail",
                "criticality": "CRITICAL",
                "actions": [
                    {
                        "id": "action-critical-1",
                        "device_id": "sw-critical",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 999, "vlan_name": "broken-critical"},
                        "previous_state": {},
                        "target_state": {},
                    }
                ],
            },
            {
                "id": "batch-after-critical-fail",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-normal-1",
                        "device_id": "sw-2",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 31, "vlan_name": "users-31"},
                        "previous_state": {},
                        "target_state": {},
                    }
                ],
            },
        ],
    }
    print_result("CRITICAL FAIL CASE", worker.process_message(critical_fail_message))

    optional_fail_message = {
        "id": "external-task-optional-001",
        "batches": [
            {
                "id": "batch-optional-fail",
                "criticality": "OPTIONAL",
                "actions": [
                    {
                        "id": "action-optional-fail-1",
                        "device_id": "sw-1",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 999, "vlan_name": "broken-optional"},
                        "previous_state": {},
                        "target_state": {},
                    }
                ],
            },
            {
                "id": "batch-after-optional-fail",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-after-optional-1",
                        "device_id": "sw-2",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 40, "vlan_name": "users-40"},
                        "previous_state": {},
                        "target_state": {},
                    }
                ],
            },
        ],
    }
    print_result("OPTIONAL FAIL CASE", worker.process_message(optional_fail_message))

    set_trunk_message = {
        "id": "external-task-trunk-001",
        "batches": [
            {
                "id": "batch-trunk-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-trunk-1",
                        "device_id": "sw-1",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 50, "vlan_name": "servers-50"},
                        "previous_state": {},
                        "target_state": {},
                    },
                    {
                        "id": "action-trunk-2",
                        "device_id": "sw-1",
                        "action_type": "SET_TRUNK",
                        "params": {"port": "Gi0/24", "allowed_vlans": [10, 20, 50]},
                        "previous_state": {},
                        "target_state": {},
                    },
                ],
            }
        ],
    }
    print_result("SET_TRUNK CASE", worker.process_message(set_trunk_message))

    switch_vlan_message = {
        "id": "external-task-switch-vlan-001",
        "batches": [
            {
                "id": "batch-switch-vlan-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-switch-vlan-1",
                        "device_id": "sw-1",
                        "action_type": "SWITCH_VLAN",
                        "params": {"port": "Gi0/10", "target_vlan_id": 50},
                        "previous_state": {"vlan_id": 20},
                        "target_state": {"vlan_id": 50},
                    }
                ],
            }
        ],
    }
    print_result("SWITCH_VLAN CASE", worker.process_message(switch_vlan_message))

    subinterface_message = {
        "id": "external-task-subinterface-001",
        "batches": [
            {
                "id": "batch-subinterface-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-subif-1",
                        "device_id": "sw-1",
                        "action_type": "ADD_VLAN",
                        "params": {"vlan_id": 30, "vlan_name": "users-30"},
                        "previous_state": {},
                        "target_state": {},
                    },
                    {
                        "id": "action-subif-2",
                        "device_id": "sw-1",
                        "action_type": "CREATE_SUBINTERFACE",
                        "params": {
                            "parent_interface": "GigabitEthernet0/0/1",
                            "vlan_id": 30,
                            "ip_address": "192.168.30.1/24",
                        },
                        "previous_state": {},
                        "target_state": {},
                    },
                ],
            }
        ],
    }
    print_result("CREATE_SUBINTERFACE CASE", worker.process_message(subinterface_message))

    delete_subinterface_message = {
        "id": "external-task-delete-subinterface-001",
        "batches": [
            {
                "id": "batch-delete-subinterface-sw-1",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "action-delete-subif-1",
                        "device_id": "sw-1",
                        "action_type": "DELETE_SUBINTERFACE",
                        "params": {
                            "parent_interface": "GigabitEthernet0/0/1",
                            "vlan_id": 30,
                        },
                        "previous_state": {},
                        "target_state": {},
                    },
                    {
                        "id": "action-delete-subif-2",
                        "device_id": "sw-1",
                        "action_type": "DELETE_VLAN",
                        "params": {"vlan_id": 30},
                        "previous_state": {},
                        "target_state": {},
                    },
                ],
            }
        ],
    }
    print_result("DELETE_SUBINTERFACE + DELETE_VLAN CASE", worker.process_message(delete_subinterface_message))

    if hasattr(worker.message_bus, "get_published_messages"):
        print("\n=== ALL PUBLISHED MESSAGES ===")
        print(
            json.dumps(
                worker.message_bus.get_published_messages(),
                indent=2,
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
