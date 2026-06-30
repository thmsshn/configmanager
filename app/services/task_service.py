from __future__ import annotations

from sqlalchemy.orm import Session

from app.enums import ActionStatus, BatchStatus, TaskStatus
from app.exceptions import TaskNotFoundError
from app.integrations.device_connector import DeviceConnector
from app.models import ActionExecutionModel, BatchModel, ReconfigurationTaskModel
from app.repositories.task_repository import TaskRepository
from app.schemas import TaskCreateRequest
from app.services.execution_service import ExecutionService


class TaskService:
    """
    Сервис работы с задачами реконфигурации.
    """

    def __init__(
        self,
        db: Session,
        connector: DeviceConnector | None = None,
    ) -> None:
        self.db = db
        self.repository = TaskRepository(db)
        self.connector = connector

    def create_task(self, data: TaskCreateRequest) -> ReconfigurationTaskModel:
        task = ReconfigurationTaskModel(
            name=data.name,
            description=data.description,
            device_id=data.device_id,
            status=TaskStatus.PENDING.value,
            rollback_policy=data.rollback_policy.value,
            trigger_source=data.trigger_source.value,
        )

        for batch_data in sorted(data.batches, key=lambda item: item.sequence):
            batch = BatchModel(
                sequence=batch_data.sequence,
                status=BatchStatus.PENDING.value,
                is_critical=batch_data.is_critical,
            )

            for action_data in sorted(batch_data.actions, key=lambda item: item.sequence):
                action = ActionExecutionModel(
                    sequence=action_data.sequence,
                    action_type=action_data.action_type.value,
                    status=ActionStatus.PENDING.value,
                    is_critical=action_data.is_critical,
                    params_json=action_data.params,
                    rollback_data_json={},
                    command_payload_json={},
                    result_payload_json={},
                )
                batch.actions.append(action)

            task.batches.append(batch)

        created_task = self.repository.create(task)

        execution_service = ExecutionService(
            db=self.db,
            connector=self.connector,
        )
        return execution_service.execute_task(created_task)

    def get_task_by_id(self, task_id: str) -> ReconfigurationTaskModel:
        task = self.repository.get_by_id(task_id)
        if task is None:
            raise TaskNotFoundError(
                f"Task with id '{task_id}' was not found.",
                task_id=task_id,
            )
        return task

    def list_tasks(self) -> list[ReconfigurationTaskModel]:
        return self.repository.list_all()