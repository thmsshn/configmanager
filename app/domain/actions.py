from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.enums import ActionType
from app.exceptions import ActionExecutionError
from app.integrations.device_connector import DeviceConnector
from app.utils.interface_names import normalize_interface_name, resolve_interface_key

ActionParams = dict[str, Any]
ActionResult = dict[str, Any]
RollbackData = dict[str, Any]


class BaseAction(ABC):
    """
    Базовый класс доменного действия реконфигурации.
    """

    def __init__(self, device_id: str, params: ActionParams) -> None:
        self.device_id = device_id
        self.params = params

    @property
    @abstractmethod
    def action_type(self) -> ActionType:
        raise NotImplementedError

    def require_param(self, name: str, *aliases: str) -> Any:
        """
        Возвращает обязательный параметр действия.

        Поддерживает aliases, потому что внешний контракт может использовать
        чуть разные имена параметров.
        """
        for key in (name, *aliases):
            value = self.params.get(key)
            if value is not None:
                return value

        raise ActionExecutionError(
            f"Missing required parameter '{name}'.",
            action_type=self.action_type.value,
            device_id=self.device_id,
            accepted_names=[name, *aliases],
        )

    def get_previous_state(self) -> dict[str, Any]:
        """
        previous_state приходит от Decision Engine и является готовым источником
        для rollback.
        """
        previous_state = self.params.get("_previous_state") or self.params.get("previous_state") or {}
        if not isinstance(previous_state, dict):
            raise ActionExecutionError(
                "previous_state must be a JSON object.",
                action_type=self.action_type.value,
                device_id=self.device_id,
            )
        return previous_state

    def rollback_to_previous_state(
        self,
        connector: DeviceConnector,
        fallback_rollback_data: RollbackData,
    ) -> ActionResult:
        """
        Приоритетный rollback: применить previous_state от Decision Engine.

        Если previous_state пустой, используется fallback-логика старого rollback.
        """
        previous_state = self.get_previous_state()
        if previous_state:
            return connector.apply_previous_state(
                device_id=self.device_id,
                previous_state=previous_state,
            )

        return self.rollback_without_previous_state(
            connector=connector,
            rollback_data=fallback_rollback_data,
        )

    @abstractmethod
    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        raise NotImplementedError

    def rollback(self, connector: DeviceConnector, rollback_data: RollbackData) -> ActionResult:
        return self.rollback_to_previous_state(
            connector=connector,
            fallback_rollback_data=rollback_data,
        )

    @abstractmethod
    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        raise NotImplementedError


class AddVlanAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.ADD_VLAN

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        vlan_id = int(self.require_param("vlan_id", "vlan"))
        vlan_name = self.params.get("vlan_name") or self.params.get("name")

        before_state = connector.get_device_state(self.device_id)
        vlan_existed = vlan_id in before_state.get("vlans", {})

        result = connector.create_vlan(
            device_id=self.device_id,
            vlan_id=vlan_id,
            vlan_name=vlan_name,
        )

        rollback_data: RollbackData = {
            "vlan_id": vlan_id,
            "vlan_existed_before": vlan_existed,
        }
        return result, rollback_data

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        if rollback_data.get("vlan_existed_before"):
            return {
                "operation": "rollback_add_vlan",
                "skipped": True,
                "reason": "VLAN existed before execution.",
            }

        return connector.delete_vlan(
            device_id=self.device_id,
            vlan_id=rollback_data["vlan_id"],
        )


class DeleteVlanAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.DELETE_VLAN

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        vlan_id = int(self.require_param("vlan_id", "vlan"))

        before_state = connector.get_device_state(self.device_id)
        previous_vlan_state = before_state.get("vlans", {}).get(vlan_id)

        result = connector.delete_vlan(
            device_id=self.device_id,
            vlan_id=vlan_id,
        )

        rollback_data: RollbackData = {
            "vlan_id": vlan_id,
            "previous_vlan_state": previous_vlan_state,
        }
        return result, rollback_data

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        previous_vlan_state = rollback_data.get("previous_vlan_state")
        if previous_vlan_state is None:
            return {
                "operation": "rollback_delete_vlan",
                "skipped": True,
                "reason": "VLAN did not exist before execution.",
            }

        return connector.create_vlan(
            device_id=self.device_id,
            vlan_id=rollback_data["vlan_id"],
            vlan_name=previous_vlan_state.get("name"),
        )


class SetAccessAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.SET_ACCESS

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        interface_name = self.require_param("interface_name", "interface", "port")
        vlan_id = int(self.require_param("vlan_id", "vlan"))

        before_state = connector.get_device_state(self.device_id)
        actual_interface_name, interface = resolve_interface_key(
            before_state.get("interfaces", {}),
            str(interface_name),
        )
        if interface is None or actual_interface_name is None:
            raise ActionExecutionError(
                "Interface not found before execution.",
                action_type=self.action_type.value,
                device_id=self.device_id,
                interface_name=interface_name,
                canonical_interface_name=normalize_interface_name(str(interface_name)),
            )

        rollback_data: RollbackData = {
            "interface_name": actual_interface_name,
            "previous_mode": interface.get("mode"),
            "previous_access_vlan": interface.get("access_vlan") or interface.get("vlan_id"),
            "previous_allowed_vlans": interface.get("allowed_vlans", []),
        }

        result = connector.set_access_vlan(
            device_id=self.device_id,
            interface_name=actual_interface_name,
            vlan_id=vlan_id,
        )

        return result, rollback_data

    def rollback_to_previous_state(
        self,
        connector: DeviceConnector,
        fallback_rollback_data: RollbackData,
    ) -> ActionResult:
        previous_state = self.get_previous_state()
        if previous_state:
            interface_name = normalize_interface_name(str(self.require_param("interface_name", "interface", "port")))

            # previous_state может приходить минимальным (например только vlan_id)
            # от external producer, без rollback commands.
            if "commands" in previous_state:
                return connector.apply_previous_state(
                    device_id=self.device_id,
                    previous_state=previous_state,
                )

            previous_mode = previous_state.get("mode")
            if previous_mode == "TRUNK":
                return connector.restore_interface_state(
                    device_id=self.device_id,
                    interface_name=interface_name,
                    interface_state={
                        "mode": "TRUNK",
                        "access_vlan": None,
                        "allowed_vlans": previous_state.get("allowed_vlans", []),
                    },
                )

            prev_vlan = previous_state.get("vlan_id") or previous_state.get("access_vlan")
            if prev_vlan is not None:
                return connector.set_access_vlan(
                    device_id=self.device_id,
                    interface_name=interface_name,
                    vlan_id=int(prev_vlan),
                )

        return self.rollback_without_previous_state(
            connector=connector,
            rollback_data=fallback_rollback_data,
        )

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        return connector.restore_interface_state(
            device_id=self.device_id,
            interface_name=rollback_data["interface_name"],
            interface_state={
                "mode": rollback_data.get("previous_mode"),
                "access_vlan": rollback_data.get("previous_access_vlan"),
                "allowed_vlans": rollback_data.get("previous_allowed_vlans", []),
            },
        )


