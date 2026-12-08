"""Core pipeline of Anonymous BLE Presence.

This module has no Home Assistant imports, so it can be unit-tested on its own.
The coordinator feeds it scanners and the current monotonic time; it answers
with counts. The steps, in the order one poll runs them:

1. collect   read the adverts every scanner (proxy) holds, keep fresh ones
2. classify  keep phone-like resolvable private addresses (table-driven rules)
3. smooth    median RSSI per (address, scanner), plus a per-scanner offset
4. assign    nearest scanner with incumbent/challenger hysteresis
5. link      carry a track across an address rotation
6. exclude   known devices (IRK: household, or ignored) and stationary tracks
7. snapshot  counts per area

Privacy: addresses live only in the objects of this module, in memory. Nothing
here logs, stores or returns them, except `PresenceEngine.tracks()`, whose
callers (diagnostics, calibration) must hash or drop them.
"""

from __future__ import annotations

import base64
import binascii
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import math
from typing import Any, Final, Literal, Protocol

from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address

FAKE_RSSI: Final = -127
"""BlueZ reports this for paired devices that are not actually in range."""

APPLE_COMPANY_ID: Final = 0x004C
SAMSUNG_COMPANY_ID: Final = 0x0075
MICROSOFT_COMPANY_ID: Final = 0x0006
FAST_PAIR_SERVICE_UUID: Final = "0000fe2c-0000-1000-8000-00805f9b34fb"

APPLE_HANDOFF: Final = 0x0C
APPLE_NEARBY_INFO: Final = 0x10
APPLE_PROXIMITY_PAIRING: Final = 0x07
APPLE_FIND_MY: Final = 0x12

_APPLE_PHONE_TYPES: Final = frozenset({APPLE_NEARBY_INFO, APPLE_HANDOFF})
_APPLE_IGNORED_TYPES: Final = frozenset({APPLE_PROXIMITY_PAIRING, APPLE_FIND_MY})

_MINUTE: Final = 60.0


class KnownDevices(StrEnum):
    """What to do with addresses a known IRK resolves."""

    HOUSEHOLD = "household"
    """Track them, count them apart as household (they still mark occupancy)."""
    IGNORE = "ignore"
    """Drop them completely, as if they were not there."""


class Category(StrEnum):
    """What kind of device a tracked address belongs to."""

    APPLE = "apple"
    SAMSUNG = "samsung"
    ANDROID = "android"
    OTHER = "other"
    """Only for addresses a known IRK resolves but no rule classifies."""


VISITOR_CATEGORIES: Final = (Category.APPLE, Category.SAMSUNG, Category.ANDROID)


class _Ignore:
    """Sentinel: a rule decided the advert is not a phone."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "IGNORE"


IGNORE: Final = _Ignore()

type Decision = Category | _Ignore | None
"""A rule's verdict: a category, IGNORE, or None to let the next rule decide."""


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClassificationRule:
    """One row of the classification table.

    `source` says where `key` is looked up: manufacturer data (key = company
    ID) or service data (key = 128-bit UUID string, lower case). `decide` gets
    the payload stored under that key.
    """

    name: str
    source: Literal["manufacturer", "service_data"]
    key: int | str
    decide: Callable[[bytes], Decision]


def iter_apple_blocks(payload: bytes) -> Iterator[tuple[int, bytes]]:
    """Walk Apple manufacturer data as [type, length, payload] blocks.

    A block whose length runs past the end is yielded truncated, then the
    walk stops.
    """
    index = 0
    size = len(payload)
    while index + 1 < size:
        block_type = payload[index]
        start = index + 2
        end = start + payload[index + 1]
        yield block_type, payload[start:end]
        index = end


def _decide_apple(payload: bytes) -> Decision:
    """Nearby Info or Handoff means a phone-like device; AirPods/Find My not."""
    phone = False
    for block_type, _ in iter_apple_blocks(payload):
        if block_type in _APPLE_IGNORED_TYPES:
            return IGNORE
        if block_type in _APPLE_PHONE_TYPES:
            phone = True
    return Category.APPLE if phone else None


