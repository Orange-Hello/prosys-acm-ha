"""One alarm panel entity per partition (arm away / arm home / disarm)."""

from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProsysConfigEntry
from .acm.panel import PartitionInfo
from .const import CONF_USER_CODE, DOMAIN
from .coordinator import ProsysCoordinator, ProsysData
from .entity import ProsysEntity


async def async_setup_entry(hass: HomeAssistant, entry: ProsysConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(ProsysPartition(coordinator, p) for p in coordinator.info.partitions)


class ProsysPartition(ProsysEntity, AlarmControlPanelEntity):
    def __init__(self, coordinator: ProsysCoordinator, partition: PartitionInfo) -> None:
        super().__init__(coordinator, f"partition_{partition.number}")
        self._number = partition.number
        self._attr_name = partition.label
        self._attr_translation_key = "partition"
        self._code = coordinator.config_entry.data.get(CONF_USER_CODE) or None
        if self._code:
            self._attr_code_format = CodeFormat.NUMBER
        self._attr_code_arm_required = bool(self._code)
        features = AlarmControlPanelEntityFeature(0)
        if coordinator.control:
            features |= AlarmControlPanelEntityFeature.ARM_AWAY
            # Stay only where it differs from full arming: interior zones (types 6-10) or
            # Entry Follower + Stay (20); from the current discovery, never stored
            if coordinator.panel.has_stay_zones(partition.number):
                features |= AlarmControlPanelEntityFeature.ARM_HOME
        self._attr_supported_features = features

    def _partition(self, data: ProsysData):
        return data.state.system.partitions[self._number - 1]

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        data = self.coordinator.data
        p = self._partition(data)
        if p.alarm:
            return AlarmControlPanelState.TRIGGERED
        if (p.armed or p.stay) and self._entry_delay(data):
            return AlarmControlPanelState.PENDING
        if p.armed:
            return AlarmControlPanelState.ARMED_AWAY
        if p.stay:
            return AlarmControlPanelState.ARMED_HOME
        if self._exit_delay(data):
            return AlarmControlPanelState.ARMING
        return AlarmControlPanelState.DISARMED

    def _entry_delay(self, data: ProsysData) -> bool:
        """Entry delay running: an armed entry/exit zone of the partition is open and the
        partition has no alarm yet (an open entry zone gives the alarm after the entry delay)."""
        for z in self.coordinator.info.zones:
            st = data.state.zones.get(z.number)
            if (z.partition == self._number and z.entry_exit and st is not None
                    and st.open and st.armed and not st.bypassed):
                return True
        return False

    def _exit_delay(self, data: ProsysData) -> bool:
        """Exit delay: zones of the partition armed, partition bit not yet."""
        zones = [z.number for z in self.coordinator.info.zones if z.partition == self._number]
        return any(data.state.zones[n].armed for n in zones if n in data.state.zones)

    @property
    def extra_state_attributes(self) -> dict:
        p = self._partition(self.coordinator.data)
        return {"ready": p.ready, "partition": self._number}

    def _check_code(self, code: str | None) -> None:
        if self._code and code != self._code:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_code")

    def _check_ready(self, stay: bool) -> None:
        """The panel ignores arming a partition that is not ready (HA test 2026-11-20 21:18):
        refuse up front and name the open zones. Bypassed zones do not block arming; for stay
        an open interior zone is left to the panel (it is not armed in stay)."""
        data = self.coordinator.data
        if self._partition(data).ready:
            return
        open_zones = [z.label for z in self.coordinator.info.zones
                      if z.partition == self._number and (st := data.state.zones.get(z.number))
                      and st.open and not st.bypassed and not (stay and z.interior)]
        if not open_zones and stay:
            return
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_ready",
            translation_placeholders={"partition": self.name or str(self._number),
                                      "zones": ", ".join(open_zones) or "-"})

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        self._check_code(code)
        await self.coordinator.async_command(
            lambda: self.coordinator.panel.disarm(self._number),
            lambda d: not (self._partition(d).armed or self._partition(d).stay))

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        self._check_code(code)
        self._check_ready(stay=False)
        await self.coordinator.async_command(
            lambda: self.coordinator.panel.arm_away(self._number),
            lambda d: self._partition(d).armed or self._exit_delay(d))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        self._check_code(code)
        self._check_ready(stay=True)
        await self.coordinator.async_command(
            lambda: self.coordinator.panel.arm_home(self._number),
            lambda d: self._partition(d).stay or self._exit_delay(d))
