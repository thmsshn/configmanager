from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
import json
import logging
import time
from threading import Lock

from pydantic import ValidationError as PydanticValidationError

from app.config import settings
from app.db import create_session
from app.exceptions import ConfigManagerError, ConnectorError, QueueConsumeError
from app.schemas.common import TaskCreateRequest
from app.schemas.external import ExternalBatchMessage, ExternalReconfigurationTaskMessage
from app.services.external_batch_execution_service import ExternalBatchExecutionService
from app.services.external_task_adapter import ExternalTaskAdapter
from app.services.reconfiguration_status_service import ReconfigurationStatusService
from app.services.reconfiguration_status_schema import ensure_reconfiguration_task_status_schema
from app.services.inventory_topology_sync_service import InventoryTopologySyncService
from app.services.topology_sync_status_schema import ensure_topology_sync_status_schema
from app.integrations.connector_factory import build_device_connector
from app.utils.logger import get_logger, log_event


@dataclass(frozen=True)
class BatchExecutionJob:
    external_task_id: str
    external_batch: ExternalBatchMessage
    internal_task_request: TaskCreateRequest
    sequence: int


@dataclass(frozen=True)
class BatchExecutionResult:
    sequence: int
    criticality: str
    status: str
    task_id: str
    batch_id: str
    error_reason: str | None
    applied_at: str
    device_apply_succeeded: bool = False
    db_sync_error: str | None = None