def _always(decision: Decision) -> Callable[[bytes], Decision]:
    def decide(_payload: bytes) -> Decision:
        return decision

    return decide


CLASSIFICATION_RULES: tuple[ClassificationRule, ...] = (
    ClassificationRule(
        "microsoft", "manufacturer", MICROSOFT_COMPANY_ID, _always(IGNORE)
    ),
    ClassificationRule("apple", "manufacturer", APPLE_COMPANY_ID, _decide_apple),
    ClassificationRule(
        "samsung", "manufacturer", SAMSUNG_COMPANY_ID, _always(Category.SAMSUNG)
    ),
    ClassificationRule(
        "google_fast_pair",
        "service_data",
        FAST_PAIR_SERVICE_UUID,
        _always(Category.ANDROID),
    ),
)
"""Evaluated in order; the first rule that returns a category or IGNORE wins.
Adverts that no rule decides are ignored."""


def classify(
    manufacturer_data: Mapping[int, bytes],
    service_data: Mapping[str, bytes],
    rules: Sequence[ClassificationRule] = CLASSIFICATION_RULES,
) -> Category | None:
    """Return the category of an advert, or None when it is not phone-like."""
    for rule in rules:
        source: Mapping[Any, bytes] = (
            manufacturer_data if rule.source == "manufacturer" else service_data
        )
        payload = source.get(rule.key)
        if payload is None:
            continue
        decision = rule.decide(payload)
        if decision is None:
            continue
        if isinstance(decision, _Ignore):
            return None
        return decision
    return None


def is_resolvable_private(address: str) -> bool:
    """Return True if the two top bits of the address are 0b01 (an RPA)."""
    try:
        return int(address[:2], 16) >> 6 == 0b01
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Identity resolving keys
# ---------------------------------------------------------------------------


def parse_irk(value: str) -> bytes | None:
    """Parse an IRK the way Private BLE Device accepts it.

    Hex (optionally with ':' or '-' separators) is taken as is. Base64 (as
    iOS keychain exports show it, ending in '=') is byte-reversed. An 'irk:'
    prefix is allowed. Returns 16 bytes, or None if the value is not valid.
    """
    value = value.strip().removeprefix("irk:").strip()
    if value.endswith("="):
        try:
            irk = bytes(reversed(base64.b64decode(value, validate=True)))
        except (binascii.Error, ValueError):
            return None
    else:
        try:
            irk = binascii.unhexlify(value.replace(":", "").replace("-", ""))
        except (binascii.Error, ValueError):
            return None
    return irk if len(irk) == 16 else None


def parse_irk_lines(text: str) -> tuple[list[bytes], list[str]]:
    """Parse one IRK per line; blank lines and '#' comments are skipped.

    Returns the valid IRKs (deduplicated, in order) and the invalid lines.
    """
    valid: dict[bytes, None] = {}
    invalid: list[str] = []
    for raw_line in text.replace(",", "\n").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if (irk := parse_irk(line)) is None:
            invalid.append(line)
        else:
            valid[irk] = None
    return list(valid), invalid


class IrkResolver:
    """Match resolvable private addresses against a list of known IRKs."""

    __slots__ = ("_ciphers",)

    def __init__(self, irks: Iterable[bytes] = ()) -> None:
        """Prepare one AES cipher per distinct IRK."""
        self._ciphers = [get_cipher_for_irk(irk) for irk in dict.fromkeys(irks)]

    def __len__(self) -> int:
        """Return the number of known IRKs."""
        return len(self._ciphers)

    def resolve(self, address: str) -> int | None:
        """Return the index of the IRK the address resolves to, or None."""
        for index, cipher in enumerate(self._ciphers):
            if resolve_private_address(cipher, address):
                return index
        return None


# ---------------------------------------------------------------------------
# Small statistics helpers
# ---------------------------------------------------------------------------


