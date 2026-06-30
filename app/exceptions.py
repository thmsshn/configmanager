from __future__ import annotations

from typing import Any


class ConfigManagerError(Exception):
    """
    Базовое исключение проекта.

    Все пользовательские исключения лучше наследовать от него,
    чтобы можно было централизованно ловить ошибки верхнего уровня.
    """

    default_message = "Configuration manager error."

    def __init__(self, message: str | None = None, **details: Any) -> None:
        self.message = message or self.default_message
        self.details = details
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": self.__class__.__name__,
            "message": self.message,
            "details": self.details,
        }


class ValidationError(ConfigManagerError):
    """
    Ошибка валидации входных данных или доменных ограничений.
    """

    default_message = "Validation failed."


class DomainError(ConfigManagerError):
    """
    Ошибка бизнес-логики или недопустимого перехода состояния.
    """

    default_message = "Domain rule violation."


class TaskError(ConfigManagerError):
    """
    Базовая ошибка, связанная с задачами реконфигурации.
    """

    default_message = "Task processing error."


class TaskNotFoundError(TaskError):
    """
    Задача не найдена.
    """

    default_message = "Task not found."


class InvalidTaskStateError(TaskError):
    """
    Попытка выполнить недопустимую операцию для текущего статуса задачи.
    """

    default_message = "Invalid task state transition."


class BatchError(ConfigManagerError):
    """
    Базовая ошибка, связанная с batch.
    """

    default_message = "Batch processing error."


class BatchExecutionError(BatchError):
    """
    Ошибка выполнения batch.
    """

    default_message = "Batch execution failed."


class ActionError(ConfigManagerError):
    """
    Базовая ошибка, связанная с атомарным действием.
    """

    default_message = "Action processing error."


class ActionExecutionError(ActionError):
    """
    Ошибка выполнения action.
    """

    default_message = "Action execution failed."


class UnsupportedActionError(ActionError):
    """
    Система не знает, как обработать указанный тип действия.
    """

    default_message = "Unsupported action type."


class RollbackError(ConfigManagerError):
    """
    Базовая ошибка rollback-процесса.
    """

    default_message = "Rollback failed."


class RollbackExecutionError(RollbackError):
    """
    Ошибка выполнения конкретного rollback-действия.
    """

    default_message = "Rollback execution failed."


class CheckpointError(ConfigManagerError):
    """
    Ошибка создания, чтения или восстановления checkpoint.
    """

    default_message = "Checkpoint operation failed."


class RepositoryError(ConfigManagerError):
    """
    Базовая ошибка слоя хранения.
    """

    default_message = "Repository operation failed."


class DatabaseError(RepositoryError):
    """
    Ошибка при работе с БД.
    """

    default_message = "Database operation failed."


class NotFoundError(RepositoryError):
    """
    Универсальная ошибка отсутствия сущности в хранилище.
    """

    default_message = "Requested entity was not found."


class ConnectorError(ConfigManagerError):
    """
    Базовая ошибка взаимодействия с сетевым устройством.
    """

    default_message = "Device connector error."


class DeviceConnectionError(ConnectorError):
    """
    Не удалось установить соединение с устройством.
    """

    default_message = "Failed to connect to device."


class DeviceCommandError(ConnectorError):
    """
    Устройство вернуло ошибку на команду конфигурации или проверки.
    """

    default_message = "Device command execution failed."


class DeviceStateError(ConnectorError):
    """
    Устройство находится в неподходящем состоянии для выполнения операции.
    """

    default_message = "Invalid device state for requested operation."


class IntegrationError(ConfigManagerError):
    """
    Базовая ошибка внешней интеграции.
    """

    default_message = "External integration error."


class QueuePublishError(IntegrationError):
    """
    Ошибка публикации события или результата в очередь.
    """

    default_message = "Failed to publish message to queue."


class QueueConsumeError(IntegrationError):
    """
    Ошибка чтения сообщения из очереди.
    """

    default_message = "Failed to consume message from queue."


class ConfigurationError(ConfigManagerError):
    """
    Ошибка конфигурации приложения.
    """

    default_message = "Application configuration error."