"""Anonymous BLE Presence: count phone-like BLE devices per area."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

from .const import (
    ATTR_APPLY,
    ATTR_AREA,
    ATTR_DURATION,
    ATTR_KNOWN_DEVICE,
    ATTR_NOTIFY,
    ATTR_TARGET_RSSI,
    DEFAULT_CALIBRATION_SECONDS,
    DEFAULT_LEARN_SECONDS,
    DEFAULT_TARGET_RSSI,
    DOMAIN,
    ISSUE_SCANNERS_WITHOUT_AREA,
    SERVICE_CALIBRATE,
    SERVICE_EXPLAIN,
    SERVICE_FORGET_ROOM,
    SERVICE_LEARN_ROOM,
)
from .coordinator import AnonPresenceConfigEntry, AnonPresenceCoordinator
from .map_card import async_setup_map

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CALIBRATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_AREA): cv.string,
        vol.Optional(ATTR_DURATION, default=DEFAULT_CALIBRATION_SECONDS): vol.All(
            vol.Coerce(int), vol.Range(min=10, max=600)
        ),
        vol.Optional(ATTR_APPLY, default=False): cv.boolean,
        vol.Optional(ATTR_TARGET_RSSI, default=DEFAULT_TARGET_RSSI): vol.All(
            vol.Coerce(float), vol.Range(min=-90, max=-30)
        ),
    }
)

EXPLAIN_SCHEMA = vol.Schema({vol.Optional(ATTR_NOTIFY, default=True): cv.boolean})

LEARN_ROOM_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_AREA): cv.string,
        vol.Optional(ATTR_DURATION, default=DEFAULT_LEARN_SECONDS): vol.All(
            vol.Coerce(int), vol.Range(min=10, max=300)
        ),
        vol.Optional(ATTR_KNOWN_DEVICE): cv.string,
    }
)

FORGET_ROOM_SCHEMA = vol.Schema({vol.Optional(ATTR_AREA): cv.string})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions and the proxy map."""
    _async_setup_services(hass)
    await async_setup_map(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: AnonPresenceConfigEntry
) -> bool:
    """Start polling and set up the platforms."""
    coordinator = AnonPresenceCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: AnonPresenceConfigEntry
) -> bool:
    """Unload the platforms; all tracks are dropped with the coordinator."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_SCANNERS_WITHOUT_AREA)
    return unloaded


async def _async_options_updated(
    hass: HomeAssistant, entry: AnonPresenceConfigEntry
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _coordinator(hass: HomeAssistant) -> AnonPresenceCoordinator:
    entries: list[AnonPresenceConfigEntry] = hass.config_entries.async_loaded_entries(
        DOMAIN
    )
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )
    return entries[0].runtime_data


@callback
def _async_setup_services(hass: HomeAssistant) -> None:
    async def _async_calibrate(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_calibrate(
            call.data[ATTR_AREA],
            call.data[ATTR_DURATION],
            apply=call.data[ATTR_APPLY],
            target_rssi=call.data[ATTR_TARGET_RSSI],
        )

    async def _async_explain(call: ServiceCall) -> ServiceResponse:
        return _coordinator(hass).async_explain(call.data[ATTR_NOTIFY])

    async def _async_learn_room(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_learn_room(
            call.data[ATTR_AREA],
            call.data[ATTR_DURATION],
            call.data.get(ATTR_KNOWN_DEVICE),
        )

    async def _async_forget_room(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_forget_room(call.data.get(ATTR_AREA))

    hass.services.async_register(
        DOMAIN,
        SERVICE_CALIBRATE,
        _async_calibrate,
        schema=CALIBRATE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_EXPLAIN,
        _async_explain,
        schema=EXPLAIN_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LEARN_ROOM,
        _async_learn_room,
        schema=LEARN_ROOM_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_FORGET_ROOM,
        _async_forget_room,
        schema=FORGET_ROOM_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
