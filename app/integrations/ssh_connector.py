from __future__ import annotations

import re
from typing import Any
from contextlib import contextmanager
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

from app.config import settings
from app.exceptions import DeviceCommandError, DeviceConnectionError
from app.integrations.device_connector import ConnectorResult, DeviceConnector, DeviceState
from app.services.cisco_config_parser import parse_cisco_running_config


class SSHDeviceConnector(DeviceConnector):
    """
    Реальный connector для Cisco IOS через SSH/Netmiko.

    Реализует тот же интерфейс, что FakeDeviceConnector, но вместо изменения
    in-memory dict отправляет CLI-команды на устройство.
    """

    def __init__(
        self,
        db: Session | None = None,
        username: str | None = None,
        password: str | None = None,
        secret: str | None = None,
        device_type: str | None = None,
    ) -> None:
        self.db = db
        self.username = username or settings.ssh_default_username
        self.password = password or settings.ssh_default_password
        self.secret = secret or settings.ssh_enable_secret
        self.device_type = device_type or settings.ssh_device_type

        if not self.username:
            raise DeviceConnectionError("SSH username is not configured.")

        if not self.password:
            raise DeviceConnectionError("SSH password is not configured.")

    # ---------------------------------------------------------------------
    # device_id -> network_device.mgmt_ip
    # ---------------------------------------------------------------------

    def _resolve_host(self, device_id: str) -> str:
        """
        Разрешает device_id во внешний адрес управления устройством.

        Основной режим:
        - device_id является UUID из Network DB;
        - mgmt_ip берётся из общей PostgreSQL-таблицы network_device.

        Fallback:
        - если db не передана, device_id используется как host/IP.
          Это удобно для изолированного SSH smoke-test.
        """
        if self.db is None:
            return device_id

        try:
            mgmt_ip = self.db.execute(
                text(
                    """
                    SELECT mgmt_ip
                    FROM network_device
                    WHERE CAST(id AS TEXT) = :device_id
                      AND status = 'ACTIVE'
                    """
                ),
                {"device_id": device_id},
            ).scalar_one_or_none()

        except SQLAlchemyError as exc:
            raise DeviceConnectionError(
                "Failed to resolve device mgmt_ip from network_device.",
                device_id=device_id,
            ) from exc

        if not mgmt_ip:
            raise DeviceConnectionError(
                "Active device was not found in network_device or mgmt_ip is empty.",
                device_id=device_id,
            )

        return str(mgmt_ip)

    def _connection_params(self, device_id: str) -> dict[str, Any]:
        host = self._resolve_host(device_id)
        params: dict[str, Any] = {
            "device_type": self.device_type,
            "host": host,
            "username": self.username,
            "password": self.password,
            "secret": self.secret,
            "timeout": settings.ssh_connect_timeout_seconds,
            "global_delay_factor": settings.ssh_global_delay_factor,
            "fast_cli": settings.ssh_fast_cli,
        }
        if settings.ssh_conn_timeout_seconds is not None:
            params["conn_timeout"] = settings.ssh_conn_timeout_seconds
        if settings.ssh_auth_timeout_seconds is not None:
            params["auth_timeout"] = settings.ssh_auth_timeout_seconds
        if settings.ssh_banner_timeout_seconds is not None:
            params["banner_timeout"] = settings.ssh_banner_timeout_seconds
        if settings.ssh_read_timeout_seconds is not None:
            params["read_timeout_override"] = settings.ssh_read_timeout_seconds
        return params

    def _host_for_error(self, device_id: str) -> str | None:
        try:
            return self._resolve_host(device_id)
        except Exception:
            return None

    def _ensure_enable_mode(self, connection: Any, *, device_id: str, operation: str) -> None:
        if not self.secret:
            return

        try:
            if connection.check_enable_mode():
                return
            connection.enable()
        except Exception as exc:
            raise DeviceConnectionError(
                "ENABLE_FAILED: failed to enter privileged exec mode.",
                device_id=device_id,
                host=self._host_for_error(device_id),
                operation=operation,
            ) from exc

    @contextmanager
    def _open_connection(self, *, device_id: str, operation: str):
        try:
            with ConnectHandler(**self._connection_params(device_id)) as connection:
                self._ensure_enable_mode(
                    connection,
                    device_id=device_id,
                    operation=operation,
                )
                yield connection

        except NetmikoAuthenticationException as exc:
            raise DeviceConnectionError(
                "SSH authentication failed.",
                device_id=device_id,
                host=self._host_for_error(device_id),
            ) from exc

        except NetmikoTimeoutException as exc:
            raise DeviceConnectionError(
                "SSH connection timed out.",
                device_id=device_id,
                host=self._host_for_error(device_id),
            ) from exc

    def _send_config(
        self,
        device_id: str,
        commands: list[str],
        operation: str,
    ) -> ConnectorResult:
        if not commands:
            raise DeviceCommandError(
                "No commands generated for operation.",
                device_id=device_id,
                operation=operation,
            )

        try:
            with self._open_connection(device_id=device_id, operation=operation) as connection:
                output = connection.send_config_set(commands)

                save_output = None
                if settings.ssh_save_config:
                    save_output = connection.save_config()

                return {
                    "operation": operation,
                    "device_id": device_id,
                    "host": self._host_for_error(device_id),
                    "commands": commands,
                    "output": output,
                    "save_output": save_output,
                }

        except Exception as exc:
            raise DeviceCommandError(
                "SSH command execution failed.",
                device_id=device_id,
                host=self._host_for_error(device_id),
                operation=operation,
                commands=commands,
                reason=str(exc),
            ) from exc

    def _send_show(
        self,
        device_id: str,
        command: str,
    ) -> str:
        try:
            with self._open_connection(device_id=device_id, operation="show") as connection:
                return connection.send_command(command)

        except Exception as exc:
            raise DeviceCommandError(
                "SSH show command failed.",
                device_id=device_id,
                host=self._host_for_error(device_id),
                command=command,
                reason=str(exc),
            ) from exc

    # ---------------------------------------------------------------------
    # State / checkpoint
    # ---------------------------------------------------------------------

    def get_device_state(self, device_id: str) -> DeviceState:
        """
        Для реального устройства checkpoint делаем через show running-config.

        Это не такой структурированный state, как FakeDeviceConnector, но для
        rollback через previous_state/config restore достаточно.
        """
        running_config = self._send_show(device_id, "show running-config")
        parsed = parse_cisco_running_config(running_config)

        return {
            "device_id": device_id,
            "host": self._host_for_error(device_id),
            "device_type": self.device_type,
            "running_config": running_config,
            "vlans": {
                vlan_id: {"name": vlan.name}
                for vlan_id, vlan in parsed.vlans.items()
            },
            "interfaces": {
                name: {
                    "mode": interface.mode,
                    "access_vlan": interface.access_vlan_id,
                    "native_vlan": interface.native_vlan_id,
                    "allowed_vlans": interface.allowed_vlans,
                    "ip_address": interface.ip_address,
                    "admin_status": interface.admin_status,
                }
                for name, interface in parsed.root_interfaces.items()
            },
            "subinterfaces": {
                name: {
                    "parent_interface": interface.parent_name,
                    "vlan_id": interface.dot1q_vlan_id,
                    "ip_address": interface.ip_address,
                    "admin_status": interface.admin_status,
                }
                for name, interface in parsed.subinterfaces.items()
            },
        }

    def apply_previous_state(
        self,
        device_id: str,
        previous_state: DeviceState,
    ) -> ConnectorResult:
        """
        Rollback через previous_state.

        Поддерживает два варианта:
        1. previous_state["commands"] — список rollback-команд.
        2. previous_state["running_config"] — пока фиксируем как unsupported для
           полного restore, потому что безопасный replace-конфиг через IOS зависит
           от стенда и способа доставки файла.
        """
        commands = previous_state.get("commands")

        if isinstance(commands, list) and commands:
            return self._send_config(
                device_id=device_id,
                commands=[str(command) for command in commands],
                operation="apply_previous_state_commands",
            )

        if previous_state.get("running_config"):
            raise DeviceCommandError(
                "Rollback from raw running_config is not implemented for SSHDeviceConnector. "
                "Provide previous_state.commands instead.",
                device_id=device_id,
            )

        return {
            "operation": "apply_previous_state",
            "device_id": device_id,
            "skipped": True,
            "reason": "previous_state is empty.",
        }

    # ---------------------------------------------------------------------
    # VLAN actions
    # ---------------------------------------------------------------------

    def create_vlan(
        self,
        device_id: str,
        vlan_id: int,
        vlan_name: str | None = None,
    ) -> ConnectorResult:
        commands = [f"vlan {vlan_id}"]

        if vlan_name:
            commands.append(f"name {self._sanitize_vlan_name(vlan_name)}")

        return self._send_config(
            device_id=device_id,
            commands=commands,
            operation="create_vlan",
        )

    def delete_vlan(
        self,
        device_id: str,
        vlan_id: int,
    ) -> ConnectorResult:
        return self._send_config(
            device_id=device_id,
            commands=[f"no vlan {vlan_id}"],
            operation="delete_vlan",
        )

    # ---------------------------------------------------------------------
    # Interface / VLAN actions
    # ---------------------------------------------------------------------

    def set_access_vlan(
        self,
        device_id: str,
        interface_name: str,
        vlan_id: int,
    ) -> ConnectorResult:
        commands = [
            f"interface {self._sanitize_interface_name(interface_name)}",
            "switchport mode access",
            f"switchport access vlan {vlan_id}",
            "no shutdown",
        ]

        return self._send_config(
            device_id=device_id,
            commands=commands,
            operation="set_access_vlan",
        )

    def set_trunk_vlan(
        self,
        device_id: str,
        interface_name: str,
        allowed_vlans: list[int],
    ) -> ConnectorResult:
        vlan_list = self._format_vlan_list(allowed_vlans)
        commands = [
            f"interface {self._sanitize_interface_name(interface_name)}",
            "switchport mode trunk",
            f"switchport trunk allowed vlan {vlan_list}",
            "no shutdown",
        ]

        return self._send_config(
            device_id=device_id,
            commands=commands,
            operation="set_trunk_vlan",
        )

    def edit_trunk(
        self,
        device_id: str,
        port: str,
        allowed_vlans: list[int],
        previous_allowed_vlans: list[int] | None = None,
        operation: str | None = None,
    ) -> ConnectorResult:
        target_vlans = sorted({int(vlan_id) for vlan_id in allowed_vlans})
        previous_vlans = (
            sorted({int(vlan_id) for vlan_id in previous_allowed_vlans})
            if previous_allowed_vlans is not None
            else None
        )
        operation_name = self._infer_trunk_edit_operation(
            previous_vlans=previous_vlans,
            target_vlans=target_vlans,
            operation=operation,
        )

        command_vlans: list[int] = []
        if operation_name == "add":
            # По внешнему контракту allowed_vlans — целевой список. Для Cisco IOS
            # add идемпотентен для уже разрешённых VLAN, поэтому отправляем
            # полный целевой список, как в контрактном примере.
            command_vlans = target_vlans
            if previous_vlans is not None and not (set(target_vlans) - set(previous_vlans)):
                operation_name = "noop"
        elif operation_name == "remove":
            command_vlans = (
                sorted(set(previous_vlans) - set(target_vlans))
                if previous_vlans is not None
                else target_vlans
            )
            if not command_vlans:
                operation_name = "noop"
        elif operation_name == "replace":
            command_vlans = target_vlans

        if operation_name == "noop":
            return {
                "operation": "edit_trunk",
                "edit_operation": "noop",
                "device_id": device_id,
                "host": self._host_for_error(device_id),
                "interface_name": port,
                "allowed_vlans": target_vlans,
                "skipped": True,
                "reason": "Trunk allowed VLAN list is already up to date.",
            }

        commands = [f"interface {self._sanitize_interface_name(port)}"]
        if operation_name == "add":
            commands.append(f"switchport trunk allowed vlan add {self._format_vlan_list(command_vlans)}")
        elif operation_name == "remove":
            commands.append(f"switchport trunk allowed vlan remove {self._format_vlan_list(command_vlans)}")
        else:
            if command_vlans:
                commands.append(f"switchport trunk allowed vlan {self._format_vlan_list(command_vlans)}")
            else:
                commands.append("switchport trunk allowed vlan none")

        result = self._send_config(
            device_id=device_id,
            commands=commands,
            operation="edit_trunk",
        )
        result["edit_operation"] = operation_name
        result["interface_name"] = port
        result["allowed_vlans"] = target_vlans
        result["command_vlans"] = command_vlans
        return result

    def _infer_trunk_edit_operation(
        self,
        *,
        previous_vlans: list[int] | None,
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
                "noop": "noop",
            }
            operation_name = aliases.get(normalized)
            if operation_name is None:
                raise DeviceCommandError(
                    "Unsupported trunk edit operation.",
                    operation=operation,
                )
            return operation_name

        if previous_vlans is None:
            return "replace"

        previous_set = set(previous_vlans)
        target_set = set(target_vlans)
        added_vlans = target_set - previous_set
        removed_vlans = previous_set - target_set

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
        """
        Fallback rollback без previous_state.commands.

        Для реального Cisco IOS безопаснее использовать previous_state.commands.
        Но этот метод нужен для совместимости с BaseAction rollback.
        """
        mode = interface_state.get("mode")
        access_vlan = interface_state.get("access_vlan")
        allowed_vlans = interface_state.get("allowed_vlans", [])

        commands = [f"interface {self._sanitize_interface_name(interface_name)}"]

        if mode == "ACCESS":
            commands.append("switchport mode access")
            if access_vlan is not None:
                commands.append(f"switchport access vlan {access_vlan}")
            else:
                commands.append("no switchport access vlan")

        elif mode == "TRUNK":
            commands.append("switchport mode trunk")
            commands.append("switchport trunk allowed vlan none")
            if allowed_vlans:
                vlan_list = self._format_vlan_list(allowed_vlans)
                commands.append(f"switchport trunk allowed vlan add {vlan_list}")

        else:
            raise DeviceCommandError(
                "Cannot restore interface state: unsupported or missing interface mode.",
                device_id=device_id,
                interface_name=interface_name,
                interface_state=interface_state,
            )

        return self._send_config(
            device_id=device_id,
            commands=commands,
            operation="restore_interface_state",
        )

    # ---------------------------------------------------------------------
    # L3 subinterfaces
    # ---------------------------------------------------------------------

    def create_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
        ip_address: str,
    ) -> ConnectorResult:
        subinterface_name = f"{self._sanitize_interface_name(parent_interface)}.{int(vlan_id)}"
        commands = [
            f"interface {subinterface_name}",
            f"encapsulation dot1Q {int(vlan_id)}",
            f"ip address {self._format_cisco_ip_address(ip_address)}",
            "ip flow monitor MONITOR input",
            "ip flow monitor MONITOR output",
            "no shutdown",
        ]

        return self._send_config(
            device_id=device_id,
            commands=commands,
            operation="create_subinterface",
        )

    def delete_subinterface(
        self,
        device_id: str,
        parent_interface: str,
        vlan_id: int,
    ) -> ConnectorResult:
        subinterface_name = f"{self._sanitize_interface_name(parent_interface)}.{int(vlan_id)}"
        return self._send_config(
            device_id=device_id,
            commands=[f"no interface {subinterface_name}"],
            operation="delete_subinterface",
        )

    # ---------------------------------------------------------------------
    # Validation / formatting helpers
    # ---------------------------------------------------------------------


    def _format_cisco_ip_address(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise DeviceCommandError("IP address must not be empty.")

        # Контракт отдаёт CIDR: 192.168.30.1/24. Cisco IOS ждёт: 192.168.30.1 255.255.255.0.
        if "/" in value:
            import ipaddress

            try:
                interface = ipaddress.ip_interface(value)
            except ValueError as exc:
                raise DeviceCommandError(
                    "Invalid subinterface IP address.",
                    ip_address=value,
                ) from exc
            return f"{interface.ip} {interface.network.netmask}"

        parts = value.split()
        if len(parts) == 2:
            return value

        raise DeviceCommandError(
            "IP address must be CIDR or '<ip> <netmask>'.",
            ip_address=value,
        )

    def _sanitize_vlan_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise DeviceCommandError("VLAN name must not be empty.")

        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", value):
            raise DeviceCommandError(
                "Invalid VLAN name.",
                vlan_name=value,
            )

        return value

    def _sanitize_interface_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise DeviceCommandError("Interface name must not be empty.")

        if not re.fullmatch(r"[A-Za-z]+[A-Za-z]*[0-9/.:_-]+", value):
            raise DeviceCommandError(
                "Invalid interface name.",
                interface_name=value,
            )

        return value

    def _sanitize_acl_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise DeviceCommandError("ACL name must not be empty.")

        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value):
            raise DeviceCommandError(
                "Invalid ACL name.",
                acl_name=value,
            )

        return value

    def _sanitize_acl_direction(self, value: str) -> str:
        value = value.strip().lower()
        if value not in {"in", "out"}:
            raise DeviceCommandError(
                "ACL direction must be 'in' or 'out'.",
                direction=value,
            )
        return value

    def _format_vlan_list(self, values: list[Any]) -> str:
        vlans = [int(value) for value in values]
        return ",".join(str(vlan) for vlan in sorted(set(vlans)))
