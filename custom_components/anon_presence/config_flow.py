"""Config and options flow for Anonymous BLE Presence."""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.selector import (
    AreaSelector,
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
import voluptuous as vol

from .const import (
    CONF_AREA,
    CONF_IRKS,
    CONF_KNOWN_DEVICES_MODE,
    CONF_MIN_RSSI,
    CONF_OFFSET,
    CONF_SCANNER,
    CONF_SCANNERS,
    CONF_STATIONARY_HOURS,
    CONF_SWITCH_CYCLES,
    CONF_SWITCH_DB,
    CONF_USE_PRIVATE_BLE_DEVICE,
    DEFAULT_KNOWN_DEVICES_MODE,
    DEFAULT_MIN_RSSI,
    DEFAULT_STATIONARY_HOURS,
    DEFAULT_SWITCH_CYCLES,
    DEFAULT_SWITCH_DB,
    DEFAULT_USE_PRIVATE_BLE_DEVICE,
    DOMAIN,
    TITLE,
)
from .coordinator import private_ble_device_irks
from .engine import KnownDevices, parse_irk_lines

DEFAULT_OPTIONS: dict[str, Any] = {
    CONF_MIN_RSSI: DEFAULT_MIN_RSSI,
    CONF_SWITCH_DB: DEFAULT_SWITCH_DB,
    CONF_SWITCH_CYCLES: DEFAULT_SWITCH_CYCLES,
    CONF_STATIONARY_HOURS: DEFAULT_STATIONARY_HOURS,
    CONF_SCANNERS: {},
    CONF_IRKS: [],
    CONF_USE_PRIVATE_BLE_DEVICE: DEFAULT_USE_PRIVATE_BLE_DEVICE,
    CONF_KNOWN_DEVICES_MODE: DEFAULT_KNOWN_DEVICES_MODE,
}

SETTINGS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_MIN_RSSI): NumberSelector(
            NumberSelectorConfig(
                min=-110,
                max=-40,
                step=1,
                unit_of_measurement="dBm",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_SWITCH_DB): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=20,
                step=0.5,
                unit_of_measurement="dB",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_SWITCH_CYCLES): vol.All(
            NumberSelector(
                NumberSelectorConfig(min=1, max=30, step=1, mode=NumberSelectorMode.BOX)
            ),
            vol.Coerce(int),
        ),
        vol.Required(CONF_STATIONARY_HOURS): NumberSelector(
            NumberSelectorConfig(
                min=0.25,
                max=72,
                step=0.25,
                unit_of_measurement="h",
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
)

SCANNER_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_AREA): AreaSelector(),
        vol.Required(CONF_OFFSET, default=0): NumberSelector(
            NumberSelectorConfig(
                min=-30,
                max=30,
                step=0.5,
                unit_of_measurement="dB",
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
)

KNOWN_DEVICES_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_IRKS, default=""): TextSelector(
            TextSelectorConfig(multiline=True)
        ),
        vol.Required(
            CONF_USE_PRIVATE_BLE_DEVICE, default=DEFAULT_USE_PRIVATE_BLE_DEVICE
        ): BooleanSelector(),
        vol.Required(
            CONF_KNOWN_DEVICES_MODE, default=DEFAULT_KNOWN_DEVICES_MODE
        ): SelectSelector(
            SelectSelectorConfig(
                options=[mode.value for mode in KnownDevices],
                translation_key=CONF_KNOWN_DEVICES_MODE,
                mode=SelectSelectorMode.LIST,
            )
        ),
    }
)


class AnonPresenceConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the integration; all settings live in the options."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm setup when at least one Bluetooth scanner exists."""
        if not bluetooth.async_scanner_count(self.hass, connectable=False):
            return self.async_abort(reason="no_scanners")
        if user_input is not None:
            return self.async_create_entry(
                title=TITLE, data={}, options=dict(DEFAULT_OPTIONS)
            )
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return AnonPresenceOptionsFlow()


