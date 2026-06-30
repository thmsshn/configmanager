from __future__ import annotations

from app.integrations.ssh_connector import SSHDeviceConnector
from app.integrations.device_connector import ConnectorResult, DeviceState


class DryRunCiscoConnector(SSHDeviceConnector):
    """
    Dry-run connector: генерирует те же Cisco IOS команды, что SSHDeviceConnector,
    но не открывает SSH-сессию и ничего не применяет на устройстве.
    """

    def __init__(self) -> None:
        # Не вызываем SSHDeviceConnector.__init__(), чтобы не требовать credentials.
        self.db = None
        self.username = None
        self.password = None
        self.secret = None
        self.device_type = "cisco_ios"

    def _resolve_host(self, device_id: str) -> str:
        return f"dry-run:{device_id}"

    def _send_config(
        self,
        device_id: str,
        commands: list[str],
        operation: str,
    ) -> ConnectorResult:
        return {
            "operation": operation,
            "device_id": device_id,
            "host": self._resolve_host(device_id),
            "commands": commands,
            "dry_run": True,
            "applied": False,
        }

    def _send_show(self, device_id: str, command: str) -> str:
        return f"! dry-run output for {command} on {device_id}"

    def get_device_state(self, device_id: str) -> DeviceState:
        # Минимальное структурированное состояние для выполнения демо без SSH.
        return {
            "device_id": device_id,
            "host": self._resolve_host(device_id),
            "device_type": self.device_type,
            "vlans": {
                10: {"name": "users-10"},
                20: {"name": "users-20"},
                30: {"name": "users-30"},
                50: {"name": "servers-50"},
            },
            "interfaces": {
                "Gi0/10": {"mode": "ACCESS", "access_vlan": 10, "allowed_vlans": []},
                "Gi0/24": {"mode": "TRUNK", "access_vlan": None, "allowed_vlans": [10]},
            },
            "subinterfaces": {},
            "running_config": "! dry-run checkpoint",
        }
