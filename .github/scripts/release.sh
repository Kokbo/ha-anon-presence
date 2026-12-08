#!/usr/bin/env bash
# Publish a GitHub release for the version in manifest.json, if it has none.
#
# Tags "v<version>" on the checked-out tip of main, with that version's
# CHANGELOG.md entry as the release notes, and marks it as the latest
# release. HACS offers the update to users once the release exists, and
# shows these notes in its update dialog.
#
# Why the tip and not the commit that set the version: GITHUB_TOKEN can't
# create a tag on a commit whose .github/workflows differ from the default
# branch (that needs the `workflows` permission, which GITHUB_TOKEN never
# gets); the API answers "403 Resource not accessible by integration". The
# tip ships the same integration: CI's version check fails any change to
# shipped files once their version has a tag.
#
# Does nothing if the tag or the release already exists, so it is safe to
# run on every push and by hand (workflow_dispatch) for the first release.
#
# Runs in .github/workflows/release.yml. Environment:
#   GH_TOKEN  token for the GitHub API (contents: write)
#   REPO      owner/name
#   DRY_RUN   if "true", print what would be released, create nothing
set -euo pipefail

: "${REPO:?}"
DRY_RUN=${DRY_RUN:-false}
manifest=custom_components/anon_presence/manifest.json
changelog=CHANGELOG.md

# changelog_entry <version>: the lines under "## <version>", up to the next
# "## " heading, without leading and trailing blank lines.
changelog_entry() {
  [[ -f "${changelog}" ]] || return 0
  awk -v want="## $1" '
    $0 == want { found = 1; next }
    found && /^## / { exit }
    found { print }
  ' "${changelog}" | sed -e '/./,$!d' | sed -e ':a' -e '/^\n*$/{$d;N;ba' -e '}'
}

version=$(jq -r '.version // ""' "${manifest}")
name=$(jq -r '.name // ""' "${manifest}")
if [[ ! "${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Version '${version}' in ${manifest} is not X.Y.Z; not releasing." >&2
  exit 1
fi
tag="v${version}"

if git rev-parse -q --verify "refs/tags/${tag}" >/dev/null \
  || git ls-remote --exit-code --tags origin "refs/tags/${tag}" >/dev/null 2>&1; then
  echo "Tag ${tag} exists; nothing to do."
  exit 0
fi
if gh release view "${tag}" --repo "${REPO}" >/dev/null 2>&1; then
  echo "Release ${tag} exists; nothing to do."
  exit 0
fi

notes=$(changelog_entry "${version}")
if [[ -z "${notes}" ]]; then
  echo "No '## ${version}' entry in ${changelog}; not releasing." >&2
  exit 1
fi
# The checked-out tip of main (see the header for why).
target=$(git rev-parse HEAD)

echo "Releasing ${tag} at ${target:0:12}"
if [[ "${DRY_RUN}" == true ]]; then
  printf '%s\n' "--- notes for ${tag} ---" "${notes}" "---"
  exit 0
fi
gh release create "${tag}" --repo "${REPO}" --target "${target}" \
  --title "${name} ${version}" --notes "${notes}" --latest
echo "Released ${tag}."
