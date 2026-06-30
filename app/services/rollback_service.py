from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.enums import ActionStatus
from app.exceptions import RollbackExecutionError
from app.integrations.device_connector import DeviceConnector
from app.models import ActionExecutionModel, ExecutionLogModel
from app.utils.logger import get_logger, log_event


class RollbackService:
    """
    Выполняет откат уже успешно выполненных действий в обратном порядке.
    """

    def __init__(self, db: Session, connector: DeviceConnector) -> None:
        self.db = db
        self.connector = connector
        self.logger = get_logger(__name__)

    def rollback_actions(
        self,
        actions: list[tuple[ActionExecutionModel, Any]],
    ) -> None:
        """
        actions: список кортежей (action_model, domain_action)
        в порядке выполнения.

        Откат выполняется в обратном порядке.
        """
        for action_model, domain_action in reversed(actions):
            action_model.status = ActionStatus.ROLLBACK_IN_PROGRESS.value
            self._log_action_event(
                action_model,
                level="WARNING",
                event="ACTION_ROLLBACK_STARTED",
                message=f"Rollback for action {action_model.action_type} started.",
            )
            self.db.commit()

            try:
                result = domain_action.rollback(
                    connector=self.connector,
                    rollback_data=action_model.rollback_data_json or {},
                )

                action_model.result_payload_json = {
                    **(action_model.result_payload_json or {}),
                    "rollback_result": result,
                }
                action_model.status = ActionStatus.ROLLED_BACK.value
                action_model.finished_at = datetime.now(timezone.utc)
                self._log_action_event(
                    action_model,
                    level="WARNING",
                    event="ACTION_ROLLBACK_SUCCESS",
                    message=f"Rollback for action {action_model.action_type} completed.",
                    result=result,
                )
                self.db.commit()

            except Exception as exc:
                action_model.status = ActionStatus.ROLLBACK_FAILED.value
                action_model.error_message = str(exc)
                action_model.finished_at = datetime.now(timezone.utc)
                self._log_action_event(
                    action_model,
                    level="ERROR",
                    event="ACTION_ROLLBACK_FAILED",
                    message=f"Rollback for action {action_model.action_type} failed.",
                    error=str(exc),
                )
                self.db.commit()

                raise RollbackExecutionError(
                    "Rollback failed for action.",
                    action_id=action_model.id,
                    action_type=action_model.action_type,
                ) from exc

    def _log_action_event(
        self,
        action_model: ActionExecutionModel,
        *,
        level: str,
        event: str,
        message: str,
        **extra: Any,
    ) -> None:
        batch = action_model.batch
        task_id = batch.task_id
        context = {
            "event": event,
            "task_id": task_id,
            "batch_id": action_model.batch_id,
            "action_id": action_model.id,
            "action_type": action_model.action_type,
            **extra,
        }

        self.db.add(
            ExecutionLogModel(
                task_id=task_id,
                level=level,
                message=message,
                context_json=context,
            )
        )

        python_level = getattr(logging, level, logging.INFO)
        log_event(
            self.logger,
            event,
            level=python_level,
            message=message,
            **{key: value for key, value in context.items() if key != "event"},
        )
