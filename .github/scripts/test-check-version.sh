#!/usr/bin/env bash
# Tests for check-version.sh, on a scratch repository with no remote.
#
# Usage: test-check-version.sh
set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/check-version.sh"
scratch=$(mktemp -d)
out=$(mktemp)
trap 'rm -rf "${scratch}" "${out}"' EXIT
cd "${scratch}"

git init -q -b main
git config user.name test
git config user.email test@example.invalid
git config advice.detachedHead false

mkdir -p custom_components/anon_presence/translations tests
write_manifest() {
  printf '{\n  "domain": "anon_presence",\n  "version": "%s"\n}\n' "$1" \
    > custom_components/anon_presence/manifest.json
}
write_manifest 0.1.0
echo 'x = 1' > custom_components/anon_presence/sensor.py
echo '{}' > custom_components/anon_presence/translations/en.json
printf '# Changelog\n\n## 0.1.0\n\n- First release.\n' > CHANGELOG.md
echo '# Readme' > README.md
echo 'def test(): pass' > tests/test_x.py
git add -A
git commit -qm base
base=$(git rev-parse HEAD)

passed=0
failed=0
# case <name> <expected: pass|fail> <commands that change the tree>
case_() {
  local name=$1 expected=$2 cmd=$3 outcome
  git checkout -q "${base}"
  git checkout -q -B "case" "${base}"
  eval "${cmd}"
  git add -A
  git commit -qm "${name}" --allow-empty
  if bash "${script}" "${base}" >"${out}" 2>&1; then
    outcome=pass
  else
    outcome=fail
  fi
  if [[ "${outcome}" == "${expected}" ]]; then
    echo "ok   ${name} (${outcome})"
    passed=$((passed + 1))
  else
    echo "FAIL ${name}: expected ${expected}, got ${outcome}"
    sed 's/^/     /' "${out}"
    failed=$((failed + 1))
  fi
}

# Before the first release: v0.1.0 has no tag yet.
case_ "docs only" pass "echo more >> README.md"
case_ "tests only" pass "echo '# more' >> tests/test_x.py"
case_ "unreleased version, code change" pass "echo 'y = 2' >> custom_components/anon_presence/sensor.py"
case_ "unreleased version, no changelog entry" fail \
  "echo 'y = 2' >> custom_components/anon_presence/sensor.py; printf '# Changelog\n' > CHANGELOG.md"

git tag v0.1.0 "${base}"

# After v0.1.0 is released.
case_ "released, docs only" pass "echo more >> README.md"
case_ "released, code change without bump" fail "echo 'y = 2' >> custom_components/anon_presence/sensor.py"
case_ "released, translation change without bump" fail "echo '{\"a\": 1}' > custom_components/anon_presence/translations/en.json"
case_ "bump with changelog entry" pass \
  "write_manifest 0.1.1; sed -i 's/^## 0.1.0$/## 0.1.1\n\n- Fix.\n\n## 0.1.0/' CHANGELOG.md; echo 'y = 2' >> custom_components/anon_presence/sensor.py"
case_ "bump without changelog entry" fail "write_manifest 0.2.0"
case_ "lower version" fail "write_manifest 0.0.9; sed -i 's/^## 0.1.0$/## 0.0.9\n\n## 0.1.0/' CHANGELOG.md"
case_ "not X.Y.Z" fail "write_manifest 0.2; sed -i 's/^## 0.1.0$/## 0.2\n\n## 0.1.0/' CHANGELOG.md"
case_ "bump to an already tagged version" fail \
  "git tag v0.3.0 ${base}; write_manifest 0.3.0; sed -i 's/^## 0.1.0$/## 0.3.0\n\n## 0.1.0/' CHANGELOG.md"

echo "${passed} passed, ${failed} failed"
[[ "${failed}" -eq 0 ]]
