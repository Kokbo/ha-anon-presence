# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's
[private vulnerability reporting](https://github.com/Kokbo/ha-anon-presence/security/advisories/new)
("Report a vulnerability" on the Security tab). Don't open a public issue.

You can expect an acknowledgement within a week. This is a personal project,
so fixes are best-effort.

## Supported versions

Only the latest release is supported.

## Scope

The integration keeps Bluetooth addresses and tracks in memory only, and
shows nothing but counts. A privacy leak is a security issue here: please
report any way an address, or anything that identifies a device, reaches an
entity, attribute, the recorder, a log at INFO level or above, storage, or
unredacted diagnostics. The same goes for IRKs (keys) you enter in the
options, or that come from Private BLE Device, appearing anywhere outside the
config entry.
