from __future__ import annotations

from typing import Any, ClassVar

from pydantic import ConfigDict, Field, field_validator

from app.schemas.common import BaseSchema


class ExternalActionMessage(BaseSchema):
    """
    Action из внешнего контракта Decision Engine.
    Приходит от Decision Engine через Kafka.
    Дополнительные поля внешнего сообщения игнорируются, чтобы контракт
    оставался совместимым с producer'ом Артёма.
    """

    model_config = ConfigDict(extra="ignore")

    ALLOWED_ACTION_TYPES: ClassVar[set[str]] = {
        "ADD_VLAN",
        "DELETE_VLAN",
        "SET_ACCESS",
        "SET_TRUNK",
        "EDIT_TRUNK",
        "SWITCH_VLAN",
        "CREATE_SUBINTERFACE",
        "DELETE_SUBINTERFACE",
    }

    id: str = Field(..., min_length=1)
    device_id: str = Field(..., min_length=1)
    action_type: str = Field(..., min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    previous_state: dict[str, Any] = Field(default_factory=dict)
    target_state: dict[str, Any] = Field(default_factory=dict)
    status: str | None = None

    @field_validator("id", "device_id", "action_type")
    @classmethod
    def validate_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value must not be blank.")
        return value

    @field_validator("action_type")
    @classmethod
    def validate_action_type(cls, value: str) -> str:
        # Decision Engine may send either canonical enum-like names (ADD_VLAN)
        # or human-readable task/action names (add vlan). Internally we keep
        # the canonical action_type expected by ActionType and execution code.
        normalized_value = value.strip().upper().replace("-", "_").replace(" ", "_")
        if normalized_value not in cls.ALLOWED_ACTION_TYPES:
            raise ValueError(f"Unsupported external action_type: {value}")
        return normalized_value


class ExternalBatchMessage(BaseSchema):
    """
    Batch из внешнего контракта.
    Один batch соответствует одному устройству.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    criticality: str = Field(..., pattern="^(CRITICAL|NORMAL|OPTIONAL)$")
    actions: list[ExternalActionMessage] = Field(..., min_length=1)
    status: str | None = None

    @field_validator("id")
    @classmethod
    def validate_id_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Batch id must not be blank.")
        return value

    @field_validator("actions")
    @classmethod
    def validate_single_device_per_batch(
        cls,
        value: list[ExternalActionMessage],
    ) -> list[ExternalActionMessage]:
        device_ids = {action.device_id for action in value}
        if len(device_ids) != 1:
            raise ValueError("All actions inside one batch must belong to the same device.")
        return value


class ExternalReconfigurationTaskMessage(BaseSchema):
    """
    Внешний task от Decision Engine.
    Один внешний task содержит много batch'ов.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    batches: list[ExternalBatchMessage] = Field(..., min_length=1)
    initiated_by: str | None = None
    created_at: str | None = None
    status: str | None = None

    @field_validator("id")
    @classmethod
    def validate_id_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Task id must not be blank.")
        return value