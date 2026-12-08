"""No addresses leak; diagnostics and the calibrate action."""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from unittest.mock import patch

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.anon_presence.const import CONF_IRKS, DOMAIN
from custom_components.anon_presence.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    AIRPODS,
    GALAXY,
    IPHONE,
    PHONE_1,
    PHONE_2,
    PHONE_3,
    PHONE_4,
    PIXEL,
    SPEC_IRK,
    SPEC_RPA,
    Phones,
    Proxies,
)

PHONE_ADDRESSES = (PHONE_1, PHONE_2, PHONE_3, PHONE_4, SPEC_RPA)


def _forms(address: str) -> set[str]:
    bare = address.replace(":", "")
    return {
        address.upper(),
        address.lower(),
        bare.upper(),
        bare.lower(),
        address.replace(":", "-").upper(),
        address.replace(":", "-").lower(),
    }


def assert_no_addresses(text: str) -> None:
    for address in PHONE_ADDRESSES:
        for form in _forms(address):
            assert form not in text, f"address leaked: {form}"


async def _calibrate(
    hass: HomeAssistant, entry: MockConfigEntry, phones: Phones, area: str
) -> dict[str, Any]:
    async def collect(duration: float) -> None:
        await phones.run(20)

    with patch.object(entry.runtime_data, "_async_wait", collect):
        response = await hass.services.async_call(
            DOMAIN,
            "calibrate",
            {"area": area, "duration": 60},
            blocking=True,
            return_response=True,
        )
    assert response is not None
    return dict(response)


@pytest.fixture
def options() -> dict[str, Any]:
    from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS

    return {**DEFAULT_OPTIONS, CONF_IRKS: [SPEC_IRK.hex()]}


async def test_no_address_in_states_logs_diagnostics_or_responses(
    hass: HomeAssistant,
    proxies: Proxies,
    phones: Phones,
    entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.anon_presence")
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(PHONE_2, GALAXY, {proxies.kitchen: -60})
    phones.show(PHONE_3, PIXEL, {proxies.attic: -50})
    phones.show(PHONE_4, AIRPODS, {proxies.living: -50})
    phones.show(SPEC_RPA, IPHONE, {proxies.living: -62})
    await phones.run(30)
    assert hass.states.get("sensor.anon_presence_total").state == "4"

    states = [
        {"entity_id": s.entity_id, "state": s.state, "attributes": dict(s.attributes)}
        for s in hass.states.async_all()
        if s.entity_id.startswith(("sensor.", "binary_sensor."))
    ]
    assert_no_addresses(json.dumps(states, default=str))

    ours = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert ours
    assert_no_addresses(json.dumps([e.unique_id for e in ours]))
    assert_no_addresses(json.dumps(dict(entry.options)))

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert_no_addresses(json.dumps(diagnostics, default=str))

    response = await _calibrate(hass, entry, phones, "living_room")
    assert_no_addresses(json.dumps(response, default=str))

    with patch.object(persistent_notification, "async_create") as create:
        response = await hass.services.async_call(
            DOMAIN, "explain", {}, blocking=True, return_response=True
        )
    assert response is not None
    assert len(response["devices"]) == 4
    assert_no_addresses(json.dumps(response, default=str))
    assert_no_addresses(json.dumps(create.call_args.args[1:], default=str))

    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "anon_presence/map"})
    msg = await client.receive_json()
    assert len(msg["result"]["devices"]) == 4
    assert_no_addresses(json.dumps(msg))

    ours_logged = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.anon_presence")
    )
    assert_no_addresses(ours_logged)


async def test_diagnostics_content(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(SPEC_RPA, IPHONE, {proxies.kitchen: -60})
    await phones.run(20)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["options"][CONF_IRKS] == "**REDACTED**"
    assert diagnostics["engine"]["known_irks"] == 1

    scanners = {row["name"]: row for row in diagnostics["scanners"]}
    assert scanners["living-proxy"]["area"] == "living_room"
    assert scanners["living-proxy"]["offset"] == 0.0
    assert scanners["living-proxy"]["heard"] == 1
    assert scanners["attic-proxy"]["area"] is None

    assert len(diagnostics["tracks"]) == 2
    visitor = next(t for t in diagnostics["tracks"] if not t["household"])
    household = next(t for t in diagnostics["tracks"] if t["household"])
    assert re.fullmatch(r"[0-9a-f]{12}", visitor["address_hash"])
    assert visitor["address_hash"] != household["address_hash"]
    assert visitor["area"] == "living_room"
    assert visitor["nearest_scanner"] == "living-proxy"
    assert visitor["median_rssi"] == {"living-proxy": -55.0, "kitchen-proxy": -80.0}
    assert household["area"] == "kitchen"
    assert visitor["present"] is True
    assert diagnostics["counts"]["areas"]["kitchen"]["household"] == 1


async def test_calibrate_reports_strongest_device(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -52, proxies.kitchen: -77})
    phones.show(PHONE_2, GALAXY, {proxies.living: -75})  # someone further away
    await phones.run(20)

    response = await _calibrate(hass, entry, phones, "living_room")
    assert response["area"] == "living_room"
    assert response["device"] == {"category": "apple", "household": False}
    rows = {row["scanner"]: row for row in response["scanners"]}
    assert rows["living-proxy"]["median_rssi"] == -52
    assert rows["living-proxy"]["adjusted_rssi"] == -52
    assert rows["living-proxy"]["samples"] >= 10  # one per poll
    assert rows["kitchen-proxy"]["median_rssi"] == -77
    assert [row["scanner"] for row in response["scanners"]] == [
        "living-proxy",
        "kitchen-proxy",
    ]


async def test_calibrate_needs_a_proxy_in_the_area(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    garage = ar.async_get(hass).async_create("Garage")
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "calibrate",
            {"area": garage.id, "duration": 10},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "no_scanner_in_area"
