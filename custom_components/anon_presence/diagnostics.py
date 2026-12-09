"""Diagnostics for Anonymous BLE Presence.

Device addresses never appear here: each is replaced by a salted hash. The
salt is random and lives only in memory, so hashes cannot be linked across
Home Assistant restarts.
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import os
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_IRKS
from .coordinator import MONOTONIC_TIME, AnonPresenceConfigEntry

TO_REDACT = {CONF_IRKS}
TRACK_SAMPLE_SIZE = 50

_SALT = os.urandom(16)


def redact_address(address: str) -> str:
    """Return a salted, truncated hash of an address."""
    digest = hashlib.sha256(_SALT + address.upper().encode())
    return digest.hexdigest()[:12]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AnonPresenceConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the config entry."""
    coordinator = entry.runtime_data
    now = MONOTONIC_TIME()
    snapshot = coordinator.data
    names = {source: info.name for source, info in coordinator.scanners.items()}

    tracks = sorted(
        coordinator.engine.tracks(now), key=lambda view: view.last_seen, reverse=True
    )[:TRACK_SAMPLE_SIZE]

    return {
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "engine": coordinator.engine.stats(),
        "scanners": [
            {
                "name": info.name,
                "source": info.source,
                "area": info.area_id,
                "detected_area": info.detected_area_id,
                "offset": info.offset,
                "min_rssi": info.min_rssi,
                "ignored": info.ignored,
                "heard": snapshot.heard.get(info.source) if snapshot else None,
            }
            for info in coordinator.scanners.values()
        ],
        "learned_rooms": {
            area: len(patterns) for area, patterns in coordinator.room_patterns.items()
        },
        "counts": {
            "total": snapshot.total,
            "visitors": snapshot.visitors,
            "unassigned": snapshot.unassigned,
            "areas": {area: asdict(counts) for area, counts in snapshot.areas.items()},
        }
        if snapshot
        else None,
        "tracks": [
            {
                "address_hash": redact_address(view.address),
                "track": view.track_id,
                "category": view.category.value,
                "household": view.household,
                "stationary": view.stationary,
                "present": view.present,
                "area": view.area,
                "nearest_scanner": names.get(view.scanner, view.scanner)
                if view.scanner
                else None,
                "seconds_since_seen": round(now - view.last_seen, 1),
                "seconds_tracked": round(now - view.first_seen, 1),
                "median_rssi": {
                    names.get(source, source): round(rssi, 1)
                    for source, rssi in view.rssi.items()
                },
            }
            for view in tracks
        ],
    }
