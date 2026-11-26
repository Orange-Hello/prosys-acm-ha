"""Risco ProSYS 16/40/128 through the ACM module (SOAP, port 3000)."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .acm.panel import Panel
from .acm.soap import AcmSoapClient, Credentials, InvalidAccessCode
from .const import CONF_ACCESS_CODE, CONF_CONTROL, CONF_REMOTE_ID, DEFAULT_PORT
from .coordinator import ProsysCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.BUTTON,
             Platform.SENSOR, Platform.SWITCH]

type ProsysConfigEntry = ConfigEntry[ProsysCoordinator]


def make_panel(data: dict) -> Panel:
    host = data[CONF_HOST]
    control = bool(data.get(CONF_CONTROL, False))
    client = AcmSoapClient(
        host,
        Credentials(remote_id=data[CONF_REMOTE_ID], access_code=data[CONF_ACCESS_CODE]),
        port=data.get(CONF_PORT, DEFAULT_PORT),
        allow_write=control,
        write_hosts={host} if control else set(),
    )
    return Panel(client)


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry) -> bool:
    panel = make_panel(dict(entry.data))
    try:
        # read only; timers and clock follow when the coordinator reports "connected"
        await hass.async_add_executor_job(lambda: panel.discover(read_timers=False))
    except InvalidAccessCode as err:
        raise ConfigEntryAuthFailed("Remote access code rejected by the panel") from err
    except Exception as err:  # noqa: BLE001 - any connection/protocol error
        raise ConfigEntryNotReady(f"Cannot read panel through ACM: {err}") from err
    for limitation in panel.info.limitations:
        _LOGGER.warning("%s: %s", entry.title, limitation)
    coordinator = ProsysCoordinator(hass, entry, panel)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload_on_options))
    return True


async def _reload_on_options(hass: HomeAssistant, entry: ProsysConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ProsysConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
