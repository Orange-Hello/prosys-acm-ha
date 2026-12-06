"""Troubles and tampers: keys from the panel state and their texts in the HA language."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .acm.status import (
    DEVICE_KINDS,
    device_troubles,
    TROUBLE_AC_LOSS,
    TROUBLE_BELL,
    TROUBLE_BUS_ACCESSORY,
    TROUBLE_CLOCK_NOT_SET,
    TROUBLE_LOW_BATTERY,
)

if TYPE_CHECKING:
    from .coordinator import ProsysData

# (key, check) - order = order in the summary; names in TROUBLE_NAMES
KNOWN_TROUBLE_BITS = (TROUBLE_AC_LOSS | TROUBLE_LOW_BATTERY | TROUBLE_CLOCK_NOT_SET | TROUBLE_BELL
                      | TROUBLE_BUS_ACCESSORY)
TROUBLE_NAMES = {
    "en": {"ac_loss": "AC power loss", "low_battery": "Low battery", "clock_not_set": "Clock not set",
           "bell": "Siren trouble", "bus_accessory": "Bus accessory trouble",
           "comm": "{device} {n:02d}: communication trouble",
           "dev_tamper": "{device} {n:02d}: tamper",
           "dev_other": "{device} {n:02d}: unknown trouble ({code})",
           "keypad": "Keypad", "zone_expander": "Zone expander", "power_supply": "Power supply",
           "device": "Device {code}",
           "box_tamper": "Box tamper", "bell_tamper": "Siren tamper", "zone_tamper": "Tamper: {zone}",
           "none": "No trouble",
           "unknown": "Unknown trouble"},
    "pl": {"ac_loss": "Brak zasilania AC", "low_battery": "Słaby akumulator", "clock_not_set": "Zegar nieustawiony",
           "bell": "Usterka syreny", "bus_accessory": "Usterka akcesorium na magistrali",
           "comm": "{device} {n:02d}: brak komunikacji",
           "dev_tamper": "{device} {n:02d}: sabotaż",
           "dev_other": "{device} {n:02d}: nieznana usterka ({code})",
           "keypad": "Manipulator", "zone_expander": "Ekspander zon", "power_supply": "Zasilacz",
           "device": "Urządzenie {code}",
           "box_tamper": "Sabotaż obudowy", "bell_tamper": "Sabotaż syreny", "zone_tamper": "Sabotaż: {zone}",
           "none": "Brak usterek",
           "unknown": "Nieznana usterka"},
}


def active_troubles(data: ProsysData, zone_labels: dict[int, str] | None = None) -> list[str]:
    """Keys of active troubles and tampers: '<kind>_comm:<n>', '<kind>_tamper:<n>',
    '<kind>_other:<n>:0xNN' for bus devices (kind: keypad, zone_expander, power_supply,
    device_0xNN), unknown panel trouble bits as 'unknown:0xNN'."""
    keys: list[str] = []
    device_tampers: list[str] = []
    t = data.troubles
    if t is not None:
        keys += [k for k in ("ac_loss", "low_battery", "clock_not_set", "bell") if getattr(t, k)]
        devices = device_troubles(t.raw)
        keys += [f"{d.kind}_comm:{d.number}" for d in devices if d.comm]
        keys += [f"{d.kind}_other:{d.number}:0x{d.other:02x}" for d in devices if d.other]
        device_tampers = [f"{d.kind}_tamper:{d.number}" for d in devices if d.tamper]
        if t.bus_accessory and not any(d.comm for d in devices):
            keys.append("bus_accessory")  # summary bit without a known accessory
        unknown = t.raw[3] & ~KNOWN_TROUBLE_BITS if len(t.raw) > 3 else 0
        if unknown:
            keys.append(f"unknown:0x{unknown:02x}")
    if data.state.system.box_tamper:
        keys.append("box_tamper")
    if data.state.system.bell_tamper:
        keys.append("bell_tamper")
    keys += device_tampers
    keys += [f"zone_tamper:{n}" for n, z in sorted(data.state.zones.items()) if z.tamper]
    return keys


def device_trouble_label(key: str, names: dict[str, str]) -> str | None:
    """Text of a bus device key from active_troubles(), None for other keys."""
    head, _, rest = key.partition(":")
    kind, _, what = head.rpartition("_")
    # box_tamper, bell_tamper, zone_tamper:<n> are not bus devices
    if (what not in ("comm", "tamper", "other")
            or not (kind in DEVICE_KINDS.values() or kind.startswith("device_"))):
        return None
    number, _, code = rest.partition(":")
    device = (names["device"].format(code=kind.removeprefix("device_"))
              if kind.startswith("device_") else names.get(kind, kind))
    template = names["comm"] if what == "comm" else names[f"dev_{what}"]
    return template.format(device=device, n=int(number), code=code)


def names_for(language: str | None) -> dict[str, str]:
    """Texts for the HA language (pl, otherwise en)."""
    return TROUBLE_NAMES.get((language or "en").split("-")[0], TROUBLE_NAMES["en"])


def is_tamper(key: str) -> bool:
    """Key from active_troubles() describing a tamper (box, siren, bus device, zone)."""
    head = key.partition(":")[0]
    return head in ("box_tamper", "bell_tamper", "zone_tamper") or head.endswith("_tamper")


def trouble_label(key: str, names: dict[str, str], zone_labels: dict[int, str]) -> str:
    """Readable text of a key from active_troubles()."""
    if key.startswith("unknown:"):
        return f"{names['unknown']} ({key.split(':')[1]})"
    if (text := device_trouble_label(key, names)) is not None:
        return text
    if key.startswith("zone_tamper:"):
        n = int(key.split(":")[1])
        return names["zone_tamper"].format(zone=zone_labels.get(n, str(n)))
    return names[key]
