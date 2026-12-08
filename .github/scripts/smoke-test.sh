#!/usr/bin/env bash
# Smoke test in the official Home Assistant container.
#
# Installs the integration in a fresh /config with a config entry for it,
# starts Home Assistant, stops it again, and checks that:
#   - Home Assistant set up the integration without errors;
#   - the entry created its entities (read from the entity registry, which
#     Home Assistant writes on shutdown).
# The pytest suite only covers the Home Assistant releases its test harness
# supports; this covers the release in the image.
#
# There is no Bluetooth adapter in CI, so the integration runs with no
# scanners. The config flow refuses to start without one, so the entry is
# written to .storage directly, as the flow would create it.
#
# Usage: smoke-test.sh <image>
set -euo pipefail

image=${1:?image}
name="anon-presence-smoke-$$"
work=$(mktemp -d)
cleanup() {
  docker rm -f -v "${name}" >/dev/null 2>&1 || true
  rm -rf "${work}"
}
trap cleanup EXIT

fail() {
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    echo "::error title=Smoke test::$1"
  fi
  echo "FAIL: $1" >&2
  exit 1
}

config="${work}/config"
mkdir -p "${config}/.storage" "${config}/custom_components"
cp -R custom_components/anon_presence "${config}/custom_components/"
find "${config}" -name __pycache__ -prune -exec rm -rf {} +

cat >"${config}/configuration.yaml" <<'EOF'
logger:
  default: warning
  logs:
    homeassistant.bootstrap: info
    homeassistant.setup: info
    custom_components.anon_presence: debug
EOF

cat >"${config}/.storage/core.config_entries" <<'EOF'
{
  "version": 1,
  "minor_version": 5,
  "key": "core.config_entries",
  "data": {
    "entries": [
      {
        "entry_id": "01KSMOKETEST00000000000000",
        "version": 1,
        "minor_version": 1,
        "domain": "anon_presence",
        "title": "Anonymous BLE Presence",
        "data": {},
        "options": {
          "min_rssi": -85.0,
          "switch_db": 4.0,
          "switch_cycles": 3,
          "stationary_hours": 3.0,
          "scanners": {},
          "irks": [],
          "use_private_ble_device": true,
          "known_devices_mode": "household"
        },
        "pref_disable_new_entities": false,
        "pref_disable_polling": false,
        "source": "user",
        "unique_id": null,
        "disabled_by": null,
        "created_at": "2026-01-01T00:00:00+00:00",
        "modified_at": "2026-01-01T00:00:00+00:00",
        "discovery_keys": {},
        "subentries": []
      }
    ]
  }
}
EOF

echo "Starting ${image}"
docker create --name "${name}" --env TZ=UTC "${image}" >/dev/null
docker cp "${config}/." "${name}:/config/"
docker start "${name}" >/dev/null

log="${work}/home-assistant.log"
started=false
for _ in $(seq 1 150); do
  docker logs "${name}" >"${log}" 2>&1
  if grep -q "Home Assistant initialized in" "${log}"; then
    started=true
    break
  fi
  running=$(docker inspect --format '{{.State.Running}}' "${name}") || running=false
  if [[ "${running}" != true ]]; then
    break
  fi
  sleep 2
done

# Let the first coordinator refresh and entity registration settle, then
# stop gracefully so Home Assistant writes its registries.
sleep 5
docker stop --time 60 "${name}" >/dev/null
docker logs "${name}" >"${log}" 2>&1
docker cp "${name}:/config/.storage/core.entity_registry" "${work}/entity_registry.json" 2>/dev/null || true

echo "--- Home Assistant log (integration lines, errors and warnings) ---"
grep -E "anon_presence|ERROR|CRITICAL|Traceback|initialized in" "${log}" || true
echo "---"

[[ "${started}" == true ]] || fail "Home Assistant did not finish starting within 5 minutes"
grep -q "Setup of domain anon_presence took" "${log}" ||
  fail "Home Assistant did not set up anon_presence"
if grep -E "(ERROR|CRITICAL).*anon_presence|Error setting up entry.*Anonymous BLE Presence|Setup failed for custom integration 'anon_presence'" "${log}"; then
  fail "errors from anon_presence in the log"
fi
[[ -s "${work}/entity_registry.json" ]] || fail "Home Assistant wrote no entity registry"

ids=$(jq -r '.data.entities[] | select(.platform == "anon_presence") | .entity_id' "${work}/entity_registry.json" | sort)
mapfile -t entities <<<"${ids}"
echo "Entities: ${entities[*]:-none}"
for expected in sensor.anon_presence_total sensor.anon_presence_visitors sensor.anon_presence_unassigned; do
  printf '%s\n' "${entities[@]}" | grep -qxF "${expected}" || fail "entity ${expected} was not created"
done
echo "ok: Home Assistant set up anon_presence and created its entities"
