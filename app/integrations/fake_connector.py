from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.exceptions import DeviceCommandError
from app.integrations.device_connector import ConnectorResult, DeviceConnector, DeviceState
from app.utils.interface_names import normalize_interface_name, resolve_interface_key


class FakeDeviceConnector(DeviceConnector):
    """
    Локальный эмулятор сетевого устройства.
    """

    _devices: dict[str, DeviceState] = {}

    def _ensure_device_exists(self, device_id: str) -> None:
        if device_id not in self._devices:
            self._devices[device_id] = {
                "vlans": {
                    10: {"name": "users-10"},
                },
                "interfaces": {
                    "Gi0/10": {
                        "mode": "ACCESS",
                        "access_vlan": 10,
                        "allowed_vlans": [],
                        "acl_in": None,
                        "acl_out": None,
                    },
                    "Gi0/24": {
                        "mode": "TRUNK",
                        "access_vlan": None,
                        "allowed_vlans": [10],
                        "acl_in": None,
                        "acl_out": None,
                    },
                },
                "subinterfaces": {},
            }

    def _get_device(self, device_id: str) -> DeviceState:
        self._ensure_device_exists(device_id)
        return self._devices[device_id]

    def _resolve_interface_name(self, device_id: str, interface_name: str) -> str:
        device = self._get_device(device_id)
        actual_name, _ = resolve_interface_key(device["interfaces"], interface_name)
        if actual_name is None:
            raise DeviceCommandError(
                "Interface not found.",
                device_id=device_id,
                interface_name=interface_name,
                canonical_interface_name=normalize_interface_name(interface_name),
            )
        return actual_name

    def _get_interface(self, device_id: str, interface_name: str) -> dict[str, Any]:
        device = self._get_device(device_id)
        actual_name = self._resolve_interface_name(device_id, interface_name)
        return device["interfaces"][actual_name]

    def get_device_state(self, device_id: str) -> DeviceState:
        return deepcopy(self._get_device(device_id))

    def apply_previous_state(
        self,
        device_id: str,
        previous_state: DeviceState,
    ) -> ConnectorResult:
        self._devices[device_id] = deepcopy(previous_state)
        return {
            "operation": "apply_previous_state",
            "device_id": device_id,
            "restored": True,
        }

    def create_vlan(
        self,
        device_id: str,
        vlan_id: int,
        vlan_name: str | None = None,
    ) -> ConnectorResult:
        device = self._get_device(device_id)

        if vlan_id == 999:
            raise DeviceCommandError(
                "Simulated failure while creating VLAN.",
                device_id=device_id,
                vlan_id=vlan_id,
            )

        created = vlan_id not in device["vlans"]
        device["vlans"][vlan_id] = {
            "name": vlan_name or f"VLAN-{vlan_id}",
        }

        return {
            "operation": "create_vlan",
            "device_id": device_id,
            "vlan_id": vlan_id,
            "created": created,
        }

    def delete_vlan(
        self,
        device_id: str,
        vlan_id: int,
    ) -> ConnectorResult:
        device = self._get_device(device_id)

        existed = vlan_id in device["vlans"]
        if existed:
            del device["vlans"][vlan_id]

        for interface in device["interfaces"].values():
            if interface.get("access_vlan") == vlan_id:
                interface["access_vlan"] = None

            allowed_vlans = set(interface.get("allowed_vlans", []))
            if vlan_id in allowed_vlans:
                allowed_vlans.remove(vlan_id)
                interface["allowed_vlans"] = sorted(allowed_vlans)

        return {
            "operation": "delete_vlan",
            "device_id": device_id,
            "vlan_id": vlan_id,
            "deleted": existed,
        }

    def set_access_vlan(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        actual_name = self._resolve_interface_name(device_id, interface_name)
        interface = device["interfaces"][actual_name]

        if vlan_id not in device["vlans"]:
            raise DeviceCommandError(
                "VLAN does not exist.",
                device_id=device_id,
                interface_name=interface_name,
                vlan_id=vlan_id,
            )

        previous_mode = interface.get("mode")
        previous_vlan = interface.get("access_vlan")

        interface["mode"] = "ACCESS"
        interface["access_vlan"] = vlan_id
        interface["allowed_vlans"] = []

        return {
            "operation": "set_access_vlan",
            "device_id": device_id,
            "interface_name": actual_name,
            "previous_mode": previous_mode,
            "previous_vlan": previous_vlan,
            "new_vlan": vlan_id,
        }

    def set_trunk_vlan(
        self,
        device_id: str,
        interface_name: str,
        allowed_vlans: list[int],
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        actual_name = self._resolve_interface_name(device_id, interface_name)
        interface = device["interfaces"][actual_name]

        normalized_vlans = sorted({int(vlan_id) for vlan_id in allowed_vlans})
        missing_vlans = [vlan_id for vlan_id in normalized_vlans if vlan_id not in device["vlans"]]
        if missing_vlans:
            raise DeviceCommandError(
                "One or more VLANs do not exist.",
                device_id=device_id,
                interface_name=interface_name,
                missing_vlans=missing_vlans,
            )

        previous_mode = interface.get("mode")
        previous_allowed_vlans = list(interface.get("allowed_vlans", []))

        interface["mode"] = "TRUNK"
        interface["access_vlan"] = None
        interface["allowed_vlans"] = normalized_vlans

        return {
            "operation": "set_trunk_vlan",
            "device_id": device_id,
            "interface_name": actual_name,
            "previous_mode": previous_mode,
            "previous_allowed_vlans": previous_allowed_vlans,
            "allowed_vlans": normalized_vlans,
        }

    def edit_trunk(
        self,
        device_id: str,
        port: str,
        allowed_vlans: list[int],
        previous_allowed_vlans: list[int] | None = None,
        operation: str | None = None,
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        actual_name = self._resolve_interface_name(device_id, port)
        interface = device["interfaces"][actual_name]

        target_vlans = sorted({int(vlan_id) for vlan_id in allowed_vlans})
        current_vlans = sorted({
            int(vlan_id)
            for vlan_id in (
                previous_allowed_vlans
                if previous_allowed_vlans is not None
                else interface.get("allowed_vlans", [])
            )
        })

        operation_name = self._infer_trunk_edit_operation(
            current_vlans=current_vlans,
            target_vlans=target_vlans,
            operation=operation,
        )
        added_vlans = sorted(set(target_vlans) - set(current_vlans))
        removed_vlans = sorted(set(current_vlans) - set(target_vlans))

        if operation_name == "noop":
            return {
                "operation": "edit_trunk",
                "edit_operation": "noop",
                "device_id": device_id,
                "interface_name": actual_name,
                "allowed_vlans": current_vlans,
                "skipped": True,
                "reason": "Trunk allowed VLAN list is already up to date.",
            }

        # Fake-коннектор хранит состояние в памяти. Для удобства тестов
        # добавляем отсутствующие VLAN-записи как stub, чтобы EDIT_TRUNK мог
        # применяться изолированно от ADD_VLAN.
        for vlan_id in target_vlans:
            device["vlans"].setdefault(vlan_id, {"name": f"VLAN-{vlan_id}"})

        previous_mode = interface.get("mode")
        previous_allowed_vlans = list(interface.get("allowed_vlans", []))

        interface["mode"] = "TRUNK"
        interface["access_vlan"] = None
        interface["allowed_vlans"] = target_vlans

        return {
            "operation": "edit_trunk",
            "edit_operation": operation_name,
            "device_id": device_id,
            "interface_name": actual_name,
            "previous_mode": previous_mode,
            "previous_allowed_vlans": previous_allowed_vlans,
            "allowed_vlans": target_vlans,
            "added_vlans": added_vlans,
            "removed_vlans": removed_vlans,
        }

    def _infer_trunk_edit_operation(
        self,
        *,
        current_vlans: list[int],
        target_vlans: list[int],
        operation: str | None,
    ) -> str:
        if operation is not None:
            normalized = operation.strip().lower().replace("_", "-")
            aliases = {
                "add": "add",
                "remove": "remove",
                "replace": "replace",
                "set": "replace",
                "full-replace": "replace",
                "full_replace": "replace",
                "noop": "noop",
            }
            operation_name = aliases.get(normalized)
            if operation_name is None:
                raise DeviceCommandError(
                    "Unsupported trunk edit operation.",
                    operation=operation,
                )
            return operation_name

        current_set = set(current_vlans)
        target_set = set(target_vlans)
        added_vlans = target_set - current_set
        removed_vlans = current_set - target_set

        if not added_vlans and not removed_vlans:
            return "noop"
        if added_vlans and not removed_vlans:
            return "add"
        if removed_vlans and not added_vlans:
            return "remove"
        return "replace"

    def restore_interface_state(
        self,
        device_id: str,
        interface_name: str,
        interface_state: dict[str, Any],
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        actual_name = self._resolve_interface_name(device_id, interface_name)

        device["interfaces"][actual_name] = deepcopy(interface_state)

        return {
            "operation": "restore_interface_state",
            "device_id": device_id,
            "interface_name": actual_name,
            "restored": True,
        }

    def create_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
        ip_address: str,
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        subinterface_name = f"{parent_interface}.{int(vlan_id)}"
        existed = subinterface_name in device["subinterfaces"]

        device["subinterfaces"][subinterface_name] = {
            "parent_interface": parent_interface,
            "vlan_id": int(vlan_id),
            "ip_address": ip_address,
            "admin_status": "UP",
        }

        return {
            "operation": "create_subinterface",
            "device_id": device_id,
            "subinterface_name": subinterface_name,
            "parent_interface": parent_interface,
            "vlan_id": int(vlan_id),
            "ip_address": ip_address,
            "created": not existed,
        }

    def delete_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
    ) -> ConnectorResult:
        device = self._get_device(device_id)
        subinterface_name = f"{parent_interface}.{int(vlan_id)}"
        existed = subinterface_name in device["subinterfaces"]
        if existed:
            del device["subinterfaces"][subinterface_name]

        return {
            "operation": "delete_subinterface",
            "device_id": device_id,
            "subinterface_name": subinterface_name,
            "parent_interface": parent_interface,
            "vlan_id": int(vlan_id),
            "deleted": existed,
        }
