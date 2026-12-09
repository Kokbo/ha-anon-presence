"""Config flow and options flow."""

from __future__ import annotations

import base64
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    issue_registry as ir,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS
from custom_components.anon_presence.const import (
    CONF_AREA,
    CONF_AREA_SENSORS,
    CONF_COUNT_ANDROID,
    CONF_IGNORE,
    CONF_IRKS,
    CONF_KNOWN_DEVICES_MODE,
    CONF_KNOWN_ROOM_SENSORS,
    CONF_MIN_RSSI,
    CONF_MOTION_WINDOW,
    CONF_OCCUPIED_HOLD,
    CONF_OFFSET,
    CONF_PRESENCE_BIAS,
    CONF_RECOGNITION_HOURS,
    CONF_RECOGNIZE,
    CONF_SCANNER,
    CONF_SCANNERS,
    CONF_STATIONARY_HOURS,
    CONF_SWITCH_CYCLES,
    CONF_SWITCH_DB,
    CONF_USE_PRIVATE_BLE_DEVICE,
    DOMAIN,
    ISSUE_SCANNERS_WITHOUT_AREA,
)
from custom_components.anon_presence.engine import APPLE_ONLY_RULES, KnownDevices

from .conftest import SPEC_IRK, Proxies


async def test_user_flow_creates_entry(hass: HomeAssistant, proxies: Proxies) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    with patch(
        "custom_components.anon_presence.async_setup_entry", return_value=True
    ) as setup:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Anonymous BLE Presence"
    assert result["data"] == {}
    assert result["options"] == DEFAULT_OPTIONS
    assert result["options"][CONF_USE_PRIVATE_BLE_DEVICE] is True
    assert len(setup.mock_calls) == 1


async def test_user_flow_aborts_without_scanners(
    hass: HomeAssistant, enable_bluetooth: None
) -> None:
    with patch(
        "custom_components.anon_presence.config_flow.bluetooth.async_scanner_count",
        return_value=0,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_scanners"


async def test_single_instance(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "settings",
        "occupancy",
        "rooms",
        "scanners",
        "known_devices",
        "experimental",
    ]
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_options_settings(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    result = await _open(hass, entry, "settings")
    assert result["step_id"] == "settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_MIN_RSSI: -80,
            CONF_SWITCH_DB: 5.5,
            CONF_SWITCH_CYCLES: 4,
            CONF_STATIONARY_HOURS: 2,
            CONF_COUNT_ANDROID: False,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()  # reload
    assert entry.options[CONF_MIN_RSSI] == -80
    assert entry.options[CONF_SWITCH_CYCLES] == 4
    assert entry.options[CONF_COUNT_ANDROID] is False
    engine = entry.runtime_data.engine
    config = engine.config
    assert (config.min_rssi, config.switch_db, config.switch_cycles) == (-80, 5.5, 4)
    assert config.stationary_hours == 2
    assert engine._rules is APPLE_ONLY_RULES


async def test_options_occupancy(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    result = await _open(hass, entry, "occupancy")
    assert result["step_id"] == "occupancy"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_OCCUPIED_HOLD: 300, CONF_MOTION_WINDOW: 5, CONF_PRESENCE_BIAS: 2.5},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.occupied_hold == 300
    assert coordinator.motion_window == 300
    assert coordinator.engine.config.presence_bias_db == 2.5


async def test_options_room_presence_sensors(
    hass: HomeAssistant, proxies: Proxies, entry: MockConfigEntry
) -> None:
    area_registry = ar.async_get(hass)
    living = area_registry.async_get_area_by_name("Living Room")
    assert living is not None
    registry = er.async_get(hass)
    radar = registry.async_get_or_create(
        "binary_sensor",
        "esphome",
        "radar",
        suggested_object_id="living_radar",
        original_device_class="occupancy",
    )
    registry.async_update_entity(radar.entity_id, area_id=living.id)
    registry.async_get_or_create(
        "binary_sensor", "esphome", "door", suggested_object_id="living_door"
    )

    result = await _open(hass, entry, "rooms")
    assert result["step_id"] == "rooms"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AREA: living.id}
    )
    assert result["step_id"] == "room"
    assert result["description_placeholders"]["area"] == "Living Room"
    suggested = result["data_schema"].schema
    key = next(k for k in suggested if k == CONF_AREA_SENSORS)
    assert key.description["suggested_value"] == [radar.entity_id]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AREA_SENSORS: [radar.entity_id]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_AREA_SENSORS] == {living.id: [radar.entity_id]}
    assert entry.runtime_data.area_sensors == {living.id: [radar.entity_id]}

    # An empty list removes the room again.
    result = await _open(hass, entry, "rooms")
    assert "Living Room: 1" in result["description_placeholders"]["configured"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AREA: living.id}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AREA_SENSORS: []}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_AREA_SENSORS] == {}


