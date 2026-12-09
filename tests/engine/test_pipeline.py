"""Collect, smoothing, hysteresis, linking, stationary, household, pruning."""

from __future__ import annotations

import time

import pytest

import anon_presence_engine as eng
from helpers import (
    AIRPODS,
    ANDROID,
    IPHONE,
    SAMSUNG,
    SPEC_IRK,
    SPEC_RPA,
    UNKNOWN,
    Advert,
    FakeScanner,
    World,
    make_rpa,
    rpa,
)

A = "AA:AA:AA:AA:AA:01"
B = "AA:AA:AA:AA:AA:02"
C = "AA:AA:AA:AA:AA:03"
AREAS = {A: "living", B: "kitchen", C: None}

X = rpa(1)
Y = rpa(2)
Z = rpa(3)


def _state(world: World, address: str):
    return world.engine._addresses[address]


# -- collect -----------------------------------------------------------------


def test_fake_rssi_and_non_rpa_are_skipped() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: eng.FAKE_RSSI})
    world.show("C1:22:33:44:55:66", IPHONE, {A: -50})
    world.show("00:1A:7D:DA:71:13", IPHONE, {A: -50})
    world.run_for(20)
    assert world.engine.stats()["tracked_addresses"] == 0
    assert world.snap().total == 0


def test_old_adverts_are_skipped_and_duplicates_dropped() -> None:
    engine = eng.PresenceEngine()
    engine.set_scanners({A: "living"})
    scanner = FakeScanner(A)
    now = 1000.0
    scanner.hear(X, Advert(-60, **IPHONE), now - 16)  # before first-poll cutoff
    engine.poll([scanner], now)
    assert engine.stats()["tracked_addresses"] == 0

    scanner.hear(X, Advert(-60, **IPHONE), now - 1)
    engine.poll([scanner], now + 2)
    assert engine.stats()["tracked_addresses"] == 1

    # Same advert seen again on the next poll: still one reading.
    engine.poll([scanner], now + 4)
    assert len(engine._addresses[X].readings[A]) == 1

    # Older than the previous poll minus 3 s: skipped.
    scanner.hear(Y, Advert(-60, **IPHONE), (now + 4) - 3.5)
    engine.poll([scanner], now + 6)
    assert Y not in engine._addresses
    scanner.hear(Y, Advert(-60, **IPHONE), (now + 6) - 2.5)
    engine.poll([scanner], now + 8)
    assert Y in engine._addresses


def test_heard_counts_only_classified_addresses() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60, B: -70})
    world.show(Y, AIRPODS, {A: -60})
    world.show("C1:22:33:44:55:66", IPHONE, {A: -60})
    world.tick()
    assert world.snap().heard == {A: 1, B: 1, C: 0}


def test_note_address_keeps_exact_first_seen() -> None:
    world = World(AREAS)
    world.engine.note_address(X, 995.0)
    world.engine.note_address("C1:22:33:44:55:66", 995.0)  # not an RPA: ignored
    world.show(X, IPHONE, {A: -60})
    world.tick()
    assert _state(world, X).first_seen == 995.0
    assert "C1:22:33:44:55:66" not in world.engine._first_heard


def test_ignored_address_becomes_tracked_when_its_advert_changes() -> None:
    world = World(AREAS)
    world.show(
        X,
        {"manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("0f03aabbcc")}},
        {A: -60},
    )
    world.tick()
    assert world.engine.stats()["ignored_addresses"] == 1
    world.show(X, IPHONE, {A: -60})
    world.tick()
    assert world.engine.stats()["ignored_addresses"] == 0
    assert world.engine.stats()["tracked_addresses"] == 1


# -- smoothing -------------------------------------------------------------


def test_median_and_offset() -> None:
    world = World(AREAS, offsets={A: 5.0})
    for level in (-60, -80, -70):
        world.show(X, IPHONE, {A: level})
        world.tick()
    state = _state(world, X)
    assert state.raw[A] == -70
    assert state.smoothed[A] == -65


def test_median_uses_window_before_newest_reading() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -90})
    world.tick(polls=3)
    world.show(X, IPHONE, {A: -60})
    world.tick(polls=6)  # 6 readings at -60 span exactly the 10 s window
    assert _state(world, X).raw[A] == -60


