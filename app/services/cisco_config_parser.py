from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv4Network, ip_interface
import re

from app.utils.interface_names import normalize_interface_name


@dataclass(frozen=True)
class ParsedVlan:
    vlan_id: int
    name: str | None = None


@dataclass
class ParsedInterface:
    name: str
    admin_status: str = "UP"
    mode: str | None = None
    access_vlan_id: int | None = None
    native_vlan_id: int | None = None
    allowed_vlans: list[int] = field(default_factory=list)
    parent_name: str | None = None
    dot1q_vlan_id: int | None = None
    ip_address: str | None = None

    @property
    def is_subinterface(self) -> bool:
        return self.parent_name is not None


@dataclass
class ParsedCiscoConfig:
    vlans: dict[int, ParsedVlan] = field(default_factory=dict)
    interfaces: dict[str, ParsedInterface] = field(default_factory=dict)

    @property
    def root_interfaces(self) -> dict[str, ParsedInterface]:
        return {
            name: interface
            for name, interface in self.interfaces.items()
            if not interface.is_subinterface
        }

    @property
    def subinterfaces(self) -> dict[str, ParsedInterface]:
        return {
            name: interface
            for name, interface in self.interfaces.items()
            if interface.is_subinterface
        }

    def all_vlan_ids(self) -> set[int]:
        vlan_ids = set(self.vlans.keys())
        for interface in self.interfaces.values():
            if interface.access_vlan_id is not None:
                vlan_ids.add(interface.access_vlan_id)
            if interface.native_vlan_id is not None:
                vlan_ids.add(interface.native_vlan_id)
            if interface.dot1q_vlan_id is not None:
                vlan_ids.add(interface.dot1q_vlan_id)
            vlan_ids.update(interface.allowed_vlans)
        return vlan_ids


_INTERFACE_RE = re.compile(r"^interface\s+(.+)$", re.IGNORECASE)
_VLAN_RE = re.compile(r"^vlan\s+(.+)$", re.IGNORECASE)
_NAME_RE = re.compile(r"^name\s+(.+)$", re.IGNORECASE)
_ACCESS_VLAN_RE = re.compile(r"^switchport\s+access\s+vlan\s+(\d+)$", re.IGNORECASE)
_NATIVE_VLAN_RE = re.compile(r"^switchport\s+trunk\s+native\s+vlan\s+(\d+)$", re.IGNORECASE)
_ALLOWED_VLAN_RE = re.compile(r"^switchport\s+trunk\s+allowed\s+vlan\s+(.+)$", re.IGNORECASE)
_DOT1Q_RE = re.compile(r"^encapsulation\s+dot1q\s+(\d+)(?:\s+native)?(?:\s+.*)?$", re.IGNORECASE)
_IP_ADDRESS_RE = re.compile(r"^ip\s+address\s+(\S+)\s+(\S+)(?:\s+.*)?$", re.IGNORECASE)
_MODE_RE = re.compile(r"^switchport\s+mode\s+(access|trunk)$", re.IGNORECASE)


def parse_cisco_running_config(config_text: str) -> ParsedCiscoConfig:
    """
    Парсит фрагменты Cisco IOS running-config, нужные для инвентарной БД.
    """
    parsed = ParsedCiscoConfig()
    current_kind: str | None = None
    current_vlan_ids: list[int] = []
    current_interface: ParsedInterface | None = None

    for raw_line in config_text.splitlines():
        line = raw_line.strip()
        if not line or line == "!":
            current_kind = None
            current_vlan_ids = []
            current_interface = None
            continue

        interface_match = _INTERFACE_RE.match(line)
        if interface_match:
            current_kind = "interface"
            current_vlan_ids = []
            current_interface = _new_interface(interface_match.group(1))
            parsed.interfaces[current_interface.name] = current_interface
            continue

        vlan_match = _VLAN_RE.match(line)
        if vlan_match:
            vlan_ids = _parse_vlan_list_safely(vlan_match.group(1), expand_all=False)
            if not vlan_ids:
                # Cisco IOS global commands such as
                # ``vlan internal allocation policy ascending`` are not VLAN
                # declarations. Ignore them instead of trying int("internal...").
                current_kind = None
                current_interface = None
                current_vlan_ids = []
                continue
            current_kind = "vlan"
            current_interface = None
            current_vlan_ids = vlan_ids
            for vlan_id in current_vlan_ids:
                parsed.vlans.setdefault(vlan_id, ParsedVlan(vlan_id=vlan_id))
            continue

        if current_kind == "vlan" and current_vlan_ids:
            name_match = _NAME_RE.match(line)
            if name_match and len(current_vlan_ids) == 1:
                vlan_id = current_vlan_ids[0]
                parsed.vlans[vlan_id] = ParsedVlan(
                    vlan_id=vlan_id,
                    name=name_match.group(1).strip() or None,
                )
            continue

        if current_kind == "interface" and current_interface is not None:
            _parse_interface_line(current_interface, line)
            continue

    for vlan_id in parsed.all_vlan_ids():
        parsed.vlans.setdefault(vlan_id, ParsedVlan(vlan_id=vlan_id))

    return parsed


