from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import settings
from app.enums import ConnectorType
from app.integrations.device_connector import DeviceConnector
from app.integrations.fake_connector import FakeDeviceConnector
from app.integrations.dry_run_cisco_connector import DryRunCiscoConnector
from app.integrations.ssh_connector import SSHDeviceConnector


def build_device_connector(db: Session | None = None) -> DeviceConnector:
    if settings.connector_type == ConnectorType.FAKE:
        return FakeDeviceConnector()

    if settings.connector_type == ConnectorType.NETMIKO:
        return SSHDeviceConnector(db=db)

    if settings.connector_type == ConnectorType.DRY_RUN_CISCO:
        return DryRunCiscoConnector()

    raise ValueError(f"Unsupported connector type: {settings.connector_type}")