"""Proxy limits, Apple only, bias, learned and known rooms, recognition."""

from __future__ import annotations

import anon_presence_engine as eng
from helpers import IPHONE, SAMSUNG, SPEC_IRK, World, make_rpa, rpa

A = "AA:AA:AA:AA:AA:01"
B = "AA:AA:AA:AA:AA:02"
AREAS = {A: "living", B: "kitchen"}

X = rpa(1)
Y = rpa(2)
Z = rpa(3)

# Same Nearby Info layout and flags as IPHONE, another action code and tag.
IPHONE_LATER = {
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("1005071c998877")}
}
OTHER_IPHONE = {
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("10053118aabbcc")}
}


def _explanation(world: World, track_id: int | None) -> eng.Explanation:
    return next(e for e in world.snap().devices if e.track_id == track_id)


# -- per-proxy minimum RSSI ---------------------------------------------------


def test_a_proxy_can_have_its_own_minimum_rssi() -> None:
    world = World(AREAS)
    world.engine.set_scanners(AREAS, {}, {A: -70})
    world.show(X, IPHONE, {A: -75, B: -80})
    world.run_for(20)
    assert world.snap().areas["kitchen"].devices == 1
    assert world.engine.min_rssi_for(A) == -70
    assert world.engine.min_rssi_for(B) == world.engine.config.min_rssi


# -- Apple only ----------------------------------------------------------------


def test_apple_only_rules_skip_samsung_and_fast_pair() -> None:
    rules = eng.APPLE_ONLY_RULES
    assert eng.classify(SAMSUNG["manufacturer_data"], {}, rules) is None
    assert eng.classify(IPHONE["manufacturer_data"], {}, rules) is eng.Category.APPLE
    assert {rule.name for rule in rules} == {"microsoft", "apple"}


# -- presence bias ---------------------------------------------------------------


def test_presence_bias_settles_a_device_where_someone_moves() -> None:
    config = eng.EngineConfig(presence_bias_db=3.0)
    world = World(AREAS, config=config)
    world.show(X, IPHONE, {A: -62, B: -60})
    world.run_for(20)
    assert world.snap().areas["kitchen"].devices == 1

    biased = World(AREAS, config=eng.EngineConfig(presence_bias_db=3.0))
    biased.engine.set_active_areas({"living"})
    biased.show(X, IPHONE, {A: -62, B: -60})
    biased.run_for(20)
    assert biased.snap().areas["living"].devices == 1


def test_no_bias_without_a_bias_value() -> None:
    world = World(AREAS)
    world.engine.set_active_areas({"living"})
    world.show(X, IPHONE, {A: -62, B: -60})
    world.run_for(20)
    assert world.snap().areas["kitchen"].devices == 1


# -- learned rooms ---------------------------------------------------------------


def test_a_learned_room_without_a_proxy_gets_devices() -> None:
    world = World(AREAS)
    world.engine.set_room_patterns(
        {"hall": [{A: -76, B: -78}, {A: -74, B: -78}], "empty": []}
    )
    assert world.engine.areas == {"living", "kitchen", "hall"}
    assert world.engine.learned_areas == {"hall"}
    world.show(X, IPHONE, {A: -75, B: -79})
    world.show(Y, IPHONE, {A: -50, B: -80})
    world.run_for(20)
    snap = world.snap()
    assert snap.areas["hall"].devices == 1
    assert snap.areas["living"].devices == 1
    exp = _explanation(world, world.track_id(X))
    assert exp.room_reason is eng.RoomReason.LEARNED
    assert exp.area == "hall"
    assert world.engine.stats()["learned_rooms"] == 1


def test_a_learned_match_needs_a_clear_margin() -> None:
    world = World(AREAS)
    world.engine.set_room_patterns({"hall": [{A: -75}], "stairs": [{A: -76}]})
    world.show(X, IPHONE, {A: -75})
    world.run_for(20)
    exp = _explanation(world, world.track_id(X))
    assert exp.room_reason is eng.RoomReason.NEAREST
    assert exp.area == "living"


def test_leaving_a_learned_room_takes_switch_polls() -> None:
    world = World(AREAS)
    world.engine.set_room_patterns({"hall": [{A: -75, B: -78}]})
    world.show(X, IPHONE, {A: -75, B: -78})
    world.run_for(20)
    assert world.snap().areas["hall"].devices == 1
    world.show(X, IPHONE, {A: -45, B: -80})
    # The median takes a few polls to move; then the switch polls apply.
    world.run_for(20)
    assert world.snap().areas["living"].devices == 1
    assert world.snap().areas["hall"].devices == 0


def test_new_patterns_reset_learned_rooms() -> None:
    world = World(AREAS)
    world.engine.set_room_patterns({"hall": [{A: -75, B: -78}]})
    world.show(X, IPHONE, {A: -75, B: -78})
    world.run_for(20)
    world.engine.set_room_patterns({})
    world.run_for(4)
    assert world.engine.areas == {"living", "kitchen"}
    assert world.snap().areas["living"].devices == 1


