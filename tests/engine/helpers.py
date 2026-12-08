"""Fake scanners and a small simulated world for engine tests."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import anon_presence_engine as eng

IPHONE: dict[str, Any] = {
    # Nearby Info block: type 0x10, length 5.
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("1005011c1e2a3b")}
}
APPLE_HANDOFF_AND_NEARBY: dict[str, Any] = {
    "manufacturer_data": {
        eng.APPLE_COMPANY_ID: bytes.fromhex("0c0e" + "00" * 14 + "1005031c1e2a3b")
    }
}
AIRPODS: dict[str, Any] = {
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("0719" + "01" * 25)}
}
FIND_MY: dict[str, Any] = {
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("1219" + "02" * 25)}
}
IBEACON: dict[str, Any] = {
    "manufacturer_data": {eng.APPLE_COMPANY_ID: bytes.fromhex("0215" + "03" * 21)}
}
SAMSUNG: dict[str, Any] = {
    "manufacturer_data": {eng.SAMSUNG_COMPANY_ID: bytes.fromhex("42090102030405")}
}
ANDROID: dict[str, Any] = {
    "service_data": {eng.FAST_PAIR_SERVICE_UUID: bytes.fromhex("00112233")}
}
MICROSOFT: dict[str, Any] = {
    "manufacturer_data": {eng.MICROSOFT_COMPANY_ID: bytes.fromhex("0109200211")}
}
UNKNOWN: dict[str, Any] = {"manufacturer_data": {0x0059: b"\x01\x02"}}

# Bluetooth Core spec sample data for the ah() function.
SPEC_IRK = bytes.fromhex("ec0234a357c8ad05341010a60a397d9b")
SPEC_RPA = "70:81:94:0D:FB:AA"


def rpa(n: int) -> str:
    """Return a distinct resolvable private address (top bits 0b01)."""
    return f"5A:{(n >> 24) & 0xFF:02X}:{(n >> 16) & 0xFF:02X}:{(n >> 8) & 0xFF:02X}:{n & 0xFF:02X}:01"


def make_rpa(irk: bytes, prand: bytes) -> str:
    """Build the RPA an IRK produces for a 3-byte prand (top bits forced 01)."""
    prand = bytes([(prand[0] & 0x3F) | 0x40]) + prand[1:3]
    # The Bluetooth spec's ah() function is AES in ECB mode on one block.
    encryptor = Cipher(algorithms.AES(irk), modes.ECB()).encryptor()  # noqa: S305
    digest = encryptor.update(b"\x00" * 13 + prand) + encryptor.finalize()
    return ":".join(f"{b:02X}" for b in prand + digest[13:])


@dataclass
class Advert:
    """Duck-typed bleak AdvertisementData."""

    rssi: int
    manufacturer_data: Mapping[int, bytes] = field(default_factory=dict)
    service_data: Mapping[str, bytes] = field(default_factory=dict)


class FakeScanner:
    """Duck-typed habluetooth scanner: latest advert and time per address."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.adverts: dict[str, Advert] = {}
        self.stamps: dict[str, float] = {}

    def hear(self, address: str, advert: Advert, stamp: float) -> None:
        self.adverts[address] = advert
        self.stamps[address] = stamp

    @property
    def discovered_device_timestamps(self) -> dict[str, float]:
        return dict(self.stamps)

    @property
    def discovered_devices_and_advertisement_data(
        self,
    ) -> dict[str, tuple[None, Advert]]:
        return {address: (None, adv) for address, adv in self.adverts.items()}


class World:
    """Devices that advertise to scanners while simulated time moves on."""

    def __init__(
        self,
        areas: Mapping[str, str | None],
        *,
        config: eng.EngineConfig | None = None,
        offsets: Mapping[str, float] | None = None,
        irks: Iterable[bytes] = (),
    ) -> None:
        self.now = 1000.0
        self.engine = eng.PresenceEngine(config or eng.EngineConfig(), irks=irks)
        self.engine.set_scanners(areas, offsets or {})
        self.scanners = {source: FakeScanner(source) for source in areas}
        self.devices: dict[str, tuple[dict[str, Any], dict[str, int]]] = {}

    def show(self, address: str, payload: dict[str, Any], rssi: dict[str, int]) -> None:
        """Make a device advertise, heard by these scanners at these levels."""
        self.devices[address] = (payload, dict(rssi))

    def hide(self, address: str) -> None:
        """Stop a device advertising."""
        self.devices.pop(address, None)

    def tick(self, seconds: float = 2.0, polls: int = 1) -> None:
        """Advance time; devices advertise just before each poll."""
        for _ in range(polls):
            self.now += seconds
            for address, (payload, levels) in self.devices.items():
                for source, rssi in levels.items():
                    self.scanners[source].hear(
                        address, Advert(rssi, **payload), self.now - 0.5
                    )
            self.engine.poll(self.scanners.values(), self.now)

    def run_for(self, seconds: float) -> None:
        """Poll every 2 s for this long."""
        self.tick(2.0, int(seconds // 2))

    def snap(self) -> eng.Snapshot:
        return self.engine.snapshot(self.now)

    def track_id(self, address: str) -> int | None:
        """The track an address belongs to (None while pending)."""
        state = self.engine._addresses.get(address)
        if state is None or state.track is None:
            return None
        return state.track.track_id

    def incumbent(self, address: str) -> str | None:
        return self.engine._addresses[address].incumbent