def _new_interface(raw_name: str) -> ParsedInterface:
    name = normalize_interface_name(raw_name)
    parent_name: str | None = None
    dot1q_vlan_id: int | None = None

    if "." in name:
        parent, suffix = name.rsplit(".", 1)
        parent_name = normalize_interface_name(parent)
        if suffix.isdigit():
            dot1q_vlan_id = int(suffix)

    return ParsedInterface(
        name=name,
        parent_name=parent_name,
        dot1q_vlan_id=dot1q_vlan_id,
    )


def _parse_interface_line(interface: ParsedInterface, line: str) -> None:
    lowered = line.lower()

    if lowered == "shutdown":
        interface.admin_status = "DOWN"
        return
    if lowered == "no shutdown":
        interface.admin_status = "UP"
        return

    mode_match = _MODE_RE.match(line)
    if mode_match:
        interface.mode = mode_match.group(1).upper()
        return

    access_match = _ACCESS_VLAN_RE.match(line)
    if access_match:
        interface.access_vlan_id = int(access_match.group(1))
        if interface.mode is None:
            interface.mode = "ACCESS"
        return

    native_match = _NATIVE_VLAN_RE.match(line)
    if native_match:
        interface.native_vlan_id = int(native_match.group(1))
        if interface.mode is None:
            interface.mode = "TRUNK"
        return

    allowed_match = _ALLOWED_VLAN_RE.match(line)
    if allowed_match:
        interface.allowed_vlans = _parse_vlan_list(allowed_match.group(1), expand_all=True)
        if interface.mode is None:
            interface.mode = "TRUNK"
        return

    dot1q_match = _DOT1Q_RE.match(line)
    if dot1q_match:
        interface.dot1q_vlan_id = int(dot1q_match.group(1))
        return

    ip_match = _IP_ADDRESS_RE.match(line)
    if ip_match:
        interface.ip_address = _to_cidr(ip_match.group(1), ip_match.group(2))
        return


def _parse_vlan_list_safely(value: str, *, expand_all: bool) -> list[int]:
    try:
        return _parse_vlan_list(value, expand_all=expand_all)
    except ValueError:
        return []

def _parse_vlan_list(value: str, *, expand_all: bool) -> list[int]:
    normalized = value.strip().lower()
    for keyword in ("add ", "remove ", "except "):
        if normalized.startswith(keyword):
            normalized = normalized[len(keyword):].strip()
            break

    if normalized == "none":
        return []
    if normalized == "all":
        return list(range(1, 4095)) if expand_all else []

    vlan_ids: set[int] = set()
    for item in normalized.split(","):
        item = item.strip()
        if not item:
            continue
        if "-" in item:
            left, right = item.split("-", 1)
            start = int(left)
            end = int(right)
            vlan_ids.update(range(min(start, end), max(start, end) + 1))
        else:
            vlan_ids.add(int(item))
    return sorted(vlan_ids)


def _to_cidr(address: str, mask: str) -> str:
    try:
        return str(ip_interface(f"{address}/{mask}"))
    except ValueError:
        prefix_len = IPv4Network(f"0.0.0.0/{mask}").prefixlen
        return str(ip_interface(f"{address}/{prefix_len}"))
