"""Button: set the panel clock from Home Assistant.

Only with control enabled and automatic clock sync OFF (with automatic sync the button is
redundant: the integration sets the clock itself when it is not set or off by > 2 min).
While the command is verified the button is unavailable (greyed out); the result is shown
as a notification (success) or an error message (failure).
"""

from __future__ import annotations

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .const import CONF_AUTO_CLOCK, DOMAIN
from .entity import ProsysEntity

KEY = "sync_clock"
MESSAGES = {
    "en": ("Alarm panel: time synchronised",
           "The clock of {name} was set to Home Assistant time: {clock}.", "%Y-%m-%d, %H:%M"),
    "pl": ("Centrala alarmowa: czas zsynchronizowany",
           "Zegar centrali {name} ustawiono zgodnie z Home Assistant: {clock}.", "%d.%m.%Y, %H:%M"),
}


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    if coordinator.control and not entry.options.get(CONF_AUTO_CLOCK, True):
        async_add_entities([ProsysClockSync(coordinator, KEY)])
        return
    registry = er.async_get(hass)  # automatic sync on (or no control): no manual button
    if entity_id := registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_{KEY}"):
        registry.async_remove(entity_id)


class ProsysClockSync(ProsysEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sync_clock"
    _busy = False

    @property
    def available(self) -> bool:
        return super().available and not self._busy

    async def async_press(self) -> None:
        if self._busy:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="clock_busy")
        self._busy = True
        self.async_write_ha_state()
        try:
            clock = await self.coordinator.async_sync_clock()
        finally:
            self._busy = False
            self.async_write_ha_state()
        lang = (self.hass.config.language or "en").split("-")[0]
        title, text, date_fmt = MESSAGES.get(lang, MESSAGES["en"])
        persistent_notification.async_create(
            self.hass, text.format(name=self._panel_name(), clock=clock.strftime(date_fmt)),
            title=title, notification_id=f"{DOMAIN}_{self.coordinator.config_entry.entry_id}_clock")

    def _panel_name(self) -> str:
        """Name chosen by the user in HA, else the device name (system label), plus the model."""
        model = self.coordinator.info.model.name
        entry_id = self.coordinator.config_entry.entry_id
        device = dr.async_get(self.hass).async_get_device_by_identifier((DOMAIN, entry_id), entry_id)
        name = (device.name_by_user or device.name) if device else None
        name = name or self.coordinator.info.system_label or model
        return name if name == model else f"{name} ({model})"
