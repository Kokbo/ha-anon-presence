"""Coordinator: poll the Bluetooth scanners every 2 s and publish counts."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
from typing import Any

from homeassistant.components import bluetooth, persistent_notification
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_AREA,
    CONF_IRKS,
    CONF_KNOWN_DEVICES_MODE,
    CONF_MIN_RSSI,
    CONF_OFFSET,
    CONF_SCANNERS,
    CONF_STATIONARY_HOURS,
    CONF_SWITCH_CYCLES,
    CONF_SWITCH_DB,
    CONF_USE_PRIVATE_BLE_DEVICE,
    DEFAULT_KNOWN_DEVICES_MODE,
    DEFAULT_MIN_RSSI,
    DEFAULT_STATIONARY_HOURS,
    DEFAULT_SWITCH_CYCLES,
    DEFAULT_SWITCH_DB,
    DEFAULT_USE_PRIVATE_BLE_DEVICE,
    DOMAIN,
    ISSUE_SCANNERS_WITHOUT_AREA,
    POLL_INTERVAL,
    PRIVATE_BLE_DEVICE_DOMAIN,
    PUBLISH_INTERVAL,
    TITLE,
)
from .engine import (
    EngineConfig,
    Explanation,
    KnownDevices,
    PresenceEngine,
    Snapshot,
    TrackView,
    median,
    parse_irk,
)
from .explain import MAX_LISTED, Context, describe, markdown, ordered

_LOGGER = logging.getLogger(__name__)

MONOTONIC_TIME = bluetooth.MONOTONIC_TIME

type AnonPresenceConfigEntry = ConfigEntry[AnonPresenceCoordinator]

# Offsets from a proxy's Bluetooth MAC to its network MAC. ESP32s derive
# their MACs from one base: Wi-Fi = base, Bluetooth = base + 2, Ethernet =
# base + 3. Most likely first.
_NETWORK_MAC_OFFSETS = (-2, 1, -1, 0, -3, 2)


def engine_config(options: Mapping[str, Any]) -> EngineConfig:
    """Build the engine configuration from the entry options."""
    return EngineConfig(
        min_rssi=float(options.get(CONF_MIN_RSSI, DEFAULT_MIN_RSSI)),
        switch_db=float(options.get(CONF_SWITCH_DB, DEFAULT_SWITCH_DB)),
        switch_cycles=int(options.get(CONF_SWITCH_CYCLES, DEFAULT_SWITCH_CYCLES)),
        stationary_hours=float(
            options.get(CONF_STATIONARY_HOURS, DEFAULT_STATIONARY_HOURS)
        ),
        known_devices=KnownDevices(
            options.get(CONF_KNOWN_DEVICES_MODE, DEFAULT_KNOWN_DEVICES_MODE)
        ),
    )


def uses_private_ble_device(options: Mapping[str, Any]) -> bool:
    """Return True if the Private BLE Device keys count as known devices."""
    return bool(
        options.get(CONF_USE_PRIVATE_BLE_DEVICE, DEFAULT_USE_PRIVATE_BLE_DEVICE)
    )


@callback
def private_ble_device_names(hass: HomeAssistant) -> dict[bytes, str]:
    """Return the title of the Private BLE Device entry of each IRK."""
    names: dict[bytes, str] = {}
    for entry in hass.config_entries.async_entries(PRIVATE_BLE_DEVICE_DOMAIN):
        if (value := entry.data.get("irk")) and (irk := parse_irk(str(value))):
            names.setdefault(irk, entry.title)
    return names


@callback
def private_ble_device_irks(hass: HomeAssistant) -> frozenset[bytes]:
    """Return the IRKs of all Private BLE Device entries."""
    return frozenset(private_ble_device_names(hass))


def _mac_with_offset(mac: str, offset: int) -> str | None:
    try:
        value = int(mac.replace(":", "").replace("-", ""), 16) + offset
    except ValueError:
        return None
    if not 0 <= value < 1 << 48:
        return None
    return ":".join(f"{(value >> shift) & 0xFF:02X}" for shift in range(40, -8, -8))


def _devices_with_connections(
    device_registry: dr.DeviceRegistry, connections: set[tuple[str, str]]
) -> list[dr.DeviceEntry]:
    """Return every device that has one of the connections."""
    # async_get_devices exists since HA 2026.8; async_get_device is deprecated
    # there (and stops working in 2027.8) but is all that older versions have.
    if (get_devices := getattr(device_registry, "async_get_devices", None)) is not None:
        devices: list[dr.DeviceEntry] = get_devices(connections=connections)
        return devices
    found: dict[str, dr.DeviceEntry] = {}
    for connection in connections:
        if device := device_registry.async_get_device(connections={connection}):
            found[device.id] = device
    return list(found.values())


@dataclass(frozen=True, slots=True)
class ScannerInfo:
    """A proxy as this integration sees it."""

    source: str
    name: str
    area_id: str | None
    detected_area_id: str | None
    offset: float


@dataclass(slots=True)
class CalibrationSession:
    """Collect per-scanner RSSI of tracks heard by an area's scanners."""

    area_id: str
    area_scanners: frozenset[str]
    samples: dict[int, dict[str, list[float]]] = field(default_factory=dict)
    categories: dict[int, str] = field(default_factory=dict)
    household: dict[int, bool] = field(default_factory=dict)

    def sample(self, views: list[TrackView]) -> None:
        """Record one poll's medians for every present, moving track."""
        for view in views:
            if view.stationary or not view.present:
                continue
            if not self.area_scanners & view.raw_rssi.keys():
                continue
            per_scanner = self.samples.setdefault(view.track_id, {})
            for source, rssi in view.raw_rssi.items():
                per_scanner.setdefault(source, []).append(rssi)
            self.categories[view.track_id] = view.category.value
            self.household[view.track_id] = view.household

    def result(
        self, scanners: Mapping[str, ScannerInfo], duration: float
    ) -> dict[str, Any]:
        """Per scanner, the median RSSI of the strongest track in the area."""

        def strength(track_id: int) -> float:
            per_scanner = self.samples[track_id]
            return max(
                median(values) + _offset(scanners, source)
                for source, values in per_scanner.items()
                if source in self.area_scanners
            )

        candidates = [
            track_id
            for track_id, per_scanner in self.samples.items()
            if self.area_scanners & per_scanner.keys()
        ]
        response: dict[str, Any] = {
            "area": self.area_id,
            "duration": duration,
            "device": None,
            "scanners": [],
        }
        if not candidates:
            return response
        best = max(candidates, key=strength)
        response["device"] = {
            "category": self.categories[best],
            "household": self.household[best],
        }
        rows = []
        for source, values in self.samples[best].items():
            info = scanners.get(source)
            raw = median(values)
            offset = _offset(scanners, source)
            rows.append(
                {
                    "scanner": info.name if info else source,
                    "source": source,
                    "area": info.area_id if info else None,
                    "offset": offset,
                    "median_rssi": round(raw, 1),
                    "adjusted_rssi": round(raw + offset, 1),
                    "samples": len(values),
                }
            )
        rows.sort(key=lambda row: row["adjusted_rssi"], reverse=True)
        response["scanners"] = rows
        return response


