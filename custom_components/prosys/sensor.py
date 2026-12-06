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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .acm.panel import Timers
from .const import DOMAIN
from .entity import ProsysEntity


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
    registry = er.async_get(hass)  # text sensor replaced by the "Troubles" binary sensor
    if entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_troubles"):
        registry.async_remove(entity_id)
    if coordinator.panel.supports_timers:  # available once the timers were read
        async_add_entities(ProsysTimer(coordinator, d) for d in TIMERS)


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
