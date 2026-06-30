from __future__ import annotations

import json
import logging
import sys
from typing import Any

from app.config import settings

_SENSITIVE_KEYS = {
    "password",
    "passwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "credential",
    "credentials",
}

_CONFIGURED = False


def configure_logging(level: str | None = None) -> None:
    """
    Настраивает стандартное консольное логирование приложения.

    Формат выбран простым и читаемым для демонстрации:
    timestamp | level | logger | message {json-context}
    """
    global _CONFIGURED

    log_level = (level or settings.log_level).upper()
    numeric_level = getattr(logging, log_level, logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    if not _CONFIGURED:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        root_logger.handlers.clear()
        root_logger.addHandler(handler)
        _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    message: str | None = None,
    **context: Any,
) -> None:
    """
    Пишет структурированное событие в обычный Python logging.

    event — короткий машинно-читаемый код события:
    TASK_STARTED, BATCH_STARTED, ACTION_FAILED, ROLLBACK_SUCCESS и т.д.
    """
    safe_context = _redact(context)
    suffix = ""
    if safe_context:
        suffix = " " + json.dumps(safe_context, ensure_ascii=False, default=str, sort_keys=True)

    logger.log(level, f"{event}: {message or event}{suffix}")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in _SENSITIVE_KEYS:
                result[key_str] = "***"
            else:
                result[key_str] = _redact(item)
        return result

    if isinstance(value, list):
        return [_redact(item) for item in value]

    if isinstance(value, tuple):
        return tuple(_redact(item) for item in value)

    return value
