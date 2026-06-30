from __future__ import annotations

import json

from app.config import settings
from app.db import engine
from app.models import Base
from app.workers.task_worker import TaskWorker


def main() -> None:
    Base.metadata.create_all(bind=engine)

    print(f"CONNECTOR_TYPE={settings.connector_type}")
    print(f"DATABASE_URL={settings.database_url}")
    print(f"KAFKA_ENABLED={settings.kafka_enabled}")

    worker = TaskWorker(max_parallel_batches=1)

    message = {
        "id": "ssh-smoke-task-001",
        "batches": [
            {
                "id": "ssh-smoke-batch-001",
                "criticality": "NORMAL",
                "actions": [
                    {
                        "id": "ssh-smoke-action-001",

                        # ВАЖНО:
                        # здесь должен быть id из таблицы network_device,
                        # а не IP-адрес.
                        "device_id": "PUT-NETWORK-DEVICE-UUID-HERE",

                        "action_type": "ADD_VLAN",
                        "params": {
                            "vlan_id": 123,
                            "vlan_name": "SMOKE_123",
                        },
                        "previous_state": {
                            "commands": [
                                "no vlan 123"
                            ]
                        },
                        "target_state": {},
                    }
                ],
            }
        ],
    }

    result = worker.process_message(message)

    print(
        json.dumps(
            [item.model_dump(mode="json") for item in result],
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()