def test_readings_older_than_15s_do_not_count() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60, B: -70})
    world.run_for(10)
    world.show(X, IPHONE, {B: -70})  # A stops hearing it
    world.run_for(14)
    assert A in _state(world, X).smoothed  # last A reading 14.5 s old
    world.tick()
    assert A not in _state(world, X).smoothed
    assert B in _state(world, X).smoothed


# -- hysteresis ------------------------------------------------------------

FAST = eng.EngineConfig(smoothing_window=0.0)


def test_no_flapping_at_equal_rssi() -> None:
    world = World(AREAS, config=FAST)
    world.show(X, IPHONE, {A: -60, B: -60})
    world.tick()
    first = world.incumbent(X)
    for i in range(30):
        jitter = (-2, 1, 0, 3)[i % 4]
        world.show(X, IPHONE, {A: -60 + jitter, B: -60 - jitter})
        world.tick()
        assert world.incumbent(X) == first


def test_challenger_switches_after_n_cycles() -> None:
    world = World(AREAS, config=FAST)
    world.show(X, IPHONE, {A: -60, B: -80})
    world.run_for(10)
    assert world.incumbent(X) == A
    world.show(X, IPHONE, {A: -60, B: -56})  # exactly switch_db stronger
    world.tick()
    assert world.incumbent(X) == A
    world.tick()
    assert world.incumbent(X) == A
    world.tick()
    assert world.incumbent(X) == B


def test_challenger_streak_resets_when_lead_drops() -> None:
    world = World(AREAS, config=FAST)
    world.show(X, IPHONE, {A: -60, B: -80})
    world.run_for(10)
    world.show(X, IPHONE, {A: -60, B: -55})
    world.tick(polls=2)
    world.show(X, IPHONE, {A: -60, B: -58})  # lead below switch_db
    world.tick()
    world.show(X, IPHONE, {A: -60, B: -55})
    world.tick(polls=2)
    assert world.incumbent(X) == A
    world.tick()
    assert world.incumbent(X) == B


def test_stale_incumbent_is_replaced_immediately() -> None:
    world = World(AREAS, config=FAST)
    world.show(X, IPHONE, {A: -60, B: -75})
    world.run_for(10)
    assert world.incumbent(X) == A
    world.show(X, IPHONE, {B: -75})
    world.run_for(14)
    assert world.incumbent(X) == A  # A's last reading is still < 15 s old
    world.tick()
    assert world.incumbent(X) == B  # no switch_cycles wait for a stale incumbent


def test_min_rssi_and_scanner_without_area_do_not_qualify() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -90})
    world.show(Y, IPHONE, {C: -40})
    world.run_for(20)
    assert world.incumbent(X) is None
    assert world.incumbent(Y) is None
    snap = world.snap()
    assert (snap.total, snap.unassigned, snap.visitors) == (2, 2, 2)
    assert snap.areas["living"].devices == 0


def test_offset_moves_the_nearest_scanner() -> None:
    world = World(AREAS, offsets={B: 10.0})
    world.show(X, IPHONE, {A: -60, B: -65})
    world.run_for(10)
    assert world.incumbent(X) == B


# -- rotation linking ----------------------------------------------------------


def _rotate(world: World, old: str, new: str, payload: dict, levels: dict) -> list[int]:
    """Swap old for new and return the total after each of the next polls."""
    world.hide(old)
    world.show(new, payload, levels)
    totals = []
    for _ in range(12):
        world.tick()
        totals.append(world.snap().total)
    return totals


def test_rotation_links_and_never_double_counts() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60, B: -75})
    world.run_for(20)
    assert world.snap().total == 1
    old_track = world.track_id(X)

    totals = _rotate(world, X, Y, IPHONE, {A: -62, B: -74})
    assert totals == [1] * 12
    assert world.track_id(Y) == old_track
    assert world.engine.stats()["tracks"] == 1


def test_new_device_counts_only_after_grace() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    totals = []
    for _ in range(6):
        world.tick()
        totals.append(world.snap().total)
    # first_seen 1001.5; pending until more than 8 s later (poll at 1010).
    assert totals == [0, 0, 0, 0, 1, 1]


