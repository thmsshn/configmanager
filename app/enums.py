from __future__ import annotations

from enum import Enum


class StrEnum(str, Enum):
    """
    Базовый enum, который:
    - хранится как строка,
    - удобно сериализуется в JSON/Pydantic,
    - нормально пишется в БД.
    """

    def __str__(self) -> str:
        return str(self.value)


class TaskStatus(StrEnum):
    """
    Статус всей задачи реконфигурации.
    """

    PENDING = "PENDING"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    ROLLBACK_IN_PROGRESS = "ROLLBACK_IN_PROGRESS"
    ROLLED_BACK = "ROLLED_BACK"
    ROLLBACK_FAILED = "ROLLBACK_FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.PARTIALLY_COMPLETED,
            TaskStatus.ROLLED_BACK,
            TaskStatus.ROLLBACK_FAILED,
        }

    @property
    def is_successful(self) -> bool:
        return self == TaskStatus.COMPLETED

    @property
    def is_failed(self) -> bool:
        return self in {
            TaskStatus.FAILED,
            TaskStatus.ROLLBACK_FAILED,
        }


class BatchStatus(StrEnum):
    """
    Статус batch — группы действий, которые выполняются последовательно.
    """

    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ROLLBACK_IN_PROGRESS = "ROLLBACK_IN_PROGRESS"
    ROLLED_BACK = "ROLLED_BACK"
    ROLLBACK_FAILED = "ROLLBACK_FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in {
            BatchStatus.COMPLETED,
            BatchStatus.FAILED,
            BatchStatus.SKIPPED,
            BatchStatus.ROLLED_BACK,
            BatchStatus.ROLLBACK_FAILED,
        }


class ActionStatus(StrEnum):
    """
    Статус отдельного атомарного действия.
    """

    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ROLLBACK_PENDING = "ROLLBACK_PENDING"
    ROLLBACK_IN_PROGRESS = "ROLLBACK_IN_PROGRESS"
    ROLLED_BACK = "ROLLED_BACK"
    ROLLBACK_FAILED = "ROLLBACK_FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ActionStatus.COMPLETED,
            ActionStatus.FAILED,
            ActionStatus.SKIPPED,
            ActionStatus.ROLLED_BACK,
            ActionStatus.ROLLBACK_FAILED,
        }

    @property
    def was_executed_successfully(self) -> bool:
        return self == ActionStatus.COMPLETED


class RollbackPolicy(StrEnum):
    """
    Политика отката.
    Определяет, как система должна вести себя при ошибке.
    """

    NO_ROLLBACK = "NO_ROLLBACK"
    BATCH = "BATCH"
    TASK = "TASK"


class TriggerSource(StrEnum):
    """
    Откуда была инициирована задача.
    Полезно для аудита и дальнейшей интеграции.
    """

    API = "API"
    QUEUE = "QUEUE"
    MANUAL = "MANUAL"
    SYSTEM = "SYSTEM"
    TEST = "TEST"


class ConnectorType(StrEnum):
    """
    Тип адаптера подключения к устройству.
    """

    FAKE = "FAKE"
    NETMIKO = "NETMIKO"
    DRY_RUN_CISCO = "DRY_RUN_CISCO"


class ActionType(StrEnum):
    """
    Поддерживаемые типы действий реконфигурации.
    """

    # Внешний контракт от Decision Engine
    ADD_VLAN = "ADD_VLAN"
    SWITCH_VLAN = "SWITCH_VLAN"
    DELETE_VLAN = "DELETE_VLAN"
    SET_ACCESS = "SET_ACCESS"
    SET_TRUNK = "SET_TRUNK"
    EDIT_TRUNK = "EDIT_TRUNK"
    CREATE_SUBINTERFACE = "CREATE_SUBINTERFACE"
    DELETE_SUBINTERFACE = "DELETE_SUBINTERFACE"

    # Старые внутренние имена, временно оставляем для совместимости
    CREATE_VLAN = "CREATE_VLAN"
    ASSIGN_ACCESS_VLAN = "ASSIGN_ACCESS_VLAN"
    CLEAR_ACCESS_VLAN = "CLEAR_ACCESS_VLAN"
    ALLOW_VLAN_ON_TRUNK = "ALLOW_VLAN_ON_TRUNK"
    REMOVE_VLAN_FROM_TRUNK = "REMOVE_VLAN_FROM_TRUNK"

    SET_TRUNK_NATIVE_VLAN = "SET_TRUNK_NATIVE_VLAN"
    CLEAR_TRUNK_NATIVE_VLAN = "CLEAR_TRUNK_NATIVE_VLAN"

    SET_INTERFACE_MODE_ACCESS = "SET_INTERFACE_MODE_ACCESS"
    SET_INTERFACE_MODE_TRUNK = "SET_INTERFACE_MODE_TRUNK"

    SHUTDOWN_INTERFACE = "SHUTDOWN_INTERFACE"
    NO_SHUTDOWN_INTERFACE = "NO_SHUTDOWN_INTERFACE"

    SAVE_RUNNING_CONFIG = "SAVE_RUNNING_CONFIG"
    VERIFY_CONFIGURATION = "VERIFY_CONFIGURATION"


class DeviceType(StrEnum):
    """
    Тип сетевого устройства.
    """

    SWITCH = "SWITCH"
    ROUTER = "ROUTER"
    UNKNOWN = "UNKNOWN"


class DeviceStatus(StrEnum):
    """
    Эксплуатационный статус устройства в системе.
    """

    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    MAINTENANCE = "MAINTENANCE"
    ERROR = "ERROR"


class InterfaceAdminStatus(StrEnum):
    """
    Административное состояние интерфейса.
    """

    UP = "UP"
    DOWN = "DOWN"


class InterfaceOperStatus(StrEnum):
    """
    Фактическое операционное состояние интерфейса.
    """

    UP = "UP"
    DOWN = "DOWN"
    UNKNOWN = "UNKNOWN"


class InterfaceMode(StrEnum):
    """
    Режим работы L2-порта.
    """

    ACCESS = "ACCESS"
    TRUNK = "TRUNK"
    UNKNOWN = "UNKNOWN"


class VlanAdminStatus(StrEnum):
    """
    Административный статус VLAN.
    """

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"


class VlanOperStatus(StrEnum):
    """
    Операционный статус VLAN.
    """

    UP = "UP"
    DOWN = "DOWN"
    UNKNOWN = "UNKNOWN"


class LogLevel(StrEnum):
    """
    Уровень записи в журнале выполнения.
    """

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class ExecutionResult(StrEnum):
    """
    Унифицированный итог выполнения операции.
    Полезен для внутренних ответов сервисов и коннекторов.
    """

    SUCCESS = "SUCCESS"
    ERROR = "ERROR"
    PARTIAL = "PARTIAL"


class CheckpointType(StrEnum):
    """
    Тип сохранённого checkpoint/snapshot.
    """

    DEVICE_STATE = "DEVICE_STATE"
    RUNNING_CONFIG = "RUNNING_CONFIG"
    LOGICAL_TOPOLOGY_STATE = "LOGICAL_TOPOLOGY_STATE"


class SortOrder(StrEnum):
    """
    Вспомогательный enum для сортировки в запросах/репозиториях.
    """

    ASC = "ASC"
    DESC = "DESC"


class Criticality(StrEnum):
    """
    Критичность batch из внешнего контракта.
    """

    CRITICAL = "CRITICAL"
    NORMAL = "NORMAL"
    OPTIONAL = "OPTIONAL"