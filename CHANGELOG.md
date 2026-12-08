# Changelog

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
