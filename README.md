# Anonymous BLE Presence

A Home Assistant integration that estimates how many phone-like Bluetooth
devices are in each room. It uses the Bluetooth proxies Home Assistant already
has, such as ESPHome Bluetooth proxies or a local adapter.

The devices stay anonymous. There are no keys, no pairing and no connections:
the integration only listens to advertisements, finds the nearest proxy and
counts. It works like [Bermuda](https://github.com/agittins/bermuda)
(nearest proxy → area), but for devices whose address keeps changing, and it
only outputs counts.

It runs next to Bermuda and Private BLE Device without getting in their way.
It only reads what the proxies already hear, it registers a *passive*
Bluetooth callback, and it never asks for active scans or connections.

## Install

1. In HACS, open **⋮ → Custom repositories**, add
   `https://github.com/Kokbo/ha-anon-presence` with type **Integration**, then
   install **Anonymous BLE Presence**.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Anonymous BLE
   Presence**.
4. Give every proxy an area: set it on the proxy's device (ESPHome or
   Bluetooth device page), or in this integration's options. A repair issue
   lists proxies that have no area.

Requires Home Assistant 2026.1 or newer. Tested on 2026.10.

## Entities

For every area that has at least one proxy:

| Entity | What it shows |
|---|---|
| `sensor.<area>_ble_devices` | Visitors in the area: tracks that are not stationary and not known devices. Attributes `apple`, `samsung`, `android` (visitors per kind), `household` and `stationary`. The attributes are not recorded. |
| `binary_sensor.<area>_ble_occupied` | Occupancy: on when the area has a visitor or a household device. |

Global:

| Entity | What it shows |
|---|---|
| `sensor.anon_presence_total` | All present tracks that are not stationary, including those without an area. |
| `sensor.anon_presence_visitors` | Total minus household devices. |
| `sensor.anon_presence_unassigned` | Present tracks that no proxy with an area heard strongly enough. |
| `sensor.anon_presence_<proxy>_heard` | Diagnostic, disabled by default: phone-like addresses the proxy heard in the last poll. |

`<area>` is the area ID, which is the area's name in lower case with
underscores, as it was when the area was created.

States are published at most every 5 seconds, and only when a value changes.

## How it works

Every 2 seconds the integration reads the adverts each proxy holds, then:

1. **Collect.** Keeps adverts newer than the previous poll minus 3 s, and
   skips RSSI −127 (fake BlueZ readings).
2. **Classify.** Keeps only *resolvable private addresses*, which is what
   phones use. A rule table decides the kind:
   - Apple manufacturer data with a *Nearby Info* or *Handoff* block is
     `apple`; AirPods and Find My blocks are ignored.
   - Samsung manufacturer data is `samsung`.
   - Google Fast Pair service data is `android`.
   - Microsoft data, and everything else, is ignored.
3. **Smooth.** Takes the median RSSI per address per proxy over 10 s, then
   adds the proxy's offset. A proxy whose last reading is older than 15 s no
   longer counts.
4. **Assign.** The nearest proxy wins, with hysteresis. A challenger must be
   `switch_db` stronger for `switch_cycles` polls in a row. If the current
   proxy has not heard the device for 15 s, the strongest other proxy takes
   over at once.
5. **Link.** Phones change their address about every 15 minutes. When an
   address goes quiet for more than 5 s and a new address appears within ±3 s
   with the same kind, the same area and an RSSI within 6 dB, the new address
   continues the old *track*. To avoid counting a rotation twice, a new
   address waits about 8 s before it counts as a new device.
6. **Exclude.** Known devices (see below) and *stationary* devices are left
   out of the visitor counts. A track is stationary when it stays in one area
   longer than `stationary_hours` with a steady signal: the 10th-to-90th
   percentile spread of its per-minute RSSI is under 6 dB.
7. **Count** tracks per area. A track is dropped 60 s after its last advert.

## Known devices (household)

Devices whose identity resolving key (IRK) is known are recognised whatever
address they use. Two sources are combined:

- **Private BLE Device.** The keys of your Private BLE Device entries are
  used by default. They are read each time this integration starts, and
  again when you add or remove a Private BLE Device entry. They are not
  copied.
- **Extra keys** that you enter in the options, one per line: 32 hex
  characters, or base64 ending in `=` (the same formats Private BLE Device
  accepts).

The option **Known devices are** decides what happens to them:

- **Counted as household** (default). They are left out of the area count
  and the visitor count, shown in the `household` attribute and in `total`,
  and they still turn a room's occupancy on.
- **Ignored completely.** They are dropped as if they were not there: no
  counts, no `total`, no occupancy.

## Options

| Option | Default | Meaning |
|---|---|---|
| Minimum RSSI | −85 dBm | A proxy only counts a device it hears at least this strongly, after its offset. |
| Switch margin | 4 dB | How much stronger another proxy must hear a device before the device moves there… |
| Switch polls | 3 | …for this many polls in a row (6 s). |
| Stationary after | 3 h | Time in one area with a steady signal before a device counts as left lying around. |
| Per proxy: area override | – | Use another area than the proxy's device has. |
| Per proxy: RSSI offset | 0 dB | Added to every RSSI the proxy reports. |
| Known devices | Private BLE Device keys, counted as household | See above. |

