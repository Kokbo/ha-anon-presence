"""Text for the Devices sensor and the explain action.

An `Explanation` holds no device address, so none can reach this module.
Scanner sources (the proxies' own Bluetooth MACs) are shown by proxy name.
The text is English only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from .engine import (
    Category,
    EngineConfig,
    Explanation,
    RoomReason,
    Status,
    identity_label,
)

MAX_LISTED: Final = 50
"""Devices the sensor attribute and the notification show at most."""
MAX_SIGNALS: Final = 4
"""Proxies per device the notification table shows at most."""

_STATUS_ORDER: Final = {
    Status.VISITOR: 0,
    Status.HOUSEHOLD: 1,
    Status.WAITING: 2,
    Status.STATIONARY: 3,
    Status.LEFT: 4,
}

DETECTED_BY: Final = {
    Category.APPLE: "Apple Nearby Info or Handoff advert",
    Category.SAMSUNG: "Samsung manufacturer data",
    Category.ANDROID: "Google Fast Pair service data",
    Category.OTHER: "a known key only (no phone advert)",
}

_TYPE_NAMES: Final = {
    Category.APPLE: "Apple",
    Category.SAMSUNG: "Samsung",
    Category.ANDROID: "Android",
    Category.OTHER: "Other",
}

LEGEND: Final = (
    "**visitor**: counted in its room's *BLE visitors* and *BLE occupied*, "
    "in *Visitors* and in *Total*. "
    "**household**: counted in its room's *BLE household* and *BLE occupied*, "
    "and in *Total*. "
    "Without a room, both count in *Unassigned* instead of a room. "
    "**waiting**, **stationary** and **left** are not counted."
)


@dataclass(frozen=True, slots=True)
class Context:
    """The names and settings the text needs."""

    config: EngineConfig
    proxy_names: Mapping[str, str]
    """Scanner source -> proxy name."""
    proxy_rooms: Mapping[str, str | None]
    """Scanner source -> name of its room (None: no room)."""
    room_names: Mapping[str, str]
    """Area ID -> area name."""
    key_labels: Sequence[str]
    """Known key index (as the engine numbers them) -> where the key is from."""
    proxy_min_rssi: Mapping[str, float] = field(default_factory=dict)
    """Scanner source -> its own minimum RSSI, where it has one."""

    def proxy(self, source: str | None) -> str | None:
        """Return the proxy's name."""
        if source is None:
            return None
        return self.proxy_names.get(source, source)

    def room(self, area_id: str | None) -> str | None:
        """Return the area's name."""
        if area_id is None:
            return None
        return self.room_names.get(area_id, area_id)

    def key(self, index: int | None) -> str:
        """Return where a known key comes from."""
        if index is not None and 0 <= index < len(self.key_labels):
            return self.key_labels[index]
        return "a known key"

    def min_rssi(self, source: str | None) -> float:
        """Return the minimum RSSI that applies to a proxy."""
        if source is None:
            return self.config.min_rssi
        return self.proxy_min_rssi.get(source, self.config.min_rssi)


def ordered(explanations: Iterable[Explanation], ctx: Context) -> list[Explanation]:
    """Sort by status (counted ones first), then room, then ID."""
    return sorted(
        explanations,
        key=lambda exp: (
            _STATUS_ORDER[exp.status],
            exp.area is None,
            ctx.room(exp.area) or "",
            exp.track_id or 0,
        ),
    )


def counted_in(status: Status, room: str | None) -> list[str]:
    """Name the counts a device adds to, as the entities are named."""
    if status is Status.VISITOR:
        if room is None:
            return ["Total", "Visitors", "Unassigned"]
        return [f"{room} BLE visitors", f"{room} BLE occupied", "Total", "Visitors"]
    if status is Status.HOUSEHOLD:
        if room is None:
            return ["Total", "Unassigned"]
        return [f"{room} BLE household", f"{room} BLE occupied", "Total"]
    if status is Status.STATIONARY and room is not None:
        return [f"{room} BLE visitors (stationary)"]
    return []


def _room_text(exp: Explanation, ctx: Context, room: str | None) -> str:
    proxy = ctx.proxy(exp.scanner)
    match exp.room_reason:
        case RoomReason.NEAREST:
            return f"Nearest proxy with a room: {proxy}."
        case RoomReason.TOO_WEAK:
            return (
                "No room: the proxies with a room hear it below their minimum "
                f"(best: {proxy}, minimum {ctx.min_rssi(exp.scanner):g} dBm)."
            )
        case RoomReason.LEARNED:
            return f"Matches the learned signal pattern of {room}."
        case RoomReason.NO_AREA_SCANNER:
            return f"No room: only proxies without a room hear it (best: {proxy})."
    quiet = f"Not heard for over {ctx.config.disappear_after:g} s"
    return f"{quiet}; keeps its last room." if room else f"{quiet}."


