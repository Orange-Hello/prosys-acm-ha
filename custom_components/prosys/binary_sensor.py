"""Zone sensors and system sensors (troubles, tampers, siren)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .acm.panel import PartitionInfo, ZoneInfo
from .acm.status import device_troubles
from .const import DOMAIN
from .coordinator import ProsysCoordinator, ProsysData
from .entity import ProsysEntity
from .troubles import active_troubles, is_tamper, names_for, trouble_label

# replaced by the "Troubles" sensor (details) and the single "Tamper" sensor
REMOVED_KEYS = ("accessory_trouble", "box_tamper", "siren_tamper", "clock_not_set", "siren_trouble")


@dataclass(frozen=True, kw_only=True)
class SystemSensorDescription(BinarySensorEntityDescription):
    value: Callable[[ProsysData], bool | None]


def _trouble(attr: str) -> Callable[[ProsysData], bool | None]:
    return lambda d: None if d.troubles is None else getattr(d.troubles, attr)


SYSTEM_SENSORS = (
    SystemSensorDescription(key="ac_power", translation_key="ac_power",
                            device_class=BinarySensorDeviceClass.POWER,
                            value=lambda d: None if d.troubles is None else not d.troubles.ac_loss),
    SystemSensorDescription(key="battery_low", translation_key="battery_low",
                            device_class=BinarySensorDeviceClass.BATTERY,
                            value=_trouble("low_battery")),
    SystemSensorDescription(key="tamper", translation_key="tamper",
                            device_class=BinarySensorDeviceClass.TAMPER,
                            value=lambda d: (d.state.system.box_tamper or d.state.system.bell_tamper
                                             or any(z.tamper for z in d.state.zones.values())
                                             or (d.troubles is not None and any(
                                                 x.tamper for x in device_troubles(d.troubles.raw))))),
    SystemSensorDescription(key="siren_active", translation_key="siren_active",
                            value=lambda d: d.state.system.bell_active),  # HA default on/off states
)


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    for removed in REMOVED_KEYS:  # replaced by the "Troubles" sensor
        if entity_id := registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_{removed}"):
            registry.async_remove(entity_id)
    entities: list[BinarySensorEntity] = [ProsysZone(coordinator, z) for z in coordinator.info.zones]
    entities += [ProsysPartitionReady(coordinator, p) for p in coordinator.info.partitions]
    entities += [ProsysSystemSensor(coordinator, d) for d in SYSTEM_SENSORS]
    entities.append(ProsysAlarm(coordinator))
    entities.append(ProsysTroubles(coordinator))
    async_add_entities(entities)


class ProsysZone(ProsysEntity, BinarySensorEntity):
    """On = zone violated. Same device class for every zone (motion: detected / clear);
    change it per entity in HA if a zone is a door/window contact."""

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _attr_translation_key = "zone"

    def __init__(self, coordinator: ProsysCoordinator, zone: ZoneInfo) -> None:
        super().__init__(coordinator, f"zone_{zone.number}")
        self._zone = zone
        self._attr_name = zone.label

    @property
    def is_on(self) -> bool | None:
        z = self.coordinator.data.state.zones.get(self._zone.number)
        return None if z is None else z.open

    @property
    def extra_state_attributes(self) -> dict:
        z = self.coordinator.data.state.zones.get(self._zone.number)
        attrs = {"zone": self._zone.number, "partition": self._zone.partition,
                 "zone_type": self._zone.type_key}
        if z is not None:
            attrs.update(armed=z.armed, alarm=z.alarm, bypassed=z.bypassed, tamper=z.tamper)
        return attrs


class ProsysSystemSensor(ProsysEntity, BinarySensorEntity):
    entity_description: SystemSensorDescription

    def __init__(self, coordinator: ProsysCoordinator, description: SystemSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict | None:
        if self.entity_description.key != "tamper":
            return None
        data = self.coordinator.data
        codes = [] if data is None else [k for k in active_troubles(data) if is_tamper(k)]
        return {"tampers": _labels(self, is_tamper), "codes": codes}


def _labels(entity: ProsysEntity, keep: Callable[[str], bool]) -> list[str]:
    """Texts of the active troubles/tampers selected by keep(), in the HA language."""
    data = entity.coordinator.data
    if data is None:
        return []
    names = names_for(entity.hass.config.language if entity.hass else None)
    zones = {z.number: z.label for z in entity.coordinator.info.zones}
    return [trouble_label(k, names, zones) for k in active_troubles(data) if keep(k)]


def _not_tamper(key: str) -> bool:
    return not is_tamper(key)


def _trouble_codes(data: ProsysData) -> list[str]:
    return [k for k in active_troubles(data) if not is_tamper(k)]


class ProsysTroubles(ProsysEntity, BinarySensorEntity):
    """On = any trouble (tampers excluded: see the Tamper sensor); texts in the "troubles" attribute."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "troubles"

    def __init__(self, coordinator: ProsysCoordinator) -> None:
        super().__init__(coordinator, "troubles")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None or data.troubles is None:
            return None
        return bool(_trouble_codes(data))

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        if data is None:
            return {}
        attrs: dict = {"troubles": _labels(self, _not_tamper), "codes": _trouble_codes(data)}
        if data.troubles is not None:
            attrs["raw"] = data.troubles.raw.hex(" ")
        return attrs


class ProsysAlarm(ProsysEntity, BinarySensorEntity):
    """On = alarm in any partition (partition alarm bit, held by the panel until disarm).
    Partitions and zones in alarm are listed in the attributes."""

    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_translation_key = "alarm"

    def __init__(self, coordinator: ProsysCoordinator) -> None:
        super().__init__(coordinator, "alarm")

    def _alarm_partitions(self) -> list[PartitionInfo]:
        parts = self.coordinator.data.state.system.partitions
        return [p for p in self.coordinator.info.partitions
                if p.number <= len(parts) and parts[p.number - 1].alarm]

    @property
    def is_on(self) -> bool | None:
        return bool(self._alarm_partitions())

    @property
    def extra_state_attributes(self) -> dict:
        zones = self.coordinator.data.state.zones
        return {"partitions": [p.label for p in self._alarm_partitions()],
                "zones": [z.label for z in self.coordinator.info.zones
                          if (s := zones.get(z.number)) is not None and s.alarm]}


class ProsysPartitionReady(ProsysEntity, BinarySensorEntity):
    """On = partition ready to arm (status byte bit 0: no open, non-bypassed zone)."""

    _attr_translation_key = "partition_ready"

    def __init__(self, coordinator: ProsysCoordinator, partition: PartitionInfo) -> None:
        super().__init__(coordinator, f"partition_{partition.number}_ready")
        self._number = partition.number
        self._attr_translation_placeholders = {"partition": partition.label}

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.state.system.partitions[self._number - 1].ready
