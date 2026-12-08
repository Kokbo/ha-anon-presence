"""Fixtures: fake Bluetooth proxies, areas, a controllable clock."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anon_presence.config_flow import DEFAULT_OPTIONS
from custom_components.anon_presence.const import DOMAIN, TITLE
from custom_components.anon_presence.coordinator import MONOTONIC_TIME

APPLE = 0x004C
SAMSUNG = 0x0075
FAST_PAIR = "0000fe2c-0000-1000-8000-00805f9b34fb"

IPHONE: dict[str, Any] = {"manufacturer_data": {APPLE: bytes.fromhex("1005011c1e2a3b")}}
GALAXY: dict[str, Any] = {"manufacturer_data": {SAMSUNG: bytes.fromhex("420901020304")}}
PIXEL: dict[str, Any] = {"service_data": {FAST_PAIR: bytes.fromhex("00112233")}}
AIRPODS: dict[str, Any] = {"manufacturer_data": {APPLE: bytes.fromhex("0703010203")}}

SPEC_IRK = bytes.fromhex("ec0234a357c8ad05341010a60a397d9b")
SPEC_RPA = "70:81:94:0D:FB:AA"

PHONE_1 = "5A:11:22:33:44:01"
PHONE_2 = "5A:11:22:33:44:02"
PHONE_3 = "5A:11:22:33:44:03"
PHONE_4 = "5A:11:22:33:44:04"


class FakeProxy(bluetooth.BaseHaRemoteScanner):
    """A non-connectable remote scanner, like an ESPHome Bluetooth proxy."""

    def hear(self, address: str, rssi: int, stamp: float, **payload: Any) -> None:
        """Inject one advert, heard at `stamp` (monotonic seconds)."""
        self._async_on_advertisement(
            address,
            rssi,
            None,
            [],
            payload.get("service_data", {}),
            payload.get("manufacturer_data", {}),
            None,
            {},
            stamp,
        )


@dataclass
class FakeClock:
    """Monotonic clock the tests move by hand."""

    now: float

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Phones:
    """Devices that advertise to proxies on every simulated poll."""

    hass: HomeAssistant
    clock: FakeClock
    entry: MockConfigEntry | None = None
    devices: dict[str, tuple[dict[str, Any], dict[FakeProxy, int]]] = field(
        default_factory=dict
    )

    def show(
        self, address: str, payload: dict[str, Any], levels: dict[FakeProxy, int]
    ) -> None:
        self.devices[address] = (payload, levels)

    def hide(self, address: str) -> None:
        self.devices.pop(address, None)

    async def run(self, seconds: float) -> None:
        """Advance time in 2 s polls, advertising before each one."""
        assert self.entry is not None
        coordinator = self.entry.runtime_data
        for _ in range(int(seconds // 2)):
            self.clock.advance(2)
            for address, (payload, levels) in self.devices.items():
                for proxy, rssi in levels.items():
                    proxy.hear(address, rssi, self.clock.now - 0.5, **payload)
            await coordinator.async_refresh()
        await self.hass.async_block_till_done()


def mac_offset(mac: str, offset: int) -> str:
    value = int(mac.replace(":", ""), 16) + offset
    return ":".join(f"{(value >> s) & 0xFF:02x}" for s in range(40, -8, -8))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom_components/anon_presence."""


@pytest.fixture
def clock() -> Generator[FakeClock]:
    """Patch the integration's clock; start from the real monotonic time."""
    fake = FakeClock(MONOTONIC_TIME())
    with (
        patch("custom_components.anon_presence.coordinator.MONOTONIC_TIME", fake),
        patch("custom_components.anon_presence.diagnostics.MONOTONIC_TIME", fake),
    ):
        yield fake


@dataclass
class Proxies:
    living: FakeProxy
    kitchen: FakeProxy
    attic: FakeProxy
    owner: MockConfigEntry
    cancels: list[Any]


async def add_proxy(
    hass: HomeAssistant,
    owner: MockConfigEntry,
    source: str,
    name: str,
    area_id: str | None,
    cancels: list[Any],
) -> FakeProxy:
    """Register a proxy the way ESPHome does: network MAC = Bluetooth MAC - 2."""
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac_offset(source, -2))},
        name=name,
    )
    if area_id:
        device_registry.async_update_device(device.id, area_id=area_id)
    proxy = FakeProxy(source, name)
    cancels.append(proxy.async_setup())
    cancels.append(bluetooth.async_register_scanner(hass, proxy))
    return proxy


@pytest.fixture
async def proxies(
    hass: HomeAssistant, enable_bluetooth: None
) -> AsyncGenerator[Proxies]:
    """Three proxies: Living Room, Kitchen and one without an area."""
    area_registry = ar.async_get(hass)
    living_room = area_registry.async_create("Living Room")
    kitchen = area_registry.async_create("Kitchen")
    owner = MockConfigEntry(domain="test_proxies")
    owner.add_to_hass(hass)
    cancels: list[Any] = []
    result = Proxies(
        living=await add_proxy(
            hass, owner, "AA:BB:CC:00:00:12", "living-proxy", living_room.id, cancels
        ),
        kitchen=await add_proxy(
            hass, owner, "AA:BB:CC:00:00:22", "kitchen-proxy", kitchen.id, cancels
        ),
        attic=await add_proxy(
            hass, owner, "AA:BB:CC:00:00:32", "attic-proxy", None, cancels
        ),
        owner=owner,
        cancels=cancels,
    )
    yield result
    for cancel in reversed(cancels):
        cancel()


@pytest.fixture
def options() -> dict[str, Any]:
    """Options for the config entry; tests may change them before setup."""
    return dict(DEFAULT_OPTIONS)


@pytest.fixture
async def entry(
    hass: HomeAssistant, proxies: Proxies, clock: FakeClock, options: dict[str, Any]
) -> MockConfigEntry:
    """A loaded Anonymous BLE Presence entry."""
    config_entry = MockConfigEntry(domain=DOMAIN, title=TITLE, options=options)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture
def phones(hass: HomeAssistant, clock: FakeClock, entry: MockConfigEntry) -> Phones:
    """Simulated phones for the loaded entry."""
    return Phones(hass, clock, entry)
