"""The proxy map: the websocket command and the dashboard card."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from homeassistant.components import frontend
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import (
    ClientSessionGenerator,
    WebSocketGenerator,
)

from custom_components.anon_presence.const import CONF_IGNORE, CONF_SCANNERS, DOMAIN
from custom_components.anon_presence.map_card import CARD_URL

from .conftest import GALAXY, IPHONE, PHONE_1, PHONE_2, Phones, Proxies

MANIFEST = Path(__file__).parents[2] / "custom_components" / DOMAIN / "manifest.json"


async def _map(ws_client: WebSocketGenerator, **kwargs: str) -> dict:
    client = await ws_client(**kwargs)
    await client.send_json_auto_id({"type": "anon_presence/map"})
    return await client.receive_json()


async def test_map_lists_proxies_and_what_each_hears(
    hass: HomeAssistant,
    proxies: Proxies,
    phones: Phones,
    entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(PHONE_2, GALAXY, {proxies.attic: -50})
    await phones.run(20)

    msg = await _map(hass_ws_client)
    assert msg["success"]
    result = msg["result"]
    ids = {proxy["name"]: proxy["id"] for proxy in result["proxies"]}
    rooms = {proxy["name"]: proxy["room"] for proxy in result["proxies"]}
    assert rooms["living-proxy"] == "Living Room"
    assert rooms["attic-proxy"] is None
    assert sorted(ids.values()) == [f"p{i}" for i in range(len(ids))]

    phone, galaxy = result["devices"]
    assert phone["key"] == f"t{phone['id']}"
    assert (phone["type"], phone["status"], phone["room"]) == (
        "apple",
        "visitor",
        "Living Room",
    )
    assert phone["why"] == "Nearest proxy with a room: living-proxy."
    assert phone["links"] == [
        {"proxy": ids["living-proxy"], "rssi": -55, "nearest": True},
        {"proxy": ids["kitchen-proxy"], "rssi": -80, "nearest": False},
    ]
    assert (galaxy["status"], galaxy["room"]) == ("visitor", None)
    assert galaxy["links"] == [
        {"proxy": ids["attic-proxy"], "rssi": -50, "nearest": True}
    ]
    assert result["omitted"] == 0
    assert result["min_rssi"] == -85.0


async def test_ignored_proxy_is_left_out(
    hass: HomeAssistant,
    proxies: Proxies,
    phones: Phones,
    entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_SCANNERS: {proxies.kitchen.source: {CONF_IGNORE: True}},
        },
    )
    await hass.async_block_till_done()
    phones.entry = entry
    phones.show(PHONE_1, IPHONE, {proxies.living: -75, proxies.kitchen: -50})
    await phones.run(20)

    result = (await _map(hass_ws_client))["result"]
    assert "kitchen-proxy" not in {proxy["name"] for proxy in result["proxies"]}
    (phone,) = result["devices"]
    assert phone["room"] == "Living Room"
    assert [link["rssi"] for link in phone["links"]] == [-75]
    assert hass.states.get("sensor.living_room_ble_devices").state == "1"
    assert hass.states.get("sensor.kitchen_ble_devices").state == "unavailable"


async def test_map_is_for_admins_only(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    msg = await _map(hass_ws_client, access_token=hass_read_only_access_token)
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def test_map_needs_a_loaded_entry(
    hass: HomeAssistant, entry: MockConfigEntry, hass_ws_client: WebSocketGenerator
) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    msg = await _map(hass_ws_client)
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


async def test_card_is_served(
    hass: HomeAssistant, entry: MockConfigEntry, hass_client: ClientSessionGenerator
) -> None:
    client = await hass_client()
    response = await client.get(CARD_URL)
    assert response.status == 200
    assert "customElements.define(TAG, AnonPresenceMapCard)" in await response.text()


@pytest.mark.parametrize("with_frontend", [True, False])
async def test_card_is_loaded_on_dashboards(
    hass: HomeAssistant, proxies: Proxies, with_frontend: bool
) -> None:
    if with_frontend:
        hass.config.components.add("frontend")
    version = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    with patch.object(frontend, "add_extra_js_url") as add_extra_js_url:
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
    if with_frontend:
        add_extra_js_url.assert_called_once_with(hass, f"{CARD_URL}?v={version}")
    else:
        add_extra_js_url.assert_not_called()
