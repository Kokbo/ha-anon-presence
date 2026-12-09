"""Entities, counts, repairs and publishing with fake proxies."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS
from custom_components.anon_presence.const import (
    CONF_KNOWN_DEVICES_MODE,
    CONF_USE_PRIVATE_BLE_DEVICE,
    DOMAIN,
    ISSUE_SCANNERS_WITHOUT_AREA,
    TITLE,
)
from custom_components.anon_presence.engine import AreaCounts, Snapshot

from .conftest import (
    GALAXY,
    IPHONE,
    PHONE_1,
    PHONE_2,
    PHONE_3,
    PIXEL,
    SPEC_IRK,
    SPEC_RPA,
    FakeClock,
    Phones,
    Proxies,
    add_proxy,
)

AREA_ATTRS = ("apple", "samsung", "android", "household", "stationary")


def _attrs(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return {key: state.attributes[key] for key in AREA_ATTRS}


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


async def test_entities_created_per_area(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert entry.state is ConfigEntryState.LOADED
    for area in ("living_room", "kitchen"):
        assert _state(hass, f"sensor.{area}_ble_devices") == "0"
        assert _state(hass, f"binary_sensor.{area}_ble_occupied") == STATE_OFF
        assert _attrs(hass, f"sensor.{area}_ble_devices") == dict.fromkeys(
            AREA_ATTRS, 0
        )
        assert _state(hass, f"sensor.{area}_ble_household") == "0"
    for key in ("total", "visitors", "unassigned"):
        assert _state(hass, f"sensor.anon_presence_{key}") == "0"
    assert not [s for s in hass.states.async_entity_ids() if "attic" in s]

    state = hass.states.get("sensor.living_room_ble_devices")
    assert state.attributes["friendly_name"] == (
        "Anonymous BLE Presence Living Room BLE visitors"
    )
    household = hass.states.get("sensor.living_room_ble_household")
    assert household.attributes["friendly_name"] == (
        "Anonymous BLE Presence Living Room BLE household"
    )
    assert household.attributes["state_class"] == "measurement"
    assert state.attributes["state_class"] == "measurement"
    assert set(AREA_ATTRS) <= state.state_info["unrecorded_attributes"]
    occupied = hass.states.get("binary_sensor.living_room_ble_occupied")
    assert occupied.attributes["device_class"] == "occupancy"

    registry = er.async_get(hass)
    heard = registry.async_get("sensor.anon_presence_attic_proxy_heard")
    assert heard is not None
    assert heard.entity_category is EntityCategory.DIAGNOSTIC
    assert heard.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_counts_follow_phones(
    hass: HomeAssistant, proxies: Proxies, phones: Phones
) -> None:
    phones.show(PHONE_1, IPHONE, {proxies.living: -55, proxies.kitchen: -80})
    phones.show(PHONE_2, GALAXY, {proxies.kitchen: -60, proxies.living: -82})
    phones.show(PHONE_3, PIXEL, {proxies.attic: -50})
    await phones.run(20)

    assert _state(hass, "sensor.living_room_ble_devices") == "1"
    assert _attrs(hass, "sensor.living_room_ble_devices")["apple"] == 1
    assert _state(hass, "sensor.kitchen_ble_devices") == "1"
    assert _attrs(hass, "sensor.kitchen_ble_devices")["samsung"] == 1
    assert _state(hass, "binary_sensor.living_room_ble_occupied") == STATE_ON
    assert _state(hass, "binary_sensor.kitchen_ble_occupied") == STATE_ON
    assert _state(hass, "sensor.anon_presence_total") == "3"
    assert _state(hass, "sensor.anon_presence_visitors") == "3"
    assert _state(hass, "sensor.anon_presence_unassigned") == "1"

    # The iPhone walks into the kitchen: the hysteresis needs 3 polls.
    phones.show(PHONE_1, IPHONE, {proxies.living: -80, proxies.kitchen: -52})
    await phones.run(16)
    assert _state(hass, "sensor.living_room_ble_devices") == "0"
    assert _state(hass, "sensor.kitchen_ble_devices") == "2"
    # Occupancy holds for occupied_hold (120 s by default) after the room empties.
    assert _state(hass, "binary_sensor.living_room_ble_occupied") == STATE_ON
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=121))
    await hass.async_block_till_done()
    assert _state(hass, "binary_sensor.living_room_ble_occupied") == STATE_OFF

    for address in (PHONE_1, PHONE_2, PHONE_3):
        phones.hide(address)
    await phones.run(20)
    assert _state(hass, "sensor.kitchen_ble_devices") == "0"
    assert _state(hass, "sensor.anon_presence_total") == "0"


async def test_renamed_entity_keeps_updating(
    hass: HomeAssistant, proxies: Proxies, phones: Phones
) -> None:
    registry = er.async_get(hass)
    registry.async_update_entity(
        "sensor.kitchen_ble_devices", new_entity_id="sensor.keuken_telefoons"
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_ble_devices") is None
    assert _state(hass, "sensor.keuken_telefoons") == "0"

    phones.show(PHONE_2, GALAXY, {proxies.kitchen: -60, proxies.living: -82})
    await phones.run(20)
    assert _state(hass, "sensor.keuken_telefoons") == "1"
    assert hass.states.get("sensor.kitchen_ble_devices") is None


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        # (living devices, household attr, occupied, total, visitors)
        ("household", ("0", 1, STATE_ON, "1", "0")),
        ("ignore", ("0", 0, STATE_OFF, "0", "0")),
    ],
)
async def test_private_ble_device_keys_mark_known_devices(
    hass: HomeAssistant,
    proxies: Proxies,
    clock: FakeClock,
    mode: str,
    expected: tuple[str, int, str, str, str],
) -> None:
    MockConfigEntry(
        domain="private_ble_device", data={"irk": SPEC_IRK.hex()}
    ).add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        options={**DEFAULT_OPTIONS, CONF_KNOWN_DEVICES_MODE: mode},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.options[CONF_USE_PRIVATE_BLE_DEVICE] is True  # on by default

    phones = Phones(hass, clock, entry)
    phones.show(SPEC_RPA, IPHONE, {proxies.living: -58})
    await phones.run(12)

    assert (
        _state(hass, "sensor.living_room_ble_devices"),
        _attrs(hass, "sensor.living_room_ble_devices")["household"],
        _state(hass, "binary_sensor.living_room_ble_occupied"),
        _state(hass, "sensor.anon_presence_total"),
        _state(hass, "sensor.anon_presence_visitors"),
    ) == expected


async def test_reloads_when_private_ble_device_keys_change(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert entry.runtime_data.engine.stats()["known_irks"] == 0
    pbd = MockConfigEntry(domain="private_ble_device", data={"irk": SPEC_IRK.hex()})
    pbd.add_to_hass(hass)
    async_dispatcher_send(
        hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.ADDED, pbd
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.engine.stats()["known_irks"] == 1

    # Changes to other integrations' entries do not reload.
    coordinator = entry.runtime_data
    other = MockConfigEntry(domain="test_other")
    other.add_to_hass(hass)
    async_dispatcher_send(
        hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.ADDED, other
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is coordinator


async def test_repair_issue_lists_scanners_without_area(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA)
    assert issue is not None
    assert "- attic-proxy" in issue.translation_placeholders["scanners"]
    assert "living-proxy" not in issue.translation_placeholders["scanners"]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA) is None
    )
    assert _state(hass, "sensor.living_room_ble_devices") == STATE_UNAVAILABLE


async def test_new_proxy_adds_area_entities(
    hass: HomeAssistant, proxies: Proxies, phones: Phones
) -> None:
    office = ar.async_get(hass).async_create("Office")
    await add_proxy(
        hass,
        proxies.owner,
        "AA:BB:CC:00:00:42",
        "office-proxy",
        office.id,
        proxies.cancels,
    )
    await phones.run(6)
    assert _state(hass, "sensor.office_ble_devices") == "0"
    assert _state(hass, "binary_sensor.office_ble_occupied") == STATE_OFF


async def test_publishes_at_most_every_5_seconds(
    hass: HomeAssistant, entry: MockConfigEntry, clock: FakeClock
) -> None:
    coordinator = entry.runtime_data
    areas = dict(coordinator.data.areas)

    def snap(total: int) -> Snapshot:
        return Snapshot(
            areas=areas, total=total, visitors=total, unassigned=0, heard={}
        )

    published: list[int] = []
    coordinator.async_add_listener(lambda: published.append(coordinator.data.total))
    with patch.object(coordinator.engine, "snapshot") as snapshot:
        for advance, total in ((6, 1), (2, 2), (2, 2), (2, 2), (2, 2), (2, 3)):
            snapshot.return_value = snap(total)
            clock.advance(advance)
            await coordinator.async_refresh()
    # 1 is published (6 s after setup); 2 is held back twice and published
    # 6 s after 1; the unchanged 2 is not published again; 3 comes 4 s after
    # the last publication and waits.
    assert published == [1, 2]


async def test_counts_are_area_counts_objects(entry: MockConfigEntry) -> None:
    assert entry.runtime_data.data.areas["living_room"] == AreaCounts()
