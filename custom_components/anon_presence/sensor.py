"""Count sensors for Anonymous BLE Presence."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .coordinator import AnonPresenceConfigEntry, AnonPresenceCoordinator
from .engine import AreaCounts, Snapshot
from .entity import AnonPresenceEntity

PARALLEL_UPDATES = 0

AREA_ATTRIBUTES = ("apple", "samsung", "android", "household", "stationary")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnonPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the global sensors now, area and scanner sensors as they appear."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            *(
                GlobalCountSensor(coordinator, key, getter)
                for key, getter in (
                    ("total", lambda snap: snap.total),
                    ("visitors", lambda snap: snap.visitors),
                    ("unassigned", lambda snap: snap.unassigned),
                )
            ),
            DevicesSensor(coordinator),
        ]
    )

    known_areas: set[str] = set()
    known_scanners: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new: list[SensorEntity] = []
        area_registry = ar.async_get(hass)
        for area_id in sorted(coordinator.data.areas.keys() - known_areas):
            known_areas.add(area_id)
            area = area_registry.async_get_area(area_id)
            new.append(
                AreaDevicesSensor(coordinator, area_id, area.name if area else area_id)
            )
        for source in sorted(coordinator.scanners.keys() - known_scanners):
            known_scanners.add(source)
            new.append(
                ScannerHeardSensor(
                    coordinator, source, coordinator.scanners[source].name
                )
            )
        if new:
            async_add_entities(new)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class GlobalCountSensor(AnonPresenceEntity, SensorEntity):
    """Total, visitors or unassigned count."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: AnonPresenceCoordinator,
        key: str,
        getter: Callable[[Snapshot], int],
    ) -> None:
        """Initialize."""
        super().__init__(coordinator, key, f"sensor.anon_presence_{key}")
        self._attr_translation_key = key
        self._getter = getter

    @property
    def native_value(self) -> int:
        """Return the count."""
        return self._getter(self.coordinator.data)

    def _state_key(self) -> Any:
        return self.native_value


class AreaDevicesSensor(AnonPresenceEntity, SensorEntity):
    """Visitors (non-stationary, non-household) assigned to one area."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "area_devices"
    _unrecorded_attributes = frozenset(AREA_ATTRIBUTES)

    def __init__(
        self, coordinator: AnonPresenceCoordinator, area_id: str, area_name: str
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator, f"area_{area_id}", f"sensor.{area_id}_ble_devices"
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
    def native_value(self) -> int | None:
        """Return the visitor count."""
        return counts.devices if (counts := self._counts) else None

    @property
    def extra_state_attributes(self) -> dict[str, int] | None:
        """Return the breakdown (not recorded)."""
        if (counts := self._counts) is None:
            return None
        values = asdict(counts)
        return {name: values[name] for name in AREA_ATTRIBUTES}

    def _state_key(self) -> Any:
        return self._counts


class DevicesSensor(AnonPresenceEntity, SensorEntity):
    """Every device the engine tracks, with what it counts as and why.

    The list holds no addresses and no signal levels, so it changes only when
    a device's status, room, proxy or reason changes. It is not recorded.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "devices"
    _unrecorded_attributes = frozenset({"devices", "omitted"})

    def __init__(self, coordinator: AnonPresenceCoordinator) -> None:
        """Initialize."""
        super().__init__(coordinator, "devices", "sensor.anon_presence_devices")

    @property
    def native_value(self) -> int:
        """Return the number of devices listed."""
        return len(self.coordinator.data.devices)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the devices (not recorded)."""
        return self.coordinator.describe_devices(self.coordinator.data.devices)

    def _state_key(self) -> Any:
        return (self.coordinator.data.devices, self.coordinator.scanners)


class ScannerHeardSensor(AnonPresenceEntity, SensorEntity):
    """Classified addresses a proxy heard in the last poll."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "scanner_heard"

    def __init__(
        self, coordinator: AnonPresenceCoordinator, source: str, name: str
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            f"scanner_{source.replace(':', '').lower()}",
            f"sensor.anon_presence_{slugify(name)}_heard",
        )
        self._source = source
        self._attr_translation_placeholders = {"scanner": name}

    @property
    def available(self) -> bool:
        """Unavailable while the proxy is not registered with Bluetooth."""
        return super().available and self._source in self.coordinator.data.heard

    @property
    def native_value(self) -> int | None:
        """Return the count."""
        return self.coordinator.data.heard.get(self._source)

    def _state_key(self) -> Any:
        return self.native_value
