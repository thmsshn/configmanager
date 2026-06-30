from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.enums import ConnectorType


class Settings(BaseSettings):
    """
    Глобальная конфигурация приложения.

    Значения берутся из:
    1. переменных окружения
    2. файла .env
    3. значений по умолчанию
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # -------------------------------------------------------------------------
    # Общие настройки приложения
    # -------------------------------------------------------------------------
    app_name: str = Field(
        default="config-manager",
        description="Название приложения.",
    )
    app_version: str = Field(
        default="0.1.0",
        description="Текущая версия приложения.",
    )
    app_host: str = Field(
        default="127.0.0.1",
        description="Хост для запуска приложения.",
    )
    app_port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Порт для запуска приложения.",
    )
    debug: bool = Field(
        default=True,
        description="Режим отладки.",
    )
    log_level: str = Field(
        default="INFO",
        description="Уровень логирования.",
    )

    max_parallel_batches: int = Field(
        default=4,
        ge=1,
        description="Максимальное количество batch'ей, выполняемых параллельно.",
    )

    # -------------------------------------------------------------------------
    # Approval / подтверждение задач
    # -------------------------------------------------------------------------
    approval_required: bool = Field(
        default=False,
        description="Требуется ли подтверждение внешней задачи перед выполнением.",
    )
    approval_poll_interval_seconds: float = Field(
        default=2.0,
        ge=0.1,
        description="Интервал polling PostgreSQL при ожидании подтверждения задачи.",
    )

    # -------------------------------------------------------------------------
    # Кафка
    # -------------------------------------------------------------------------
    kafka_enabled: bool = Field(
        default=False,
        description="Включена ли Kafka-интеграция.",
    )
    
    kafka_bootstrap_servers: str = Field(
        default="localhost:9092",
        description="Адрес Kafka broker.",
    )
    
    kafka_request_topic: str = Field(
        default="reconfig.tasks",
        description="Топик входящих задач реконфигурации.",
    )
    
    kafka_result_topic: str = Field(
        default="results.reconfig",
        description="Топик исходящих результатов выполнения batch.",
    )
    
    kafka_group_id: str = Field(
        default="config-manager",
        description="Kafka consumer group id.",
    )

    # -------------------------------------------------------------------------
    # База данных
    # -------------------------------------------------------------------------
    database_url: str = Field(
        default="sqlite:///./config_manager.db",
        description="URL подключения к базе данных.",
    )
    db_echo: bool = Field(
        default=False,
        description="Логировать SQL-запросы SQLAlchemy.",
    )
    db_pool_pre_ping: bool = Field(
        default=True,
        description="Проверять соединение перед использованием.",
    )
    db_pool_timeout: int = Field(
        default=10,
        ge=1,
        description="Таймаут ожидания соединения из пула (секунды).",
    )
    db_statement_timeout_ms: int = Field(
        default=30000,
        ge=1000,
        description="PostgreSQL statement_timeout для воркера (миллисекунды).",
    )
    db_lock_timeout_ms: int = Field(
        default=5000,
        ge=500,
        description="PostgreSQL lock_timeout для воркера (миллисекунды).",
    )

    # -------------------------------------------------------------------------
    # Интеграции
    # -------------------------------------------------------------------------
    connector_type: ConnectorType = Field(
        default=ConnectorType.FAKE,
        description="Тип коннектора к сетевому устройству.",
    )

    queue_enabled: bool = Field(
        default=False,
        description="Включена ли интеграция с очередью.",
    )
    queue_url: str | None = Field(
        default=None,
        description="URL подключения к очереди сообщений.",
    )

    # -------------------------------------------------------------------------
    # Поведение исполнения
    # -------------------------------------------------------------------------
    auto_execute_tasks: bool = Field(
        default=True,
        description="Запускать ли задачу сразу после создания.",
    )
    default_rollback_on_failure: bool = Field(
        default=True,
        description="Выполнять ли rollback по умолчанию при ошибке.",
    )
    execution_timeout_seconds: int = Field(
        default=60,
        ge=1,
        description="Таймаут выполнения задачи в секундах.",
    )

    sync_interval_seconds: int = Field(
        default=300,
        ge=1,
        description="Интервал периодической сверки инвентарной БД с running-config.",
    )

    # -------------------------------------------------------------------------
    # Checkpoints / snapshots
    # -------------------------------------------------------------------------
    checkpoints_dir: str = Field(
        default="data/checkpoints",
        description="Каталог для хранения checkpoint-файлов.",
    )

    # -------------------------------------------------------------------------
    # SSH / future real integrations
    # -------------------------------------------------------------------------
    ssh_default_username: str | None = Field(
        default=None,
        description="Имя пользователя по умолчанию для SSH.",
    )
    ssh_default_password: str | None = Field(
        default=None,
        description="Пароль по умолчанию для SSH.",
    )
    ssh_connect_timeout_seconds: int = Field(
        default=10,
        ge=1,
        description="Таймаут SSH-подключения.",
    )
    ssh_conn_timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Netmiko conn_timeout (optional override).",
    )
    ssh_auth_timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Netmiko auth_timeout (optional override).",
    )
    ssh_banner_timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Netmiko banner_timeout (optional override).",
    )
    ssh_read_timeout_seconds: float | None = Field(
        default=None,
        ge=0.1,
        description="Netmiko read_timeout override for slow labs/devices.",
    )
    ssh_enable_secret: str | None = Field(
        default=None,
        description="Enable secret для privileged EXEC mode.",
    )
    ssh_device_type: str = Field(
        default="cisco_ios",
        description="Netmiko device_type.",
    )
    ssh_global_delay_factor: float = Field(
        default=1.0,
        ge=0.1,
        description="Netmiko global_delay_factor.",
    )
    ssh_fast_cli: bool = Field(
        default=False,
        description="Netmiko fast_cli mode. Default false for stability on emulated labs.",
    )
    ssh_save_config: bool = Field(
        default=False,
        description="Сохранять ли running-config после изменений.",
    )

    # -------------------------------------------------------------------------
    # Validators
    # -------------------------------------------------------------------------
    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper_value = value.upper().strip()
        if upper_value not in allowed:
            raise ValueError(
                f"Invalid log level: {value}. Allowed values: {', '.join(sorted(allowed))}."
            )
        return upper_value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("DATABASE_URL must not be empty.")
        return value

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


@lru_cache
def get_settings() -> Settings:
    """
    Возвращает кэшированный объект настроек.
    Это удобно, чтобы не перечитывать .env много раз.
    """
    return Settings()


settings = get_settings()
