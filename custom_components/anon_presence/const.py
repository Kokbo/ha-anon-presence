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
"""Per-scanner settings: {source MAC: {"area", "offset", "min_rssi", "ignore"}}."""
CONF_SCANNER: Final = "scanner"
CONF_AREA: Final = "area"
CONF_OFFSET: Final = "offset"
CONF_IRKS: Final = "irks"
"""Known IRKs, stored as hex strings."""
CONF_USE_PRIVATE_BLE_DEVICE: Final = "use_private_ble_device"
CONF_KNOWN_DEVICES_MODE: Final = "known_devices_mode"
""""household" (count apart) or "ignore" (drop completely); see engine.KnownDevices."""
CONF_IGNORE: Final = "ignore"
"""Per scanner: leave the scanner out completely."""
CONF_OCCUPIED_HOLD: Final = "occupied_hold"
"""Seconds an occupancy sensor stays on after the room empties."""
CONF_COUNT_ANDROID: Final = "count_android"
"""Count Samsung and Fast Pair adverts (they also match earbuds and tags)."""
CONF_AREA_SENSORS: Final = "area_sensors"
"""Presence (mmWave, motion) sensors per area: {area_id: [entity_id, ...]}."""
CONF_PRESENCE_BIAS: Final = "presence_bias"
"""dB added to the proxies of an area while one of its presence sensors is on."""
CONF_MOTION_WINDOW: Final = "motion_window"
"""Minutes a presence sensor counts as recent for the combined occupancy."""
CONF_KNOWN_ROOM_SENSORS: Final = "known_room_sensors"
"""Create a room sensor for every known device."""
CONF_RECOGNIZE: Final = "recognize_returning"
"""Experimental: recognise visitor devices that come back."""
CONF_RECOGNITION_HOURS: Final = "recognition_hours"
"""Experimental: how long a departed visitor device is remembered."""

DEFAULT_MIN_RSSI: Final = -85.0
DEFAULT_SWITCH_DB: Final = 4.0
DEFAULT_SWITCH_CYCLES: Final = 3
DEFAULT_STATIONARY_HOURS: Final = 3.0
DEFAULT_USE_PRIVATE_BLE_DEVICE: Final = True
DEFAULT_KNOWN_DEVICES_MODE: Final = "household"
DEFAULT_OCCUPIED_HOLD: Final = 120
DEFAULT_COUNT_ANDROID: Final = True
DEFAULT_PRESENCE_BIAS: Final = 3.0
DEFAULT_MOTION_WINDOW: Final = 10
DEFAULT_KNOWN_ROOM_SENSORS: Final = False
DEFAULT_RECOGNIZE: Final = False
DEFAULT_RECOGNITION_HOURS: Final = 24

# Actions
SERVICE_CALIBRATE: Final = "calibrate"
ATTR_AREA: Final = "area"
ATTR_DURATION: Final = "duration"
DEFAULT_CALIBRATION_SECONDS: Final = 60
ATTR_APPLY: Final = "apply"
ATTR_TARGET_RSSI: Final = "target_rssi"
DEFAULT_TARGET_RSSI: Final = -60.0
SERVICE_EXPLAIN: Final = "explain"
ATTR_NOTIFY: Final = "notify"
SERVICE_LEARN_ROOM: Final = "learn_room"
SERVICE_FORGET_ROOM: Final = "forget_room"
ATTR_KNOWN_DEVICE: Final = "known_device"
DEFAULT_LEARN_SECONDS: Final = 30

# Storage: learned room patterns (signal levels per proxy, no addresses).
STORAGE_KEY: Final = f"{DOMAIN}.learned_rooms"
STORAGE_VERSION: Final = 1

ISSUE_SCANNERS_WITHOUT_AREA: Final = "scanners_without_area"