# -- known devices' rooms -----------------------------------------------------------


def test_known_rooms_follow_known_devices() -> None:
    world = World(AREAS, irks=[SPEC_IRK])
    known = make_rpa(SPEC_IRK, b"\x11\x22\x33")
    world.show(known, IPHONE, {B: -55})
    world.run_for(12)
    assert world.snap().known == (eng.KnownRoom(key=0, present=True, area="kitchen"),)
    world.hide(known)
    world.run_for(20)
    assert world.snap().known == (eng.KnownRoom(key=0, present=False, area="kitchen"),)
    world.run_for(60)
    assert world.snap().known == ()


# -- experimental recognition -----------------------------------------------------


def _recognizing(hours: float = 24.0) -> World:
    return World(
        AREAS, config=eng.EngineConfig(recognize=True, recognition_hours=hours)
    )


def test_identity_labels() -> None:
    assert [eng.identity_label(n) for n in (1, 2, 26, 27, 28, 52, 53, 702, 703)] == [
        "A",
        "B",
        "Z",
        "AA",
        "AB",
        "AZ",
        "BA",
        "ZZ",
        "AAA",
    ]


def test_fingerprint_ignores_the_changing_bytes() -> None:
    def fp(payload: dict) -> eng.Fingerprint | None:
        return eng.fingerprint(eng.Category.APPLE, payload["manufacturer_data"], {})

    assert fp(IPHONE) == fp(IPHONE_LATER) == ("apple", 5, 0, 0x1C)
    assert fp(OTHER_IPHONE) != fp(IPHONE)
    handoff = {eng.APPLE_COMPANY_ID: bytes.fromhex("0c0e" + "00" * 14)}
    assert eng.fingerprint(eng.Category.APPLE, handoff, {}) == ("apple", "handoff")
    assert eng.fingerprint(eng.Category.SAMSUNG, SAMSUNG["manufacturer_data"], {}) == (
        "samsung",
        7,
        0x42,
    )
    assert eng.fingerprint(eng.Category.OTHER, {}, {}) is None


def test_recognition_is_off_by_default() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    exp = _explanation(world, world.track_id(X))
    assert exp.identity is None
    assert exp.visits == 0
    assert world.engine._addresses[X].first_payload is None


def test_a_returning_device_is_recognised() -> None:
    world = _recognizing()
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    first = _explanation(world, world.track_id(X))
    assert first.identity == 1
    assert first.visits == 1
    world.hide(X)
    world.run_for(80)  # pruned: the visit is over
    assert world.engine.stats()["tracks"] == 0
    assert world.engine.stats()["identities"] == 1

    world.show(Y, IPHONE_LATER, {B: -60})
    world.run_for(20)
    back = _explanation(world, world.track_id(Y))
    assert back.identity == 1
    assert back.visits == 2
    assert world.snap().returning == 1


def test_an_ambiguous_return_gets_a_new_identity() -> None:
    world = _recognizing()
    world.show(X, IPHONE, {A: -60})
    world.show(Y, IPHONE, {B: -60})
    world.run_for(20)
    world.hide(X)
    world.hide(Y)
    world.run_for(80)
    world.show(Z, IPHONE, {A: -60})
    world.run_for(20)
    exp = _explanation(world, world.track_id(Z))
    assert exp.identity == 3
    assert exp.visits == 1
    assert world.snap().returning == 0


def test_departed_identities_are_forgotten_after_the_retention() -> None:
    world = _recognizing(hours=0.02)  # 72 s
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    world.hide(X)
    world.run_for(160)
    assert world.engine.stats()["identities"] == 0
    world.show(Y, IPHONE, {A: -60})
    world.run_for(20)
    assert _explanation(world, world.track_id(Y)).visits == 1


def test_a_carried_over_payload_bridges_a_long_gap() -> None:
    world = _recognizing()
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    track = world.track_id(X)
    world.hide(X)
    world.run_for(20)  # far beyond the 3 s timing match
    world.show(Y, IPHONE, {B: -70})  # same payload bytes, other room and level
    world.run_for(12)
    assert world.track_id(Y) == track


def test_without_recognition_a_long_gap_starts_a_new_track() -> None:
    world = World(AREAS)
    world.show(X, IPHONE, {A: -60})
    world.run_for(20)
    track = world.track_id(X)
    world.hide(X)
    world.run_for(20)
    world.show(Y, IPHONE, {B: -70})
    world.run_for(12)
    assert world.track_id(Y) not in (None, track)


def test_known_devices_get_no_identity() -> None:
    world = _recognizing()
    known = make_rpa(SPEC_IRK, b"\x11\x22\x33")
    world.engine = eng.PresenceEngine(eng.EngineConfig(recognize=True), irks=[SPEC_IRK])
    world.engine.set_scanners(AREAS)
    world.show(known, IPHONE, {A: -60})
    world.run_for(12)
    exp = next(e for e in world.snap().devices if e.status is eng.Status.HOUSEHOLD)
    assert exp.identity is None
    assert world.engine._addresses[known].first_payload is None
