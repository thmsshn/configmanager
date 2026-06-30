from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.enums import ActionType, RollbackPolicy, TriggerSource


class BaseSchema(BaseModel):
    """
    Базовая схема проекта.
    """

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        extra="forbid",
    )


class ActionCreateRequest(BaseSchema):
    """
    Унифицированная входная схема одного действия.
    Используется и в API, и в Kafka-сообщениях.
    """

    sequence: int = Field(..., ge=1, description="Порядок действия внутри batch.")
    action_type: ActionType = Field(..., description="Тип конфигурационного действия.")
    params: dict = Field(
        default_factory=dict,
        description="Параметры действия.",
    )
    is_critical: bool = Field(
        default=True,
        description="Критично ли действие для batch.",
    )

    @field_validator("params")
    @classmethod
    def validate_params_not_empty_for_non_verify(
        cls,
        value: dict,
        info,
    ) -> dict:
        action_type = info.data.get("action_type")
        if action_type != ActionType.VERIFY_CONFIGURATION and not value:
            raise ValueError("Action params must not be empty.")
        return value


class BatchCreateRequest(BaseSchema):
    """
    Унифицированная входная схема batch.
    """

    sequence: int = Field(..., ge=1, description="Порядок batch внутри задачи.")
    is_critical: bool = Field(
        default=True,
        description="Критичен ли batch для всей задачи.",
    )
    actions: list[ActionCreateRequest] = Field(
        ...,
        min_length=1,
        description="Список действий batch.",
    )

    @field_validator("actions")
    @classmethod
    def validate_action_sequences_unique(
        cls,
        value: list[ActionCreateRequest],
    ) -> list[ActionCreateRequest]:
        sequences = [item.sequence for item in value]
        if len(sequences) != len(set(sequences)):
            raise ValueError("Action sequence values must be unique within a batch.")
        return value


class TaskCreateRequest(BaseSchema):
    """
    Унифицированная схема создания задачи.
    Это внутренняя каноническая схема, в которую можно преобразовать
    и HTTP-запрос, и Kafka-сообщение.
    """

    name: str = Field(..., min_length=3, max_length=255, description="Название задачи.")
    description: str | None = Field(
        default=None,
        max_length=1000,
        description="Описание задачи.",
    )
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Идентификатор устройства.",
    )
    rollback_policy: RollbackPolicy = Field(
        default=RollbackPolicy.TASK,
        description="Политика отката.",
    )
    trigger_source: TriggerSource = Field(
        default=TriggerSource.API,
        description="Источник запуска задачи.",
    )
    batches: list[BatchCreateRequest] = Field(
        ...,
        min_length=1,
        description="Список batch.",
    )

    @field_validator("name")
    @classmethod
    def validate_name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Task name must not be blank.")
        return value

    @field_validator("device_id")
    @classmethod
    def validate_device_id_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Device ID must not be blank.")
        return value

    @field_validator("batches")
    @classmethod
    def validate_batch_sequences_unique(
        cls,
        value: list[BatchCreateRequest],
    ) -> list[BatchCreateRequest]:
        sequences = [item.sequence for item in value]
        if len(sequences) != len(set(sequences)):
            raise ValueError("Batch sequence values must be unique within a task.")
        return value