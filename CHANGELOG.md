# Changelog

## 0.3.0

- Proxy map: a dashboard card that draws Home Assistant, your Bluetooth
  proxies and every phone-like device they hear, with a line to each proxy
  that hears a device and the signal on the line to the proxy it counts for.
  Devices are coloured by status and shown by number, never by address.
  Drag to pan, zoom with the buttons or Ctrl + scroll, and click a device or
  proxy to highlight its connections and see its details.
  It ships with the integration (no resource to add), refreshes every few
  seconds while it is on screen, records nothing, and is for administrators.

## 0.2.0

- See which devices are counted where, and why. The new diagnostic
  `sensor.anon_presence_devices` lists every phone-like device: its kind,
  what it counts as (visitor, household, waiting, stationary or left), its
  room and nearest proxy, the counts it adds to, and the reason. Show it with
  a Markdown card; the list is not recorded and holds no signal levels, so it
  only changes when a device does.
- New `anon_presence.explain` action: the same list with the signal each
  proxy hears, as a response and as a notification.
- Neither shows addresses: devices are numbered per start (`#3`), and known
  devices are named after their Private BLE Device entry.

## 0.1.0

- First release: estimates how many phone-like Bluetooth devices are in each
  area, from the advertisements your Bluetooth proxies already hear.
  Addresses stay in memory; entities only show counts.
- Per area: `sensor.<area>_ble_devices` (visitors, with apple, samsung,
  android, household and stationary counts) and
  `binary_sensor.<area>_ble_occupied`. Global total, visitors and unassigned
  sensors, and a diagnostic sensor per proxy.
- Known devices: keys from Private BLE Device or entered in the options are
  counted as household devices, or left out entirely.
- `anon_presence.calibrate` action to measure a proxy's RSSI offset.
- Brand icon (Home Assistant 2026.3 and newer) and integration categories.
- Ready for in-place entity ID changes (Home Assistant 2026.11).