def _offset(scanners: Mapping[str, ScannerInfo], source: str) -> float:
    info = scanners.get(source)
    return info.offset if info else 0.0


class AnonPresenceCoordinator(DataUpdateCoordinator[Snapshot]):
    """Run the presence engine on a 2 s timer; publish at most every 5 s."""

    config_entry: AnonPresenceConfigEntry

    def __init__(self, hass: HomeAssistant, entry: AnonPresenceConfigEntry) -> None:
        """Create the engine from the entry options."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
            always_update=False,
        )
        options = entry.options
        self._own_irks = [
            irk for value in options.get(CONF_IRKS, []) if (irk := parse_irk(value))
        ]
        self._pbd_irks = (
            private_ble_device_irks(hass)
            if uses_private_ble_device(options)
            else frozenset()
        )
        # Deduplicated here, so the engine numbers the keys the same way.
        self._irks = list(dict.fromkeys([*self._own_irks, *sorted(self._pbd_irks)]))
        self.engine = PresenceEngine(engine_config(options), irks=self._irks)
        self.scanners: dict[str, ScannerInfo] = {}
        self._ha_scanners: list[bluetooth.BaseHaScanner] = []
        self._scanner_sources: frozenset[str] | None = None
        self._registry_dirty = True
        self._last_publish: float | None = None
        self._calibrations: list[CalibrationSession] = []
        self._issue_scanners: tuple[str, ...] | None = None

    @callback
    def async_start(self) -> None:
        """Subscribe to Bluetooth, registry and Private BLE Device changes."""
        entry = self.config_entry
        entry.async_on_unload(
            bluetooth.async_register_callback(
                self.hass,
                self._async_seen,
                bluetooth.BluetoothCallbackMatcher(connectable=False),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        entry.async_on_unload(
            self.hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._async_registry_changed
            )
        )
        entry.async_on_unload(
            self.hass.bus.async_listen(
                ar.EVENT_AREA_REGISTRY_UPDATED, self._async_registry_changed
            )
        )
        if uses_private_ble_device(entry.options):
            entry.async_on_unload(
                async_dispatcher_connect(
                    self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._async_entry_changed
                )
            )

    @callback
    def _async_seen(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Note when a new address shows up (preferred source only)."""
        self.engine.note_address(service_info.address, service_info.time)

    @callback
    def _async_registry_changed(self, event: Event[Any]) -> None:
        self._registry_dirty = True

    @callback
    def _async_entry_changed(
        self, change: ConfigEntryChange, entry: ConfigEntry
    ) -> None:
        """Reload when the Private BLE Device keys change."""
        if entry.domain != PRIVATE_BLE_DEVICE_DOMAIN:
            return
        if private_ble_device_irks(self.hass) != self._pbd_irks:
            _LOGGER.debug("Private BLE Device keys changed, reloading")
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def _async_update_data(self) -> Snapshot:
        """Poll the scanners; return a new snapshot only when it is due."""
        now = MONOTONIC_TIME()
        self._refresh_scanners()
        self.engine.poll(self._ha_scanners, now)
        if self._calibrations:
            views = self.engine.tracks(now)
            for session in self._calibrations:
                session.sample(views)

        snapshot = self.engine.snapshot(now)
        if self.data is not None:
            if snapshot == self.data:
                return self.data
            if (
                self._last_publish is not None
                and now - self._last_publish < PUBLISH_INTERVAL
            ):
                return self.data  # changed, but published too recently
        self._last_publish = now
        return snapshot

    # -- scanners and areas --------------------------------------------------

    @callback
    def _refresh_scanners(self) -> None:
        scanners = bluetooth.async_current_scanners(self.hass)
        self._ha_scanners = scanners
        sources = frozenset(scanner.source for scanner in scanners)
        if sources == self._scanner_sources and not self._registry_dirty:
            return
        self._scanner_sources = sources
        self._registry_dirty = False
        self._resolve_scanners(scanners)

    @callback
    def _resolve_scanners(self, scanners: list[bluetooth.BaseHaScanner]) -> None:
        """Map every scanner to an area: option override, else its device's."""
        device_registry = dr.async_get(self.hass)
        area_registry = ar.async_get(self.hass)
        settings: Mapping[str, Mapping[str, Any]] = self.config_entry.options.get(
            CONF_SCANNERS, {}
        )
        infos: dict[str, ScannerInfo] = {}
        for scanner in scanners:
            source = scanner.source
            bt_device, mac_device = self._find_devices(device_registry, source)
            detected = (bt_device.area_id if bt_device else None) or (
                mac_device.area_id if mac_device else None
            )
            own = settings.get(source, {})
            area_id = own.get(CONF_AREA) or detected
            if area_id and area_registry.async_get_area(area_id) is None:
                area_id = None
            device = mac_device or bt_device
            name = (
                (device.name_by_user or device.name) if device else None
            ) or scanner.name
            infos[source] = ScannerInfo(
                source=source,
                name=name,
                area_id=area_id,
                detected_area_id=detected,
                offset=float(own.get(CONF_OFFSET, 0.0)),
            )
        self.scanners = infos
        self.engine.set_scanners(
            {source: info.area_id for source, info in infos.items()},
            {source: info.offset for source, info in infos.items()},
        )
        self._update_issue(
            [info.name for info in infos.values() if info.area_id is None]
        )

    @staticmethod
    def _find_devices(
        device_registry: dr.DeviceRegistry, source: str
    ) -> tuple[dr.DeviceEntry | None, dr.DeviceEntry | None]:
        """Find the bluetooth device and the network (ESPHome, Shelly) device.

        Connections are not unique across config entries, so several devices
        can match one; a device that has an area wins.
        """
        bluetooth_connections = [
            (dr.CONNECTION_BLUETOOTH, source.upper()),
            (dr.CONNECTION_BLUETOOTH, source.lower()),
        ]
        network_connections = [
            (dr.CONNECTION_NETWORK_MAC, mac.lower())
            for offset in _NETWORK_MAC_OFFSETS
            if (mac := _mac_with_offset(source, offset)) is not None
        ]
        devices = _devices_with_connections(
            device_registry, {*bluetooth_connections, *network_connections}
        )

        def pick(connections: list[tuple[str, str]]) -> dr.DeviceEntry | None:
            for connection in connections:  # most likely first
                matches = [d for d in devices if connection in d.connections]
                if matches:
                    return next((d for d in matches if d.area_id), matches[0])
            return None

        return pick(bluetooth_connections), pick(network_connections)

    @callback
    def _update_issue(self, names: list[str]) -> None:
        """Raise (or clear) one repair issue listing scanners without an area."""
        key = tuple(sorted(names))
        if key == self._issue_scanners:
            return
        self._issue_scanners = key
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA)
        if key:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_SCANNERS_WITHOUT_AREA,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_SCANNERS_WITHOUT_AREA,
                translation_placeholders={
                    "scanners": "\n".join(f"- {name}" for name in key)
                },
            )

    # -- explanations ----------------------------------------------------------

    @callback
    def explain_context(self) -> Context:
        """Names of proxies, rooms and known keys, for the explanation text."""
        area_registry = ar.async_get(self.hass)
        room_names: dict[str, str] = {}
        for info in self.scanners.values():
            if info.area_id and (area := area_registry.async_get_area(info.area_id)):
                room_names[info.area_id] = area.name
        pbd_names = (
            private_ble_device_names(self.hass)
            if uses_private_ble_device(self.config_entry.options)
            else {}
        )
        own: dict[bytes, int] = {}
        for number, irk in enumerate(self._own_irks, 1):
            own.setdefault(irk, number)
        return Context(
            config=self.engine.config,
            proxy_names={source: info.name for source, info in self.scanners.items()},
            proxy_rooms={
                source: room_names.get(info.area_id) if info.area_id else None
                for source, info in self.scanners.items()
            },
            room_names=room_names,
            key_labels=[
                f'the key of Private BLE Device "{pbd_names[irk]}"'
                if irk in pbd_names
                else f"key {own.get(irk, '?')} in the options"
                for irk in self._irks
            ],
        )

    @callback
    def describe_devices(self, devices: tuple[Explanation, ...]) -> dict[str, Any]:
        """Return the Devices sensor's attributes: at most MAX_LISTED devices."""
        ctx = self.explain_context()
        rows = [describe(exp, ctx) for exp in ordered(devices, ctx)[:MAX_LISTED]]
        return {"devices": rows, "omitted": max(0, len(devices) - MAX_LISTED)}

    @callback
    def async_explain(self, notify: bool) -> dict[str, Any]:
        """Explain every device, with signal levels; optionally notify."""
        ctx = self.explain_context()
        explanations = self.engine.explain(MONOTONIC_TIME(), with_signals=True)
        rows = [describe(exp, ctx) for exp in ordered(explanations, ctx)]
        stats = self.engine.stats()
        not_listed = {
            "not_phone_like": stats["ignored_addresses"],
            "known_ignored": stats["excluded_known_addresses"],
        }
        if notify:
            persistent_notification.async_create(
                self.hass,
                markdown(rows, not_listed),
                title=f"{TITLE}: devices",
                notification_id=f"{DOMAIN}_devices",
            )
        return {"devices": rows, "not_listed": not_listed}

    @callback
    def map_data(self) -> dict[str, Any]:
        """Return the proxy map: every proxy, and every device with its signals.

        Proxies are numbered (`p0`, `p1`, ...) in a fixed order instead of
        by their Bluetooth MAC. Devices are keyed by track (`t3`), or by
        position while they wait for one (`w1`). At most MAX_LISTED devices,
        counted ones first.
        """
        ctx = self.explain_context()
        sources = sorted(self.scanners)
        proxy_ids = {source: f"p{index}" for index, source in enumerate(sources)}
        explanations = ordered(
            self.engine.explain(MONOTONIC_TIME(), with_signals=True), ctx
        )
        devices: list[dict[str, Any]] = []
        waiting = 0
        for exp in explanations[:MAX_LISTED]:
            if exp.track_id is None:
                waiting += 1
                key = f"w{waiting}"
            else:
                key = f"t{exp.track_id}"
            row = describe(exp, ctx)
            devices.append(
                {
                    "key": key,
                    "id": exp.track_id,
                    "type": row["type"],
                    "status": row["status"],
                    "room": row["room"],
                    "why": row["why"],
                    "links": [
                        {
                            "proxy": proxy_ids[source],
                            "rssi": round(rssi),
                            "nearest": source == exp.scanner,
                        }
                        for source, rssi in exp.signals
                        if source in proxy_ids
                    ],
                }
            )
        return {
            "proxies": [
                {
                    "id": proxy_ids[source],
                    "name": self.scanners[source].name,
                    "room": ctx.proxy_rooms.get(source),
                }
                for source in sources
            ],
            "devices": devices,
            "omitted": max(0, len(explanations) - MAX_LISTED),
            "min_rssi": self.engine.config.min_rssi,
        }

    # -- calibration -----------------------------------------------------------

    async def async_calibrate(self, area_id: str, duration: float) -> dict[str, Any]:
        """Sample for `duration` seconds and report the strongest track."""
        area_scanners = frozenset(
            source for source, info in self.scanners.items() if info.area_id == area_id
        )
        if not area_scanners:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_scanner_in_area",
                translation_placeholders={"area": area_id},
            )
        session = CalibrationSession(area_id, area_scanners)
        self._calibrations.append(session)
        try:
            await self._async_wait(duration)
        finally:
            self._calibrations.remove(session)
        return session.result(self.scanners, duration)

    async def _async_wait(self, duration: float) -> None:
        """Wait while polls collect samples (patched in tests)."""
        await asyncio.sleep(duration)
