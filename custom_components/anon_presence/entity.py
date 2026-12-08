"""Base entity for Anonymous BLE Presence."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, TITLE
from .coordinator import AnonPresenceCoordinator


class AnonPresenceEntity(CoordinatorEntity[AnonPresenceCoordinator]):
    """Entity that writes its state only when its own value changed."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: AnonPresenceCoordinator, key: str, entity_id: str
    ) -> None:
        """Set unique ID, the suggested entity ID and the service device."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self.entity_id = entity_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=TITLE,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._written: Any = None

    def _state_key(self) -> Any:
        """Everything this entity shows; a write happens only when it changes."""
        raise NotImplementedError

    @callback
    def _handle_coordinator_update(self) -> None:
        key = (self.available, self._state_key())
        if key == self._written:
            return
        self._written = key
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        """Remember what was written first."""
        await super().async_added_to_hass()
        self._written = (self.available, self._state_key())

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to in-place entity ID changes (Home Assistant 2026.11+).

        Nothing here is keyed on the entity ID, so there is nothing to move.
        Without this method, Home Assistant removes and re-adds the entity
        on a rename; that fallback ends in 2027.11.
        """
