"""The Devices sensor and the explain action."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.components import persistent_notification
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.util.yaml import parse_yaml
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS
from custom_components.anon_presence.const import CONF_IRKS, DOMAIN, TITLE

from .conftest import (
    AIRPODS,
    GALAXY,
    IPHONE,
    PHONE_1,
    PHONE_2,
    PHONE_4,
    SPEC_IRK,
    SPEC_RPA,
    FakeClock,
    Phones,
    Proxies,
)

DEVICES = "sensor.anon_presence_devices"


@pytest.fixture
def options() -> dict[str, Any]:
    return {**DEFAULT_OPTIONS, CONF_IRKS: [SPEC_IRK.hex()]}


def _devices(hass: HomeAssistant) -> list[dict[str, Any]]:
    state = hass.states.get(DEVICES)
    assert state is not None
    return list(state.attributes["devices"])


async def _explain(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    response = await hass.services.async_call(
        DOMAIN, "explain", data, blocking=True, return_response=True
    )
    assert response is not None
    return dict(response)


async def test_devices_sensor_lists_each_device_and_why(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(PHONE_2, GALAXY, {proxies.attic: -50})
    phones.show(SPEC_RPA, IPHONE, {proxies.kitchen: -60})
    phones.show(PHONE_4, AIRPODS, {proxies.living: -50})  # not phone-like
    await phones.run(20)

    state = hass.states.get(DEVICES)
    assert state is not None
    assert state.state == "3"
    assert state.attributes["omitted"] == 0
    devices = _devices(hass)
    for row in devices:
        assert isinstance(row.pop("id"), int)
    assert devices == [
        {
            "type": "apple",
            "status": "visitor",
            "room": "Living Room",
            "proxy": "living-proxy",
            "counted_in": [
                "Living Room BLE visitors",
                "Living Room BLE occupied",
                "Total",
                "Visitors",
            ],
            "detected_by": "Apple Nearby Info or Handoff advert",
            "why": "Nearest proxy with a room: living-proxy.",
        },
        {
            "type": "samsung",
            "status": "visitor",
            "room": None,
            "proxy": "attic-proxy",
            "counted_in": ["Total", "Visitors", "Unassigned"],
            "detected_by": "Samsung manufacturer data",
            "why": "No room: only proxies without a room hear it (best: attic-proxy).",
        },
        {
            "type": "apple",
            "status": "household",
            "room": "Kitchen",
            "proxy": "kitchen-proxy",
            "counted_in": [
                "Kitchen BLE household",
                "Kitchen BLE occupied",
                "Total",
            ],
            "detected_by": "Apple Nearby Info or Handoff advert",
            "why": "Known device: its address resolves with key 1 in the options. "
            "Nearest proxy with a room: kitchen-proxy.",
        },
    ]
    # Signal levels are for the action only.
    assert "-55" not in json.dumps(devices)

    assert {"devices", "omitted"} <= state.state_info["unrecorded_attributes"]
    registry_entry = er.async_get(hass).async_get(DEVICES)
    assert registry_entry is not None
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_devices_sensor_writes_only_when_a_device_changes(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    await phones.run(20)
    written = hass.states.get(DEVICES)
    assert written is not None

    phones.show(PHONE_1, IPHONE, {proxies.living: -62, proxies.kitchen: -77})
    await phones.run(20)
    state = hass.states.get(DEVICES)
    assert state is not None
    assert state.last_updated == written.last_updated

    phones.show(PHONE_1, IPHONE, {proxies.living: -80, proxies.kitchen: -52})
    await phones.run(20)
    assert [(row["room"], row["proxy"]) for row in _devices(hass)] == [
        ("Kitchen", "kitchen-proxy")
    ]


async def test_devices_sensor_shows_waiting_and_left_devices(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55})
    await phones.run(6)  # published after 5 s, still within the 8 s grace
    (row,) = _devices(hass)
    assert (row["id"], row["status"], row["counted_in"]) == (None, "waiting", [])
    assert row["why"].startswith("New address, not counted for up to 8 s")

    await phones.run(14)
    phones.hide(PHONE_1)
    await phones.run(20)
    (row,) = _devices(hass)
    assert (row["status"], row["counted_in"]) == ("left", [])
    assert row["why"] == (
        "Not heard for over 15 s, so no longer counted; forgotten after 60 s."
    )

    await phones.run(50)
    assert hass.states.get(DEVICES).state == "0"


async def test_explain_action_returns_signals_and_notifies(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(PHONE_2, GALAXY, {proxies.living: -90, proxies.attic: -50})
    phones.show(PHONE_4, AIRPODS, {proxies.living: -50})
    await phones.run(20)

    with patch.object(persistent_notification, "async_create") as create:
        response = await _explain(hass)
    visitor, unassigned = response["devices"]
    assert visitor["signals"] == [
        {"proxy": "living-proxy", "room": "Living Room", "rssi": -55},
        {"proxy": "kitchen-proxy", "room": "Kitchen", "rssi": -80},
    ]
    assert visitor["seen_ago"] == 0.5
    assert unassigned["why"] == (
        "No room: the proxies with a room hear it below their minimum "
        "(best: living-proxy, minimum -85 dBm)."
    )
    assert unassigned["signals"] == [
        {"proxy": "attic-proxy", "room": None, "rssi": -50},
        {"proxy": "living-proxy", "room": "Living Room", "rssi": -90},
    ]
    assert response["not_listed"] == {"not_phone_like": 1, "known_ignored": 0}

    create.assert_called_once()
    message = create.call_args.args[1]
    assert create.call_args.kwargs["notification_id"] == f"{DOMAIN}_devices"
    assert "| Device | Counted as | Room | Signal (dBm) | Why |" in message
    assert (
        f"| #{visitor['id']} Apple | visitor | Living Room "
        "| living-proxy -55, kitchen-proxy -80 | Nearest proxy with a room: "
        "living-proxy. |"
    ) in message
    assert "attic-proxy (no room) -50, living-proxy -90" in message
    assert "1 private addresses that are not phone-like" in message

    with patch.object(persistent_notification, "async_create") as create:
        await _explain(hass, notify=False)
    create.assert_not_called()


async def test_explain_names_the_private_ble_device(
    hass: HomeAssistant, proxies: Proxies, clock: FakeClock
) -> None:
    MockConfigEntry(
        domain="private_ble_device",
        title="Kokbo | iPhone",
        data={"irk": SPEC_IRK.hex()},
    ).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, title=TITLE, options=dict(DEFAULT_OPTIONS))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    phones = Phones(hass, clock, entry)
    phones.show(SPEC_RPA, IPHONE, {proxies.living: -58})
    await phones.run(12)
    (row,) = _devices(hass)
    assert row["why"].startswith(
        'Known device: its address resolves with the key of Private BLE Device "Kokbo | iPhone".'
    )

    create = MagicMock()
    with patch.object(persistent_notification, "async_create", create):
        await _explain(hass)
    assert 'Private BLE Device "Kokbo \\| iPhone"' in create.call_args.args[1]


async def test_explain_needs_a_loaded_entry(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await _explain(hass)
    assert err.value.translation_key == "not_loaded"


async def test_readme_markdown_card_renders(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
    (card,) = [
        block
        for block in re.findall(r"```yaml\n(.*?)```", readme, re.DOTALL)
        if block.startswith("type: markdown")
    ]
    content = parse_yaml(card)["content"]

    assert Template(content, hass).async_render().strip() == (
        "No phone-like devices heard."
    )

    phones.show(PHONE_1, IPHONE, {proxies.living: -55})
    phones.show(PHONE_2, GALAXY, {proxies.attic: -50})
    await phones.run(20)
    first, second = (row["id"] for row in _devices(hass))
    rendered = Template(content, hass).async_render(parse_result=False)
    paragraphs = [
        [line.strip() for line in paragraph.splitlines()]
        for paragraph in re.split(r"\n\s*\n", rendered.strip())
    ]
    assert paragraphs == [
        [
            f"**#{first} Apple** · visitor · Living Room<br>",
            "Nearest proxy with a room: living-proxy.<br>*Counted in: Living Room "
            "BLE visitors, Living Room BLE occupied, Total, Visitors*",
        ],
        [
            f"**#{second} Samsung** · visitor<br>",
            "No room: only proxies without a room hear it (best: attic-proxy).<br>"
            "*Counted in: Total, Visitors, Unassigned*",
        ],
    ]
