"""Occupancy binary sensors for Anonymous BLE Presence."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AnonPresenceConfigEntry, AnonPresenceCoordinator
from .engine import AreaCounts
from .entity import AnonPresenceEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnonPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an occupancy sensor for every area that has a proxy."""
    coordinator = entry.runtime_data
    known_areas: set[str] = set()

    @callback
    def _async_add_new() -> None:
        area_registry = ar.async_get(hass)
        new = []
        for area_id in sorted(coordinator.data.areas.keys() - known_areas):
            known_areas.add(area_id)
            area = area_registry.async_get_area(area_id)
            new.append(
                AreaOccupiedSensor(coordinator, area_id, area.name if area else area_id)
            )
        if new:
            async_add_entities(new)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class AreaOccupiedSensor(AnonPresenceEntity, BinarySensorEntity):
    """On while the area has a visitor or a household device."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_translation_key = "area_occupied"

    def __init__(
        self, coordinator: AnonPresenceCoordinator, area_id: str, area_name: str
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            f"area_{area_id}_occupied",
            f"binary_sensor.{area_id}_ble_occupied",
        )
        self._area_id = area_id
        self._attr_translation_placeholders = {"area": area_name}

    @property
    def _counts(self) -> AreaCounts | None:
        return self.coordinator.data.areas.get(self._area_id)

    @property
    def available(self) -> bool:
        """Unavailable once the area has no proxy left."""
        return super().available and self._counts is not None

    @property
    def is_on(self) -> bool | None:
        """Return True if anyone (visitor or household) is in the area."""
        if (counts := self._counts) is None:
            return None
        return counts.devices + counts.household > 0

    def _state_key(self) -> Any:
        return self.is_on
