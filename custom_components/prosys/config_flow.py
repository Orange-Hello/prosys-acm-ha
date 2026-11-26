"""Config flow: ACM address and remote credentials; control is opt-in."""

from __future__ import annotations

import logging
import ssl
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback

from .acm.panel import UnknownModel
from .acm.soap import InvalidAccessCode
from .const import (
    CONF_ACCESS_CODE,
    CONF_ALLOW_BYPASS,
    CONF_AUTO_CLOCK,
    CONF_CONTROL,
    CONF_REMOTE_ID,
    CONF_USER_CODE,
    DEFAULT_PORT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

FOUR_DIGITS = vol.All(str, vol.Match(r"^\d{4}$"))

USER_SCHEMA = vol.Schema({
    vol.Required(CONF_HOST): str,
    vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
    vol.Required(CONF_REMOTE_ID): FOUR_DIGITS,
    vol.Required(CONF_ACCESS_CODE): FOUR_DIGITS,
    vol.Required(CONF_CONTROL, default=False): bool,
})

# re-authentication: the access code is the only credential the panel verifies
REAUTH_SCHEMA = vol.Schema({
    vol.Required(CONF_REMOTE_ID): FOUR_DIGITS,
    vol.Required(CONF_ACCESS_CODE): FOUR_DIGITS,
})

# shown only when control was enabled in the first step
CONTROL_SCHEMA = vol.Schema({
    vol.Required(CONF_ALLOW_BYPASS, default=False): bool,
    vol.Optional(CONF_USER_CODE): str,
})


def allow_bypass(entry: ConfigEntry) -> bool:
    """Bypass control: needs control AND the separate opt-in (options override setup data)."""
    if not entry.data.get(CONF_CONTROL, False):
        return False
    return bool(entry.options.get(CONF_ALLOW_BYPASS, entry.data.get(CONF_ALLOW_BYPASS, False)))


class ProsysConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._title = ""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            from . import make_panel

            await self.async_set_unique_id(user_input[CONF_HOST])
            self._abort_if_unique_id_configured()
            try:
                # discovery is read only, independent of the control setting
                info = await self.hass.async_add_executor_job(
                    lambda: make_panel({**user_input, CONF_CONTROL: False}).discover(read_timers=False))
            except InvalidAccessCode:
                errors["base"] = "invalid_auth"
            except UnknownModel as err:
                _LOGGER.warning("Unsupported panel: %s", err)
                errors["base"] = "unknown_model"
            except ssl.SSLError as err:
                _LOGGER.warning("TLS error talking to the ACM: %s", err)
                errors["base"] = "tls"
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Cannot read panel through the ACM at %s: %r",
                                user_input[CONF_HOST], err)
                errors["base"] = "cannot_connect"
            else:
                self._data = dict(user_input)
                self._title = f"{info.model.name} ({user_input[CONF_HOST]})"
                if user_input[CONF_CONTROL]:
                    return await self.async_step_control()
                return self.async_create_entry(title=self._title,
                                               data={**self._data, CONF_ALLOW_BYPASS: False})
        return self.async_show_form(step_id="user",
                                    data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
                                    errors=errors)

    async def async_step_control(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=self._title, data={**self._data, **user_input})
        return self.async_show_form(step_id="control", data_schema=CONTROL_SCHEMA)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The panel rejected the access code (changed in the panel): ask for it again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            from . import make_panel

            data = {**entry.data, **user_input}
            try:
                await self.hass.async_add_executor_job(
                    lambda: make_panel({**data, CONF_CONTROL: False}).discover(read_timers=False))
            except InvalidAccessCode:
                errors["base"] = "invalid_auth"
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Cannot read panel through the ACM at %s: %r", data[CONF_HOST], err)
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        suggested = user_input or {CONF_REMOTE_ID: entry.data.get(CONF_REMOTE_ID, "")}
        return self.async_show_form(step_id="reauth_confirm",
                                    data_schema=self.add_suggested_values_to_schema(REAUTH_SCHEMA, suggested),
                                    errors=errors, description_placeholders={"name": entry.title})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ProsysOptionsFlow()


class ProsysOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        fields: dict = {}
        if self.config_entry.data.get(CONF_CONTROL, False):
            fields[vol.Required(CONF_AUTO_CLOCK,
                                default=self.config_entry.options.get(CONF_AUTO_CLOCK, True))] = bool
            fields[vol.Required(CONF_ALLOW_BYPASS, default=allow_bypass(self.config_entry))] = bool
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