## Recommended ESPHome proxy settings

Use continuous **passive** scanning, so phones are heard all the time and
nothing is sent to them:

```yaml
esp32_ble_tracker:
  scan_parameters:
    active: false
    continuous: true
    # Ethernet boards: listen all the time.
    interval: 1100ms
    window: 1100ms
    # Wi-Fi boards share one radio between Wi-Fi and Bluetooth. Start with
    # interval 320ms / window 300ms and lower the window if the board becomes
    # unstable.

bluetooth_proxy:
  active: true   # only needed if other integrations connect through it
```

Ethernet boards give the most stable readings. Mount proxies at roughly the
same height in every room, away from metal and from the floor.

Home Assistant can still switch proxies to active scanning when another
integration asks for it. That does not affect this integration.

## Calibration

Proxies differ: board, antenna, enclosure and position all shift RSSI by
several dB. Use the **calibrate** action to even them out:

1. Make sure every proxy has the right area.
2. Stand in a room with your phone in your hand, unlocked and awake. Keep
   other people's phones away from that room's proxy.
3. Run the action from **Developer tools → Actions**:

   ```yaml
   action: anon_presence.calibrate
   data:
     area: living_room
     duration: 60
   ```

   It waits for the duration, then returns per proxy the median RSSI of the
   strongest moving device in that area (that should be your phone), both raw
   and after the current offset.
4. The room's own proxy should be clearly the strongest, at least the switch
   margin above the next one. If a proxy in another room reads stronger
   (through a thin wall, or because it is a more sensitive board), give that
   proxy a negative offset, or give the room's proxy a positive one.
5. Repeat for every room. A good target is about −55 to −65 dBm for the
   room's own proxy with the phone 1–2 m away.
6. Raise **Minimum RSSI** (for example to −80 dBm) if devices from next door
   are counted as unassigned, or lower it if people at the far end of a large
   room are missed.

## Limits

- **Android phones are hard to see.** Most Android phones broadcast nothing
  recognisable most of the time. The Fast Pair rule catches phones that
  advertise Nearby or Quick Share, but it also catches Fast Pair earbuds
  waiting to be paired. Many Android phones will not be counted.
- **One person can be several devices.** Apple's Nearby Info also comes from
  iPads, Macs and Apple Watches, and Samsung data also comes from Galaxy Buds,
  watches and TVs.
- **Room level only.** This is nearest-proxy assignment, not trilateration.
  Walls, floors and bodies change RSSI; a device near a wall can land in the
  next room.
- **Devices left lying around** count as visitors until they have been
  stationary for `stationary_hours`. A phone that sits next to someone who
  does not move for that long is also left out until it moves to another
  area. A stationary device that is not heard for 60 s loses its track and
  starts again.
- **Linking is a heuristic.** Two phones of the same kind in the same room
  that rotate at the same moment can swap tracks. The count stays right, but
  a stationary flag can move with the wrong track. When linking fails, the
  count can be one too high for up to 15 s.
- **New devices count after about 8 s.** This is what keeps address
  rotations from being counted twice.
- **`total` includes devices without an area**, such as a neighbour's phone
  heard faintly through a wall. Use the area sensors or `visitors` if that
  matters.

## Privacy

- The integration is passive. It never connects to devices and never asks
  for active scans.
- Device addresses and tracks are kept **in memory only**. They are never
  written to entities, attributes, the recorder, logs or storage. A restart
  forgets everything.
- Diagnostics replace each address with a salted hash. The salt is random
  and changes on every restart, so hashes cannot be linked across restarts.
  IRKs are redacted.
- The calibrate action returns per-proxy readings, never addresses.
- IRKs you enter are stored in this integration's options, like Private BLE
  Device stores its own. Private BLE Device keys are read, not copied.
- Counting other people's devices, even anonymously, may be subject to local
  privacy rules. Check what applies where you use it.

## Troubleshooting

- **Download diagnostics** from the integration page. It shows each proxy's
  area, offset and heard count, and a sample of tracks with hashed addresses,
  per-proxy median RSSI, area and kind.
- Enable the disabled-by-default `_heard` sensors to see what each proxy
  hears.
- Debug logging (it never contains addresses):

  ```yaml
  logger:
    logs:
      custom_components.anon_presence: debug
  ```

## Development

The pipeline lives in `custom_components/anon_presence/engine.py`, which is
plain Python with no Home Assistant imports. Its tests run without Home
Assistant:

```bash
pip install -r requirements_engine.txt
pytest tests/engine
```

The full suite needs Python 3.14 (Home Assistant 2026.3+).
`install-test-deps.sh` installs the test harness and the requirements of the
Bluetooth integration for the Home Assistant version under test:

```bash
docker run --rm -v "$PWD:/work" -w /work python:3.14 \
  sh -c ".github/scripts/install-test-deps.sh requirements_test.txt && pytest"
```

CI (`.github/workflows/ci.yml`) also runs the suite against the oldest
supported Home Assistant (`requirements_test_min.txt`, Python 3.13), hassfest,
HACS validation, and a smoke test that starts the official Home Assistant
container with the integration installed (`.github/scripts/smoke-test.sh`).

## License

MIT
