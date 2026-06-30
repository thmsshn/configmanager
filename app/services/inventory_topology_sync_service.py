from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.device_connector import DeviceConnector, DeviceState
from app.services.cisco_config_parser import (
    ParsedCiscoConfig,
    ParsedInterface,
    ParsedVlan,
    parse_cisco_running_config,
)
from app.services.topology_sync_status_service import TopologySyncStatusService
from app.utils.interface_names import normalize_interface_name
from app.utils.logger import get_logger, log_event


@dataclass
class InventoryDevice:
    device_id: str
    mgmt_ip: str | None


@dataclass
class TopologySyncResult:
    total: int = 0
    synced: int = 0
    failed: int = 0
    warnings: list[str] = field(default_factory=list)


class InventoryTopologySyncService:
    """
    Full-sync инвентарной топологии из фактического Cisco running-config.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self.sync_status_service = TopologySyncStatusService(db)
        self.logger = get_logger(__name__)

    def run_full_sync(self, connector: DeviceConnector) -> TopologySyncResult:
        self.sync_status_service.insert_in_progress()
        result = TopologySyncResult()

        try:
            devices = self._load_inventory_devices()
            result.total = len(devices)

            for device in devices:
                if not device.mgmt_ip:
                    result.failed += 1
                    warning = f"Device {device.device_id} skipped: mgmt_ip is empty."
                    result.warnings.append(warning)
                    log_event(
                        self.logger,
                        "TOPOLOGY_SYNC_DEVICE_SKIPPED",
                        level=30,
                        message=warning,
                        device_id=device.device_id,
                    )
                    continue

                try:
                    self.sync_device(device_id=device.device_id, connector=connector)
                    self.db.commit()
                    result.synced += 1
                except Exception as exc:
                    self.db.rollback()
                    result.failed += 1
                    log_event(
                        self.logger,
                        "TOPOLOGY_SYNC_DEVICE_FAILED",
                        level=40,
                        message="Failed to synchronize device topology from running-config.",
                        device_id=device.device_id,
                        error=str(exc),
                    )

            self.sync_status_service.insert_finished(
                total=result.total,
                synced=result.synced,
                failed=result.failed,
            )
            return result

        except Exception:
            self.db.rollback()
            if result.total == 0:
                result.failed = max(result.failed, 1)
            self.sync_status_service.insert_finished(
                total=result.total,
                synced=result.synced,
                failed=result.failed,
            )
            raise

    def run_device_sync_with_status(
        self,
        *,
        device_id: str,
        connector: DeviceConnector,
    ) -> TopologySyncResult:
        self.sync_status_service.insert_in_progress()
        result = TopologySyncResult(total=1)
        try:
            self.sync_device(device_id=device_id, connector=connector)
            self.db.commit()
            result.synced = 1
        except Exception as exc:
            self.db.rollback()
            result.failed = 1
            log_event(
                self.logger,
                "TOPOLOGY_SYNC_DEVICE_FAILED",
                level=40,
                message="Failed to synchronize affected device topology from running-config.",
                device_id=device_id,
                error=str(exc),
            )
        self.sync_status_service.insert_finished(
            total=result.total,
            synced=result.synced,
            failed=result.failed,
        )
        return result

    def sync_device(self, *, device_id: str, connector: DeviceConnector) -> None:
        state = connector.get_device_state(device_id)
        parsed = self._state_to_parsed_config(state)
        if not parsed.interfaces and not parsed.vlans:
            raise ValueError("No topology records were parsed from device configuration.")
        self.apply_parsed_config(device_id=device_id, parsed=parsed)

    def apply_parsed_config(self, *, device_id: str, parsed: ParsedCiscoConfig) -> None:
        vlan_ids = parsed.all_vlan_ids()
        for vlan_id in sorted(vlan_ids):
            vlan = parsed.vlans.get(vlan_id) or ParsedVlan(vlan_id=vlan_id)
            self._upsert_vlan(vlan_id=vlan_id, vlan_name=vlan.name)
            self._upsert_device_vlan(device_id=device_id, vlan_id=vlan_id, vlan_name=vlan.name)

        interface_ids: dict[str, str] = {}

        for interface in parsed.root_interfaces.values():
            interface_ids[interface.name] = self._upsert_device_interface(
                device_id=device_id,
                interface=interface,
                parent_id=None,
            )

        for interface in parsed.subinterfaces.values():
            parent_name = interface.parent_name or interface.name.rsplit(".", 1)[0]
            parent_id = interface_ids.get(parent_name)
            if parent_id is None:
                parent_id = self._upsert_device_interface(
                    device_id=device_id,
                    interface=ParsedInterface(name=parent_name),
                    parent_id=None,
                )
                interface_ids[parent_name] = parent_id
            interface_ids[interface.name] = self._upsert_device_interface(
                device_id=device_id,
                interface=interface,
                parent_id=parent_id,
            )

        for interface in parsed.root_interfaces.values():
            interface_id = interface_ids[interface.name]
            self._sync_interface_vlan(interface_id=interface_id, interface=interface)

        for interface in parsed.subinterfaces.values():
            interface_id = interface_ids[interface.name]
            self._clear_switchport_state(interface_id=interface_id)

        # Важно: не удаляем device_interface, которых нет в текущем running-config.
        # На интерфейсы ссылаются link и endpoint_network_attachment через FK
        # с ON DELETE CASCADE; удаление и пересоздание интерфейса разрушает
        # администраторскую топологию и привязки конечных устройств.
        self._delete_stale_device_vlans(device_id=device_id, actual_vlan_ids=vlan_ids)
        self._delete_orphan_vlans()

    def _state_to_parsed_config(self, state: DeviceState) -> ParsedCiscoConfig:
        running_config = state.get("running_config")
        if isinstance(running_config, str) and running_config.strip():
            return parse_cisco_running_config(running_config)

        parsed = ParsedCiscoConfig()
        for raw_vlan_id, vlan_state in (state.get("vlans") or {}).items():
            vlan_id = int(raw_vlan_id)
            name = vlan_state.get("name") if isinstance(vlan_state, dict) else None
            parsed.vlans[vlan_id] = ParsedVlan(vlan_id=vlan_id, name=name)

        for raw_name, interface_state in (state.get("interfaces") or {}).items():
            if not isinstance(interface_state, dict):
                continue
            interface = ParsedInterface(
                name=normalize_interface_name(str(raw_name)),
                mode=str(interface_state.get("mode")).upper() if interface_state.get("mode") else None,
                access_vlan_id=_optional_int(interface_state.get("access_vlan") or interface_state.get("vlan_id")),
                allowed_vlans=sorted({int(item) for item in interface_state.get("allowed_vlans", [])}),
                ip_address=interface_state.get("ip_address"),
            )
            parsed.interfaces[interface.name] = interface

        for raw_name, subif_state in (state.get("subinterfaces") or {}).items():
            if not isinstance(subif_state, dict):
                continue
            name = normalize_interface_name(str(raw_name))
            parent_name = normalize_interface_name(name.rsplit(".", 1)[0]) if "." in name else None
            interface = ParsedInterface(
                name=name,
                parent_name=parent_name,
                dot1q_vlan_id=_optional_int(subif_state.get("vlan_id")) or _suffix_vlan(name),
                ip_address=subif_state.get("ip_address"),
            )
            parsed.interfaces[interface.name] = interface

        for vlan_id in parsed.all_vlan_ids():
            parsed.vlans.setdefault(vlan_id, ParsedVlan(vlan_id=vlan_id))
        return parsed

    def _load_inventory_devices(self) -> list[InventoryDevice]:
        rows = self.db.execute(
            text(
                """
                SELECT CAST(id AS TEXT) AS device_id,
                       NULLIF(TRIM(CAST(mgmt_ip AS TEXT)), '') AS mgmt_ip
                FROM network_device
                ORDER BY CAST(id AS TEXT)
                """
            )
        ).mappings().all()
        return [InventoryDevice(device_id=row["device_id"], mgmt_ip=row["mgmt_ip"]) for row in rows]

    def _upsert_vlan(self, *, vlan_id: int, vlan_name: str | None) -> None:
        self.db.execute(
            text(
                """
                INSERT INTO vlan (vlan_id, name, admin_status, oper_status)
                VALUES (:vlan_id, :name, 'ACTIVE', 'UP')
                ON CONFLICT (vlan_id)
                DO UPDATE
                SET name = COALESCE(EXCLUDED.name, vlan.name),
                    admin_status = 'ACTIVE'
                """
            ),
            {"vlan_id": vlan_id, "name": vlan_name},
        )

    def _upsert_device_vlan(self, *, device_id: str, vlan_id: int, vlan_name: str | None) -> None:
        self.db.execute(
            text(
                f"""
                INSERT INTO device_vlan (device_id, vlan_id, name, admin_status, oper_status)
                VALUES ({self._device_id_expr()}, :vlan_id, :name, 'ACTIVE', 'UP')
                ON CONFLICT (device_id, vlan_id)
                DO UPDATE
                SET name = COALESCE(EXCLUDED.name, device_vlan.name),
                    admin_status = 'ACTIVE',
                    oper_status = COALESCE(device_vlan.oper_status, 'UP')
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id, "name": vlan_name},
        )

    def _upsert_device_interface(
        self,
        *,
        device_id: str,
        interface: ParsedInterface,
        parent_id: str | None,
    ) -> str:
        ip_expr = "CAST(:ip_address AS inet)" if settings.is_postgres else ":ip_address"
        parent_expr = self._uuid_expr("parent_id") if parent_id else "NULL"
        row = self.db.execute(
            text(
                f"""
                INSERT INTO device_interface (
                    device_id, name, admin_status, parent_interface_id, dot1q_vlan_id, ip_address
                )
                VALUES (
                    {self._device_id_expr()}, :name, :admin_status,
                    {parent_expr}, :dot1q_vlan_id, {ip_expr}
                )
                ON CONFLICT (device_id, name)
                DO UPDATE
                SET admin_status = EXCLUDED.admin_status,
                    parent_interface_id = EXCLUDED.parent_interface_id,
                    dot1q_vlan_id = EXCLUDED.dot1q_vlan_id,
                    ip_address = EXCLUDED.ip_address
                RETURNING CAST(id AS TEXT)
                """
            ),
            {
                "device_id": device_id,
                "name": interface.name,
                "admin_status": interface.admin_status,
                "parent_id": parent_id,
                "dot1q_vlan_id": interface.dot1q_vlan_id,
                "ip_address": interface.ip_address,
            },
        ).scalar_one()
        return str(row)

    def _sync_interface_vlan(self, *, interface_id: str, interface: ParsedInterface) -> None:
        if interface.mode is None:
            self._clear_switchport_state(interface_id=interface_id)
            return

        self.db.execute(
            text(
                f"""
                INSERT INTO interface_vlan (interface_id, mode, access_vlan_id, native_vlan_id)
                VALUES ({self._uuid_expr('interface_id')}, :mode, :access_vlan_id, :native_vlan_id)
                ON CONFLICT (interface_id)
                DO UPDATE
                SET mode = EXCLUDED.mode,
                    access_vlan_id = EXCLUDED.access_vlan_id,
                    native_vlan_id = EXCLUDED.native_vlan_id
                """
            ),
            {
                "interface_id": interface_id,
                "mode": interface.mode,
                "access_vlan_id": interface.access_vlan_id,
                "native_vlan_id": interface.native_vlan_id,
            },
        )
        self.db.execute(
            text(
                f"DELETE FROM trunk_allowed_vlan WHERE interface_id = {self._uuid_expr('interface_id')}"
            ),
            {"interface_id": interface_id},
        )
        if interface.mode == "TRUNK":
            for vlan_id in interface.allowed_vlans:
                self.db.execute(
                    text(
                        f"""
                        INSERT INTO trunk_allowed_vlan (interface_id, vlan_id)
                        VALUES ({self._uuid_expr('interface_id')}, :vlan_id)
                        ON CONFLICT (interface_id, vlan_id) DO NOTHING
                        """
                    ),
                    {"interface_id": interface_id, "vlan_id": vlan_id},
                )

    def _clear_switchport_state(self, *, interface_id: str) -> None:
        self.db.execute(
            text(f"DELETE FROM trunk_allowed_vlan WHERE interface_id = {self._uuid_expr('interface_id')}"),
            {"interface_id": interface_id},
        )
        self.db.execute(
            text(f"DELETE FROM interface_vlan WHERE interface_id = {self._uuid_expr('interface_id')}"),
            {"interface_id": interface_id},
        )

    def _delete_stale_device_vlans(self, *, device_id: str, actual_vlan_ids: set[int]) -> None:
        params: dict[str, Any] = {"device_id": device_id}
        if actual_vlan_ids:
            stmt = text(
                f"""
                DELETE FROM device_vlan
                WHERE device_id = {self._device_id_expr()}
                  AND vlan_id NOT IN :actual_vlan_ids
                """
            ).bindparams(bindparam("actual_vlan_ids", expanding=True))
            params["actual_vlan_ids"] = sorted(actual_vlan_ids)
        else:
            stmt = text(f"DELETE FROM device_vlan WHERE device_id = {self._device_id_expr()}")
        self.db.execute(stmt, params)

    def _delete_orphan_vlans(self) -> None:
        self.db.execute(
            text(
                """
                DELETE FROM vlan
                WHERE NOT EXISTS (SELECT 1 FROM device_vlan WHERE device_vlan.vlan_id = vlan.vlan_id)
                  AND NOT EXISTS (SELECT 1 FROM trunk_allowed_vlan WHERE trunk_allowed_vlan.vlan_id = vlan.vlan_id)
                  AND NOT EXISTS (
                      SELECT 1 FROM interface_vlan
                      WHERE interface_vlan.access_vlan_id = vlan.vlan_id
                         OR interface_vlan.native_vlan_id = vlan.vlan_id
                  )
                  AND NOT EXISTS (SELECT 1 FROM device_interface WHERE device_interface.dot1q_vlan_id = vlan.vlan_id)
                """
            )
        )

    def _device_id_expr(self) -> str:
        return self._uuid_expr("device_id")

    def _uuid_expr(self, param_name: str) -> str:
        return f"CAST(:{param_name} AS uuid)" if settings.is_postgres else f":{param_name}"


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _suffix_vlan(interface_name: str) -> int | None:
    if "." not in interface_name:
        return None
    suffix = interface_name.rsplit(".", 1)[1]
    return int(suffix) if suffix.isdigit() else None
