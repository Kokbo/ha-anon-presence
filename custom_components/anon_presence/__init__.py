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
    ATTR_AREA,
    ATTR_DURATION,
    DEFAULT_CALIBRATION_SECONDS,
    DOMAIN,
    ISSUE_SCANNERS_WITHOUT_AREA,
    SERVICE_CALIBRATE,
)
from .coordinator import AnonPresenceConfigEntry, AnonPresenceCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CALIBRATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_AREA): cv.string,
        vol.Optional(ATTR_DURATION, default=DEFAULT_CALIBRATION_SECONDS): vol.All(
            vol.Coerce(int), vol.Range(min=10, max=600)
        ),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the calibrate action."""
    _async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: AnonPresenceConfigEntry
) -> bool:
    """Start polling and set up the platforms."""
    coordinator = AnonPresenceCoordinator(hass, entry)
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
def _async_setup_services(hass: HomeAssistant) -> None:
    async def _async_calibrate(call: ServiceCall) -> ServiceResponse:
        entries: list[AnonPresenceConfigEntry] = (
            hass.config_entries.async_loaded_entries(DOMAIN)
        )
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )
        return await entries[0].runtime_data.async_calibrate(
            call.data[ATTR_AREA], call.data[ATTR_DURATION]
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_CALIBRATE,
        _async_calibrate,
        schema=CALIBRATE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
