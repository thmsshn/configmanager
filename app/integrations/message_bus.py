from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

MessagePayload = dict[str, Any]


class MessageBus(ABC):
    """
    Абстракция межсервисной шины сообщений.

    Через неё подсистема:
    - публикует результаты выполнения задач,
    - позже сможет публиковать промежуточные статусы,
    - не зависит от конкретной технологии транспорта
      (Kafka, RabbitMQ, fake bus и т.д.).
    """

    @abstractmethod
    def publish(self, topic: str, message: MessagePayload) -> None:
        """
        Публикует сообщение в указанный topic.
        """
        raise NotImplementedError