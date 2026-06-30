from __future__ import annotations

import json

from app.db import create_session, engine
from app.models import Base, ExecutionLogModel, ReconfigurationTaskModel
from app.workers.task_worker import TaskWorker


DEMO_MESSAGE = {
    "id": "external-task-logging-demo-001",
    "batches": [
        {
            "id": "batch-logging-demo-sw-1",
            "criticality": "NORMAL",
            "actions": [
                {
                    "id": "action-logging-demo-1",
                    "device_id": "sw-1",
                    "action_type": "ADD_VLAN",
                    "params": {"vlan_id": 77, "vlan_name": "logging-demo-77"},
                    "previous_state": {},
                    "target_state": {},
                },
                {
                    "id": "action-logging-demo-2",
                    "device_id": "sw-1",
                    "action_type": "CREATE_SUBINTERFACE",
                    "params": {
                        "parent_interface": "GigabitEthernet0/0/1",
                        "vlan_id": 77,
                        "ip_address": "192.168.77.1/24",
                    },
                    "previous_state": {},
                    "target_state": {},
                },
            ],
        }
    ],
}


def main() -> None:
    Base.metadata.create_all(bind=engine)

    worker = TaskWorker()
    results = worker.process_message(DEMO_MESSAGE)

    print("\n=== BATCH RESULT ===")
    print(json.dumps([item.model_dump(mode="json") for item in results], indent=2, ensure_ascii=False))

    db = create_session()
    try:
        task = (
            db.query(ReconfigurationTaskModel)
            .filter(ReconfigurationTaskModel.name.like("External task external-task-logging-demo-001%"))
            .order_by(ReconfigurationTaskModel.created_at.desc())
            .first()
        )
        if task is None:
            print("\nNo internal task found for logging demo.")
            return

        logs = (
            db.query(ExecutionLogModel)
            .filter(ExecutionLogModel.task_id == task.id)
            .order_by(ExecutionLogModel.created_at.asc())
            .all()
        )

        print("\n=== EXECUTION LOGS FROM DB ===")
        for log in logs:
            event = (log.context_json or {}).get("event", "EXECUTION_EVENT")
            print(f"{log.created_at} | {log.level:<7} | {event:<24} | {log.message}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
