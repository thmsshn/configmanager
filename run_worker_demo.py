from __future__ import annotations

import json

from app.db import engine
from app.models import Base
from app.workers.task_worker import TaskWorker


def main() -> None:
    Base.metadata.create_all(bind=engine)

    worker = TaskWorker()

    success_message = {
        "request_id": "req-success-001",
        "name": "Move port to VLAN 20",
        "description": "Локальная проверка worker-потока",
        "device_id": "sw-1",
        "rollback_policy": "TASK",
        "trigger_source": "QUEUE",
        "batches": [
            {
                "sequence": 1,
                "is_critical": True,
                "actions": [
                    {
                        "sequence": 1,
                        "action_type": "CREATE_VLAN",
                        "params": {
                            "vlan_id": 20,
                            "vlan_name": "users-20",
                        },
                        "is_critical": True,
                    },
                    {
                        "sequence": 2,
                        "action_type": "ALLOW_VLAN_ON_TRUNK",
                        "params": {
                            "interface_name": "Gi0/24",
                            "vlan_id": 20,
                        },
                        "is_critical": True,
                    },
                    {
                        "sequence": 3,
                        "action_type": "ASSIGN_ACCESS_VLAN",
                        "params": {
                            "interface_name": "Gi0/10",
                            "vlan_id": 20,
                        },
                        "is_critical": True,
                    },
                ],
            }
        ],
    }

    fail_message = {
        "request_id": "req-fail-001",
        "name": "Fail on create vlan",
        "description": "Локальная проверка rollback в worker-потоке",
        "device_id": "sw-1",
        "rollback_policy": "TASK",
        "trigger_source": "QUEUE",
        "batches": [
            {
                "sequence": 1,
                "is_critical": True,
                "actions": [
                    {
                        "sequence": 1,
                        "action_type": "CREATE_VLAN",
                        "params": {
                            "vlan_id": 999,
                            "vlan_name": "broken",
                        },
                        "is_critical": True,
                    }
                ],
            }
        ],
    }

    print("\n=== SUCCESS CASE ===")
    success_result = worker.process_message(success_message)
    print(json.dumps(success_result.model_dump(mode="json"), indent=2, ensure_ascii=False))

    print("\n=== FAIL CASE ===")
    fail_result = worker.process_message(fail_message)
    print(json.dumps(fail_result.model_dump(mode="json"), indent=2, ensure_ascii=False))

    print("\n=== PUBLISHED MESSAGES ===")
    print(json.dumps(worker.message_bus.get_published_messages(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()