from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

DeviceState = dict[str, Any]
ConnectorResult = dict[str, Any]


class DeviceConnector(ABC):
    """
    Абстракция взаимодействия с сетевым устройством.
    """

    @abstractmethod
    def get_device_state(self, device_id: str) -> DeviceState:
        raise NotImplementedError

    @abstractmethod
    def apply_previous_state(
        self,
        device_id: str,
        previous_state: DeviceState,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def create_vlan(
        self,
        device_id: str,
        vlan_id: int,
        vlan_name: str | None = None,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def delete_vlan(
        self,
        device_id: str,
        vlan_id: int,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def set_access_vlan(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def set_trunk_vlan(
        self,
        device_id: str,
        interface_name: str,
        allowed_vlans: list[int],
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def edit_trunk(
        self,
        device_id: str,
        port: str,
        allowed_vlans: list[int],
        previous_allowed_vlans: list[int] | None = None,
        operation: str | None = None,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def restore_interface_state(
        self,
        device_id: str,
        interface_name: str,
        interface_state: dict[str, Any],
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def create_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
        ip_address: str,
    ) -> ConnectorResult:
        raise NotImplementedError

    @abstractmethod
    def delete_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
    ) -> ConnectorResult:
        raise NotImplementedError

    # ---------------------------------------------------------------------
    # Backward-compatible старые методы
    # ---------------------------------------------------------------------

    def allow_vlan_on_trunk(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        return self.set_trunk_vlan(
            device_id=device_id,
            interface_name=interface_name,
            allowed_vlans=[vlan_id],
        )

    def remove_vlan_from_trunk(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        state = self.get_device_state(device_id)
        interface = state.get("interfaces", {}).get(interface_name, {})
        allowed_vlans = list(interface.get("allowed_vlans", []))

        if vlan_id in allowed_vlans:
            allowed_vlans.remove(vlan_id)

        return self.restore_interface_state(
            device_id=device_id,
            interface_name=interface_name,
            interface_state={
                **interface,
                "allowed_vlans": allowed_vlans,
            },
        )

    def assign_access_vlan(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        return self.set_access_vlan(
            device_id=device_id,
            interface_name=interface_name,
            vlan_id=vlan_id,
        )

    def clear_access_vlan(
        self,
        device_id: str,
        interface_name: str,
    ) -> ConnectorResult:
        state = self.get_device_state(device_id)
        interface = state.get("interfaces", {}).get(interface_name, {})

        return self.restore_interface_state(
            device_id=device_id,
            interface_name=interface_name,
            interface_state={
                **interface,
                "access_vlan": None,
            },
        )