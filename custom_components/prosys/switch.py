"""Zone bypass switches: only with control AND the separate "allow bypass" opt-in."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .acm.panel import ZoneInfo
from .config_flow import allow_bypass
from .const import DOMAIN
from .coordinator import ProsysCoordinator
from .entity import ProsysEntity


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    if allow_bypass(entry):
        async_add_entities(ProsysBypass(coordinator, z) for z in coordinator.info.zones)
        return
    registry = er.async_get(hass)  # bypass not allowed: remove switches created earlier
    for z in coordinator.info.zones:
        if entity_id := registry.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_bypass_{z.number}"):
            registry.async_remove(entity_id)


class ProsysBypass(ProsysEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "bypass"

    def __init__(self, coordinator: ProsysCoordinator, zone: ZoneInfo) -> None:
        super().__init__(coordinator, f"bypass_{zone.number}")
        self._zone = zone.number
        self._attr_translation_placeholders = {"zone": zone.label}

    @property
    def is_on(self) -> bool | None:
        z = self.coordinator.data.state.zones.get(self._zone)
        return None if z is None else z.bypassed

    async def _set(self, on: bool) -> None:
        if not allow_bypass(self.coordinator.config_entry):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="bypass_disabled")
        await self.coordinator.async_command(
            lambda: self.coordinator.panel.set_bypass(self._zone, on),
            lambda d: (z := d.state.zones.get(self._zone)) is not None and z.bypassed == on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
