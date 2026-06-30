from __future__ import annotations

import time
from threading import Thread

from app.config import settings
from app.integrations.kafka_consumer import KafkaTaskConsumer
from app.utils.logger import get_logger, log_event
from app.workers.task_worker import TaskWorker


def init_app() -> None:
    return None


def _run_periodic_topology_sync_loop(worker: TaskWorker) -> None:
    while True:
        try:
            worker.run_periodic_topology_sync_if_due()
        except Exception as exc:
            print(f"[WORKER] topology sync error: {exc}")
        time.sleep(1)


def run_worker() -> None:
    logger = get_logger(__name__)
    worker = TaskWorker()

    print("[WORKER] started")
    print(f"[WORKER] kafka_enabled={settings.kafka_enabled}")
    print(f"[WORKER] request_topic={settings.kafka_request_topic}")
    log_event(
        logger,
        "EFFECTIVE_CONFIG",
        message="Effective worker configuration loaded.",
        approval_required=settings.approval_required,
        connector_type=str(settings.connector_type),
        kafka_enabled=settings.kafka_enabled,
        kafka_request_topic=settings.kafka_request_topic,
        max_parallel_batches=settings.max_parallel_batches,
        auto_execute_tasks=settings.auto_execute_tasks,
        ssh_device_type=settings.ssh_device_type,
        ssh_fast_cli=settings.ssh_fast_cli,
        ssh_connect_timeout_seconds=settings.ssh_connect_timeout_seconds,
        ssh_conn_timeout_seconds=settings.ssh_conn_timeout_seconds,
        ssh_auth_timeout_seconds=settings.ssh_auth_timeout_seconds,
        ssh_banner_timeout_seconds=settings.ssh_banner_timeout_seconds,
        ssh_read_timeout_seconds=settings.ssh_read_timeout_seconds,
        ssh_global_delay_factor=settings.ssh_global_delay_factor,
        ssh_save_config=settings.ssh_save_config,
        ssh_default_username=(
            settings.ssh_default_username[:1] + "***"
            if settings.ssh_default_username
            else None
        ),
        ssh_enable_secret_set=bool(settings.ssh_enable_secret),
        ssh_default_password_set=bool(settings.ssh_default_password),
    )

    try:
        worker.run_topology_sync_once()
    except Exception as exc:
        print(f"[WORKER] initial topology sync error: {exc}")

    if settings.kafka_enabled:
        Thread(
            target=_run_periodic_topology_sync_loop,
            args=(worker,),
            daemon=True,
        ).start()
        consumer = KafkaTaskConsumer(worker)
        consumer.run()
        return

    while True:
        try:
            worker.poll()
            worker.run_periodic_topology_sync_if_due()
        except Exception as exc:
            print(f"[WORKER] error: {exc}")

        time.sleep(1)


if __name__ == "__main__":
    init_app()
    run_worker()