@pytest.mark.parametrize(
    ("payload", "levels"),
    [
        (SAMSUNG, {A: -60, B: -75}),  # category differs
        (IPHONE, {A: -75, B: -55}),  # area differs
        (IPHONE, {A: -70, B: -85}),  # RSSI 10 dB lower
    ],
    ids=["category", "area", "rssi"],
)
def test_rotation_mismatch_starts_new_track(payload: dict, levels: dict) -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60, B: -75})
    world.run_for(20)
    old_track = world.track_id(X)
    _rotate(world, X, Y, payload, levels)
    assert world.track_id(Y) not in (None, old_track)
    world.run_for(20)
    assert world.snap().total == 1  # the old track has aged out


def test_rotation_with_time_gap_starts_new_track() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    old_track = world.track_id(X)
    world.hide(X)
    world.tick(polls=3)  # 6 s of silence: new address appears > 3 s later
    world.show(Y, IPHONE, {A: -60})
    world.run_for(20)
    assert world.track_id(Y) not in (None, old_track)


# -- stationary ----------------------------------------------------------------

TWO_MINUTES = eng.EngineConfig(stationary_hours=2 / 60)


def test_device_left_lying_becomes_stationary() -> None:
    world = World(AREAS, config=TWO_MINUTES)
    world.show(X, IPHONE, {A: -60, B: -80})
    world.run_for(100)
    assert world.snap().areas["living"].devices == 1
    world.run_for(100)
    snap = world.snap()
    assert snap.areas["living"] == eng.AreaCounts(stationary=1)
    assert (snap.total, snap.visitors, snap.unassigned) == (0, 0, 0)


def test_device_with_varying_rssi_is_not_stationary() -> None:
    world = World(AREAS, config=TWO_MINUTES)
    for i in range(6):
        world.show(X, IPHONE, {A: -55 if i % 2 else -70, B: -85})
        world.run_for(60)
        assert world.snap().areas["living"].devices == 1


def test_stationary_survives_rotation_and_resets_on_area_change() -> None:
    world = World(AREAS, config=TWO_MINUTES)
    world.show(X, IPHONE, {A: -60, B: -80})
    world.run_for(200)
    assert world.snap().areas["living"].stationary == 1
    _rotate(world, X, Y, IPHONE, {A: -60, B: -80})
    assert world.snap().areas["living"].stationary == 1

    world.show(Y, IPHONE, {A: -80, B: -55})  # picked up and carried to the kitchen
    world.run_for(20)
    snap = world.snap()
    assert snap.areas["kitchen"].devices == 1
    assert snap.areas["living"].stationary == 0


# -- household (IRK) -----------------------------------------------------------


def test_household_device_counts_as_household_and_links_by_irk() -> None:
    world = World(AREAS, irks=[SPEC_IRK])
    world.show(SPEC_RPA, IPHONE, {A: -60})
    world.tick()  # no pending grace for a resolved address
    snap = world.snap()
    assert snap.areas["living"] == eng.AreaCounts(household=1)
    assert (snap.total, snap.visitors) == (1, 0)
    track = world.track_id(SPEC_RPA)

    rotated = make_rpa(SPEC_IRK, b"\x01\x02\x03")
    world.hide(SPEC_RPA)
    world.show(rotated, IPHONE, {B: -60})  # rotated and walked to the kitchen
    world.tick()
    assert world.track_id(rotated) == track
    world.run_for(20)
    snap = world.snap()
    assert snap.areas["kitchen"].household == 1
    assert snap.total == 1


def test_household_device_with_unclassified_advert_still_counts() -> None:
    world = World(AREAS, irks=[SPEC_IRK])
    world.show(SPEC_RPA, UNKNOWN, {A: -60})
    world.show(X, UNKNOWN, {A: -60})  # unknown and not ours: ignored
    world.tick()
    assert world.snap().areas["living"].household == 1
    assert world.engine.tracks(world.now)[0].category is eng.Category.OTHER
    assert world.engine.stats()["ignored_addresses"] == 1


