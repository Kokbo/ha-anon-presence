#!/usr/bin/env bash
# Version and changelog check for pull requests.
#
# HACS offers an update when a new GitHub release appears, and the release
# workflow creates one for the version in manifest.json. So every change to
# files that ship (anything under custom_components/anon_presence/) needs a
# version that has not been released yet, with a changelog entry:
#
#   - files that ship changed, the version didn't, and v<version> is already
#     tagged                                            -> fail
#     (a version that has no tag yet is still open: more changes may land in
#     it before it is released)
#   - the version isn't X.Y.Z, or it changed but isn't higher -> fail
#   - CHANGELOG.md has no "## <version>" entry, when the version changed or
#     shipped files changed                                    -> fail
#   - only docs, tests or CI changed                           -> no bump needed
#
# Usage: check-version.sh <base-commit>

# The helper functions are meant to be used as conditions.
# shellcheck disable=SC2310
set -euo pipefail

base=${1:?base commit}
component=custom_components/anon_presence
manifest=${component}/manifest.json
changelog=CHANGELOG.md

errors=0
error() {
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    echo "::error title=Version check::$1"
  fi
  echo "FAIL: $1" >&2
  errors=$((errors + 1))
}

# version_at <rev>: the version in manifest.json at <rev>, or "" if none.
version_at() {
  local json
  json=$(git show "$1:${manifest}" 2>/dev/null) || return 0
  jq -r '.version // ""' <<<"${json}"
}

# is_higher <new> <old>: true if <new> is a higher X.Y.Z than <old>.
is_higher() {
  local highest
  highest=$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n 1)
  [[ "$1" != "$2" && "${highest}" == "$1" ]]
}

# is_released <version>: true if tag v<version> exists here or on origin.
is_released() {
  git rev-parse -q --verify "refs/tags/v$1" >/dev/null && return 0
  git ls-remote --exit-code --tags origin "refs/tags/v$1" >/dev/null 2>&1
}

# has_entry <version>: true if CHANGELOG.md has a "## <version>" heading.
has_entry() {
  [[ -f "${changelog}" ]] && grep -qxF "## $1" "${changelog}"
}

changed=$(git diff --name-only "${base}...HEAD")
shipped=$(grep "^${component}/" <<<"${changed}" || true)
old=$(version_at "${base}")
new=$(version_at HEAD)

if [[ ! "${new}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  error "version '${new}' in ${manifest} is not X.Y.Z"
elif [[ "${new}" == "${old}" ]]; then
  if [[ -z "${shipped}" ]]; then
    echo "ok: nothing that ships changed; no version bump needed"
  elif is_released "${new}"; then
    shipped_list=$(tr '\n' ' ' <<<"${shipped}")
    error "files that ship changed, but ${new} is already released (tag v${new}). Bump the version in ${manifest} and add a '## <version>' entry to ${changelog}. Changed: ${shipped_list}"
  elif ! has_entry "${new}"; then
    error "${new} is not released yet, but ${changelog} has no '## ${new}' entry"
  else
    echo "ok: ${new} is not released yet; this change lands in it"
  fi
else
  if [[ -n "${old}" ]] && ! is_higher "${new}" "${old}"; then
    error "version ${new} is not higher than ${old}"
  elif is_released "${new}"; then
    error "version ${new} is already released (tag v${new})"
  elif ! has_entry "${new}"; then
    error "version changed to ${new}, but ${changelog} has no '## ${new}' entry"
  else
    echo "ok: ${old:-none} -> ${new}, with changelog entry"
  fi
fi

if [[ "${errors}" -gt 0 ]]; then
  echo "${errors} version check error(s)." >&2
  exit 1
fi
