"""Core pipeline of Anonymous BLE Presence.

This module has no Home Assistant imports, so it can be unit-tested on its own.
The coordinator feeds it scanners and the current monotonic time; it answers
with counts. The steps, in the order one poll runs them:

1. collect   read the adverts every scanner (proxy) holds, keep fresh ones
2. classify  keep phone-like resolvable private addresses (table-driven rules)
3. smooth    median RSSI per (address, scanner), plus a per-scanner offset
4. assign    nearest scanner with incumbent/challenger hysteresis, or a
             learned room pattern; areas with presence get a small bias
5. link      carry a track across an address rotation (and, experimental,
             recognise a visitor device that comes back)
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
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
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

FLOOR_RSSI: Final = -100.0
"""Stands in for 'not heard' when comparing signal patterns."""
LEARNED_MAX_DISTANCE: Final = 8.0
"""A learned room matches only within this RMS distance (dB)."""
LEARNED_MARGIN: Final = 2.0
"""...and only when the next room is at least this much farther (dB)."""
MAX_PATTERNS_PER_ROOM: Final = 40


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

APPLE_ONLY_RULES: tuple[ClassificationRule, ...] = tuple(
    rule for rule in CLASSIFICATION_RULES if rule.name in {"microsoft", "apple"}
)
"""The rules without Samsung and Fast Pair, which also match earbuds and tags."""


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


type Fingerprint = tuple[Any, ...]


def fingerprint(
    category: Category,
    manufacturer_data: Mapping[int, bytes],
    service_data: Mapping[str, bytes],
) -> Fingerprint | None:
    """Return a coarse, class-level signature of a phone-like advert.

    Experimental. It is what ESPresense calls a fingerprint: the layout and
    the slow-changing flag bytes of the advert. Many devices of one model
    share a fingerprint, and one device can change it (Wi-Fi off, an update),
    so it can only suggest that a device came back, never prove it.
    """
    if category is Category.APPLE:
        payload = manufacturer_data.get(APPLE_COMPANY_ID, b"")
        for block_type, data in iter_apple_blocks(payload):
            if block_type == APPLE_NEARBY_INFO:
                status = data[0] >> 4 if data else None
                flags = data[1] if len(data) > 1 else None
                return ("apple", len(data), status, flags)
        return ("apple", "handoff")
    if category is Category.SAMSUNG:
        payload = manufacturer_data.get(SAMSUNG_COMPANY_ID, b"")
        return ("samsung", len(payload), payload[0] if payload else None)
    if category is Category.ANDROID:
        payload = service_data.get(FAST_PAIR_SERVICE_UUID, b"")
        return ("android", len(payload), payload[0] if payload else None)
    return None


def phone_payload(
    category: Category,
    manufacturer_data: Mapping[int, bytes],
    service_data: Mapping[str, bytes],
) -> bytes | None:
    """Return the raw phone payload, to spot one carried across a rotation."""
    if category is Category.APPLE:
        return manufacturer_data.get(APPLE_COMPANY_ID)
    if category is Category.SAMSUNG:
        return manufacturer_data.get(SAMSUNG_COMPANY_ID)
    if category is Category.ANDROID:
        return service_data.get(FAST_PAIR_SERVICE_UUID)
    return None


def identity_label(number: int) -> str:
    """Return the pseudonym of identity 1, 2, ...: A, B, ..., Z, AA, AB, ..."""
    letters = ""
    while number > 0:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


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
    presence_bias_db: float = 0.0
    recognize: bool = False
    """Experimental: recognise visitor devices across absences."""
    recognition_hours: float = 24.0
    carry_over_window: float = 60.0
    """Experimental: how long after going quiet a payload can bridge a rotation."""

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
    LEARNED = "learned"
    """Its signals match a learned room pattern."""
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
    identity: int | None = None
    """Experimental: the pseudonym number of a recognised visitor device."""
    visits: int = 0
    signals: tuple[tuple[str, float], ...] = ()
    seen_ago: float | None = None


@dataclass(frozen=True, slots=True)
class KnownRoom:
    """Where a known device (by key index) is: its area, or None."""

    key: int
    present: bool
    area: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything the entities show, comparable with ==."""

    areas: dict[str, AreaCounts]
    total: int
    visitors: int
    unassigned: int
    heard: dict[str, int]
    devices: tuple[Explanation, ...] = ()
    known: tuple[KnownRoom, ...] = ()
    returning: int = 0
    """Experimental: present visitors recognised from an earlier visit."""


@dataclass(frozen=True, slots=True)
class TrackView:
    """Read-only view of a track, for diagnostics and calibration.

    `address` is the track's current address. Callers must hash it or drop
    it before it leaves the process.
    """

    track_id: int
    category: Category
    household: bool
    known_key: int | None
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
    identity: _Identity | None = None

    @property
    def household(self) -> bool:
        return self.irk is not None


