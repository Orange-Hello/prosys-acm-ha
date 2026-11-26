"""Base entity: one device per panel."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ProsysCoordinator


class ProsysEntity(CoordinatorEntity[ProsysCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: ProsysCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        info = coordinator.info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            manufacturer="Risco",
            model=info.model.name,
            sw_version=info.version.strip(),
            name=info.system_label or info.model.name,
        )