def why(exp: Explanation, ctx: Context) -> str:
    """Explain in a sentence or two why the device counts as it does."""
    cfg = ctx.config
    room = ctx.room(exp.area)
    match exp.status:
        case Status.LEFT:
            return (
                f"Not heard for over {cfg.max_reading_age:g} s, so no longer "
                f"counted; forgotten after {cfg.track_ttl:g} s."
            )
        case Status.STATIONARY:
            where = f"in {room}" if room else "in one room"
            return (
                f"Stayed {where} for over {cfg.stationary_hours:g} h with a "
                "steady signal: taken to be left lying around, so not counted."
            )
        case Status.WAITING:
            prefix = (
                f"New address, not counted for up to {cfg.pending_grace:g} s: "
                "it may be the next address of a device that just went quiet. "
            )
        case Status.HOUSEHOLD:
            prefix = (
                f"Known device: its address resolves with {ctx.key(exp.known_key)}. "
            )
        case _:
            prefix = ""
    if exp.identity is not None:
        name = f"Visitor {identity_label(exp.identity)}"
        prefix += (
            f"Experimental: {name}, back for visit {exp.visits} (a guess from "
            "its advert's fingerprint). "
            if exp.visits > 1
            else f"Experimental: {name}, first visit. "
        )
    return prefix + _room_text(exp, ctx, room)


def describe(exp: Explanation, ctx: Context) -> dict[str, Any]:
    """One device for the sensor attribute or the action response.

    Signal levels are added only when the explanation carries them.
    """
    room = ctx.room(exp.area)
    row: dict[str, Any] = {
        "id": exp.track_id,
        "type": exp.category.value,
        "status": exp.status.value,
        "room": room,
        "proxy": ctx.proxy(exp.scanner),
        "counted_in": counted_in(exp.status, room),
        "detected_by": DETECTED_BY[exp.category],
        "why": why(exp, ctx),
    }
    if exp.identity is not None:
        row["identity"] = f"Visitor {identity_label(exp.identity)}"
        row["visits"] = exp.visits
    if exp.seen_ago is not None:
        row["seen_ago"] = round(exp.seen_ago, 1)
        row["signals"] = [
            {
                "proxy": ctx.proxy(source),
                "room": ctx.proxy_rooms.get(source),
                "rssi": round(rssi),
            }
            for source, rssi in exp.signals
        ]
    return row


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _signals_text(row: Mapping[str, Any]) -> str:
    signals = row.get("signals") or []
    parts = [
        f"{signal['proxy']}{'' if signal['room'] else ' (no room)'} {signal['rssi']}"
        for signal in signals[:MAX_SIGNALS]
    ]
    if len(signals) > MAX_SIGNALS:
        parts.append(f"+{len(signals) - MAX_SIGNALS} more")
    return ", ".join(parts) or "none"


def markdown(rows: Sequence[Mapping[str, Any]], not_listed: Mapping[str, int]) -> str:
    """Return the notification: a legend, a table, and what is not listed."""
    lines = [LEGEND, ""]
    if rows:
        lines += [
            "| Device | Counted as | Room | Signal (dBm) | Why |",
            "|---|---|---|---|---|",
        ]
        for row in rows[:MAX_LISTED]:
            device = f"#{row['id']}" if row["id"] is not None else "new"
            device += f" {_TYPE_NAMES[Category(row['type'])]}"
            if identity := row.get("identity"):
                device += f" ({identity}, visit {row.get('visits', 1)})"
            lines.append(
                "| "
                + " | ".join(
                    _cell(value)
                    for value in (
                        device,
                        row["status"],
                        row["room"] or "-",
                        _signals_text(row),
                        row["why"],
                    )
                )
                + " |"
            )
        if len(rows) > MAX_LISTED:
            lines += ["", f"{len(rows) - MAX_LISTED} more not shown."]
    else:
        lines.append("No phone-like devices heard.")
    lines += ["", _not_listed_text(not_listed)]
    return "\n".join(lines)


def _not_listed_text(not_listed: Mapping[str, int]) -> str:
    text = (
        "Not listed, heard in the last minute: "
        f"{not_listed['not_phone_like']} private addresses that are not "
        "phone-like (earbuds, watches, trackers and the like)"
    )
    if not_listed["known_ignored"]:
        text += (
            f", and {not_listed['known_ignored']} addresses of known devices, "
            "which are set to be ignored"
        )
    return text + ". Public (fixed) addresses are never counted."
