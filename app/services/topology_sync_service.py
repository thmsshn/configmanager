from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import ActionExecutionModel, BatchModel
from app.utils.interface_names import normalize_interface_name


class TopologySyncService:
    """
    Синхронизирует таблицы топологии в admin_panel после успешного batch.
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    def apply_batch(self, *, device_id: str, batch: BatchModel) -> None:
        actions = sorted(batch.actions, key=lambda item: item.sequence)
        for action in actions:
            if action.status != "COMPLETED":
                continue
            self._apply_action(device_id=device_id, action=action)

    def apply_action_payload(
        self,
        *,
        device_id: str,
        action_type: str,
        params: dict[str, Any],
    ) -> None:
        """
        Синхронизация топологии для in-memory execution без ORM-моделей batch/action.
        """
        class _Action:
            def __init__(self, action_type: str, params_json: dict[str, Any]) -> None:
                self.action_type = action_type
                self.params_json = params_json

        self._apply_action(
            device_id=device_id,
            action=_Action(action_type=action_type, params_json=params),
        )

    def _apply_action(self, *, device_id: str, action: ActionExecutionModel) -> None:
        action_type = action.action_type
        params = action.params_json or {}

        if action_type == "ADD_VLAN":
            vlan_id = int(self._require_param(params, "vlan_id", "vlan"))
            vlan_name = params.get("vlan_name") or params.get("name")
            self._upsert_vlan(vlan_id=vlan_id, vlan_name=vlan_name)
            self._upsert_device_vlan(
                device_id=device_id,
                vlan_id=vlan_id,
                vlan_name=vlan_name,
            )
            return

        if action_type == "DELETE_VLAN":
            vlan_id = int(self._require_param(params, "vlan_id", "vlan"))
            self._delete_device_vlan(device_id=device_id, vlan_id=vlan_id)
            self._delete_vlan(device_id=device_id, vlan_id=vlan_id)
            return

        if action_type in {"SET_ACCESS", "SWITCH_VLAN"}:
            interface_name = normalize_interface_name(str(self._require_param(params, "interface_name", "interface", "port")))
            vlan_id = params.get("target_vlan_id")
            if vlan_id is None:
                vlan_id = self._require_param(params, "vlan_id", "vlan")
            self._set_access_mode(
                device_id=device_id,
                interface_name=interface_name,
                vlan_id=int(vlan_id),
            )
            return

        if action_type in {"SET_TRUNK", "EDIT_TRUNK"}:
            interface_name = normalize_interface_name(str(self._require_param(params, "interface_name", "interface", "port")))
            allowed_vlans = self._extract_target_allowed_vlans(params)
            if allowed_vlans is None:
                allowed_vlans = [self._require_param(params, "vlan_id", "vlan")]
            normalized_vlans = sorted({int(item) for item in allowed_vlans})
            self._set_trunk_mode(
                device_id=device_id,
                interface_name=interface_name,
                allowed_vlans=normalized_vlans,
            )
            return

        if action_type == "CREATE_SUBINTERFACE":
            parent_name = normalize_interface_name(str(self._require_param(params, "parent_interface", "parent", "interface_name", "interface")))
            vlan_id = int(self._require_param(params, "vlan_id", "vlan"))
            ip_address = str(self._require_param(params, "ip_address", "ip"))
            self._create_or_update_subinterface(
                device_id=device_id,
                parent_interface_name=parent_name,
                vlan_id=vlan_id,
                ip_address=ip_address,
            )
            return

        if action_type == "DELETE_SUBINTERFACE":
            parent_name = normalize_interface_name(str(self._require_param(params, "parent_interface", "parent", "interface_name", "interface")))
            vlan_id = int(self._require_param(params, "vlan_id", "vlan"))
            self._delete_subinterface(
                device_id=device_id,
                parent_interface_name=parent_name,
                vlan_id=vlan_id,
            )

    def _require_param(self, params: dict[str, Any], name: str, *aliases: str) -> Any:
        for key in (name, *aliases):
            value = params.get(key)
            if value is not None:
                return value
        raise ValueError(f"Missing required topology-sync param: {name}")

    def _extract_target_allowed_vlans(self, params: dict[str, Any]) -> Any:
        target_state = params.get("_target_state") or params.get("target_state") or {}
        if isinstance(target_state, dict) and target_state.get("allowed_vlans") is not None:
            return target_state.get("allowed_vlans")
        return params.get("allowed_vlans")

    def _upsert_vlan(self, *, vlan_id: int, vlan_name: str | None) -> None:
        self.db.execute(
            text(
                """
                INSERT INTO vlan (vlan_id, name, admin_status, oper_status)
                VALUES (:vlan_id, :name, 'ACTIVE', 'UP')
                ON CONFLICT (vlan_id)
                DO UPDATE
                SET name = EXCLUDED.name,
                    admin_status = 'ACTIVE'
                """
            ),
            {"vlan_id": vlan_id, "name": vlan_name},
        )

    def _upsert_device_vlan(self, *, device_id: str, vlan_id: int, vlan_name: str | None) -> None:
        self.db.execute(
            text(
                """
                INSERT INTO device_vlan (device_id, vlan_id, name, admin_status, oper_status)
                VALUES (CAST(:device_id AS uuid), :vlan_id, :name, 'ACTIVE', 'UP')
                ON CONFLICT (device_id, vlan_id)
                DO UPDATE
                SET name = COALESCE(EXCLUDED.name, device_vlan.name),
                    admin_status = 'ACTIVE',
                    oper_status = COALESCE(device_vlan.oper_status, 'UP')
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id, "name": vlan_name},
        )

    def _delete_device_vlan(self, *, device_id: str, vlan_id: int) -> None:
        self.db.execute(
            text(
                """
                DELETE FROM device_vlan
                WHERE device_id = CAST(:device_id AS uuid)
                  AND vlan_id = :vlan_id
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id},
        )

    def _delete_vlan(self, *, device_id: str, vlan_id: int) -> None:
        # 1. Убрать из trunk_allowed_vlan
        self.db.execute(
            text(
                """
                DELETE FROM trunk_allowed_vlan tav
                USING device_interface di
                WHERE tav.interface_id = di.id
                  AND di.device_id = CAST(:device_id AS uuid)
                  AND tav.vlan_id = :vlan_id
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id},
        )

        # 2. ACCESS-порты: удалить строку interface_vlan целиком.
        #    Нельзя просто SET access_vlan_id = NULL — нарушает CHECK constraint
        #    ck_interface_vlan_access (mode='ACCESS' → access_vlan_id IS NOT NULL).
        self.db.execute(
            text(
                """
                DELETE FROM interface_vlan
                WHERE mode = 'ACCESS'
                  AND access_vlan_id = :vlan_id
                  AND interface_id IN (
                      SELECT id FROM device_interface WHERE device_id = CAST(:device_id AS uuid)
                  )
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id},
        )

        # 3. TRUNK-порты: обнулить native_vlan_id если он == удаляемый VLAN
        self.db.execute(
            text(
                """
                UPDATE interface_vlan
                SET native_vlan_id = NULL
                WHERE native_vlan_id = :vlan_id
                  AND interface_id IN (
                      SELECT id FROM device_interface WHERE device_id = CAST(:device_id AS uuid)
                  )
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id},
        )

        # 4. Удалить субинтерфейсы привязанные к этому VLAN
        self.db.execute(
            text(
                """
                DELETE FROM device_interface
                WHERE device_id = CAST(:device_id AS uuid)
                  AND dot1q_vlan_id = :vlan_id
                """
            ),
            {"device_id": device_id, "vlan_id": vlan_id},
        )

        # 5. Удалить глобальную запись VLAN если больше нигде не используется
        self.db.execute(
            text(
                """
                DELETE FROM vlan
                WHERE vlan_id = :vlan_id
                  AND NOT EXISTS (SELECT 1 FROM device_vlan WHERE vlan_id = :vlan_id)
                  AND NOT EXISTS (SELECT 1 FROM trunk_allowed_vlan WHERE vlan_id = :vlan_id)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM interface_vlan
                      WHERE access_vlan_id = :vlan_id OR native_vlan_id = :vlan_id
                  )
                  AND NOT EXISTS (SELECT 1 FROM device_interface WHERE dot1q_vlan_id = :vlan_id)
                """
            ),
            {"vlan_id": vlan_id},
        )

    def _set_access_mode(self, *, device_id: str, interface_name: str, vlan_id: int) -> None:
        self._upsert_vlan(vlan_id=vlan_id, vlan_name=None)
        self._upsert_device_vlan(device_id=device_id, vlan_id=vlan_id, vlan_name=None)
        interface_id = self._get_root_interface_id(device_id=device_id, interface_name=interface_name)
        self.db.execute(
            text("DELETE FROM trunk_allowed_vlan WHERE interface_id = CAST(:interface_id AS uuid)"),
            {"interface_id": interface_id},
        )
        self.db.execute(
            text(
                """
                INSERT INTO interface_vlan (interface_id, mode, access_vlan_id, native_vlan_id)
                VALUES (CAST(:interface_id AS uuid), 'ACCESS', :access_vlan_id, NULL)
                ON CONFLICT (interface_id)
                DO UPDATE
                SET mode = 'ACCESS',
                    access_vlan_id = EXCLUDED.access_vlan_id,
                    native_vlan_id = NULL
                """
            ),
            {"interface_id": interface_id, "access_vlan_id": vlan_id},
        )

    def _set_trunk_mode(self, *, device_id: str, interface_name: str, allowed_vlans: list[int]) -> None:
        interface_id = self._get_root_interface_id(device_id=device_id, interface_name=interface_name)
        for vlan_id in allowed_vlans:
            self._upsert_vlan(vlan_id=vlan_id, vlan_name=None)
            self._upsert_device_vlan(device_id=device_id, vlan_id=vlan_id, vlan_name=None)
        self.db.execute(
            text(
                """
                INSERT INTO interface_vlan (interface_id, mode, access_vlan_id, native_vlan_id)
                VALUES (CAST(:interface_id AS uuid), 'TRUNK', NULL, NULL)
                ON CONFLICT (interface_id)
                DO UPDATE
                SET mode = 'TRUNK',
                    access_vlan_id = NULL
                """
            ),
            {"interface_id": interface_id},
        )
        self.db.execute(
            text("DELETE FROM trunk_allowed_vlan WHERE interface_id = CAST(:interface_id AS uuid)"),
            {"interface_id": interface_id},
        )
        for vlan_id in allowed_vlans:
            self.db.execute(
                text(
                    """
                    INSERT INTO trunk_allowed_vlan (interface_id, vlan_id)
                    VALUES (CAST(:interface_id AS uuid), :vlan_id)
                    ON CONFLICT (interface_id, vlan_id) DO NOTHING
                    """
                ),
                {"interface_id": interface_id, "vlan_id": vlan_id},
            )

    def _create_or_update_subinterface(
        self,
        *,
        device_id: str,
        parent_interface_name: str,
        vlan_id: int,
        ip_address: str,
    ) -> None:
        self._upsert_vlan(vlan_id=vlan_id, vlan_name=None)
        self._upsert_device_vlan(device_id=device_id, vlan_id=vlan_id, vlan_name=None)
        parent_interface_name = normalize_interface_name(parent_interface_name)
        parent_id = self._get_root_interface_id(device_id=device_id, interface_name=parent_interface_name)
        subif_name = f"{parent_interface_name}.{vlan_id}"
        self.db.execute(
            text(
                """
                INSERT INTO device_interface (device_id, name, admin_status, parent_interface_id, dot1q_vlan_id, ip_address)
                VALUES (CAST(:device_id AS uuid), :name, 'UP', CAST(:parent_id AS uuid), :vlan_id, CAST(:ip_address AS inet))
                ON CONFLICT (device_id, name)
                DO UPDATE
                SET admin_status = 'UP',
                    parent_interface_id = EXCLUDED.parent_interface_id,
                    dot1q_vlan_id = EXCLUDED.dot1q_vlan_id,
                    ip_address = EXCLUDED.ip_address
                """
            ),
            {
                "device_id": device_id,
                "name": subif_name,
                "parent_id": parent_id,
                "vlan_id": vlan_id,
                "ip_address": ip_address,
            },
        )

    def _delete_subinterface(self, *, device_id: str, parent_interface_name: str, vlan_id: int) -> None:
        parent_interface_name = normalize_interface_name(parent_interface_name)
        parent_id = self._get_root_interface_id(device_id=device_id, interface_name=parent_interface_name)
        self.db.execute(
            text(
                """
                DELETE FROM device_interface
                WHERE device_id = CAST(:device_id AS uuid)
                  AND parent_interface_id = CAST(:parent_id AS uuid)
                  AND dot1q_vlan_id = :vlan_id
                """
            ),
            {"device_id": device_id, "parent_id": parent_id, "vlan_id": vlan_id},
        )

    def _get_root_interface_id(self, *, device_id: str, interface_name: str) -> str:
        interface_name = normalize_interface_name(interface_name)
        interface_id = self.db.execute(
            text(
                """
                SELECT id
                FROM device_interface
                WHERE device_id = CAST(:device_id AS uuid)
                  AND name = :name
                  AND parent_interface_id IS NULL
                """
            ),
            {"device_id": device_id, "name": interface_name},
        ).scalar_one_or_none()
        if interface_id is None:
            raise ValueError(
                f"Root interface '{interface_name}' was not found for device '{device_id}'."
            )
        return str(interface_id)
