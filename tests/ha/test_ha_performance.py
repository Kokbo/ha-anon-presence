"""Poll cost with real habluetooth scanner objects: 10 proxies x 500 addresses."""

from __future__ import annotations

import time

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import AIRPODS, GALAXY, IPHONE, PIXEL, FakeClock, Proxies, add_proxy


async def test_poll_under_budget_with_real_scanners(
    hass: HomeAssistant, proxies: Proxies, clock: FakeClock, entry: MockConfigEntry
) -> None:
    area = ar.async_get(hass).async_create("Hall")
    scanners = [proxies.living, proxies.kitchen, proxies.attic]
    for i in range(7):
        scanners.append(
            await add_proxy(
                hass,
                proxies.owner,
                f"AA:BB:CC:00:01:{i:02X}",
                f"proxy-{i}",
                area.id,
                proxies.cancels,
            )
        )
    population = []
    for n in range(500):
        if n < 200:
            population.append((f"C1:00:00:00:{n >> 8:02X}:{n & 0xFF:02X}", IPHONE))
        elif n < 350:
            population.append((f"6A:00:00:00:{n >> 8:02X}:{n & 0xFF:02X}", AIRPODS))
        else:
            payload = (IPHONE, GALAXY, PIXEL)[n % 3]
            population.append((f"5B:00:00:00:{n >> 8:02X}:{n & 0xFF:02X}", payload))

    coordinator = entry.runtime_data
    timings = []
    for poll in range(8):
        clock.advance(2)
        for s_index, scanner in enumerate(scanners):
            for n, (address, payload) in enumerate(population):
                rssi = -50 - ((n * 7 + s_index * 13 + poll) % 45)
                scanner.hear(address, rssi, clock.now - 0.5, **payload)
        start = time.perf_counter()
        await coordinator._async_update_data()
        timings.append(time.perf_counter() - start)

    worst = max(timings) * 1000
    mean = sum(timings) / len(timings) * 1000
    print(
        f"coordinator poll, 10 real scanners x 500: mean {mean:.1f} ms, worst {worst:.1f} ms"
    )
    assert coordinator.engine.stats()["tracked_addresses"] == 150
    assert worst < 50
