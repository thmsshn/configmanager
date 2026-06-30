from __future__ import annotations

import json

from confluent_kafka import Producer

from app.config import settings
from app.integrations.message_bus import MessageBus, MessagePayload


class KafkaMessageBus(MessageBus):
    """
    Kafka producer для публикации результатов выполнения задач.
    """

    def __init__(self) -> None:
        self.producer = Producer(
            {
                "bootstrap.servers": settings.kafka_bootstrap_servers,
                "allow.auto.create.topics": "true",
            }
        )

    def publish(self, topic: str, message: MessagePayload) -> None:
        payload = json.dumps(message, ensure_ascii=False).encode("utf-8")

        self.producer.produce(
            topic=topic,
            value=payload,
        )

        self.producer.flush()