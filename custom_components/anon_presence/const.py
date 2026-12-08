"""Constants for Anonymous BLE Presence."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "anon_presence"
TITLE: Final = "Anonymous BLE Presence"

POLL_INTERVAL: Final = timedelta(seconds=2)
PUBLISH_INTERVAL: Final = 5.0
"""Seconds between state publications at most."""

PRIVATE_BLE_DEVICE_DOMAIN: Final = "private_ble_device"

# Options
CONF_MIN_RSSI: Final = "min_rssi"
CONF_SWITCH_DB: Final = "switch_db"
CONF_SWITCH_CYCLES: Final = "switch_cycles"
CONF_STATIONARY_HOURS: Final = "stationary_hours"
CONF_SCANNERS: Final = "scanners"
"""Per-scanner settings: {source MAC: {"area": area_id | None, "offset": dB}}."""
CONF_SCANNER: Final = "scanner"
CONF_AREA: Final = "area"
CONF_OFFSET: Final = "offset"
CONF_IRKS: Final = "irks"
"""Known IRKs, stored as hex strings."""
CONF_USE_PRIVATE_BLE_DEVICE: Final = "use_private_ble_device"
CONF_KNOWN_DEVICES_MODE: Final = "known_devices_mode"
""""household" (count apart) or "ignore" (drop completely); see engine.KnownDevices."""

DEFAULT_MIN_RSSI: Final = -85.0
DEFAULT_SWITCH_DB: Final = 4.0
DEFAULT_SWITCH_CYCLES: Final = 3
DEFAULT_STATIONARY_HOURS: Final = 3.0
DEFAULT_USE_PRIVATE_BLE_DEVICE: Final = True
DEFAULT_KNOWN_DEVICES_MODE: Final = "household"

# Actions
SERVICE_CALIBRATE: Final = "calibrate"
ATTR_AREA: Final = "area"
ATTR_DURATION: Final = "duration"
DEFAULT_CALIBRATION_SECONDS: Final = 60
SERVICE_EXPLAIN: Final = "explain"
ATTR_NOTIFY: Final = "notify"

ISSUE_SCANNERS_WITHOUT_AREA: Final = "scanners_without_area"