class TaskWorker:
    DEFAULT_MAX_PARALLEL_BATCHES = 4

    def __init__(
        self,
        max_parallel_batches: int | None = None,
    ) -> None:
        self.adapter = ExternalTaskAdapter()
        self.max_parallel_batches = max_parallel_batches or settings.max_parallel_batches
        self.logger = get_logger(__name__)
        self._device_locks: dict[str, Lock] = {}
        self._device_locks_guard = Lock()
        self._topology_sync_lock = Lock()
        self._last_topology_sync_monotonic: float | None = None

    def poll(self) -> None:
        return None

    def run_topology_sync_once(self) -> None:
        if not self._topology_sync_lock.acquire(blocking=False):
            return

        db = create_session()
        try:
            ensure_reconfiguration_task_status_schema(db)
            ensure_topology_sync_status_schema(db)
            sync_service = InventoryTopologySyncService(db)
            sync_service.run_full_sync(connector=build_device_connector(db=db))
            self._last_topology_sync_monotonic = time.monotonic()
        finally:
            db.close()
            self._topology_sync_lock.release()

    def run_periodic_topology_sync_if_due(self) -> None:
        now = time.monotonic()
        last = self._last_topology_sync_monotonic
        if last is not None and now - last < settings.sync_interval_seconds:
            return
        self.run_topology_sync_once()

    def process_message(self, raw_message: dict[str, Any]) -> list[dict[str, Any]]:
        if raw_message.get("type") == "decision_engine_bootstrap":
            log_event(
                self.logger,
                "BOOTSTRAP_MESSAGE_SKIPPED",
                message="Skipping bootstrap message from Decision Engine.",
                source=raw_message.get("source"),
                status=raw_message.get("status"),
            )
            return []

        log_event(
            self.logger,
            "RAW_EXTERNAL_MESSAGE",
            message="Raw external Kafka message received.",
            raw_message=json.dumps(raw_message, ensure_ascii=False, indent=2, default=str),
        )

        try:
            external_task = ExternalReconfigurationTaskMessage.model_validate(raw_message)
            log_event(
                self.logger,
                "EXTERNAL_TASK_RECEIVED",
                message="External reconfiguration task received.",
                task_id=external_task.id,
                batches_count=len(external_task.batches),
                initiated_by=external_task.initiated_by,
                created_at=external_task.created_at,
                status=external_task.status,
            )
        except PydanticValidationError as exc:
            log_event(
                self.logger,
                "EXTERNAL_TASK_VALIDATION_FAILED",
                level=logging.ERROR,
                message="Failed to validate incoming external task message.",
                validation_errors=exc.errors(),
                raw_message=raw_message,
            )
            raise QueueConsumeError(
                "Failed to validate incoming external task message.",
                errors=exc.errors(),
                raw_message=raw_message,
            ) from exc

        try:
            if not self._prepare_external_task_for_execution(external_task.id):
                return []

            jobs = self._build_execution_jobs(external_task)

            log_event(
                self.logger,
                "BATCH_JOBS_BUILT",
                message="External task was split into internal batch jobs.",
                task_id=external_task.id,
                jobs_count=len(jobs),
                max_parallel_batches=self.max_parallel_batches,
            )
            results = self._execute_jobs_parallel(jobs)

            log_event(
                self.logger,
                "EXTERNAL_TASK_FINISHED",
                message="External reconfiguration task processing finished.",
                task_id=external_task.id,
                results_count=len(results),
            )
            self._finalize_task_status(external_task.id, results)
            return [
                {
                    "task_id": item.task_id,
                    "batch_id": item.batch_id,
                    "status": item.status,
                    "error_reason": item.error_reason,
                    "applied_at": item.applied_at,
                }
                for item in sorted(results, key=lambda item: item.sequence)
            ]

        except ConfigManagerError:
            raise
        except Exception as exc:
            raise QueueConsumeError(
                "Unexpected error while processing external task message.",
                raw_message=raw_message,
            ) from exc

    def _prepare_external_task_for_execution(self, external_task_id: str) -> bool:
        db = create_session()

        try:
            ensure_reconfiguration_task_status_schema(db)
            status_service = ReconfigurationStatusService(db)
            if status_service.has_cancelled_task(external_task_id):
                log_event(
                    self.logger,
                    "EXTERNAL_TASK_CANCELLED",
                    message="External task has CANCEL status and will be skipped.",
                    task_id=external_task_id,
                )
                return False

            if settings.approval_required:
                if not status_service.has_confirmed_task(external_task_id):
                    status_service.add_awaiting_confirmation(external_task_id)
                    log_event(
                        self.logger,
                        "EXTERNAL_TASK_AWAITING_CONFIRMATION",
                        message="External task is waiting for admin confirmation.",
                        task_id=external_task_id,
                    )

                    decision = status_service.wait_for_confirmation(external_task_id)
                    if decision == ReconfigurationStatusService.STATUS_CANCEL:
                        log_event(
                            self.logger,
                            "EXTERNAL_TASK_CANCELLED",
                            message="External task was cancelled by admin before execution.",
                            task_id=external_task_id,
                        )
                        return False

                log_event(
                    self.logger,
                    "EXTERNAL_TASK_CONFIRMED",
                    message="External task was confirmed and will be executed.",
                    task_id=external_task_id,
                )

            status_service.add_status(
                task_id=external_task_id,
                status=ReconfigurationStatusService.STATUS_IN_PROGRESS,
            )
            return True

        finally:
            db.close()

    def _build_execution_jobs(
        self,
        external_task: ExternalReconfigurationTaskMessage,
    ) -> list[BatchExecutionJob]:
        internal_task_requests = self.adapter.split_to_internal_tasks(external_task)

        if len(internal_task_requests) != len(external_task.batches):
            raise QueueConsumeError(
                "ExternalTaskAdapter returned invalid number of internal tasks.",
                external_task_id=external_task.id,
                external_batches_count=len(external_task.batches),
                internal_tasks_count=len(internal_task_requests),
            )

        return [
            BatchExecutionJob(
                external_task_id=external_task.id,
                external_batch=external_batch,
                internal_task_request=internal_task_request,
                sequence=index,
            )
            for index, (external_batch, internal_task_request) in enumerate(
                zip(external_task.batches, internal_task_requests, strict=True),
                start=1,
            )
        ]

    def _execute_jobs_parallel(
        self,
        jobs: list[BatchExecutionJob],
    ) -> list[BatchExecutionResult]:
        if not jobs:
            return []

        results: list[BatchExecutionResult] = []

        critical_jobs = self._filter_jobs_by_criticality(jobs, "CRITICAL")
        normal_jobs = self._filter_jobs_by_criticality(jobs, "NORMAL")
        optional_jobs = self._filter_jobs_by_criticality(jobs, "OPTIONAL")

        ordered_groups: list[tuple[str, list[BatchExecutionJob]]] = [
            ("CRITICAL", critical_jobs),
            ("NORMAL", normal_jobs),
            ("OPTIONAL", optional_jobs),
        ]

        for criticality, group_jobs in ordered_groups:
            if not group_jobs:
                continue

            group_results = self._execute_jobs_parallel_group(group_jobs)
            results.extend(group_results)

            if criticality == "CRITICAL" and any(
                self._is_failed_critical_result(result) for result in group_results
            ):
                remaining_jobs = normal_jobs + optional_jobs
                if remaining_jobs:
                    skipped_results = self._publish_skipped_results_for_pending_jobs(
                        remaining_jobs
                    )
                    results.extend(skipped_results)
                break

        return results

    def _execute_jobs_parallel_group(
        self,
        jobs: list[BatchExecutionJob],
    ) -> list[BatchExecutionResult]:
        if not jobs:
            return []

        max_workers = max(1, min(self.max_parallel_batches, len(jobs)))

        pending_jobs = list(jobs)
        running: dict[Future[BatchExecutionResult], BatchExecutionJob] = {}
        results: list[BatchExecutionResult] = []
        stop_submitting = False

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            self._submit_available_jobs(
                executor=executor,
                pending_jobs=pending_jobs,
                running=running,
                stop_submitting=stop_submitting,
                max_workers=max_workers,
            )

            while running:
                completed_futures, _ = wait(
                    running.keys(),
                    return_when=FIRST_COMPLETED,
                )

                for future in completed_futures:
                    job = running.pop(future)

                    try:
                        result = future.result()
                    except Exception as exc:
                        result = self._build_failed_execution_result_from_exception(
                            job=job,
                            exc=exc,
                        )
                        self._log_first_failed_sql(
                            task_id=result.task_id,
                            batch_id=result.batch_id,
                            error_reason=result.error_reason,
                            exc=exc,
                        )
                        log_event(
                            self.logger,
                            "BATCH_FAILED",
                            level=logging.ERROR,
                            message="Batch execution failed with unexpected exception.",
                            task_id=result.task_id,
                            batch_id=result.batch_id,
                            status=result.status,
                            error_reason=result.error_reason,
                        )
                        self.logger.exception("Batch execution traceback")
                        self._save_batch_status(
                            task_id=result.task_id,
                            batch_id=result.batch_id,
                            status=result.status,
                            status_reason=result.error_reason,
                        )

                    results.append(result)

                    if self._is_failed_critical_result(result):
                        stop_submitting = True

                self._submit_available_jobs(
                    executor=executor,
                    pending_jobs=pending_jobs,
                    running=running,
                    stop_submitting=stop_submitting,
                    max_workers=max_workers,
                )

            if stop_submitting and pending_jobs:
                skipped_results = self._publish_skipped_results_for_pending_jobs(pending_jobs)
                results.extend(skipped_results)
                pending_jobs.clear()

        return results

    def _filter_jobs_by_criticality(
        self,
        jobs: list[BatchExecutionJob],
        criticality: str,
    ) -> list[BatchExecutionJob]:
        return [job for job in jobs if job.external_batch.criticality == criticality]

    def _submit_available_jobs(
        self,
        executor: ThreadPoolExecutor,
        pending_jobs: list[BatchExecutionJob],
        running: dict[Future[BatchExecutionResult], BatchExecutionJob],
        stop_submitting: bool,
        max_workers: int,
    ) -> None:
        if stop_submitting:
            return

        while pending_jobs and len(running) < max_workers:
            job = pending_jobs.pop(0)
            future = executor.submit(self._execute_one_job, job)
            running[future] = job

    def _execute_one_job(self, job: BatchExecutionJob) -> BatchExecutionResult:
        """
        Выполняет один batch-job с полной изоляцией сессий:

        1. Статус IN_PROGRESS — через ReconfigurationStatusService
           (внутри которого create_session() для каждой записи).
        2. SSH-apply + topology sync — ExternalBatchExecutionService
           со своей сессией для DB-операций. Сессия явно коммитится/
           откатывается и закрывается ДО записи финального статуса.
        3. Запись финального статуса — опять через ReconfigurationStatusService
           (своя сессия).
        4. Inventory sync — ПОСЛЕ коммита терминального статуса, в отдельной
           сессии. Не блокирует основной поток и не deadlock'ит work_db.

        Внешний try/finally гарантирует, что терминальный статус будет
        записан при любом исходе.
        """
        device_id = job.internal_task_request.device_id
        outcome = None
        result = None

        # ── Шаг 1: Статус IN_PROGRESS (изолированная транзакция) ──────
        try:
            self._save_batch_status(
                task_id=job.external_task_id,
                batch_id=job.external_batch.id,
                status="IN_PROGRESS",
                status_reason=None,
            )
        except Exception as exc:
            log_event(
                self.logger,
                "BATCH_STATUS_WRITE_FAILED",
                level=logging.WARNING,
                message="Failed to write IN_PROGRESS status; proceeding with execution.",
                task_id=job.external_task_id,
                batch_id=job.external_batch.id,
                error=repr(exc),
            )

        try:
            # ── Шаг 2: Apply + topology sync (своя сессия для DB) ────────
            work_db = create_session()
            try:
                ensure_reconfiguration_task_status_schema(work_db)
                connector = build_device_connector(db=work_db)

                execution_service = ExternalBatchExecutionService(
                    connector=connector,
                    db=work_db,
                )
                with self._get_device_lock(device_id):
                    outcome = execution_service.execute(job.internal_task_request)

                # Явно освобождаем все row-locks рабочей сессии ПЕРЕД
                # записью статуса и inventory sync (предотвращение deadlock).
                try:
                    work_db.commit()
                except Exception:
                    pass
            except Exception as exc:
                # Непредвиденная ошибка до или во время execute
                try:
                    work_db.rollback()
                except Exception:
                    pass

                self._log_first_failed_sql(
                    task_id=job.external_task_id,
                    batch_id=job.external_batch.id,
                    error_reason=repr(exc),
                    exc=exc,
                )
                result = BatchExecutionResult(
                    sequence=job.sequence,
                    criticality=job.external_batch.criticality,
                    task_id=job.external_task_id,
                    batch_id=job.external_batch.id,
                    status="FAILED",
                    error_reason=repr(exc),
                    applied_at=self._to_utc_z(),
                    device_apply_succeeded=False,
                )
            finally:
                work_db.close()

            # ── Шаг 3: Формируем результат из outcome ────────────────────
            if result is None and outcome is not None:
                result = BatchExecutionResult(
                    sequence=job.sequence,
                    criticality=job.external_batch.criticality,
                    task_id=job.external_task_id,
                    batch_id=job.external_batch.id,
                    status=outcome.status,
                    error_reason=outcome.error_reason,
                    applied_at=self._to_utc_z(outcome.finished_at),
                    device_apply_succeeded=outcome.device_apply_succeeded,
                    db_sync_error=outcome.db_sync_error,
                )

            if result is None:
                result = BatchExecutionResult(
                    sequence=job.sequence,
                    criticality=job.external_batch.criticality,
                    task_id=job.external_task_id,
                    batch_id=job.external_batch.id,
                    status="FAILED",
                    error_reason="Unknown error: no outcome produced.",
                    applied_at=self._to_utc_z(),
                    device_apply_succeeded=False,
                )

        finally:
            # ── Гарантированная запись терминального статуса ──────────────
            if result is None:
                result = BatchExecutionResult(
                    sequence=job.sequence,
                    criticality=job.external_batch.criticality,
                    task_id=job.external_task_id,
                    batch_id=job.external_batch.id,
                    status="FAILED",
                    error_reason="Execution terminated without producing a result.",
                    applied_at=self._to_utc_z(),
                    device_apply_succeeded=False,
                )

            if result.status != "SUCCESS":
                self._log_first_failed_sql(
                    task_id=result.task_id,
                    batch_id=result.batch_id,
                    error_reason=result.error_reason,
                )

            if result.db_sync_error is not None:
                log_event(
                    self.logger,
                    "BATCH_DB_SYNC_WARNING",
                    level=logging.WARNING,
                    message="Batch apply succeeded on device but DB sync had errors.",
                    task_id=result.task_id,
                    batch_id=result.batch_id,
                    db_sync_error=result.db_sync_error,
                )

            try:
                self._save_batch_status(
                    task_id=result.task_id,
                    batch_id=result.batch_id,
                    status=result.status,
                    status_reason=result.error_reason,
                )
            except Exception as status_exc:
                log_event(
                    self.logger,
                    "BATCH_FINAL_STATUS_WRITE_FAILED",
                    level=logging.ERROR,
                    message="Failed to write final batch status to journal.",
                    task_id=result.task_id,
                    batch_id=result.batch_id,
                    intended_status=result.status,
                    error=repr(status_exc),
                )

        # ── Шаг 4: Inventory sync — ПОСЛЕ терминального статуса ──────
        # Отдельная сессия, не может заблокировать work_db (уже закрыта).
        if result.device_apply_succeeded:
            try:
                inv_db = create_session()
                try:
                    ensure_topology_sync_status_schema(inv_db)
                    inventory_sync_service = InventoryTopologySyncService(inv_db)
                    inventory_sync_service.run_device_sync_with_status(
                        device_id=device_id,
                        connector=build_device_connector(db=inv_db),
                    )
                finally:
                    inv_db.close()
            except Exception as inv_exc:
                log_event(
                    self.logger,
                    "INVENTORY_SYNC_AFTER_APPLY_FAILED",
                    level=logging.WARNING,
                    message="Inventory sync failed after successful apply; terminal status already written.",
                    task_id=result.task_id,
                    batch_id=result.batch_id,
                    device_id=device_id,
                    error=repr(inv_exc),
                )

        return result

    def _build_failed_execution_result_from_exception(
        self,
        job: BatchExecutionJob,
        exc: Exception,
    ) -> BatchExecutionResult:
        return BatchExecutionResult(
            sequence=job.sequence,
            criticality=job.external_batch.criticality,
            task_id=job.external_task_id,
            batch_id=job.external_batch.id,
            status="FAILED",
            error_reason=repr(exc),
            applied_at=self._to_utc_z(),
            device_apply_succeeded=False,
        )

    def _publish_skipped_results_for_pending_jobs(
        self,
        pending_jobs: list[BatchExecutionJob],
    ) -> list[BatchExecutionResult]:
        results: list[BatchExecutionResult] = []

        for job in pending_jobs:
            result = BatchExecutionResult(
                sequence=job.sequence,
                criticality=job.external_batch.criticality,
                task_id=job.external_task_id,
                batch_id=job.external_batch.id,
                status="FAILED",
                error_reason="Batch was not started because previous CRITICAL batch failed.",
                applied_at=self._to_utc_z(),
                device_apply_succeeded=False,
            )
            self._save_batch_status(
                task_id=result.task_id,
                batch_id=result.batch_id,
                status=result.status,
                status_reason=result.error_reason,
            )
            results.append(result)

        return results

    def _save_batch_status(
        self,
        *,
        task_id: str,
        batch_id: str,
        status: str,
        status_reason: str | None,
    ) -> None:
        db = create_session()
        try:
            ensure_reconfiguration_task_status_schema(db)
            status_service = ReconfigurationStatusService(db)
            status_service.add_status(
                task_id=task_id,
                batch_id=batch_id,
                status=status,
                status_reason=status_reason,
            )
        finally:
            db.close()

    def _is_failed_critical_result(self, result: BatchExecutionResult) -> bool:
        return (
            result.criticality == "CRITICAL"
            and result.status != "SUCCESS"
        )

    def _log_first_failed_sql(
        self,
        *,
        task_id: str,
        batch_id: str | None,
        error_reason: str | None,
        exc: Exception | None = None,
    ) -> None:
        """
        Явно логирует первую упавшую SQL-команду / ошибку, которая привела
        к non-success статусу — чтобы причина не пряталась за
        InFailedSqlTransaction при попытке записать терминальный статус.
        """
        extra: dict[str, Any] = {
            "task_id": task_id,
            "batch_id": batch_id,
            "error_reason": error_reason,
        }
        if exc is not None:
            orig = getattr(exc, "orig", None)
            extra["exception_type"] = type(exc).__qualname__
            extra["pgcode"] = getattr(orig, "pgcode", None)
            extra["original_error"] = repr(exc)

        log_event(
            self.logger,
            "BATCH_FIRST_SQL_ERROR",
            level=logging.ERROR,
            message="First failed SQL command / error that caused batch failure.",
            **extra,
        )

    def _finalize_task_status(
        self,
        external_task_id: str,
        results: list[BatchExecutionResult],
    ) -> None:
        if not results:
            final_status = "SUCCESS"
            reason = None
        elif any(item.status == "FAILED" for item in results):
            final_status = "FAILED"
            first_failed = next(item for item in results if item.status == "FAILED")
            reason = first_failed.error_reason
        elif any(item.status == "ROLLED_BACK" for item in results):
            final_status = "ROLLED_BACK"
            first_rolled_back = next(item for item in results if item.status == "ROLLED_BACK")
            reason = first_rolled_back.error_reason
        else:
            final_status = "SUCCESS"
            reason = None

        db = create_session()
        try:
            ensure_reconfiguration_task_status_schema(db)
            status_service = ReconfigurationStatusService(db)
            status_service.add_status(
                task_id=external_task_id,
                status=final_status,
                status_reason=reason,
            )
        finally:
            db.close()

    def _to_utc_z(self, value: datetime | None = None) -> str:
        dt = value or datetime.now(timezone.utc)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        dt = dt.astimezone(timezone.utc)

        return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _get_device_lock(self, device_id: str) -> Lock:
        with self._device_locks_guard:
            lock = self._device_locks.get(device_id)
            if lock is None:
                lock = Lock()
                self._device_locks[device_id] = lock
            return lock
