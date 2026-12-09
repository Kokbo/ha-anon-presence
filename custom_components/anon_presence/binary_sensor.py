"""Occupancy binary sensors for Anonymous BLE Presence."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .coordinator import AnonPresenceConfigEntry, AnonPresenceCoordinator
from .engine import AreaCounts
from .entity import AnonPresenceEntity, async_remove_stale_entities

PARALLEL_UPDATES = 0

COMBINED_PREFIX = "combined_"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnonPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an occupancy sensor per area, and a combined one per area with sensors."""
    coordinator = entry.runtime_data
    area_registry = ar.async_get(hass)

    combined = [
        CombinedOccupiedSensor(coordinator, area_id, area.name)
        for area_id in sorted(coordinator.area_sensors)
        if (area := area_registry.async_get_area(area_id)) is not None
    ]
    async_remove_stale_entities(
        hass,
        entry,
        Platform.BINARY_SENSOR,
        f"{entry.entry_id}_{COMBINED_PREFIX}",
        {entity.unique_id for entity in combined if entity.unique_id},
    )
    async_add_entities(combined)

    known_areas: set[str] = set()

    @callback
    def _async_add_new() -> None:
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


class _HeldOccupancy(AnonPresenceEntity, BinarySensorEntity):
    """Occupancy that stays on for `occupied_hold` seconds after it clears."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(
        self,
        coordinator: AnonPresenceCoordinator,
        key: str,
        entity_id: str,
        area_id: str,
        area_name: str,
    ) -> None:
        """Initialize."""
        super().__init__(coordinator, key, entity_id)
        self._area_id = area_id
        self._attr_translation_placeholders = {"area": area_name}
        self._on = False
        self._cancel_hold: CALLBACK_TYPE | None = None

    def _raw(self) -> bool | None:
        """Return whether the area is occupied right now (None: unknown)."""
        raise NotImplementedError

    @property
    def _counts(self) -> AreaCounts | None:
        return self.coordinator.data.areas.get(self._area_id)

    @property
    def is_on(self) -> bool | None:
        """Return True while occupied, or within the hold after that."""
        if self._raw() is None:
            return None
        return self._on

    @callback
    def _evaluate(self) -> None:
        raw = self._raw()
        hold = self.coordinator.occupied_hold
        if raw:
            self._stop_hold()
            self._on = True
        elif self._on and hold > 0:
            if self._cancel_hold is None:
                self._cancel_hold = async_call_later(
                    self.hass, hold, self._async_hold_expired
                )
        else:
            self._stop_hold()
            self._on = False

    @callback
    def _async_hold_expired(self, _now: Any) -> None:
        self._cancel_hold = None
        self._on = False
        self._handle_coordinator_update()

    @callback
    def _stop_hold(self) -> None:
        if self._cancel_hold is not None:
            self._cancel_hold()
            self._cancel_hold = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._evaluate()
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        """Start from the current occupancy."""
        self._on = bool(self._raw())
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the hold timer."""
        self._stop_hold()
        await super().async_will_remove_from_hass()

    def _state_key(self) -> Any:
        return self.is_on


class AreaOccupiedSensor(_HeldOccupancy):
    """On while the area has a visitor or a household device."""

    _attr_translation_key = "area_occupied"

    def __init__(
        self, coordinator: AnonPresenceCoordinator, area_id: str, area_name: str
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            f"area_{area_id}_occupied",
            f"binary_sensor.{area_id}_ble_occupied",
            area_id,
            area_name,
        )

    @property
    def available(self) -> bool:
        """Unavailable once the area has no proxy or learned pattern left."""
        return super().available and self._counts is not None

    def _raw(self) -> bool | None:
        if (counts := self._counts) is None:
            return None
        return counts.devices + counts.household > 0


class CombinedOccupiedSensor(_HeldOccupancy):
    """Presence sensors, or a phone backed by recent presence.

    On while one of the area's presence sensors (mmWave, motion) is on, or
    while the area has a phone and a presence sensor was on within the
    motion window. A phone alone, such as one left on a desk, does not keep
    the area occupied.
    """

    _attr_translation_key = "area_combined"

    def __init__(
        self, coordinator: AnonPresenceCoordinator, area_id: str, area_name: str
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            f"{COMBINED_PREFIX}{area_id}",
            f"binary_sensor.{area_id}_combined_occupied",
            area_id,
            area_name,
        )
        self._cancel_recheck: CALLBACK_TYPE | None = None

    def _raw(self) -> bool:
        coordinator = self.coordinator
        if coordinator.presence_on(self._area_id):
            return True
        counts = self._counts
        if counts is None or counts.devices + counts.household == 0:
            return False
        until = coordinator.presence_recent_until(self._area_id)
        return until is not None and until > coordinator.now()

    @callback
    def _evaluate(self) -> None:
        super()._evaluate()
        self._stop_recheck()
        coordinator = self.coordinator
        if coordinator.presence_on(self._area_id):
            return
        until = coordinator.presence_recent_until(self._area_id)
        if until is not None and (delay := until - coordinator.now()) > 0:
            self._cancel_recheck = async_call_later(
                self.hass, delay, self._async_recheck
            )

    @callback
    def _async_recheck(self, _now: Any) -> None:
        self._cancel_recheck = None
        self._handle_coordinator_update()

    @callback
    def _stop_recheck(self) -> None:
        if self._cancel_recheck is not None:
            self._cancel_recheck()
            self._cancel_recheck = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the timers."""
        self._stop_recheck()
        await super().async_will_remove_from_hass()
