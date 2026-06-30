from __future__ import annotations

import json
import time

from typing import Any

from app.utils.logger import get_logger, log_event

from confluent_kafka import Consumer, KafkaError

from app.config import settings
from app.workers.task_worker import TaskWorker


class KafkaTaskConsumer:
    """
    Kafka consumer для чтения задач реконфигурации.
    """

    def __init__(self, worker: TaskWorker) -> None:
        self.worker = worker
        self.logger = get_logger(__name__)

        self.consumer = Consumer(
            {
                "bootstrap.servers": settings.kafka_bootstrap_servers,
                "group.id": settings.kafka_group_id,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
            }
        )

    def run(self) -> None:
        self.consumer.subscribe([settings.kafka_request_topic])

        print("[KAFKA CONSUMER] started")
        print(f"[KAFKA CONSUMER] bootstrap={settings.kafka_bootstrap_servers}")
        print(f"[KAFKA CONSUMER] topic={settings.kafka_request_topic}")
        print(f"[KAFKA CONSUMER] group_id={settings.kafka_group_id}")

        try:
            while True:
                msg = self.consumer.poll(timeout=1.0)

                if msg is None:
                    continue

                if msg.error():
                    error = msg.error()
                    code = error.code()
                    if code == KafkaError.UNKNOWN_TOPIC_OR_PART:
                        log_event(
                            self.logger,
                            "KAFKA_TOPIC_UNAVAILABLE",
                            level=30,
                            message="Kafka topic is not available yet. Retrying...",
                            topic=settings.kafka_request_topic,
                            error=str(error),
                        )
                        time.sleep(2)
                        continue

                    log_event(
                        self.logger,
                        "KAFKA_CONSUMER_ERROR",
                        level=40,
                        message="Kafka consumer poll returned an error.",
                        topic=settings.kafka_request_topic,
                        error=str(error),
                        code=code,
                    )
                    time.sleep(1)
                    continue

                try:
                    raw_message = self._decode_message(msg.value())
                    self.worker.process_message(raw_message)

                    self.consumer.commit(message=msg)

                except Exception as exc:
                    log_event(
                        self.logger,
                        "KAFKA_MESSAGE_PROCESSING_FAILED",
                        level=40,
                        message="Failed to process Kafka message.",
                        error_type=type(exc).__name__,
                        error=str(exc),
                        topic=msg.topic(),
                        partition=msg.partition(),
                        offset=msg.offset(),
                    )
                    self.logger.exception("Kafka message processing traceback")

                    # Коммитим poison-message, чтобы worker не зацикливался на одном
                    # невалидном событии и мог обработать следующие task'и.
                    self.consumer.commit(message=msg)

        finally:
            self.consumer.close()

    @staticmethod
    def _decode_message(value: bytes | None) -> dict[str, Any]:
        if value is None:
            raise ValueError("Kafka message value is empty.")

        decoded = value.decode("utf-8")
        data = json.loads(decoded)

        if not isinstance(data, dict):
            raise ValueError("Kafka message must be a JSON object.")

        return data
