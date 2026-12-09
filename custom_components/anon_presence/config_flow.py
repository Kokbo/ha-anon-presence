"""Config and options flow for Anonymous BLE Presence."""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.selector import (
    AreaSelector,
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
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
    DEFAULT_COUNT_ANDROID,
    DEFAULT_KNOWN_DEVICES_MODE,
    DEFAULT_KNOWN_ROOM_SENSORS,
    DEFAULT_MIN_RSSI,
    DEFAULT_MOTION_WINDOW,
    DEFAULT_OCCUPIED_HOLD,
    DEFAULT_PRESENCE_BIAS,
    DEFAULT_RECOGNITION_HOURS,
    DEFAULT_RECOGNIZE,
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
    CONF_COUNT_ANDROID: DEFAULT_COUNT_ANDROID,
    CONF_OCCUPIED_HOLD: DEFAULT_OCCUPIED_HOLD,
    CONF_MOTION_WINDOW: DEFAULT_MOTION_WINDOW,
    CONF_PRESENCE_BIAS: DEFAULT_PRESENCE_BIAS,
    CONF_AREA_SENSORS: {},
    CONF_KNOWN_ROOM_SENSORS: DEFAULT_KNOWN_ROOM_SENSORS,
    CONF_RECOGNIZE: DEFAULT_RECOGNIZE,
    CONF_RECOGNITION_HOURS: DEFAULT_RECOGNITION_HOURS,
}

PRESENCE_DEVICE_CLASSES = frozenset(
    {
        BinarySensorDeviceClass.OCCUPANCY,
        BinarySensorDeviceClass.MOTION,
        BinarySensorDeviceClass.PRESENCE,
    }
)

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
        vol.Required(CONF_COUNT_ANDROID): BooleanSelector(),
    }
)

OCCUPANCY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_OCCUPIED_HOLD): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=1800,
                    step=10,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
        ),
        vol.Required(CONF_MOTION_WINDOW): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=60,
                    step=1,
                    unit_of_measurement="min",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
        ),
        vol.Required(CONF_PRESENCE_BIAS): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=10,
                step=0.5,
                unit_of_measurement="dB",
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
)

ROOM_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_AREA_SENSORS): EntitySelector(
            EntitySelectorConfig(
                domain="binary_sensor",
                device_class=sorted(PRESENCE_DEVICE_CLASSES),
                multiple=True,
            )
        ),
    }
)

EXPERIMENTAL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RECOGNIZE): BooleanSelector(),
        vol.Required(CONF_RECOGNITION_HOURS): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=168,
                    step=1,
                    unit_of_measurement="h",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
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
        vol.Optional(CONF_MIN_RSSI): NumberSelector(
            NumberSelectorConfig(
                min=-110,
                max=-40,
                step=1,
                unit_of_measurement="dBm",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_IGNORE, default=False): BooleanSelector(),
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
        vol.Required(
            CONF_KNOWN_ROOM_SENSORS, default=DEFAULT_KNOWN_ROOM_SENSORS
        ): BooleanSelector(),
    }
)


def detected_presence_sensors(hass: HomeAssistant, area_id: str) -> list[str]:
    """Return the occupancy, motion and presence sensors in an area.

    The entity's own area wins over its device's; this integration's own
    sensors are left out.
    """
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    found: list[str] = []
    for entity in entity_registry.entities.values():
        if entity.domain != "binary_sensor" or entity.platform == DOMAIN:
            continue
        if entity.disabled_by is not None:
            continue
        area = entity.area_id
        if area is None and entity.device_id:
            device = device_registry.async_get(entity.device_id)
            area = device.area_id if device else None
        device_class = entity.device_class or entity.original_device_class
        if area == area_id and device_class in PRESENCE_DEVICE_CLASSES:
            found.append(entity.entity_id)
    return sorted(found)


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
        self._area: str | None = None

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
            step_id="init",
            menu_options=[
                "settings",
                "occupancy",
                "rooms",
                "scanners",
                "known_devices",
                "experimental",
            ],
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

    async def async_step_occupancy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the occupancy hold, motion window and presence bias."""
        if user_input is not None:
            return self._save(**user_input)
        return self.async_show_form(
            step_id="occupancy",
            data_schema=self.add_suggested_values_to_schema(
                OCCUPANCY_SCHEMA, self._options
            ),
        )

    async def async_step_rooms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick an area to set its presence sensors."""
        if user_input is not None:
            self._area = user_input[CONF_AREA]
            return await self.async_step_room()
        configured = self._options[CONF_AREA_SENSORS]
        area_registry = ar.async_get(self.hass)
        summary = [
            f"- {area.name}: {len(ids)}"
            for area_id, ids in sorted(configured.items())
            if ids and (area := area_registry.async_get_area(area_id))
        ]
        return self.async_show_form(
            step_id="rooms",
            data_schema=vol.Schema({vol.Required(CONF_AREA): AreaSelector()}),
            description_placeholders={"configured": "\n".join(summary) or "-"},
        )

    async def async_step_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set the presence sensors of one area."""
        assert self._area is not None
        area_id = self._area
        configured: dict[str, list[str]] = {
            key: list(value) for key, value in self._options[CONF_AREA_SENSORS].items()
        }
        if user_input is not None:
            if selected := list(user_input.get(CONF_AREA_SENSORS) or []):
                configured[area_id] = selected
            else:
                configured.pop(area_id, None)
            return self._save(**{CONF_AREA_SENSORS: configured})
        area = ar.async_get(self.hass).async_get_area(area_id)
        current = configured.get(area_id)
        return self.async_show_form(
            step_id="room",
            data_schema=self.add_suggested_values_to_schema(
                ROOM_SCHEMA,
                {
                    CONF_AREA_SENSORS: current
                    if current is not None
                    else detected_presence_sensors(self.hass, area_id)
                },
            ),
            description_placeholders={"area": area.name if area else area_id},
        )

    async def async_step_experimental(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Turn the experimental recognition of returning devices on or off."""
        if user_input is not None:
            return self._save(**user_input)
        return self.async_show_form(
            step_id="experimental",
            data_schema=self.add_suggested_values_to_schema(
                EXPERIMENTAL_SCHEMA, self._options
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
            if (min_rssi := user_input.get(CONF_MIN_RSSI)) is not None:
                settings[CONF_MIN_RSSI] = float(min_rssi)
            if user_input.get(CONF_IGNORE):
                settings[CONF_IGNORE] = True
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
                    CONF_MIN_RSSI: current.get(CONF_MIN_RSSI),
                    CONF_IGNORE: current.get(CONF_IGNORE, False),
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
                        CONF_KNOWN_ROOM_SENSORS: user_input.get(
                            CONF_KNOWN_ROOM_SENSORS, DEFAULT_KNOWN_ROOM_SENSORS
                        ),
                    }
                )
        options = self._options
        suggested = user_input or {
            CONF_IRKS: "\n".join(options[CONF_IRKS]),
            CONF_USE_PRIVATE_BLE_DEVICE: options[CONF_USE_PRIVATE_BLE_DEVICE],
            CONF_KNOWN_DEVICES_MODE: options[CONF_KNOWN_DEVICES_MODE],
            CONF_KNOWN_ROOM_SENSORS: options[CONF_KNOWN_ROOM_SENSORS],
        }
        return self.async_show_form(
            step_id="known_devices",
            data_schema=self.add_suggested_values_to_schema(
                KNOWN_DEVICES_SCHEMA, suggested
            ),
            errors=errors,
            description_placeholders=placeholders,
        )
