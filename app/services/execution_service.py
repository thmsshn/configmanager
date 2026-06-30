from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.domain.actions import build_action
from app.enums import ActionStatus, BatchStatus, CheckpointType, LogLevel, TaskStatus
from app.integrations.device_connector import DeviceConnector
from app.integrations.fake_connector import FakeDeviceConnector
from app.models import CheckpointModel, ExecutionLogModel, ReconfigurationTaskModel
from app.services.rollback_service import RollbackService
from app.services.topology_sync_service import TopologySyncService
from app.services.inventory_topology_sync_service import InventoryTopologySyncService
from app.utils.logger import get_logger, log_event


class ExecutionService:
    """
    Исполнитель задачи реконфигурации.
    """

    def __init__(
        self,
        db: Session,
        connector: DeviceConnector | None = None,
    ) -> None:
        self.db = db
        self.connector = connector or FakeDeviceConnector()
        self.rollback_service = RollbackService(db=self.db, connector=self.connector)
        self.topology_sync_service = TopologySyncService(db=self.db)
        self.inventory_sync_service = InventoryTopologySyncService(db=self.db)
        self.logger = get_logger(__name__)

    def execute_task(self, task: ReconfigurationTaskModel) -> ReconfigurationTaskModel:
        task.status = TaskStatus.IN_PROGRESS.value
        task.started_at = datetime.now(timezone.utc)
        self._log(
            task.id,
            LogLevel.INFO.value,
            "Task execution started.",
            event="TASK_STARTED",
            context={"task_id": task.id, "device_id": task.device_id},
        )
        self.db.commit()

        self._create_checkpoint(task)

        executed_actions: list[tuple[Any, Any]] = []

        try:
            for batch in sorted(task.batches, key=lambda item: item.sequence):
                batch.status = BatchStatus.IN_PROGRESS.value
                batch.started_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.INFO.value,
                    f"Batch #{batch.sequence} started.",
                    event="BATCH_STARTED",
                    context={
                        "task_id": task.id,
                        "batch_id": batch.id,
                        "batch_sequence": batch.sequence,
                        "is_critical": batch.is_critical,
                    },
                )
                self.db.commit()

                for action_model in sorted(batch.actions, key=lambda item: item.sequence):
                    action_model.status = ActionStatus.IN_PROGRESS.value
                    action_model.started_at = datetime.now(timezone.utc)
                    self._log(
                        task.id,
                        LogLevel.INFO.value,
                        f"Action {action_model.action_type} started.",
                        event="ACTION_STARTED",
                        context={
                            "task_id": task.id,
                            "batch_id": batch.id,
                            "action_id": action_model.id,
                            "action_sequence": action_model.sequence,
                            "action_type": action_model.action_type,
                            "device_id": task.device_id,
                            "params": action_model.params_json or {},
                        },
                    )
                    self.db.commit()

                    domain_action = build_action(
                        action_type=action_model.action_type,
                        device_id=task.device_id,
                        params=action_model.params_json or {},
                    )

                    result_payload, rollback_data = domain_action.execute(self.connector)

                    action_model.result_payload_json = result_payload
                    action_model.rollback_data_json = rollback_data
                    action_model.status = ActionStatus.COMPLETED.value
                    action_model.finished_at = datetime.now(timezone.utc)

                    executed_actions.append((action_model, domain_action))

                    self._log(
                        task.id,
                        LogLevel.INFO.value,
                        f"Action {action_model.action_type} completed.",
                        event="ACTION_SUCCESS",
                        context={
                            "task_id": task.id,
                            "batch_id": batch.id,
                            "action_id": action_model.id,
                            "action_type": action_model.action_type,
                            "device_id": task.device_id,
                            "result": result_payload,
                        },
                    )
                    self.db.commit()

                self.topology_sync_service.apply_batch(
                    device_id=task.device_id,
                    batch=batch,
                )
                self._log(
                    task.id,
                    LogLevel.INFO.value,
                    f"Topology was synchronized for batch #{batch.sequence}.",
                    event="TOPOLOGY_SYNC_SUCCESS",
                    context={
                        "task_id": task.id,
                        "batch_id": batch.id,
                        "batch_sequence": batch.sequence,
                    },
                )
                self.db.commit()

                batch.status = BatchStatus.COMPLETED.value
                batch.finished_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.INFO.value,
                    f"Batch #{batch.sequence} completed.",
                    event="BATCH_SUCCESS",
                    context={
                        "task_id": task.id,
                        "batch_id": batch.id,
                        "batch_sequence": batch.sequence,
                    },
                )
                self.db.commit()

            self.inventory_sync_service.run_device_sync_with_status(
                device_id=task.device_id,
                connector=self.connector,
            )

            task.status = TaskStatus.COMPLETED.value
            task.finished_at = datetime.now(timezone.utc)
            self._log(
                task.id,
                LogLevel.INFO.value,
                "Task completed successfully.",
                event="TASK_SUCCESS",
                context={"task_id": task.id, "device_id": task.device_id},
            )
            self.db.commit()
            self.db.refresh(task)
            return task

        except Exception as exc:
            self._log(
                task.id,
                LogLevel.ERROR.value,
                f"Execution failed: {str(exc)}",
                event="TASK_FAILED",
                context={"task_id": task.id, "device_id": task.device_id, "error": str(exc)},
            )
            self._mark_current_error(task, exc)
            self.db.commit()

            try:
                task.status = TaskStatus.ROLLBACK_IN_PROGRESS.value
                self._log(
                    task.id,
                    LogLevel.WARNING.value,
                    "Rollback started.",
                    event="ROLLBACK_STARTED",
                    context={"task_id": task.id, "device_id": task.device_id},
                )
                self.db.commit()

                self.rollback_service.rollback_actions(executed_actions)

                task.status = TaskStatus.ROLLED_BACK.value
                task.finished_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.WARNING.value,
                    "Rollback completed.",
                    event="ROLLBACK_SUCCESS",
                    context={"task_id": task.id, "device_id": task.device_id},
                )
                self.db.commit()

            except Exception as rollback_exc:
                task.status = TaskStatus.ROLLBACK_FAILED.value
                task.error_message = str(rollback_exc)
                task.finished_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.ERROR.value,
                    f"Rollback failed: {str(rollback_exc)}",
                    event="ROLLBACK_FAILED",
                    context={
                        "task_id": task.id,
                        "device_id": task.device_id,
                        "error": str(rollback_exc),
                    },
                )
                self.db.commit()

            self.db.refresh(task)
            return task

    def _create_checkpoint(self, task: ReconfigurationTaskModel) -> None:
        snapshot = self.connector.get_device_state(task.device_id)

        checkpoint = CheckpointModel(
            task_id=task.id,
            device_id=task.device_id,
            checkpoint_type=CheckpointType.DEVICE_STATE.value,
            snapshot_json=snapshot,
        )
        self.db.add(checkpoint)
        self._log(
            task.id,
            LogLevel.INFO.value,
            "Checkpoint created before execution.",
            event="CHECKPOINT_CREATED",
            context={
                "task_id": task.id,
                "device_id": task.device_id,
                "checkpoint_type": CheckpointType.DEVICE_STATE.value,
            },
        )
        self.db.commit()

    def _mark_current_error(self, task: ReconfigurationTaskModel, exc: Exception) -> None:
        task.error_message = str(exc)

        for batch in task.batches:
            in_progress_actions = [
                action
                for action in batch.actions
                if action.status == ActionStatus.IN_PROGRESS.value
            ]

            for action in in_progress_actions:
                action.status = ActionStatus.FAILED.value
                action.error_message = str(exc)
                action.finished_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.ERROR.value,
                    f"Action {action.action_type} failed.",
                    event="ACTION_FAILED",
                    context={
                        "task_id": task.id,
                        "batch_id": batch.id,
                        "action_id": action.id,
                        "action_type": action.action_type,
                        "device_id": task.device_id,
                        "error": str(exc),
                    },
                )

            if batch.status == BatchStatus.IN_PROGRESS.value:
                batch.status = BatchStatus.FAILED.value
                batch.error_message = str(exc)
                batch.finished_at = datetime.now(timezone.utc)
                self._log(
                    task.id,
                    LogLevel.ERROR.value,
                    f"Batch #{batch.sequence} failed.",
                    event="BATCH_FAILED",
                    context={
                        "task_id": task.id,
                        "batch_id": batch.id,
                        "batch_sequence": batch.sequence,
                        "error": str(exc),
                    },
                )

    def _log(
        self,
        task_id: str,
        level: str,
        message: str,
        *,
        event: str = "EXECUTION_EVENT",
        context: dict[str, Any] | None = None,
    ) -> None:
        context_json = context or {}
        log_entry = ExecutionLogModel(
            task_id=task_id,
            level=level,
            message=message,
            context_json={"event": event, **context_json},
        )
        self.db.add(log_entry)

        python_level = getattr(logging, level, logging.INFO)
        log_event(
            self.logger,
            event,
            level=python_level,
            message=message,
            **context_json,
        )