def median(values: Sequence[float]) -> float:
    """Return the median of a non-empty sequence."""
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def spread(values: Sequence[float]) -> float:
    """Return the 10th-to-90th percentile range (nearest rank)."""
    ordered = sorted(values)
    last = len(ordered) - 1
    return ordered[round(0.9 * last)] - ordered[round(0.1 * last)]


# ---------------------------------------------------------------------------
# Inputs: scanners as the engine sees them
# ---------------------------------------------------------------------------


class AdvertisementLike(Protocol):
    """The parts of bleak's AdvertisementData the engine reads."""

    @property
    def rssi(self) -> int:
        """Signal strength of the advert."""
        ...

    @property
    def manufacturer_data(self) -> Mapping[int, bytes]:
        """Manufacturer data by company ID."""
        ...

    @property
    def service_data(self) -> Mapping[str, bytes]:
        """Service data by UUID."""
        ...


class ScannerLike(Protocol):
    """The parts of habluetooth's BaseHaScanner the engine reads."""

    @property
    def source(self) -> str:
        """The scanner's Bluetooth MAC."""
        ...

    @property
    def discovered_device_timestamps(self) -> Mapping[str, float]:
        """Monotonic time each address was last heard."""
        ...

    @property
    def discovered_devices_and_advertisement_data(
        self,
    ) -> Mapping[str, tuple[Any, AdvertisementLike]]:
        """Latest (device, advert) per address."""
        ...


# ---------------------------------------------------------------------------
# Configuration and outputs
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class EngineConfig:
    """Tunables. Times are seconds, signal levels dBm or dB."""

    min_rssi: float = -85.0
    switch_db: float = 4.0
    switch_cycles: int = 3
    stationary_hours: float = 3.0
    stationary_spread_db: float = 6.0
    smoothing_window: float = 10.0
    max_reading_age: float = 15.0
    disappear_after: float = 5.0
    link_window: float = 3.0
    link_rssi_db: float = 6.0
    track_ttl: float = 60.0
    poll_overlap: float = 3.0
    known_devices: KnownDevices = KnownDevices.HOUSEHOLD

    @property
    def pending_grace(self) -> float:
        """How long a new address waits for a link before it is a new track."""
        return self.disappear_after + self.link_window


@dataclass(frozen=True, slots=True)
class AreaCounts:
    """Counts for one area. `devices` counts visitors only."""

    devices: int = 0
    apple: int = 0
    samsung: int = 0
    android: int = 0
    household: int = 0
    stationary: int = 0


class Status(StrEnum):
    """What a device counts as, in the order `snapshot` decides it."""

    VISITOR = "visitor"
    """Counted in its area, in visitors and in the total."""
    HOUSEHOLD = "household"
    """A known IRK resolves it: counted apart, and in the total."""
    STATIONARY = "stationary"
    """Left lying in one area with a steady signal: not counted."""
    WAITING = "waiting"
    """A new address within its grace period: not counted yet."""
    LEFT = "left"
    """Not heard within max_reading_age: no longer counted."""


class RoomReason(StrEnum):
    """Why a device has the area it has (or none)."""

    NEAREST = "nearest"
    """The nearest scanner with an area (with hysteresis) hears it."""
    TOO_WEAK = "too_weak"
    """Scanners with an area hear it, but all below min_rssi."""
    NO_AREA_SCANNER = "no_area_scanner"
    """Only scanners without an area hear it."""
    QUIET = "quiet"
    """Not heard for disappear_after seconds: it keeps its last area."""


