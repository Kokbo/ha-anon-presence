"""Combined occupancy, known rooms, learned rooms, calibration and recognition."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS
from custom_components.anon_presence.const import (
    CONF_AREA_SENSORS,
    CONF_IRKS,
    CONF_KNOWN_ROOM_SENSORS,
    CONF_OCCUPIED_HOLD,
    CONF_OFFSET,
    CONF_RECOGNIZE,
    CONF_SCANNERS,
    CONF_USE_PRIVATE_BLE_DEVICE,
    DOMAIN,
    STORAGE_KEY,
)

from .conftest import (
    IPHONE,
    PHONE_1,
    PHONE_2,
    PHONE_3,
    SPEC_IRK,
    SPEC_RPA,
    FakeClock,
    Phones,
    Proxies,
)
from .test_ha_privacy import assert_no_addresses

RADAR = "binary_sensor.living_radar"
COMBINED = "binary_sensor.living_room_combined_occupied"


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


async def _call(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    phones: Phones,
    action: str,
    **data: Any,
) -> dict[str, Any]:
    async def collect(duration: float) -> None:
        await phones.run(20)

    with patch.object(entry.runtime_data, "_async_wait", collect):
        response = await hass.services.async_call(
            DOMAIN, action, data, blocking=True, return_response=True
        )
    assert response is not None
    return dict(response)


# -- combined occupancy ------------------------------------------------------------


@pytest.fixture
def options(hass: HomeAssistant) -> dict[str, Any]:
    hass.states.async_set(RADAR, STATE_OFF)
    return {
        **DEFAULT_OPTIONS,
        CONF_OCCUPIED_HOLD: 0,
        CONF_AREA_SENSORS: {"living_room": [RADAR]},
    }


async def test_combined_occupancy(
    hass: HomeAssistant,
    proxies: Proxies,
    phones: Phones,
    clock: FakeClock,
    entry: MockConfigEntry,
) -> None:
    assert _state(hass, COMBINED) == STATE_OFF

    # The radar alone turns it on, and biases the proxy choice.
    hass.states.async_set(RADAR, STATE_ON)
    await hass.async_block_till_done()
    assert _state(hass, COMBINED) == STATE_ON
    assert entry.runtime_data.engine._active_areas == {"living_room"}

    # A phone keeps it on while the radar was on recently...
    phones.show(PHONE_1, IPHONE, {proxies.living: -55})
    await phones.run(20)
    hass.states.async_set(RADAR, STATE_OFF)
    await hass.async_block_till_done()
    await phones.run(4)
    assert _state(hass, COMBINED) == STATE_ON
    assert _state(hass, "binary_sensor.living_room_ble_occupied") == STATE_ON

    # ...but not after the motion window (10 min): a phone on a desk alone.
    clock.advance(601)
    await phones.run(8)  # the phone is heard again, as a new device
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=601))
    await hass.async_block_till_done()
    assert _state(hass, COMBINED) == STATE_OFF
    assert _state(hass, "binary_sensor.living_room_ble_occupied") == STATE_ON


async def test_combined_sensor_is_removed_with_its_room(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    assert registry.async_get(COMBINED) is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_AREA_SENSORS: {}}
    )
    await hass.async_block_till_done()
    assert registry.async_get(COMBINED) is None


# -- known rooms --------------------------------------------------------------------


async def test_known_device_room_sensor(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_IRKS: [SPEC_IRK.hex()],
            CONF_USE_PRIVATE_BLE_DEVICE: False,
            CONF_KNOWN_ROOM_SENSORS: True,
        },
    )
    await hass.async_block_till_done()
    phones.entry = entry
    sensor = "sensor.known_device_1_ble_room"
    assert _state(hass, sensor) == "away"

    phones.show(SPEC_RPA, IPHONE, {proxies.kitchen: -55})
    await phones.run(12)
    state = hass.states.get(sensor)
    assert state.state == "Kitchen"
    assert state.attributes["area_id"] == "kitchen"
    assert state.attributes["friendly_name"].endswith("Known device 1 room")
    assert _state(hass, "sensor.kitchen_ble_household") == "1"

    phones.show(SPEC_RPA, IPHONE, {proxies.attic: -55})
    await phones.run(20)
    assert _state(hass, sensor) == "unassigned"

    phones.hide(SPEC_RPA)
    await phones.run(20)
    assert _state(hass, sensor) == "away"

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_KNOWN_ROOM_SENSORS: False}
    )
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(sensor) is None


# -- calibration ------------------------------------------------------------------


async def test_calibrate_suggests_and_applies_offsets(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    # The kitchen proxy, next door, hears it within the switch margin (4 dB)
    # of the -60 dBm target.
    phones.show(PHONE_1, IPHONE, {proxies.living: -66, proxies.kitchen: -62})
    await phones.run(20)

    response = await _call(
        hass, entry, phones, "calibrate", area="living_room", duration=60
    )
    rows = {row["scanner"]: row for row in response["scanners"]}
    assert rows["living-proxy"]["suggested_offset"] == 6
    assert rows["living-proxy"]["too_close"] is False
    assert rows["kitchen-proxy"]["suggested_offset"] is None
    assert rows["kitchen-proxy"]["too_close"] is True
    assert response["applied"] is False
    assert entry.options[CONF_SCANNERS] == {}

    response = await _call(
        hass, entry, phones, "calibrate", area="living_room", duration=60, apply=True
    )
    assert response["applied"] is True
    await hass.async_block_till_done()
    assert entry.options[CONF_SCANNERS] == {proxies.living.source: {CONF_OFFSET: 6.0}}
    assert entry.runtime_data.scanners[proxies.living.source].offset == 6.0


# -- learned rooms ------------------------------------------------------------------


async def test_learn_and_forget_a_room_without_a_proxy(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    proxies: Proxies,
    phones: Phones,
    entry: MockConfigEntry,
) -> None:
    hall = ar.async_get(hass).async_create("Hall")
    phones.show(PHONE_1, IPHONE, {proxies.living: -76, proxies.kitchen: -77})
    await phones.run(20)

    response = await _call(hass, entry, phones, "learn_room", area=hall.id, duration=30)
    assert response["learned"] >= 10
    assert response["device"] == {"category": "apple", "known": False}
    stored = json.dumps(hass_storage[STORAGE_KEY])
    assert_no_addresses(stored)
    assert hall.id in hass_storage[STORAGE_KEY]["data"]["rooms"]

    # Another phone with the same pattern lands in the hall.
    phones.hide(PHONE_1)
    phones.show(PHONE_2, IPHONE, {proxies.living: -76, proxies.kitchen: -78})
    await phones.run(20)
    assert _state(hass, "sensor.hall_ble_devices") == "1"
    assert _state(hass, "binary_sensor.hall_ble_occupied") == STATE_ON
    rows = hass.states.get("sensor.anon_presence_devices").attributes["devices"]
    assert any("learned signal pattern of Hall" in row["why"] for row in rows)

    response = await _call(hass, entry, phones, "forget_room", area=hall.id)
    assert response == {"forgotten": [hall.id]}
    assert hass_storage[STORAGE_KEY]["data"]["rooms"] == {}
    await phones.run(10)
    assert _state(hass, "sensor.hall_ble_devices") == "unavailable"


async def test_learned_patterns_survive_a_reload(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    hall = ar.async_get(hass).async_create("Hall")
    phones.show(PHONE_1, IPHONE, {proxies.living: -76, proxies.kitchen: -77})
    await phones.run(20)
    await _call(hass, entry, phones, "learn_room", area=hall.id, duration=30)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.learned_areas == {hall.id}


async def test_learn_room_errors(
    hass: HomeAssistant, phones: Phones, entry: MockConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, entry, phones, "learn_room", area="nowhere")
    assert err.value.translation_key == "unknown_area"
    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass, entry, phones, "learn_room", area="kitchen", known_device="Nobody"
        )
    assert err.value.translation_key == "unknown_known_device"


# -- experimental recognition -----------------------------------------------------


async def test_recognition_is_off_by_default(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert hass.states.get("sensor.anon_presence_returning") is None


async def test_returning_visitor_is_recognised(
    hass: HomeAssistant, proxies: Proxies, phones: Phones, entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_RECOGNIZE: True}
    )
    await hass.async_block_till_done()
    phones.show(PHONE_1, IPHONE, {proxies.living: -60})
    await phones.run(20)
    assert _state(hass, "sensor.anon_presence_returning") == "0"
    rows = hass.states.get("sensor.anon_presence_devices").attributes["devices"]
    assert rows[0]["identity"] == "Visitor A"
    assert rows[0]["visits"] == 1

    phones.hide(PHONE_1)
    await phones.run(80)
    phones.show(PHONE_3, IPHONE, {proxies.kitchen: -60})
    await phones.run(20)
    assert _state(hass, "sensor.anon_presence_returning") == "1"
    rows = hass.states.get("sensor.anon_presence_devices").attributes["devices"]
    assert rows[0]["identity"] == "Visitor A"
    assert rows[0]["visits"] == 2
    assert "back for visit 2" in rows[0]["why"]

    states = [
        {"entity_id": s.entity_id, "state": s.state, "attributes": dict(s.attributes)}
        for s in hass.states.async_all()
    ]
    assert_no_addresses(json.dumps(states, default=str))

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_RECOGNIZE: False}
    )
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get("sensor.anon_presence_returning") is None
