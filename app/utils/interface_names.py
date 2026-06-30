from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_INTERFACE_PREFIXES: dict[str, str] = {
    "FastEthernet": "FastEthernet",
    "GigabitEthernet": "GigabitEthernet",
    "TenGigabitEthernet": "TenGigabitEthernet",
    "Ethernet": "Ethernet",
    "Port-channel": "Port-channel",
    "Loopback": "Loopback",
    "Vlan": "Vlan",
    "Tunnel": "Tunnel",
    "Serial": "Serial",
    "Fa": "FastEthernet",
    "Gi": "GigabitEthernet",
    "Te": "TenGigabitEthernet",
    "Eth": "Ethernet",
    "Po": "Port-channel",
    "Lo": "Loopback",
    "Vl": "Vlan",
    "Tu": "Tunnel",
    "Se": "Serial",
}

_PREFIXES_BY_LENGTH = sorted(
    _INTERFACE_PREFIXES.items(),
    key=lambda item: len(item[0]),
    reverse=True,
)


def normalize_interface_name(interface_name: str) -> str:
    """
    Возвращает каноническое имя интерфейса Cisco с раскрытым буквенным префиксом.

    Числовой суффикс не изменяется:
    Fa0/3 -> FastEthernet0/3, Gi0/0/1 -> GigabitEthernet0/0/1.
    Если префикс неизвестен, возвращается исходная строка без внешних пробелов.
    """
    value = str(interface_name).strip()
    folded = value.casefold()

    for prefix, full_prefix in _PREFIXES_BY_LENGTH:
        if folded.startswith(prefix.casefold()):
            suffix = value[len(prefix):].lstrip()
            return f"{full_prefix}{suffix}"

    return value


def interface_names_equal(left: str, right: str) -> bool:
    return normalize_interface_name(left) == normalize_interface_name(right)


def resolve_interface_key(
    interfaces: Mapping[str, Any],
    requested_name: str,
) -> tuple[str, Any] | tuple[None, None]:
    """
    Ищет интерфейс по каноническому имени, но возвращает исходный ключ из state.

    Это позволяет пред-исполнительной проверке принимать короткие имена в задаче,
    а вызов коннектора выполнять с тем именем, которое реально присутствует в
    состоянии устройства/тексте конфигурации.
    """
    requested_canonical = normalize_interface_name(requested_name)
    for actual_name, interface in interfaces.items():
        if normalize_interface_name(str(actual_name)) == requested_canonical:
            return str(actual_name), interface
    return None, None