@dataclass(slots=True, eq=False)
class _Identity:
    """Experimental: a pseudonymous visitor device, remembered across visits."""

    number: int
    fingerprint: Fingerprint
    visits: int
    last_seen: float
    departed: bool = False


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
    learned: str | None = None
    learned_candidate: str | None = None
    learned_streak: int = 0
    fingerprint: Fingerprint | None = None
    first_payload: bytes | None = None
    payload: bytes | None = None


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
        self._scanner_min_rssi: dict[str, float] = {}
        self._addresses: dict[str, _Address] = {}
        self._ignored: dict[str, _Ignored] = {}
        self._excluded: dict[str, float] = {}
        self._first_heard: dict[str, float] = {}
        self._tracks: dict[int, _Track] = {}
        self._household: dict[int, _Track] = {}
        self._next_track_id = 1
        self._active_areas: frozenset[str] = frozenset()
        self._centroids: dict[str, dict[str, float]] = {}
        self._identities: dict[int, _Identity] = {}
        self._next_identity = 1
        self._last_poll: float | None = None
        self._poll_count = 0
        self._heard: dict[str, int] = {}

    # -- configuration -----------------------------------------------------

    def set_scanners(
        self,
        areas: Mapping[str, str | None],
        offsets: Mapping[str, float] | None = None,
        min_rssi: Mapping[str, float] | None = None,
    ) -> None:
        """Set each scanner's area, RSSI offset and own minimum RSSI.

        An area of None means no area. A scanner without its own minimum
        RSSI uses the global one.
        """
        self._scanner_areas = {src: area for src, area in areas.items() if area}
        self._scanner_offsets = dict(offsets or {})
        self._scanner_min_rssi = dict(min_rssi or {})

    def min_rssi_for(self, source: str | None) -> float:
        """Return the minimum RSSI that applies to a scanner."""
        if source is None:
            return self.config.min_rssi
        return self._scanner_min_rssi.get(source, self.config.min_rssi)

    @property
    def areas(self) -> set[str]:
        """Areas that have a scanner or a learned room pattern."""
        return set(self._scanner_areas.values()) | self._centroids.keys()

    def set_active_areas(self, areas: Collection[str]) -> None:
        """Set the areas where a presence sensor (mmWave, motion) is on.

        Their scanners count `presence_bias_db` stronger when the engine
        picks the nearest scanner, so a device between two rooms settles in
        the one where someone is moving.
        """
        self._active_areas = frozenset(areas)

    def set_room_patterns(
        self, patterns: Mapping[str, Sequence[Mapping[str, float]]]
    ) -> None:
        """Set the learned signal patterns per area (raw dBm per scanner).

        Each area's patterns are averaged into one centroid; a scanner a
        pattern lacks counts as FLOOR_RSSI.
        """
        centroids: dict[str, dict[str, float]] = {}
        for area, rows in patterns.items():
            if not rows:
                continue
            sources = {source for row in rows for source in row}
            centroids[area] = {
                source: sum(row.get(source, FLOOR_RSSI) for row in rows) / len(rows)
                for source in sources
            }
        self._centroids = centroids
        for state in self._addresses.values():
            state.learned = state.learned_candidate = None
            state.learned_streak = 0

    @property
    def learned_areas(self) -> set[str]:
        """Areas that have a learned room pattern."""
        return set(self._centroids)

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
        recognize = cfg.recognize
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
                if recognize and state.first_payload is not None:
                    state.payload = phone_payload(
                        state.category, adv.manufacturer_data, adv.service_data
                    )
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
        if self.config.recognize and category is not None and irk is None:
            state.fingerprint = fingerprint(category, manufacturer_data, service_data)
            state.first_payload = state.payload = phone_payload(
                category, manufacturer_data, service_data
            )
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
        minimums = self._scanner_min_rssi
        qualifying = {
            source: rssi
            for source, rssi in state.smoothed.items()
            if source in areas and rssi >= minimums.get(source, cfg.min_rssi)
        }
        if self._active_areas and cfg.presence_bias_db:
            active = self._active_areas
            bias = cfg.presence_bias_db
            qualifying = {
                source: rssi + bias if areas[source] in active else rssi
                for source, rssi in qualifying.items()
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
        if self._centroids:
            self._apply_learned(state)

    def _apply_learned(self, state: _Address) -> None:
        """Let a confident learned-room match override the nearest scanner."""
        candidate = self._match_learned(state.raw)
        if candidate != state.learned:
            if candidate == state.learned_candidate:
                state.learned_streak += 1
            else:
                state.learned_candidate = candidate
                state.learned_streak = 1
            if (
                state.learned is None
                or state.learned_streak >= self.config.switch_cycles
            ):
                state.learned = candidate
                state.learned_streak = 0
        else:
            state.learned_candidate = None
            state.learned_streak = 0
        if state.learned is not None:
            state.area = state.learned

    def _match_learned(self, raw: Mapping[str, float]) -> str | None:
        """Return the learned area whose centroid is clearly nearest, if any."""
        if not raw:
            return None
        distances: list[tuple[float, str]] = []
        for area, centroid in self._centroids.items():
            sources = centroid.keys() | raw.keys()
            total = 0.0
            for source in sources:
                diff = raw.get(source, FLOOR_RSSI) - centroid.get(source, FLOOR_RSSI)
                total += diff * diff
            distances.append((math.sqrt(total / len(sources)), area))
        distances.sort()
        best, area = distances[0]
        if best > LEARNED_MAX_DISTANCE:
            return None
        if len(distances) > 1 and distances[1][0] - best < LEARNED_MARGIN:
            return None
        return area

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

        if cfg.recognize:
            self._link_carry_over(now, anonymous)

        for state in anonymous:
            if state.track is None and now - state.first_seen > cfg.pending_grace:
                track = self._new_track(state, now)
                if cfg.recognize:
                    self._recognize(track, state, now)

    def _link_carry_over(self, now: float, anonymous: list[_Address]) -> None:
        """Experimental: link a rotation by a payload the new address carries over.

        Phones do not always change their advert payload at the same moment
        as their address. A new address that starts with exactly the payload
        a quiet track's address last sent is taken to be that device, even
        after a gap that is too long for the timing match.
        """
        cfg = self.config
        for state in anonymous:
            if state.track is not None or not state.first_payload:
                continue
            for track in self._tracks.values():
                current = track.current
                if (
                    track.household
                    or track.category is not state.category
                    or current.payload != state.first_payload
                    or now - current.last_seen <= cfg.disappear_after
                    or state.first_seen - current.last_seen > cfg.carry_over_window
                ):
                    continue
                state.track = track
                track.current = state
                break

    def _recognize(self, track: _Track, state: _Address, now: float) -> None:
        """Experimental: give a new visitor track a pseudonymous identity.

        A departed identity with the same fingerprint is taken to have come
        back, but only when exactly one matches; otherwise it is a new one.
        """
        fp = state.fingerprint
        if fp is None:
            return
        candidates = [
            identity
            for identity in self._identities.values()
            if identity.departed and identity.fingerprint == fp
        ]
        if len(candidates) == 1:
            identity = candidates[0]
            identity.visits += 1
            identity.departed = False
        else:
            identity = _Identity(self._next_identity, fp, 1, now)
            self._identities[identity.number] = identity
            self._next_identity += 1
        identity.last_seen = now
        track.identity = identity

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
            if track.identity is not None:
                track.identity.departed = True
                track.identity.last_seen = track.last_seen
        if self._identities and self._poll_count % 5 == 0:
            forget_before = now - self.config.recognition_hours * 3600
            for number in [
                n
                for n, identity in self._identities.items()
                if identity.departed and identity.last_seen < forget_before
            ]:
                del self._identities[number]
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
        total = visitors = unassigned = returning = 0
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
            if track.identity is not None and track.identity.visits > 1:
                returning += 1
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
            known=self.known_rooms(now),
            returning=returning,
        )

    def known_rooms(self, now: float) -> tuple[KnownRoom, ...]:
        """Where each known device that has a track is, by key index."""
        max_age = self.config.max_reading_age
        return tuple(
            KnownRoom(
                key=irk,
                present=now - track.last_seen <= max_age,
                area=track.area,
            )
            for irk, track in sorted(self._household.items())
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
                    identity=track.identity,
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
        identity: _Identity | None = None,
    ) -> Explanation:
        smoothed = state.smoothed
        if now - state.last_seen > self.config.disappear_after or not smoothed:
            reason, scanner = RoomReason.QUIET, state.incumbent
        elif state.learned is not None:
            reason = RoomReason.LEARNED
            scanner = state.incumbent or max(smoothed, key=smoothed.__getitem__)
        elif state.incumbent is not None:
            reason, scanner = RoomReason.NEAREST, state.incumbent
        elif in_area := [s for s in smoothed if s in self._scanner_areas]:
            reason = RoomReason.TOO_WEAK
            scanner = max(in_area, key=smoothed.__getitem__)
        else:
            reason = RoomReason.NO_AREA_SCANNER
            scanner = max(smoothed, key=smoothed.__getitem__)
        number = identity.number if identity is not None else None
        visits = identity.visits if identity is not None else 0
        if not with_signals:
            return Explanation(
                track_id,
                category,
                status,
                area,
                scanner,
                reason,
                known_key,
                identity=number,
                visits=visits,
            )
        return Explanation(
            track_id,
            category,
            status,
            area,
            scanner,
            reason,
            known_key,
            identity=number,
            visits=visits,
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
                known_key=track.irk,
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
            "learned_rooms": len(self._centroids),
            "identities": len(self._identities),
        }
