# Anonymous BLE Presence

[![CI](https://github.com/Kokbo/ha-anon-presence/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Kokbo/ha-anon-presence/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FKokbo%2Fha-anon-presence%2Fmain%2Fcustom_components%2Fanon_presence%2Fmanifest.json&query=%24.version&label=version)](CHANGELOG.md)
[![Home Assistant](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FKokbo%2Fha-anon-presence%2Fmain%2Fhacs.json&query=%24.homeassistant&label=Home%20Assistant&suffix=%2B)](https://www.home-assistant.io/)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)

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

Requires Home Assistant 2026.1 or newer. CI runs the tests on 2026.1 and on
the newest release the test harness supports, and starts the official Home
Assistant container with the integration installed.

### With HACS

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Kokbo&repository=ha-anon-presence&category=integration)

1. Click the button, or in HACS open **⋮ → Custom repositories** and add
   `https://github.com/Kokbo/ha-anon-presence` with type **Integration**.
2. Download **Anonymous BLE Presence**, then restart Home Assistant.

### Manually

1. Download the source code of the
   [latest release](https://github.com/Kokbo/ha-anon-presence/releases/latest).
2. Copy its `custom_components/anon_presence` folder into the
   `custom_components` folder next to your `configuration.yaml`, so you have
   `/config/custom_components/anon_presence/`.
3. Restart Home Assistant.

Manual installs don't get update notifications; HACS installs do.

### Set up

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=anon_presence)

1. Click the button, or go to **Settings → Devices & services → Add
   integration → Anonymous BLE Presence**.
2. Give every proxy an area: set it on the proxy's device (ESPHome or
   Bluetooth device page), or in this integration's options. A repair issue
   lists proxies that have no area.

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
| `sensor.anon_presence_devices` | Diagnostic: the number of devices tracked, with a `devices` attribute that lists each one and why it counts as it does. See [Which devices count, and why](#which-devices-count-and-why). |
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

## Which devices count, and why

Every device the integration tracks has a status. The status decides which
counts it adds to:

| Status | Meaning | Counted in |
|---|---|---|
| `visitor` | Phone-like, not a known device, not stationary. | Its room's *BLE devices* and *BLE occupied*, *Visitors* and *Total*. Without a room: *Visitors*, *Total* and *Unassigned*. |
| `household` | A known key resolves its address (see [Known devices](#known-devices-household)). | Its room's *BLE occupied* and the `household` attribute of *BLE devices*, and *Total*. Without a room: *Total* and *Unassigned*. |
| `waiting` | A new address, heard for less than about 8 s. It may still turn out to be the next address of a device that just went quiet. | Nothing yet. |
| `stationary` | Stayed in one room longer than `stationary_hours` with a steady signal. | Only the `stationary` attribute of its room's *BLE devices*. |
| `left` | Not heard for 15 s. Forgotten after 60 s. | Nothing. |

The reason for the room is one of:

- **Nearest proxy with a room: X.** X hears it best, after offsets and
  [hysteresis](#how-it-works).
- **No room: the proxies with a room hear it below −85 dBm.** The device is
  far away, often next door. See *Minimum RSSI* in the options.
- **No room: only proxies without a room hear it.** Give that proxy an area.
- **Not heard for over 5 s; keeps its last room.** Usually an address
  rotation, or a device that is leaving.

### On a dashboard

`sensor.anon_presence_devices` lists up to 50 devices in its `devices`
attribute, counted ones first. Each entry has `id` (a number per start;
`null` while waiting), `type`, `status`, `room`, `proxy`, `counted_in`,
`detected_by` (why it counts as phone-like) and `why`. It holds no signal
levels, so it only changes when a device changes status, room, proxy or
reason. The text is in English.

A Markdown card that shows it:

```yaml
type: markdown
title: BLE devices
content: |
  {% for d in state_attr('sensor.anon_presence_devices', 'devices') or [] %}
  **{{ '#' ~ d.id if d.id is not none else 'new' }} {{ d.type | title }}** · {{ d.status }}{{ ' · ' ~ d.room if d.room else '' }}<br>
  {{ d.why }}{% if d.counted_in %}<br>*Counted in: {{ d.counted_in | join(', ') }}*{% endif %}

  {% else %}
  No phone-like devices heard.
  {% endfor %}
```

The attributes are not recorded. The state (the number of devices) is
recorded each time the list changes; to keep the sensor out of the recorder
altogether:

```yaml
recorder:
  exclude:
    entities:
      - sensor.anon_presence_devices
```

### With signal levels

The **explain** action returns the same list with the signal each proxy hears
right now (median dBm, after the proxy's offset), and shows it as a
notification table. A dashboard button for it:

```yaml
type: button
name: Explain devices
icon: mdi:information-outline
tap_action:
  action: perform-action
  perform_action: anon_presence.explain
```

From **Developer tools → Actions**, with `notify: false` to get only the
response:

```yaml
action: anon_presence.explain
data:
  notify: false
```

```yaml
devices:
  - id: 3
    type: apple
    status: household
    room: Study
    proxy: study-proxy
    counted_in:
      - Study BLE occupied
      - Study BLE devices (household)
      - Total
    detected_by: Apple Nearby Info or Handoff advert
    why: >-
      Known device: its address resolves with the key of Private BLE Device
      "Phone". Nearest proxy with a room: study-proxy.
    seen_ago: 0.4
    signals:
      - proxy: study-proxy
        room: Study
        rssi: -58
      - proxy: hall-proxy
        room: Hall
        rssi: -79
not_listed:
  not_phone_like: 12
  known_ignored: 0
```

`not_listed` counts the private addresses heard in the last minute that are
not listed: ones that are not phone-like (earbuds, watches, trackers), and
known devices when they are set to be ignored. Public (fixed) addresses are
never counted.

## Proxy map

The integration comes with a dashboard card that draws Home Assistant, your
Bluetooth proxies and every device they hear, much like the Bluetooth
visualization in Home Assistant's settings, but without addresses: devices
are shown by number and kind (`#3 Apple`).

- **Home Assistant** is the square in the middle, linked to every proxy.
- **Proxies** are cyan, with their room under the name; a proxy without a
  room is grey.
- **Devices** are coloured by status: visitor, household, waiting,
  stationary or left (see [Which devices count, and
  why](#which-devices-count-and-why)). A dashed ring means the device has no
  room, so it counts as unassigned.
- **Lines** go from each device to every proxy that hears it. The thick line,
  with the signal in dBm, goes to the proxy the device counts for; it is
  dashed when that proxy has no room or hears it too weakly. Thin lines are
  the other proxies that hear it, fainter when the signal is weaker. Stronger
  signals pull a device closer to a proxy.
- Hover over a device for its reason and the signal at every proxy.
- **Drag** to pan. Zoom with the **+** and **−** buttons, or Ctrl + scroll (a
  trackpad pinch works too); **⤢** fits the whole map again.
- **Click** a device or proxy to highlight what it is connected to; the rest
  dims. The signal then shows on every highlighted line, and the line under
  the map says why a device counts as it does, or how many devices a proxy
  hears. Click it again, click empty space or press Escape to clear.
- While the mouse is over the map, nothing moves, so nodes stay where you
  click them.

The card is loaded on every dashboard automatically; there is no resource to
add. Edit a dashboard, add a card and search for *Anonymous BLE Presence
map*, or add it in YAML:

```yaml
type: custom:anon-presence-map-card
title: BLE devices  # optional
height: 500         # optional, pixels
refresh: 5          # optional, seconds (at least 2)
show_left: true     # optional, false hides devices that have left
```

For a full-screen map, put it in a view of the *Panel* type.

The card asks for the map every few seconds, and only while it is on
screen; nothing is written to the state machine or the recorder. It shows at
most 50 devices, counted ones first. Only administrators can see the map;
other users get a message instead. After updating the integration, reload
the browser once to get the new card.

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
- The Devices sensor and the explain action show devices by a number that
  restarts at 1 on every start, with their kind, room and proxy names, never
  their addresses. The sensor's list is not recorded.
- The proxy map shows the same, plus signal levels, to administrators only.
  It is fetched while the card is on screen and stored nowhere.
- IRKs you enter are stored in this integration's options, like Private BLE
  Device stores its own. Private BLE Device keys are read, not copied.
- Counting other people's devices, even anonymously, may be subject to local
  privacy rules. Check what applies where you use it.

## Troubleshooting

- **Run the explain action** (see [Which devices count, and why](#which-devices-count-and-why))
  to see each device's status, room, signals and the reason.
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

## Updates and releases

- Versions follow [SemVer](https://semver.org/). The version is `version` in
  `custom_components/anon_presence/manifest.json`, and every version has an
  entry in [CHANGELOG.md](CHANGELOG.md).
- Every release is a [GitHub release](https://github.com/Kokbo/ha-anon-presence/releases)
  tagged `v<version>`, with its changelog entry as release notes. HACS offers
  it as an update and shows those notes.
- A pull request that changes the integration must raise the version (unless
  that version hasn't been released yet) and add a changelog entry; CI checks
  this. Once it is merged, the release workflow
  (`.github/workflows/release.yml`) tags and publishes the release.
- Renovate keeps CI tools and test dependencies up to date. Those don't ship
  with the integration, so they don't produce a release.

## Security

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

MIT
