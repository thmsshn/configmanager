from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.domain.actions import build_action
from app.exceptions import ConnectorError
from app.integrations.device_connector import DeviceConnector
from app.schemas.common import TaskCreateRequest
from app.services.topology_sync_service import TopologySyncService
from app.utils.logger import get_logger, log_event


@dataclass(frozen=True)
class ExternalBatchExecutionResult:
    status: str
    error_reason: str | None
    finished_at: datetime
    device_apply_succeeded: bool = False
    db_sync_error: str | None = None


class ExternalBatchExecutionService:
    """
    Выполняет один internal TaskCreateRequest (в текущей архитектуре это 1 batch)
    без сохранения в таблицы reconfiguration_tasks/batches/action_executions.

    Две ответственности разнесены по отдельным try/except:
    1. Применение команд на устройство по SSH (apply).
    2. Запись топологии в БД (topology sync / upsert).
    Падение в (2) не маскирует успех (1).

    Inventory sync вынесен в вызывающий код (TaskWorker), чтобы
    выполняться только после коммита терминального статуса задачи.
    """

    def __init__(self, connector: DeviceConnector, db: Session) -> None:
        self.connector = connector
        self.db = db
        self.logger = get_logger(__name__)

    def execute(self, task_request: TaskCreateRequest) -> ExternalBatchExecutionResult:
        batch = sorted(task_request.batches, key=lambda item: item.sequence)[0]
        actions = sorted(batch.actions, key=lambda item: item.sequence)

        executed_actions: list[tuple[object, dict]] = []

        # ── Шаг 1: Применение команд на устройство (SSH) ──────────────
        try:
            for action_data in actions:
                domain_action = build_action(
                    action_type=action_data.action_type.value,
                    device_id=task_request.device_id,
                    params=action_data.params,
                )
                _, rollback_data = domain_action.execute(self.connector)
                executed_actions.append((domain_action, rollback_data))

        except ConnectorError as exc:
            # Ошибка именно устройства/SSH — rollback и честный FAILED/ROLLED_BACK
            return self._handle_apply_failure(
                exc=exc,
                executed_actions=executed_actions,
                error_category="DEVICE",
            )
        except Exception as exc:
            # Непредвиденная ошибка на этапе apply (не DB и не SSH) — тоже rollback
            return self._handle_apply_failure(
                exc=exc,
                executed_actions=executed_actions,
                error_category="APPLY_UNEXPECTED",
            )

        # ── Apply прошёл успешно ──────────────────────────────────────
        # Дальше идут операции с БД. Если они упадут — изменение на железе
        # уже состоялось; батч не должен помечаться как «SSH failed».

        db_sync_error: str | None = None

        # ── Шаг 2: Topology sync (upsert в рабочие таблицы) ───────────
        try:
            topology_sync_service = TopologySyncService(db=self.db)
            for action_data in actions:
                topology_sync_service.apply_action_payload(
                    device_id=task_request.device_id,
                    action_type=action_data.action_type.value,
                    params=action_data.params,
                )
            self.db.commit()
        except Exception as exc:
            db_sync_error = f"Topology sync failed after successful apply: {repr(exc)}"
            log_event(
                self.logger,
                "TOPOLOGY_SYNC_AFTER_APPLY_FAILED",
                level=40,
                message=db_sync_error,
                device_id=task_request.device_id,
                exception_type=type(exc).__qualname__,
                original_error=repr(exc),
            )
            try:
                self.db.rollback()
            except Exception:
                pass

        # ── Результат ─────────────────────────────────────────────────
        return ExternalBatchExecutionResult(
            status="SUCCESS",
            error_reason=None,
            finished_at=datetime.now(timezone.utc),
            device_apply_succeeded=True,
            db_sync_error=db_sync_error,
        )

    def _handle_apply_failure(
        self,
        *,
        exc: Exception,
        executed_actions: list[tuple[object, dict]],
        error_category: str,
    ) -> ExternalBatchExecutionResult:
        """Обработка провала на этапе SSH-apply: rollback + честный статус."""
        error_reason = self._format_error(exc, error_category)

        try:
            for domain_action, rollback_data in reversed(executed_actions):
                domain_action.rollback(self.connector, rollback_data)

            return ExternalBatchExecutionResult(
                status="ROLLED_BACK",
                error_reason=error_reason,
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=False,
            )
        except Exception as rollback_exc:
            return ExternalBatchExecutionResult(
                status="FAILED",
                error_reason=f"Apply failed: {error_reason}; Rollback also failed: {repr(rollback_exc)}",
                finished_at=datetime.now(timezone.utc),
                device_apply_succeeded=False,
            )

    @staticmethod
    def _format_error(exc: Exception, category: str) -> str:
        """Формирует сообщение об ошибке, сохраняя оригинальный repr."""
        if isinstance(exc, ConnectorError):
            return f"[{category}] {exc.message} | {repr(exc)}"
        return f"[{category}] {repr(exc)}"
