"""System parameters read from the panel configuration (diagnostic, whole system)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .acm.panel import Timers
from .acm.status import (
    device_troubles,
    TROUBLE_AC_LOSS,
    TROUBLE_BELL,
    TROUBLE_BUS_ACCESSORY,
    TROUBLE_CLOCK_NOT_SET,
    TROUBLE_LOW_BATTERY,
)
from .coordinator import ProsysData
from .entity import ProsysEntity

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
    if what not in ("comm", "tamper", "other") or not kind:
        return None
    number, _, code = rest.partition(":")
    device = (names["device"].format(code=kind.removeprefix("device_"))
              if kind.startswith("device_") else names.get(kind, kind))
    template = names["comm"] if what == "comm" else names[f"dev_{what}"]
    return template.format(device=device, n=int(number), code=code)


@dataclass(frozen=True, kw_only=True)
class TimerDescription(SensorEntityDescription):
    value: Callable[[Timers], int | None]


def _timer(key: str, unit: str) -> TimerDescription:
    return TimerDescription(key=key, translation_key=key, device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=unit,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            value=lambda t, k=key: getattr(t, k))


TIMERS = (
    _timer("exit_delay_1", UnitOfTime.SECONDS),
    _timer("exit_delay_2", UnitOfTime.SECONDS),
    _timer("entry_delay_1", UnitOfTime.SECONDS),
    _timer("entry_delay_2", UnitOfTime.SECONDS),
    _timer("bell_timeout", UnitOfTime.MINUTES),
    _timer("bell_delay", UnitOfTime.MINUTES),
    _timer("ac_off_delay", UnitOfTime.MINUTES),
)


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [ProsysTroubles(coordinator, "troubles")]
    if coordinator.panel.supports_timers:  # available once the timers were read
        entities += [ProsysTimer(coordinator, d) for d in TIMERS]
    async_add_entities(entities)


class ProsysTroubles(ProsysEntity, SensorEntity):
    """Current troubles and tampers as one readable state in the HA language."""

    _attr_translation_key = "troubles"
    _attr_icon = "mdi:alert-circle-outline"

    def _names(self) -> dict[str, str]:
        lang = (self.hass.config.language or "en").split("-")[0] if self.hass else "en"
        return TROUBLE_NAMES.get(lang, TROUBLE_NAMES["en"])

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or data.troubles is None:
            return None
        names = self._names()
        keys = active_troubles(data)
        if not keys:
            return names["none"]
        def label(k: str) -> str:
            if k.startswith("unknown:"):
                return f"{names['unknown']} ({k.split(':')[1]})"
            if (text := device_trouble_label(k, names)) is not None:
                return text
            if k.startswith("zone_tamper:"):
                n = int(k.split(":")[1])
                zone = next((z.label for z in self.coordinator.info.zones if z.number == n), str(n))
                return names["zone_tamper"].format(zone=zone)
            return names[k]

        text = ", ".join(label(k) for k in keys)
        return text[:255]

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        if data is None:
            return {}
        keys = active_troubles(data)
        attrs = {"count": len(keys), "codes": keys}
        if data.troubles is not None:
            attrs["raw"] = data.troubles.raw.hex(" ")
        return attrs


class ProsysTimer(ProsysEntity, SensorEntity):
    """Value read once at setup (configuration memory); reload the integration after
    changing the panel configuration."""

    entity_description: TimerDescription

    def __init__(self, coordinator, description: TimerDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.info.timers is not None

    @property
    def native_value(self) -> int | None:
        t = self.coordinator.info.timers
        return None if t is None else self.entity_description.value(t)