async def test_options_experimental(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    result = await _open(hass, entry, "experimental")
    assert result["step_id"] == "experimental"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_RECOGNIZE: True, CONF_RECOGNITION_HOURS: 12}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    config = entry.runtime_data.engine.config
    assert config.recognize is True
    assert config.recognition_hours == 12


async def test_options_scanner_area_and_offset(
    hass: HomeAssistant, proxies: Proxies, entry: MockConfigEntry
) -> None:
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA)
    assert "attic-proxy" in issue.translation_placeholders["scanners"]

    result = await _open(hass, entry, "scanners")
    assert result["step_id"] == "scanners"
    labels = [
        o["label"] for o in result["data_schema"].schema[CONF_SCANNER].config["options"]
    ]
    assert {"attic-proxy", "kitchen-proxy", "living-proxy"} <= set(labels)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCANNER: proxies.attic.source}
    )
    assert result["step_id"] == "scanner"
    assert result["description_placeholders"]["scanner"] == "attic-proxy"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AREA: "kitchen", CONF_OFFSET: 3.5}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SCANNERS] == {
        proxies.attic.source: {CONF_AREA: "kitchen", CONF_OFFSET: 3.5}
    }
    info = entry.runtime_data.scanners[proxies.attic.source]
    assert (info.area_id, info.detected_area_id, info.offset) == ("kitchen", None, 3.5)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA)
    assert (
        issue is None or "attic-proxy" not in issue.translation_placeholders["scanners"]
    )

    # Its own minimum RSSI, and ignoring a proxy.
    result = await _open(hass, entry, "scanners")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCANNER: proxies.living.source}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OFFSET: 0, CONF_MIN_RSSI: -70, CONF_IGNORE: False}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_SCANNERS][proxies.living.source] == {CONF_MIN_RSSI: -70}
    coordinator = entry.runtime_data
    assert coordinator.engine.min_rssi_for(proxies.living.source) == -70
    result = await _open(hass, entry, "scanners")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCANNER: proxies.living.source}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OFFSET: 0, CONF_IGNORE: True}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_SCANNERS][proxies.living.source] == {CONF_IGNORE: True}
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    assert coordinator.scanners[proxies.living.source].ignored
    assert proxies.living.source not in coordinator.engine._scanner_areas
    assert all(s.source != proxies.living.source for s in coordinator._ha_scanners)
    result = await _open(hass, entry, "scanners")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCANNER: proxies.living.source}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OFFSET: 0}
    )
    await hass.async_block_till_done()

    # Clearing both removes the override again.
    result = await _open(hass, entry, "scanners")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCANNER: proxies.attic.source}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OFFSET: 0}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_SCANNERS] == {}


async def test_options_known_devices(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    result = await _open(hass, entry, "known_devices")
    assert result["step_id"] == "known_devices"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_IRKS: "not-a-key\n# comment\n",
            CONF_USE_PRIVATE_BLE_DEVICE: True,
            CONF_KNOWN_DEVICES_MODE: "ignore",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_IRKS: "invalid_irk"}
    assert result["description_placeholders"]["invalid_count"] == "1"

    other = bytes(range(16))
    encoded = base64.b64encode(bytes(reversed(other))).decode()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_IRKS: f"irk:{SPEC_IRK.hex().upper()}\n{encoded}  # tablet\n",
            CONF_USE_PRIVATE_BLE_DEVICE: False,
            CONF_KNOWN_DEVICES_MODE: "ignore",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_IRKS] == [SPEC_IRK.hex(), other.hex()]
    assert entry.options[CONF_USE_PRIVATE_BLE_DEVICE] is False
    assert entry.options[CONF_KNOWN_ROOM_SENSORS] is False
    engine = entry.runtime_data.engine
    assert engine.config.known_devices is KnownDevices.IGNORE
    assert engine.stats()["known_irks"] == 2
