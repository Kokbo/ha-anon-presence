#!/usr/bin/env bash
# Tests for release.sh, on a scratch repository with a local bare remote and
# a stub `gh` that records what it is asked to do.
#
# Usage: test-release.sh
set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/release.sh"
scratch=$(mktemp -d)
trap 'rm -rf "${scratch}"' EXIT

# Stub gh: "release view" succeeds only if STUB_RELEASE_EXISTS=true;
# "release create" records its arguments, one per line.
mkdir -p "${scratch}/bin"
cat >"${scratch}/bin/gh" <<'EOF'
#!/usr/bin/env bash
if [[ "$1 $2" == "release view" ]]; then
  [[ "${STUB_RELEASE_EXISTS:-false}" == true ]]
  exit
fi
if [[ "$1 $2" == "release create" ]]; then
  printf '%s\n' "$@" >"${STUB_LOG}"
  exit 0
fi
echo "stub gh: unexpected call: $*" >&2
exit 2
EOF
chmod +x "${scratch}/bin/gh"
export PATH="${scratch}/bin:${PATH}"
export REPO=owner/repo
export STUB_LOG="${scratch}/gh.log"

git init -q --bare "${scratch}/remote.git"
git init -q -b main "${scratch}/repo"
cd "${scratch}/repo"
git config user.name test
git config user.email test@example.invalid
git remote add origin "${scratch}/remote.git"

mkdir -p custom_components/anon_presence
write_manifest() {
  printf '{\n  "domain": "anon_presence",\n  "name": "Anonymous BLE Presence",\n  "version": "%s"\n}\n' "$1" \
    >custom_components/anon_presence/manifest.json
}
write_manifest 0.1.0
cat >CHANGELOG.md <<'EOF'
# Changelog

## 0.1.0

- First release.
- Second line.

## 0.0.9

- Older.
EOF
git add -A
git commit -qm base
git push -q origin main

passed=0
failed=0
# expect <name> <command...>: the test passes if the command succeeds.
expect() {
  local name=$1
  shift
  if "$@"; then
    echo "ok   ${name}"
    passed=$((passed + 1))
  else
    echo "FAIL ${name}"
    if [[ -f "${STUB_LOG}" ]]; then sed 's/^/     gh: /' "${STUB_LOG}"; fi
    failed=$((failed + 1))
  fi
}
# run [VAR=value...]: run release.sh; its exit status goes to $status.
run() {
  rm -f "${STUB_LOG}"
  status=0
  env "$@" bash "${script}" >"${scratch}/out.txt" 2>&1 || status=$?
}

run
head=$(git rev-parse HEAD)
expect "new version: exits 0" test "${status}" -eq 0
expect "new version: creates release v0.1.0" grep -qxF v0.1.0 "${STUB_LOG}"
expect "new version: targets HEAD" grep -qxF "${head}" "${STUB_LOG}"
expect "new version: title is name and version" grep -qxF "Anonymous BLE Presence 0.1.0" "${STUB_LOG}"
expect "new version: marked latest" grep -qxF -- "--latest" "${STUB_LOG}"
notes=$(awk 'p { print } /^--notes$/ { p = 1 }' "${STUB_LOG}" | sed '/^--latest$/,$d')
want=$(printf -- '- First release.\n- Second line.')
expect "notes are exactly the 0.1.0 entry" test "${notes}" = "${want}"

run STUB_RELEASE_EXISTS=true
expect "release exists: exits 0" test "${status}" -eq 0
expect "release exists: creates nothing" test ! -f "${STUB_LOG}"

git tag v0.1.0
git push -q origin v0.1.0
git tag -d v0.1.0 >/dev/null
run
expect "tag only on origin: exits 0" test "${status}" -eq 0
expect "tag only on origin: creates nothing" test ! -f "${STUB_LOG}"

write_manifest 0.2.0
run
expect "no changelog entry: fails" test "${status}" -ne 0
expect "no changelog entry: creates nothing" test ! -f "${STUB_LOG}"

write_manifest 0.2
run
expect "version not X.Y.Z: fails" test "${status}" -ne 0

write_manifest 0.0.9
run DRY_RUN=true
expect "dry run: exits 0" test "${status}" -eq 0
expect "dry run: creates nothing" test ! -f "${STUB_LOG}"
expect "dry run: prints the notes" grep -qxF -- "- Older." "${scratch}/out.txt"

echo "${passed} passed, ${failed} failed"
[[ "${failed}" -eq 0 ]]