def test_known_devices_can_be_ignored_completely() -> None:
    config = eng.EngineConfig(known_devices=eng.KnownDevices.IGNORE)
    world = World(AREAS, config=config, irks=[SPEC_IRK])
    world.engine.note_address(SPEC_RPA, 999.0)
    world.show(SPEC_RPA, IPHONE, {A: -60})
    world.show(X, IPHONE, {A: -65})  # a visitor next to it
    world.run_for(20)
    snap = world.snap()
    assert snap.areas["living"] == eng.AreaCounts(devices=1, apple=1)
    assert (snap.total, snap.visitors) == (1, 1)
    assert snap.heard[A] == 1

    # A rotated address of the same device is dropped too, even after its
    # advert changes (which re-checks ignored, unclassified addresses).
    rotated = make_rpa(SPEC_IRK, b"")
    world.hide(SPEC_RPA)
    world.show(rotated, IPHONE, {A: -60})
    world.run_for(10)
    world.show(rotated, SAMSUNG, {A: -60})
    world.run_for(10)
    assert world.snap().total == 1
    assert world.engine.stats()["excluded_known_addresses"] == 2
    assert world.engine.stats()["tracks"] == 1

    world.hide(rotated)
    world.hide(X)
    world.run_for(80)
    assert world.engine.stats()["excluded_known_addresses"] == 0


# -- pruning and snapshot -------------------------------------------------------


def test_tracks_are_pruned_after_ttl() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.show(Y, AIRPODS, {A: -60})
    world.run_for(20)
    world.hide(X)
    world.hide(Y)
    world.run_for(16)
    assert world.snap().total == 0
    assert world.engine.stats()["tracks"] == 1  # kept for a returning address
    world.run_for(50)
    assert world.engine.stats() == {
        "tracked_addresses": 0,
        "pending_addresses": 0,
        "ignored_addresses": 0,
        "excluded_known_addresses": 0,
        "tracks": 0,
        "known_irks": 0,
        "learned_rooms": 0,
        "identities": 0,
    }


def test_returning_address_keeps_its_track() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    track = world.track_id(X)
    world.hide(X)
    world.run_for(30)
    world.show(X, IPHONE, {A: -60})
    world.tick()
    assert world.track_id(X) == track
    assert world.snap().total == 1


def test_snapshot_counts_per_area_and_category() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -55, B: -80})
    world.show(Y, SAMSUNG, {A: -60})
    world.show(Z, ANDROID, {B: -50})
    world.show(rpa(4), IPHONE, {C: -50})  # only heard by a scanner without area
    world.run_for(20)
    snap = world.snap()
    assert snap.areas == {
        "living": eng.AreaCounts(devices=2, apple=1, samsung=1),
        "kitchen": eng.AreaCounts(devices=1, android=1),
    }
    assert (snap.total, snap.visitors, snap.unassigned) == (4, 4, 1)
    assert snap == world.snap()  # comparable for change detection


def test_track_views_do_not_leak_beyond_engine_without_address_field() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    (view,) = world.engine.tracks(world.now)
    assert view.address == X  # callers are responsible for hashing it
    assert view.present
    assert (view.area, view.scanner) == ("living", A)
    assert view.raw_rssi == {A: -60}


# -- explain ---------------------------------------------------------------------

Status = eng.Status
Reason = eng.RoomReason


def test_explain_says_where_each_visitor_is_and_why() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -55, B: -80})  # nearest: living
    world.show(Y, SAMSUNG, {A: -90, C: -50})  # the scanner with an area: too weak
    world.show(Z, ANDROID, {C: -50})  # only the scanner without an area
    world.run_for(20)
    assert world.engine.explain(world.now) == [
        eng.Explanation(
            world.track_id(X),
            eng.Category.APPLE,
            Status.VISITOR,
            "living",
            A,
            Reason.NEAREST,
        ),
        eng.Explanation(
            world.track_id(Y),
            eng.Category.SAMSUNG,
            Status.VISITOR,
            None,
            A,
            Reason.TOO_WEAK,
        ),
        eng.Explanation(
            world.track_id(Z),
            eng.Category.ANDROID,
            Status.VISITOR,
            None,
            C,
            Reason.NO_AREA_SCANNER,
        ),
    ]
    snap = world.snap()
    assert (snap.total, snap.visitors, snap.unassigned) == (3, 3, 2)
    assert snap.devices == tuple(world.engine.explain(world.now))