class SwitchVlanAction(SetAccessAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.SWITCH_VLAN

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        # Новый контракт использует target_vlan_id, старые демо — vlan_id.
        if "vlan_id" not in self.params and "target_vlan_id" in self.params:
            self.params["vlan_id"] = self.params["target_vlan_id"]
        return super().execute(connector)


class SetTrunkAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.SET_TRUNK

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        interface_name = self.require_param("interface_name", "interface", "port")
        allowed_vlans = self.params.get("allowed_vlans")
        if allowed_vlans is None:
            # Backward compatibility для старого демо-формата.
            allowed_vlans = [self.require_param("vlan_id", "vlan")]
        if not isinstance(allowed_vlans, list) or not allowed_vlans:
            raise ActionExecutionError(
                "allowed_vlans must be a non-empty list.",
                action_type=self.action_type.value,
                device_id=self.device_id,
                interface_name=interface_name,
            )
        allowed_vlans = [int(vlan_id) for vlan_id in allowed_vlans]

        before_state = connector.get_device_state(self.device_id)
        actual_interface_name, interface = resolve_interface_key(
            before_state.get("interfaces", {}),
            str(interface_name),
        )
        if interface is None or actual_interface_name is None:
            raise ActionExecutionError(
                "Interface not found before execution.",
                action_type=self.action_type.value,
                device_id=self.device_id,
                interface_name=interface_name,
                canonical_interface_name=normalize_interface_name(str(interface_name)),
            )

        rollback_data: RollbackData = {
            "interface_name": actual_interface_name,
            "previous_mode": interface.get("mode"),
            "previous_access_vlan": interface.get("access_vlan") or interface.get("vlan_id"),
            "previous_allowed_vlans": interface.get("allowed_vlans", []),
        }

        result = connector.set_trunk_vlan(
            device_id=self.device_id,
            interface_name=actual_interface_name,
            allowed_vlans=allowed_vlans,
        )

        return result, rollback_data

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        return connector.restore_interface_state(
            device_id=self.device_id,
            interface_name=rollback_data["interface_name"],
            interface_state={
                "mode": rollback_data.get("previous_mode"),
                "access_vlan": rollback_data.get("previous_access_vlan"),
                "allowed_vlans": rollback_data.get("previous_allowed_vlans", []),
            },
        )


class EditTrunkAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.EDIT_TRUNK

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        interface_name = str(self.require_param("interface_name", "interface", "port"))
        allowed_vlans = self._get_allowed_vlans()
        previous_allowed_vlans = self._get_previous_allowed_vlans(connector, interface_name)
        operation = self._get_requested_operation() or self._infer_operation(
            previous_allowed_vlans=previous_allowed_vlans,
            target_allowed_vlans=allowed_vlans,
        )

        before_state = connector.get_device_state(self.device_id)
        actual_interface_name, interface = resolve_interface_key(
            before_state.get("interfaces", {}),
            str(interface_name),
        )
        if interface is None or actual_interface_name is None:
            actual_interface_name = normalize_interface_name(str(interface_name))
            interface = {}

        rollback_data: RollbackData = {
            "interface_name": actual_interface_name,
            "previous_mode": interface.get("mode", "TRUNK"),
            "previous_access_vlan": interface.get("access_vlan") or interface.get("vlan_id"),
            "previous_allowed_vlans": previous_allowed_vlans if previous_allowed_vlans is not None else [],
        }

        result = connector.edit_trunk(
            device_id=self.device_id,
            port=actual_interface_name,
            allowed_vlans=allowed_vlans,
            previous_allowed_vlans=previous_allowed_vlans,
            operation=operation,
        )

        rollback_data["applied_operation"] = result.get("edit_operation", operation)
        rollback_data["target_allowed_vlans"] = allowed_vlans
        return result, rollback_data

    def rollback_to_previous_state(
        self,
        connector: DeviceConnector,
        fallback_rollback_data: RollbackData,
    ) -> ActionResult:
        previous_state = self.get_previous_state()
        if previous_state:
            if "commands" in previous_state:
                return connector.apply_previous_state(
                    device_id=self.device_id,
                    previous_state=previous_state,
                )

            interface_name = normalize_interface_name(str(self.require_param("interface_name", "interface", "port")))
            previous_allowed_vlans = self._normalize_allowed_vlans(
                previous_state.get("allowed_vlans", [])
            )
            return connector.restore_interface_state(
                device_id=self.device_id,
                interface_name=interface_name,
                interface_state={
                    "mode": previous_state.get("mode", "TRUNK"),
                    "access_vlan": previous_state.get("access_vlan"),
                    "allowed_vlans": previous_allowed_vlans,
                },
            )

        return self.rollback_without_previous_state(
            connector=connector,
            rollback_data=fallback_rollback_data,
        )

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        return connector.restore_interface_state(
            device_id=self.device_id,
            interface_name=rollback_data["interface_name"],
            interface_state={
                "mode": rollback_data.get("previous_mode", "TRUNK"),
                "access_vlan": rollback_data.get("previous_access_vlan"),
                "allowed_vlans": rollback_data.get("previous_allowed_vlans", []),
            },
        )

    def _get_allowed_vlans(self) -> list[int]:
        allowed_vlans = self.params.get("allowed_vlans")
        if allowed_vlans is None:
            target_state = self.params.get("_target_state") or self.params.get("target_state") or {}
            if isinstance(target_state, dict):
                allowed_vlans = target_state.get("allowed_vlans")

        if allowed_vlans is None:
            raise ActionExecutionError(
                "allowed_vlans is required for EDIT_TRUNK.",
                action_type=self.action_type.value,
                device_id=self.device_id,
            )

        return self._normalize_allowed_vlans(allowed_vlans)

    def _get_previous_allowed_vlans(
        self,
        connector: DeviceConnector,
        interface_name: str,
    ) -> list[int] | None:
        previous_state = self.get_previous_state()
        if "allowed_vlans" in previous_state:
            return self._normalize_allowed_vlans(previous_state.get("allowed_vlans", []))

        before_state = connector.get_device_state(self.device_id)
        _, interface = resolve_interface_key(before_state.get("interfaces", {}), str(interface_name))
        if isinstance(interface, dict) and "allowed_vlans" in interface:
            return self._normalize_allowed_vlans(interface.get("allowed_vlans", []))

        return None

    def _get_requested_operation(self) -> str | None:
        value = (
            self.params.get("operation")
            or self.params.get("edit_operation")
            or self.params.get("mode")
        )
        if value is None:
            return None
        return str(value)

    def _infer_operation(
        self,
        *,
        previous_allowed_vlans: list[int] | None,
        target_allowed_vlans: list[int],
    ) -> str:
        if previous_allowed_vlans is None:
            return "replace"

        previous_set = set(previous_allowed_vlans)
        target_set = set(target_allowed_vlans)
        added_vlans = target_set - previous_set
        removed_vlans = previous_set - target_set

        if not added_vlans and not removed_vlans:
            return "noop"
        if added_vlans and not removed_vlans:
            return "add"
        if removed_vlans and not added_vlans:
            return "remove"
        return "replace"

    def _normalize_allowed_vlans(self, value: Any) -> list[int]:
        if not isinstance(value, list):
            raise ActionExecutionError(
                "allowed_vlans must be a list.",
                action_type=self.action_type.value,
                device_id=self.device_id,
            )
        return sorted({int(vlan_id) for vlan_id in value})


class CreateSubinterfaceAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.CREATE_SUBINTERFACE

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        parent_interface = normalize_interface_name(str(self.require_param("parent_interface", "parent", "interface_name", "interface")))
        vlan_id = int(self.require_param("vlan_id", "vlan"))
        ip_address = self.require_param("ip_address", "ip")

        before_state = connector.get_device_state(self.device_id)
        subinterface_name = f"{parent_interface}.{vlan_id}"
        previous_subinterface = before_state.get("subinterfaces", {}).get(subinterface_name)

        result = connector.create_subinterface(
            device_id=self.device_id,
            parent_interface=parent_interface,
            vlan_id=vlan_id,
            ip_address=ip_address,
        )

        rollback_data: RollbackData = {
            "parent_interface": parent_interface,
            "vlan_id": vlan_id,
            "ip_address": ip_address,
            "subinterface_name": subinterface_name,
            "existed_before": previous_subinterface is not None,
            "previous_subinterface": previous_subinterface,
        }
        return result, rollback_data

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        if rollback_data.get("existed_before"):
            previous_subinterface = rollback_data.get("previous_subinterface") or {}
            ip_address = previous_subinterface.get("ip_address")
            if ip_address:
                return connector.create_subinterface(
                    device_id=self.device_id,
                    parent_interface=rollback_data["parent_interface"],
                    vlan_id=rollback_data["vlan_id"],
                    ip_address=ip_address,
                )
            return {
                "operation": "rollback_create_subinterface",
                "skipped": True,
                "reason": "Subinterface existed before execution and no ip_address was captured.",
            }

        return connector.delete_subinterface(
            device_id=self.device_id,
            parent_interface=rollback_data["parent_interface"],
            vlan_id=rollback_data["vlan_id"],
        )


class DeleteSubinterfaceAction(BaseAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.DELETE_SUBINTERFACE

    def execute(self, connector: DeviceConnector) -> tuple[ActionResult, RollbackData]:
        parent_interface = normalize_interface_name(str(self.require_param("parent_interface", "parent", "interface_name", "interface")))
        vlan_id = int(self.require_param("vlan_id", "vlan"))

        before_state = connector.get_device_state(self.device_id)
        subinterface_name = f"{parent_interface}.{vlan_id}"
        previous_subinterface = before_state.get("subinterfaces", {}).get(subinterface_name)

        result = connector.delete_subinterface(
            device_id=self.device_id,
            parent_interface=parent_interface,
            vlan_id=vlan_id,
        )

        rollback_data: RollbackData = {
            "parent_interface": parent_interface,
            "vlan_id": vlan_id,
            "subinterface_name": subinterface_name,
            "previous_subinterface": previous_subinterface,
        }
        return result, rollback_data

    def rollback_without_previous_state(
        self,
        connector: DeviceConnector,
        rollback_data: RollbackData,
    ) -> ActionResult:
        previous_subinterface = rollback_data.get("previous_subinterface")
        if not previous_subinterface:
            return {
                "operation": "rollback_delete_subinterface",
                "skipped": True,
                "reason": "Subinterface did not exist before execution or state was unavailable.",
            }

        ip_address = previous_subinterface.get("ip_address")
        if not ip_address:
            return {
                "operation": "rollback_delete_subinterface",
                "skipped": True,
                "reason": "Previous subinterface state has no ip_address.",
            }

        return connector.create_subinterface(
            device_id=self.device_id,
            parent_interface=rollback_data["parent_interface"],
            vlan_id=rollback_data["vlan_id"],
            ip_address=ip_address,
        )


# -------------------------------------------------------------------------
# Совместимость со старыми внутренними именами
# -------------------------------------------------------------------------


class CreateVlanAction(AddVlanAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.CREATE_VLAN


class AssignAccessVlanAction(SetAccessAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.ASSIGN_ACCESS_VLAN


class AllowVlanOnTrunkAction(SetTrunkAction):
    @property
    def action_type(self) -> ActionType:
        return ActionType.ALLOW_VLAN_ON_TRUNK


def build_action(action_type: str, device_id: str, params: ActionParams) -> BaseAction:
    """
    Фабрика доменных действий.
    """
    try:
        action_enum = ActionType(action_type)
    except ValueError as exc:
        raise ActionExecutionError(
            f"Unsupported action type: {action_type}",
            action_type=action_type,
            device_id=device_id,
        ) from exc

    mapping: dict[ActionType, type[BaseAction]] = {
        # Внешний контракт
        ActionType.ADD_VLAN: AddVlanAction,
        ActionType.SWITCH_VLAN: SwitchVlanAction,
        ActionType.DELETE_VLAN: DeleteVlanAction,
        ActionType.SET_ACCESS: SetAccessAction,
        ActionType.SET_TRUNK: SetTrunkAction,
        ActionType.EDIT_TRUNK: EditTrunkAction,
        ActionType.CREATE_SUBINTERFACE: CreateSubinterfaceAction,
        ActionType.DELETE_SUBINTERFACE: DeleteSubinterfaceAction,

        # Старые внутренние имена
        ActionType.CREATE_VLAN: CreateVlanAction,
        ActionType.ASSIGN_ACCESS_VLAN: AssignAccessVlanAction,
        ActionType.ALLOW_VLAN_ON_TRUNK: AllowVlanOnTrunkAction,
    }

    action_class = mapping.get(action_enum)
    if action_class is None:
        raise ActionExecutionError(
            f"Action type is not implemented yet: {action_type}",
            action_type=action_type,
            device_id=device_id,
        )

    return action_class(device_id=device_id, params=params)
