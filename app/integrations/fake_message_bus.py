from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.integrations.message_bus import MessageBus, MessagePayload


class FakeMessageBus(MessageBus):
    """
    Локальная фейковая реализация шины сообщений.

    Используется для:
    - локальной разработки,
    - отладки без Kafka,
    - проверки того, какие сообщения система
      попыталась бы отправить наружу.
    """

    def __init__(self) -> None:
        self._published_messages: list[dict[str, Any]] = []

    def publish(self, topic: str, message: MessagePayload) -> None:
        record = {
            "topic": topic,
            "message": deepcopy(message),
        }
        self._published_messages.append(record)

        print(f"[FAKE BUS] topic={topic}")
        print(f"[FAKE BUS] message={message}")

    def get_published_messages(self) -> list[dict[str, Any]]:
        """
        Возвращает все опубликованные сообщения.
        Удобно для тестов и локальной отладки.
        """
        return deepcopy(self._published_messages)

    def clear(self) -> None:
        """
        Очищает историю публикаций.
        """
        self._published_messages.clear()