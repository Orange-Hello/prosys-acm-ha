"""Polling coordinator.

Every SCAN_INTERVAL_S: system and zone blocks (troubles every TROUBLES_EVERY cycles).

Connection lifecycle - one place for everything that depends on "the panel is reachable":
  * connected: the first successful cycle after setup or after the panel was unreachable
    (UpdateFailed). Then, in the background and one after another:
      1. re-discover the system (read only; not on the very first connect, setup just did it);
         a changed configuration (zones, partitions, labels, model) reloads the integration,
      2. read the system timers (configuration memory session),
      3. check the panel clock immediately (no cooldown).
  * while connected: clock check on every cycle (cooldown CLOCK_SYNC_COOLDOWN_S between
    attempts) and a timer read retry every TIMER_RETRY_S if step 2 failed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .acm.panel import ImplausibleTimers, Panel, PanelInfo, PanelState, configuration_key
from .acm.soap import ClockRejected, InvalidAccessCode
from .acm.status import Troubles
from .const import (
    CLOCK_SYNC_COOLDOWN_S,
    CLOCK_SYNC_MIN_DIFF_S,
    COMMAND_CONFIRM_S,
    CONF_AUTO_CLOCK,
    CONF_CONTROL,
    DOMAIN,
    MAX_SILENT_FAILURES,
    SCAN_INTERVAL_S,
    TIMER_RETRY_S,
    TROUBLES_EVERY,
)

_LOGGER = logging.getLogger(__name__)


def _local_now() -> dt.datetime:
    """HA local time without tzinfo (the panel clock is naive local time)."""
    return dt_util.now().replace(tzinfo=None)




@dataclass(frozen=True)
class ProsysData:
    state: PanelState
    troubles: Troubles | None


class ProsysCoordinator(DataUpdateCoordinator[ProsysData]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, panel: Panel) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=timedelta(seconds=SCAN_INTERVAL_S))
        self.panel = panel
        self.control = bool(entry.data.get(CONF_CONTROL, False))
        self._lock = threading.Lock()   # one request at a time towards the ACM
        self._cycle = 0
        self._failures = 0
        self._troubles: Troubles | None = None
        self._connected = False
        self._first_connect = True
        self._on_connect_running = False
        # monotonic times of the last attempts; None = not tried yet (time.monotonic() counts
        # from host boot, so 0.0 would block the first attempt after a reboot, 2026-11-21)
        self._last_clock_sync: float | None = None
        self._last_timer_try: float | None = None

    @property
    def info(self) -> PanelInfo:
        assert self.panel.info is not None
        return self.panel.info

    # --- polling --------------------------------------------------------------------
    def _poll(self) -> ProsysData:
        with self._lock:
            state = self.panel.read_state()
            if self._troubles is None or self._cycle % TROUBLES_EVERY == 0:
                self._troubles = self.panel.read_troubles()
        self._cycle += 1
        return ProsysData(state=state, troubles=self._troubles)

    async def _async_update_data(self) -> ProsysData:
        try:
            data = await self.hass.async_add_executor_job(self._poll)
        except InvalidAccessCode as err:
            # access code changed in the panel: start the HA re-authentication flow
            self._connected = False
            raise ConfigEntryAuthFailed("Remote access code rejected by the panel") from err
        except Exception as err:  # noqa: BLE001 - network/protocol errors from the ACM
            self._failures += 1
            if self.data is not None and self._failures < MAX_SILENT_FAILURES:
                _LOGGER.debug("ACM read failed (%s/%s), keeping last state: %s",
                              self._failures, MAX_SILENT_FAILURES, err)
                return self.data
            if self._connected:
                _LOGGER.warning("Panel unreachable through the ACM: %s", err)
            self._connected = False
            raise UpdateFailed(f"ACM not responding: {err}") from err
        self._failures = 0
        if not self._connected:
            self._connected = True
            self._schedule_on_connect()
        elif not self._on_connect_running:
            self._maybe_schedule_clock_sync(data)
            self._maybe_retry_timers()
        return data

    # --- connection restored ------------------------------------------------------------
    def _schedule_on_connect(self) -> None:
        first, self._first_connect = self._first_connect, False
        self._on_connect_running = True
        self.config_entry.async_create_background_task(
            self.hass, self._on_connect(first), f"{DOMAIN}_on_connect")

    async def _on_connect(self, first: bool) -> None:
        _LOGGER.info("Panel reachable (%s)", "setup" if first else "connection restored")
        try:
            if not first and await self._configuration_changed():
                return  # the integration is reloading
            await self._read_timers()
            self._last_clock_sync = None  # check the clock now, without cooldown
            if self.data is not None:
                self._maybe_schedule_clock_sync(self.data)
        finally:
            self._on_connect_running = False

    async def _configuration_changed(self) -> bool:
        old = self.info

        def rediscover() -> PanelInfo:
            with self._lock:
                return self.panel.discover(read_timers=False)

        try:
            new = await self.hass.async_add_executor_job(rediscover)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Re-reading the panel configuration failed: %s", err)
            self.panel.info = old
            return False
        if configuration_key(new) != configuration_key(old):
            _LOGGER.warning("Panel configuration changed (zones/partitions/labels): reloading")
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            return True
        self.panel.info = dataclasses.replace(new, timers=old.timers, system_label=old.system_label)
        return False

    async def _read_timers(self) -> None:
        if not self.panel.supports_timers:
            return
        self._last_timer_try = time.monotonic()

        def read() -> None:
            with self._lock:
                self.panel.refresh_timers()

        try:
            await self.hass.async_add_executor_job(read)
        except ImplausibleTimers as err:
            _LOGGER.warning("System timers not shown: %s", err)   # not retried
            return
        except Exception as err:  # noqa: BLE001 - timers are optional
            _LOGGER.warning("System timers not read (retry in %s s): %s", TIMER_RETRY_S, err)
            return
        self.async_update_listeners()

    def _maybe_retry_timers(self) -> None:
        if self.info.timers is not None or not self.panel.supports_timers:
            return
        if self._last_timer_try is not None and time.monotonic() - self._last_timer_try < TIMER_RETRY_S:
            return
        self._on_connect_running = True

        async def run() -> None:
            try:
                await self._read_timers()
            finally:
                self._on_connect_running = False

        self.config_entry.async_create_background_task(self.hass, run(), f"{DOMAIN}_timers")

    # --- clock ----------------------------------------------------------------------------
    def _maybe_schedule_clock_sync(self, data: ProsysData) -> None:
        """Automatic clock sync runs as a background task, never inside a refresh (the sync
        itself refreshes to confirm the new clock)."""
        if not (self.control and self.config_entry.options.get(CONF_AUTO_CLOCK, True)):
            return
        if (self._last_clock_sync is not None
                and time.monotonic() - self._last_clock_sync < CLOCK_SYNC_COOLDOWN_S):
            return
        clock = data.state.system.clock
        not_set = data.troubles is not None and data.troubles.clock_not_set
        off = clock is None or abs((_local_now() - clock).total_seconds()) > CLOCK_SYNC_MIN_DIFF_S
        if not (not_set or off):
            return
        _LOGGER.info("Setting panel clock (clock_not_set=%s, panel=%s)", not_set, clock)
        self._last_clock_sync = time.monotonic()

        async def run() -> None:
            try:
                await self.async_sync_clock()
            except HomeAssistantError as err:
                _LOGGER.warning("Panel clock sync failed: %s", err)

        self.config_entry.async_create_background_task(self.hass, run(), f"{DOMAIN}_clock_sync")

    # --- commands ---------------------------------------------------------------------
    async def async_command(self, func: Callable[[], object],
                            confirm: Callable[[ProsysData], bool] | None = None) -> None:
        """Run a panel command and wait until the polled state confirms it."""
        if not self.control:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="control_disabled")

        def run() -> None:
            with self._lock:
                func()

        try:
            await self.hass.async_add_executor_job(run)
        except ClockRejected as err:
            raise HomeAssistantError(translation_domain=DOMAIN,
                                     translation_key="clock_rejected") from err
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed",
                                     translation_placeholders={"error": str(err)}) from err
        if confirm is None:
            await self.async_request_refresh()
            return
        deadline = time.monotonic() + COMMAND_CONFIRM_S
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)  # no busy loop when the ACM fails fast
            await self.async_refresh()
            if self.data is not None and confirm(self.data):
                return
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_confirmed")

    async def async_sync_clock(self) -> dt.datetime:
        """Set the panel clock to HA local time and wait until the polled panel clock matches
        (minute resolution). Returns the confirmed panel clock."""

        def clock_ok(d: ProsysData) -> bool:
            c = d.state.system.clock
            return c is not None and abs((_local_now() - c).total_seconds()) < 90

        await self.async_command(lambda: self.panel.set_clock(_local_now()), clock_ok)
        return self.data.state.system.clock