@dataclass(frozen=True, slots=True)
class Explanation:
    """Why one device counts the way it does. Holds no address.

    `scanner` is the nearest scanner with an area for NEAREST and QUIET, the
    strongest scanner with an area for TOO_WEAK, and the strongest scanner
    for NO_AREA_SCANNER. `known_key` is the index of the IRK that resolves a
    household device. `signals` (smoothed dBm per scanner, offset included,
    strongest first) and `seen_ago` are filled in only on request: without
    them, explanations compare equal while the signal levels wobble.
    """

    track_id: int | None
    category: Category
    status: Status
    area: str | None
    scanner: str | None
    room_reason: RoomReason
    known_key: int | None = None
    signals: tuple[tuple[str, float], ...] = ()
    seen_ago: float | None = None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything the entities show, comparable with ==."""

    areas: dict[str, AreaCounts]
    total: int
    visitors: int
    unassigned: int
    heard: dict[str, int]
    devices: tuple[Explanation, ...] = ()


@dataclass(frozen=True, slots=True)
class TrackView:
    """Read-only view of a track, for diagnostics and calibration.

    `address` is the track's current address. Callers must hash it or drop
    it before it leaves the process.
    """

    track_id: int
    category: Category
    household: bool
    stationary: bool
    present: bool
    area: str | None
    scanner: str | None
    first_seen: float
    last_seen: float
    address: str
    rssi: dict[str, float]
    raw_rssi: dict[str, float]


# ---------------------------------------------------------------------------
# Internal state
# ---------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class _Ignored:
    """An RPA no rule classified (and no IRK resolved): remembered to skip it."""

    manufacturer_data: Mapping[int, bytes]
    service_data: Mapping[str, bytes]
    last_seen: float
    checked_poll: int


@dataclass(slots=True, eq=False)
class _Track:
    track_id: int
    category: Category
    irk: int | None
    first_seen: float
    last_seen: float
    current: _Address
    area: str | None = None
    rssi: float | None = None
    settled_area: str | None = None
    settled_since: float = 0.0
    stationary: bool = False
    minute_start: float = 0.0
    minute_samples: list[float] = field(default_factory=list)
    minute_medians: deque[float] = field(default_factory=deque)

    @property
    def household(self) -> bool:
        return self.irk is not None


@dataclass(slots=True, eq=False)
class _Address:
    address: str
    category: Category
    irk: int | None
    first_seen: float
    last_seen: float
    readings: dict[str, deque[tuple[float, int]]] = field(default_factory=dict)
    smoothed: dict[str, float] = field(default_factory=dict)
    raw: dict[str, float] = field(default_factory=dict)
    incumbent: str | None = None
    streaks: dict[str, int] = field(default_factory=dict)
    area: str | None = None
    best_rssi: float | None = None
    track: _Track | None = None


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


class PresenceEngine:
    """Turn scanner adverts into per-area counts of anonymous phones."""

    def __init__(
        self,
        config: EngineConfig | None = None,
        *,
        irks: Iterable[bytes] = (),
        rules: Sequence[ClassificationRule] = CLASSIFICATION_RULES,
    ) -> None:
        """Create an engine; IRKs are fixed for its lifetime."""
        self.config = config or EngineConfig()
        self._resolver = IrkResolver(irks)
        self._rules = rules
        self._scanner_areas: dict[str, str] = {}
        self._scanner_offsets: dict[str, float] = {}
        self._addresses: dict[str, _Address] = {}
        self._ignored: dict[str, _Ignored] = {}
        self._excluded: dict[str, float] = {}
        self._first_heard: dict[str, float] = {}
        self._tracks: dict[int, _Track] = {}
        self._household: dict[int, _Track] = {}
        self._next_track_id = 1
        self._last_poll: float | None = None
        self._poll_count = 0
        self._heard: dict[str, int] = {}

    # -- configuration -----------------------------------------------------

    def set_scanners(
        self,
        areas: Mapping[str, str | None],
        offsets: Mapping[str, float] | None = None,
    ) -> None:
        """Set each scanner's area (None = no area) and RSSI offset in dB."""
        self._scanner_areas = {src: area for src, area in areas.items() if area}
        self._scanner_offsets = dict(offsets or {})

    @property
    def areas(self) -> set[str]:
        """Areas that have at least one scanner."""
        return set(self._scanner_areas.values())

    # -- step 1: collect ---------------------------------------------------

    def note_address(self, address: str, timestamp: float) -> None:
        """Record when a new address was first heard (from the HA callback).

        The poll only sees the latest advert per scanner, up to one poll
        late; this keeps the first-seen time exact for rotation linking.
        """
        if (
            address in self._addresses
            or address in self._first_heard
            or address in self._ignored
            or address in self._excluded
            or not is_resolvable_private(address)
        ):
            return
        self._first_heard[address] = timestamp

    def poll(self, scanners: Iterable[ScannerLike], now: float) -> None:
        """Run one full cycle: collect, then update."""
        self.collect(scanners, now)
        self.update(now)

    def collect(self, scanners: Iterable[ScannerLike], now: float) -> None:
        """Take in the fresh adverts each scanner holds."""
        cfg = self.config
        if self._last_poll is None:
            cutoff = now - cfg.max_reading_age
        else:
            cutoff = self._last_poll - cfg.poll_overlap
        self._last_poll = now
        self._poll_count += 1
        addresses = self._addresses
        heard: dict[str, int] = {}

        for scanner in scanners:
            source = scanner.source
            stamps = scanner.discovered_device_timestamps
            count = 0
            for address, (
                _device,
                adv,
            ) in scanner.discovered_devices_and_advertisement_data.items():
                stamp = stamps.get(address)
                if stamp is None or stamp < cutoff:
                    continue
                rssi = adv.rssi
                if rssi == FAKE_RSSI:
                    continue
                state = addresses.get(address)
                if state is None:
                    if not is_resolvable_private(address):
                        continue
                    state = self._admit(address, adv, stamp)
                    if state is None:
                        continue
                count += 1
                readings = state.readings.get(source)
                if readings is None:
                    readings = state.readings[source] = deque()
                elif readings[-1][0] >= stamp:
                    continue  # already have this advert
                readings.append((stamp, rssi))
                state.last_seen = max(state.last_seen, stamp)
            heard[source] = count
        self._heard = heard

    def _admit(
        self, address: str, adv: AdvertisementLike, stamp: float
    ) -> _Address | None:
        """Classify an RPA not yet tracked; start tracking it if it qualifies."""
        if address in self._excluded:
            self._excluded[address] = max(self._excluded[address], stamp)
            return None
        manufacturer_data = adv.manufacturer_data
        service_data = adv.service_data
        if (ignored := self._ignored.get(address)) is not None:
            ignored.last_seen = max(ignored.last_seen, stamp)
            if ignored.checked_poll == self._poll_count or (
                (
                    manufacturer_data is ignored.manufacturer_data
                    or manufacturer_data == ignored.manufacturer_data
                )
                and (
                    service_data is ignored.service_data
                    or service_data == ignored.service_data
                )
            ):
                return None
            irk = None  # already checked when it was first ignored
        else:
            irk = self._resolver.resolve(address) if len(self._resolver) else None
            if irk is not None and self.config.known_devices is KnownDevices.IGNORE:
                self._excluded[address] = stamp
                self._first_heard.pop(address, None)
                return None

        category = classify(manufacturer_data, service_data, self._rules)
        if category is None and irk is None:
            if ignored is None:
                self._ignored[address] = _Ignored(
                    manufacturer_data, service_data, stamp, self._poll_count
                )
            else:
                ignored.manufacturer_data = manufacturer_data
                ignored.service_data = service_data
                ignored.checked_poll = self._poll_count
            return None

        self._ignored.pop(address, None)
        first_seen = min(stamp, self._first_heard.pop(address, stamp))
        state = _Address(address, category or Category.OTHER, irk, first_seen, stamp)
        self._addresses[address] = state
        return state

    # -- steps 3 to 6 ------------------------------------------------------

    def update(self, now: float) -> None:
        """Smooth, assign, link, flag stationary tracks and prune."""
        stale_before = now - self.config.max_reading_age
        for state in self._addresses.values():
            self._smooth(state, stale_before)
            self._assign(state)
        self._link(now)
        self._refresh_tracks(now)
        self._prune(now)

    def _smooth(self, state: _Address, stale_before: float) -> None:
        """Median of the readings in the window before the newest one."""
        window = self.config.smoothing_window
        offsets = self._scanner_offsets
        raw: dict[str, float] = {}
        smoothed: dict[str, float] = {}
        empty: list[str] = []
        for source, readings in state.readings.items():
            while readings and readings[0][0] < stale_before:
                readings.popleft()
            if not readings:
                empty.append(source)
                continue
            since = readings[-1][0] - window
            value = median([rssi for stamp, rssi in readings if stamp >= since])
            raw[source] = value
            smoothed[source] = value + offsets.get(source, 0.0)
        for source in empty:
            del state.readings[source]
        state.raw = raw
        state.smoothed = smoothed

    def _assign(self, state: _Address) -> None:
        """Pick the nearest scanner, with incumbent/challenger hysteresis."""
        cfg = self.config
        areas = self._scanner_areas
        qualifying = {
            source: rssi
            for source, rssi in state.smoothed.items()
            if rssi >= cfg.min_rssi and source in areas
        }
        incumbent = state.incumbent
        if not qualifying:
            incumbent = None
            state.streaks = {}
        elif incumbent not in qualifying:
            # No incumbent, or it went stale (no reading within
            # max_reading_age), fell below min_rssi or lost its area.
            incumbent = max(qualifying, key=qualifying.__getitem__)
            state.streaks = {}
        else:
            beat_by = qualifying[incumbent] + cfg.switch_db
            streaks: dict[str, int] = {}
            winner: str | None = None
            for source, rssi in qualifying.items():
                if source == incumbent or rssi < beat_by:
                    continue
                streak = streaks[source] = state.streaks.get(source, 0) + 1
                if streak >= cfg.switch_cycles and (
                    winner is None or rssi > qualifying[winner]
                ):
                    winner = source
            if winner is not None:
                incumbent = winner
                streaks = {}
            state.streaks = streaks

        state.incumbent = incumbent
        if incumbent is not None:
            state.area = areas[incumbent]
            state.best_rssi = state.smoothed[incumbent]
        else:
            state.area = None
            state.best_rssi = max(state.smoothed.values(), default=None)

    def _new_track(self, state: _Address, now: float) -> _Track:
        track = _Track(
            track_id=self._next_track_id,
            category=state.category,
            irk=state.irk,
            first_seen=state.first_seen,
            last_seen=state.last_seen,
            current=state,
            minute_start=now,
            minute_medians=deque(maxlen=self._window_minutes()),
        )
        self._next_track_id += 1
        self._tracks[track.track_id] = track
        state.track = track
        return track

    def _window_minutes(self) -> int:
        return max(1, math.ceil(self.config.stationary_hours * 60))

    def _link(self, now: float) -> None:
        """Give new addresses a track: by IRK, by rotation match, or a new one."""
        cfg = self.config
        pending = [state for state in self._addresses.values() if state.track is None]
        if not pending:
            return

        anonymous: list[_Address] = []
        for state in pending:
            if state.irk is None:
                anonymous.append(state)
                continue
            track = self._household.get(state.irk)
            if track is None:
                track = self._household[state.irk] = self._new_track(state, now)
            else:
                state.track = track
                if track.category is Category.OTHER:
                    track.category = state.category
            if state.last_seen >= track.current.last_seen:
                track.current = state

        if not anonymous:
            return

        # Tracks whose current address went quiet: the old side of a rotation.
        gone = [
            track
            for track in self._tracks.values()
            if not track.household
            and now - track.current.last_seen > cfg.disappear_after
        ]
        pairs: list[tuple[float, float, _Address, _Track]] = []
        for state in anonymous:
            if state.best_rssi is None:
                continue
            for track in gone:
                if (
                    track.category is not state.category
                    or track.area != state.area
                    or track.rssi is None
                ):
                    continue
                gap = abs(state.first_seen - track.current.last_seen)
                diff = abs(state.best_rssi - track.rssi)
                if gap <= cfg.link_window and diff <= cfg.link_rssi_db:
                    pairs.append((diff, gap, state, track))

        pairs.sort(key=lambda pair: (pair[0], pair[1]))
        linked_tracks: set[int] = set()
        for _diff, _gap, state, track in pairs:
            if state.track is not None or track.track_id in linked_tracks:
                continue
            linked_tracks.add(track.track_id)
            state.track = track
            track.current = state

        for state in anonymous:
            if state.track is None and now - state.first_seen > cfg.pending_grace:
                self._new_track(state, now)

    def _refresh_tracks(self, now: float) -> None:
        """Update last_seen, area and the stationary flag of every track."""
        cfg = self.config
        for state in self._addresses.values():
            track = state.track
            if track is None:
                continue
            track.last_seen = max(track.last_seen, state.last_seen)
            if state.last_seen > track.current.last_seen:
                track.current = state

        for track in self._tracks.values():
            current = track.current
            if now - current.last_seen > cfg.disappear_after:
                continue  # quiet: keep the last known area and RSSI
            track.area = current.area
            track.rssi = current.best_rssi
            if current.area is None:
                continue  # unassigned for now: does not reset the settled area
            if current.area != track.settled_area:
                track.settled_area = current.area
                track.settled_since = now
                track.stationary = False
                track.minute_samples.clear()
                track.minute_medians.clear()
                track.minute_start = now
            if track.rssi is not None:
                track.minute_samples.append(track.rssi)
            if now - track.minute_start >= _MINUTE:
                if track.minute_samples:
                    track.minute_medians.append(median(track.minute_samples))
                    track.minute_samples.clear()
                track.minute_start = now
                track.stationary = self._is_stationary(track, now)

    def _is_stationary(self, track: _Track, now: float) -> bool:
        cfg = self.config
        if now - track.settled_since < cfg.stationary_hours * 3600:
            return False
        medians = track.minute_medians
        if len(medians) < max(1, self._window_minutes() // 2):
            return False
        return spread(medians) < cfg.stationary_spread_db

    def _prune(self, now: float) -> None:
        ttl_before = now - self.config.track_ttl
        for address in [
            a for a, state in self._addresses.items() if state.last_seen < ttl_before
        ]:
            del self._addresses[address]
        for track_id in [
            t for t, track in self._tracks.items() if track.last_seen < ttl_before
        ]:
            track = self._tracks.pop(track_id)
            if track.irk is not None:
                self._household.pop(track.irk, None)
        if self._poll_count % 5 == 0:
            for address in [
                a for a, entry in self._ignored.items() if entry.last_seen < ttl_before
            ]:
                del self._ignored[address]
            for address in [
                a for a, stamp in self._first_heard.items() if stamp < ttl_before
            ]:
                del self._first_heard[address]
            for address in [
                a for a, stamp in self._excluded.items() if stamp < ttl_before
            ]:
                del self._excluded[address]

    # -- step 7: outputs ---------------------------------------------------

    def snapshot(self, now: float) -> Snapshot:
        """Count present tracks per area.

        Precedence: stationary, then household, then visitor. `total` counts
        every present non-stationary track, with or without an area.
        """
        cfg = self.config
        counters: dict[str, dict[str, int]] = {
            area: dict.fromkeys(AreaCounts.__slots__, 0) for area in self.areas
        }
        total = visitors = unassigned = 0
        for track in self._tracks.values():
            if now - track.last_seen > cfg.max_reading_age:
                continue
            bucket = counters.get(track.area) if track.area is not None else None
            if track.stationary:
                if bucket is not None:
                    bucket["stationary"] += 1
                continue
            total += 1
            if bucket is None:
                unassigned += 1
            if track.household:
                if bucket is not None:
                    bucket["household"] += 1
                continue
            visitors += 1
            if bucket is not None:
                bucket["devices"] += 1
                bucket[track.category.value] += 1
        return Snapshot(
            areas={area: AreaCounts(**values) for area, values in counters.items()},
            total=total,
            visitors=visitors,
            unassigned=unassigned,
            heard=dict(self._heard),
            devices=tuple(self.explain(now)),
        )

    def explain(self, now: float, *, with_signals: bool = False) -> list[Explanation]:
        """Explain every track, then every address still waiting for one.

        The status follows the same precedence as `snapshot`: left, then
        stationary, then household, then visitor.
        """
        cfg = self.config
        explanations: list[Explanation] = []
        for track in self._tracks.values():
            if now - track.last_seen > cfg.max_reading_age:
                status = Status.LEFT
            elif track.stationary:
                status = Status.STATIONARY
            elif track.household:
                status = Status.HOUSEHOLD
            else:
                status = Status.VISITOR
            explanations.append(
                self._explain(
                    track.current,
                    now,
                    with_signals,
                    track_id=track.track_id,
                    category=track.category,
                    status=status,
                    area=track.area,
                    known_key=track.irk,
                    last_seen=track.last_seen,
                )
            )
        for state in self._addresses.values():
            if state.track is None:
                explanations.append(
                    self._explain(
                        state,
                        now,
                        with_signals,
                        track_id=None,
                        category=state.category,
                        status=Status.WAITING,
                        area=state.area,
                        known_key=state.irk,
                        last_seen=state.last_seen,
                    )
                )
        return explanations

    def _explain(
        self,
        state: _Address,
        now: float,
        with_signals: bool,
        *,
        track_id: int | None,
        category: Category,
        status: Status,
        area: str | None,
        known_key: int | None,
        last_seen: float,
    ) -> Explanation:
        smoothed = state.smoothed
        if now - state.last_seen > self.config.disappear_after or not smoothed:
            reason, scanner = RoomReason.QUIET, state.incumbent
        elif state.incumbent is not None:
            reason, scanner = RoomReason.NEAREST, state.incumbent
        elif in_area := [s for s in smoothed if s in self._scanner_areas]:
            reason = RoomReason.TOO_WEAK
            scanner = max(in_area, key=smoothed.__getitem__)
        else:
            reason = RoomReason.NO_AREA_SCANNER
            scanner = max(smoothed, key=smoothed.__getitem__)
        if not with_signals:
            return Explanation(
                track_id, category, status, area, scanner, reason, known_key
            )
        return Explanation(
            track_id,
            category,
            status,
            area,
            scanner,
            reason,
            known_key,
            signals=tuple(
                sorted(smoothed.items(), key=lambda item: item[1], reverse=True)
            ),
            seen_ago=now - last_seen,
        )

    def tracks(self, now: float) -> list[TrackView]:
        """Return a view of every track (see TrackView about the address)."""
        cfg = self.config
        return [
            TrackView(
                track_id=track.track_id,
                category=track.category,
                household=track.household,
                stationary=track.stationary,
                present=now - track.last_seen <= cfg.max_reading_age,
                area=track.area,
                scanner=track.current.incumbent,
                first_seen=track.first_seen,
                last_seen=track.last_seen,
                address=track.current.address,
                rssi=dict(track.current.smoothed),
                raw_rssi=dict(track.current.raw),
            )
            for track in self._tracks.values()
        ]

    def stats(self) -> dict[str, int]:
        """Sizes of the in-memory tables, for diagnostics."""
        return {
            "tracked_addresses": len(self._addresses),
            "pending_addresses": sum(
                1 for state in self._addresses.values() if state.track is None
            ),
            "ignored_addresses": len(self._ignored),
            "excluded_known_addresses": len(self._excluded),
            "tracks": len(self._tracks),
            "known_irks": len(self._resolver),
        }
