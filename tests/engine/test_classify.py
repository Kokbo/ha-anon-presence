"""Classification, address filter and IRK parsing/resolution."""

from __future__ import annotations

import base64

import pytest

import anon_presence_engine as eng
from helpers import (
    AIRPODS,
    ANDROID,
    APPLE_HANDOFF_AND_NEARBY,
    FIND_MY,
    IBEACON,
    IPHONE,
    MICROSOFT,
    SAMSUNG,
    SPEC_IRK,
    SPEC_RPA,
    UNKNOWN,
    make_rpa,
)


def _classify(payload: dict) -> eng.Category | None:
    return eng.classify(
        payload.get("manufacturer_data", {}), payload.get("service_data", {})
    )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (IPHONE, eng.Category.APPLE),
        (APPLE_HANDOFF_AND_NEARBY, eng.Category.APPLE),
        (AIRPODS, None),
        (FIND_MY, None),
        (IBEACON, None),
        (SAMSUNG, eng.Category.SAMSUNG),
        (ANDROID, eng.Category.ANDROID),
        (MICROSOFT, None),
        (UNKNOWN, None),
        ({}, None),
    ],
    ids=[
        "nearby_info",
        "handoff_plus_nearby",
        "airpods",
        "find_my",
        "ibeacon_only",
        "samsung",
        "fast_pair",
        "microsoft",
        "unknown_company",
        "empty",
    ],
)
def test_classify(payload: dict, expected: eng.Category | None) -> None:
    assert _classify(payload) is expected


def test_apple_blocks_walk_all_blocks() -> None:
    payload = bytes.fromhex("0c0e" + "00" * 14 + "0f03aabbcc" + "1005031c1e2a3b")
    assert [t for t, _ in eng.iter_apple_blocks(payload)] == [0x0C, 0x0F, 0x10]
    # Unknown block (0x0F, Nearby Action) before Nearby Info: still a phone.
    assert eng.classify({eng.APPLE_COMPANY_ID: payload[16:]}, {}) is eng.Category.APPLE


def test_apple_handoff_alone_is_apple() -> None:
    payload = bytes.fromhex("0c0e" + "00" * 14)
    assert eng.classify({eng.APPLE_COMPANY_ID: payload}, {}) is eng.Category.APPLE


def test_apple_ignored_block_wins_over_phone_block() -> None:
    payload = bytes.fromhex("1005011c1e2a3b" + "0703010203")
    assert eng.classify({eng.APPLE_COMPANY_ID: payload}, {}) is None


@pytest.mark.parametrize("payload", [b"", b"\x10", b"\x10\xff\x01", b"\x00\x00" * 4])
def test_apple_malformed_payload_does_not_crash(payload: bytes) -> None:
    eng.classify({eng.APPLE_COMPANY_ID: payload}, {})


def test_microsoft_rule_wins_over_fast_pair() -> None:
    assert eng.classify(MICROSOFT["manufacturer_data"], ANDROID["service_data"]) is None


def test_rule_table_is_extensible() -> None:
    google = eng.ClassificationRule(
        "google_mfr", "manufacturer", 0x00E0, lambda _p: eng.Category.ANDROID
    )
    rules = (*eng.CLASSIFICATION_RULES, google)
    assert eng.classify({0x00E0: b"\x01"}, {}) is None
    assert eng.classify({0x00E0: b"\x01"}, {}, rules) is eng.Category.ANDROID


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("40:00:00:00:00:00", True),
        ("5A:12:34:56:78:9A", True),
        ("7F:FF:FF:FF:FF:FF", True),
        ("3F:FF:FF:FF:FF:FF", False),  # non-resolvable private (or public)
        ("80:00:00:00:00:00", False),
        ("C0:11:22:33:44:55", False),  # static random
        ("00:1A:7D:DA:71:13", False),  # public
        ("ZZ:00:00:00:00:00", False),
        ("", False),
    ],
)
def test_is_resolvable_private(address: str, expected: bool) -> None:
    assert eng.is_resolvable_private(address) is expected


# -- IRKs -------------------------------------------------------------------


def test_parse_irk_hex_variants() -> None:
    hex_irk = SPEC_IRK.hex()
    assert eng.parse_irk(hex_irk) == SPEC_IRK
    assert eng.parse_irk(hex_irk.upper()) == SPEC_IRK
    assert eng.parse_irk(f"irk:{hex_irk}") == SPEC_IRK
    assert (
        eng.parse_irk(":".join(hex_irk[i : i + 2] for i in range(0, 32, 2))) == SPEC_IRK
    )
    assert eng.parse_irk(f"  {hex_irk}\n") == SPEC_IRK


def test_parse_irk_base64_is_reversed_like_private_ble_device() -> None:
    encoded = base64.b64encode(bytes(reversed(SPEC_IRK))).decode()
    assert encoded.endswith("=")
    assert eng.parse_irk(encoded) == SPEC_IRK


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-hex",
        "ec0234a357c8ad05341010a60a397d",
        "ec0234a357c8ad05341010a60a397d9b00",
        "@@@@=",
        "AAAA=",
    ],
)
def test_parse_irk_invalid(value: str) -> None:
    assert eng.parse_irk(value) is None


def test_parse_irk_lines() -> None:
    text = f"# my phone\n{SPEC_IRK.hex()}\n\nbogus\n{SPEC_IRK.hex()}  # duplicate\n"
    valid, invalid = eng.parse_irk_lines(text)
    assert valid == [SPEC_IRK]
    assert invalid == ["bogus"]


def test_resolve_spec_test_vector() -> None:
    resolver = eng.IrkResolver([bytes(16), SPEC_IRK])
    assert len(resolver) == 2
    assert resolver.resolve(SPEC_RPA) == 1
    assert resolver.resolve(SPEC_RPA.lower()) == 1
    assert resolver.resolve("70:81:94:0D:FB:AB") is None
    assert resolver.resolve("C0:81:94:0D:FB:AA") is None


def test_make_rpa_matches_resolver() -> None:
    resolver = eng.IrkResolver([SPEC_IRK])
    assert make_rpa(SPEC_IRK, bytes.fromhex("708194")) == SPEC_RPA
    assert resolver.resolve(make_rpa(SPEC_IRK, b"\x12\x34\x56")) == 0


def test_statistics_helpers() -> None:
    assert eng.median([3, 1, 2]) == 2
    assert eng.median([4, 1, 3, 2]) == 2.5
    assert eng.spread([-60.0] * 10) == 0
    assert eng.spread([float(v) for v in range(-70, -59)]) == 8  # P90 -61, P10 -69
