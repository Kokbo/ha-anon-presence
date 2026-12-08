"""The proxy map: a dashboard card and the websocket command that feeds it.

The card ships in this integration's `frontend` folder and is loaded on every
dashboard, so it needs no resource to be added by hand. It asks for the map
with the admin-only `anon_presence/map` command while it is on screen. The map
holds no device addresses (see `AnonPresenceCoordinator.map_data`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.start import async_at_started
from homeassistant.loader import async_get_integration
import voluptuous as vol

from .const import DOMAIN

CARD_URL: Final = f"/{DOMAIN}/anon-presence-map-card.js"
CARD_FILE: Final = Path(__file__).parent / "frontend" / "anon-presence-map-card.js"
WS_TYPE_MAP: Final = f"{DOMAIN}/map"


async def async_setup_map(hass: HomeAssistant) -> None:
    """Serve the card, load it on dashboards and register the command."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=True)]
    )
    integration = await async_get_integration(hass, DOMAIN)
    # The version makes browsers fetch the card again after an update.
    url = f"{CARD_URL}?v={integration.version}"

    @callback
    def _async_load_card(hass: HomeAssistant) -> None:
        # Without the frontend (it is not a dependency) there are no
        # dashboards to load the card on.
        if "frontend" in hass.config.components:
            frontend.add_extra_js_url(hass, url)

    async_at_started(hass, _async_load_card)
    websocket_api.async_register_command(hass, websocket_map)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_TYPE_MAP})
@callback
def websocket_map(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the proxies and the devices each one hears."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Anonymous BLE Presence is not loaded",
        )
        return
    connection.send_result(msg["id"], entries[0].runtime_data.map_data())