class AnonPresenceOptionsFlow(OptionsFlow):
    """Thresholds, per-proxy area and offset, and known devices."""

    def __init__(self) -> None:
        """Initialize."""
        self._scanner: str | None = None

    @property
    def _options(self) -> dict[str, Any]:
        return {**DEFAULT_OPTIONS, **self.config_entry.options}

    def _save(self, **changes: Any) -> ConfigFlowResult:
        return self.async_create_entry(data={**self._options, **changes})

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick what to change."""
        return self.async_show_menu(
            step_id="init", menu_options=["settings", "scanners", "known_devices"]
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the thresholds."""
        if user_input is not None:
            return self._save(**user_input)
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                SETTINGS_SCHEMA, self._options
            ),
        )

    def _scanner_names(self) -> dict[str, str]:
        entry = self.config_entry
        if entry.state is ConfigEntryState.LOADED:
            return {s: info.name for s, info in entry.runtime_data.scanners.items()}
        return {
            scanner.source: scanner.name
            for scanner in bluetooth.async_current_scanners(self.hass)
        }

    async def async_step_scanners(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a proxy to configure."""
        if user_input is not None:
            self._scanner = user_input[CONF_SCANNER]
            return await self.async_step_scanner()
        names = self._scanner_names()
        if not names:
            return self.async_abort(reason="no_scanners")
        return self.async_show_form(
            step_id="scanners",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCANNER): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=source, label=name)
                                for source, name in sorted(
                                    names.items(), key=lambda item: item[1].lower()
                                )
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_scanner(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set one proxy's area override and RSSI offset."""
        assert self._scanner is not None
        source = self._scanner
        scanners: dict[str, dict[str, Any]] = {
            key: dict(value) for key, value in self._options[CONF_SCANNERS].items()
        }
        if user_input is not None:
            settings: dict[str, Any] = {}
            if area := user_input.get(CONF_AREA):
                settings[CONF_AREA] = area
            if offset := float(user_input.get(CONF_OFFSET, 0)):
                settings[CONF_OFFSET] = offset
            if settings:
                scanners[source] = settings
            else:
                scanners.pop(source, None)
            return self._save(**{CONF_SCANNERS: scanners})

        detected = None
        if self.config_entry.state is ConfigEntryState.LOADED and (
            info := self.config_entry.runtime_data.scanners.get(source)
        ):
            detected = info.detected_area_id
        area = ar.async_get(self.hass).async_get_area(detected) if detected else None
        current = scanners.get(source, {})
        return self.async_show_form(
            step_id="scanner",
            data_schema=self.add_suggested_values_to_schema(
                SCANNER_SCHEMA,
                {
                    CONF_AREA: current.get(CONF_AREA),
                    CONF_OFFSET: current.get(CONF_OFFSET, 0),
                },
            ),
            description_placeholders={
                "scanner": self._scanner_names().get(source, source),
                "detected_area": area.name if area else "-",
            },
        )

    async def async_step_known_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the household IRKs."""
        errors: dict[str, str] = {}
        placeholders = {
            "pbd_count": str(len(private_ble_device_irks(self.hass))),
            "invalid_count": "0",
        }
        if user_input is not None:
            valid, invalid = parse_irk_lines(user_input.get(CONF_IRKS, ""))
            if invalid:
                errors[CONF_IRKS] = "invalid_irk"
                placeholders["invalid_count"] = str(len(invalid))
            else:
                return self._save(
                    **{
                        CONF_IRKS: [irk.hex() for irk in valid],
                        CONF_USE_PRIVATE_BLE_DEVICE: user_input[
                            CONF_USE_PRIVATE_BLE_DEVICE
                        ],
                        CONF_KNOWN_DEVICES_MODE: user_input[CONF_KNOWN_DEVICES_MODE],
                    }
                )
        options = self._options
        suggested = user_input or {
            CONF_IRKS: "\n".join(options[CONF_IRKS]),
            CONF_USE_PRIVATE_BLE_DEVICE: options[CONF_USE_PRIVATE_BLE_DEVICE],
            CONF_KNOWN_DEVICES_MODE: options[CONF_KNOWN_DEVICES_MODE],
        }
        return self.async_show_form(
            step_id="known_devices",
            data_schema=self.add_suggested_values_to_schema(
                KNOWN_DEVICES_SCHEMA, suggested
            ),
            errors=errors,
            description_placeholders=placeholders,
        )