def test_explain_waiting_quiet_and_left() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.tick()
    (waiting,) = world.engine.explain(world.now)
    assert (waiting.track_id, waiting.status, waiting.area, waiting.room_reason) == (
        None,
        Status.WAITING,
        "living",
        Reason.NEAREST,
    )

    world.run_for(20)
    world.hide(X)
    world.run_for(8)  # last heard 8.5 s ago: quiet, still counted
    (quiet,) = world.engine.explain(world.now)
    assert (quiet.status, quiet.area, quiet.room_reason) == (
        Status.VISITOR,
        "living",
        Reason.QUIET,
    )
    assert world.snap().areas["living"].devices == 1

    world.run_for(8)  # 16.5 s: no longer counted, not yet forgotten
    (left,) = world.engine.explain(world.now)
    assert (left.status, left.area) == (Status.LEFT, "living")
    assert world.snap().total == 0


def test_explain_stationary_and_household() -> None:
    world = World(AREAS, config=TWO_MINUTES, irks=[SPEC_IRK])
    world.show(X, IPHONE, {A: -60, B: -80})
    world.show(SPEC_RPA, UNKNOWN, {B: -58})
    world.run_for(200)
    explained = {e.category: e for e in world.engine.explain(world.now)}
    stationary = explained[eng.Category.APPLE]
    household = explained[eng.Category.OTHER]
    assert (stationary.status, stationary.area) == (Status.STATIONARY, "living")
    assert stationary.known_key is None
    # A household phone left lying around is stationary too.
    assert (household.status, household.area) == (Status.STATIONARY, "kitchen")
    assert household.known_key == 0

    world.show(SPEC_RPA, UNKNOWN, {A: -50})  # picked up, carried to the living
    world.run_for(8)
    household = next(
        e for e in world.engine.explain(world.now) if e.known_key is not None
    )
    assert (household.status, household.area, household.room_reason) == (
        Status.HOUSEHOLD,
        "living",
        Reason.NEAREST,
    )


def test_explain_signals_only_on_request_and_stable_while_rssi_wobbles() -> None:
    world = World(AREAS, offsets={B: 3})
    world.show(X, IPHONE, {A: -55, B: -80})
    world.run_for(20)
    plain = world.engine.explain(world.now)
    (detailed,) = world.engine.explain(world.now, with_signals=True)
    assert plain[0].signals == ()
    assert plain[0].seen_ago is None
    assert detailed.signals == ((A, -55.0), (B, -77.0))  # offset included
    assert detailed.seen_ago == 0.5

    world.show(X, IPHONE, {A: -61, B: -75})
    world.run_for(20)
    assert world.engine.explain(world.now) == plain
    assert world.engine.explain(world.now, with_signals=True) != [detailed]


# -- performance -------------------------------------------------------------------


def test_poll_is_fast_with_10_scanners_and_500_addresses() -> None:
    sources = [f"AA:AA:AA:AA:AB:{i:02X}" for i in range(10)]
    engine = eng.PresenceEngine()
    engine.set_scanners({s: f"area{i % 5}" for i, s in enumerate(sources)})
    scanners = [FakeScanner(s) for s in sources]
    population: list[tuple[str, dict]] = []
    for n in range(500):
        if n < 200:
            population.append((f"C1:00:00:00:{n >> 8:02X}:{n & 0xFF:02X}", IPHONE))
        elif n < 350:
            population.append((rpa(n), (AIRPODS, UNKNOWN)[n % 2]))
        else:
            population.append((rpa(n), (IPHONE, SAMSUNG, ANDROID)[n % 3]))

    now = 1000.0
    timings = []
    for poll in range(40):
        now += 2.0
        for s_index, scanner in enumerate(scanners):
            for n, (address, template) in enumerate(population):
                payload = template
                if template is AIRPODS:  # encrypted part changes every advert
                    payload = {
                        "manufacturer_data": {
                            eng.APPLE_COMPANY_ID: bytes(
                                [7, 3, poll & 0xFF, n & 0xFF, 1]
                            )
                        }
                    }
                rssi = -50 - ((n * 7 + s_index * 13 + poll) % 45)
                scanner.hear(address, Advert(rssi, **payload), now - 0.5)
        start = time.perf_counter()
        engine.poll(scanners, now)
        engine.snapshot(now)
        timings.append(time.perf_counter() - start)

    worst = max(timings) * 1000
    mean = sum(timings) / len(timings) * 1000
    print(f"poll+snapshot over 10x500: mean {mean:.1f} ms, worst {worst:.1f} ms")
    assert engine.stats()["tracks"] == 150
    assert worst < 50
