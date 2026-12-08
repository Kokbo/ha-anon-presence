#!/usr/bin/env bash
# Install the Home Assistant test harness, then the Python requirements of
# the core integrations this integration depends on.
#
# pytest-homeassistant-custom-component installs Home Assistant itself, but
# not the requirements of its integrations (bluetooth and what it needs).
# This reads them from the manifest.json files of the Home Assistant it just
# installed, so they always match the Home Assistant version under test, and
# installs them with Home Assistant's own package constraints.
#
# Usage: install-test-deps.sh <requirements file>
set -euo pipefail

requirements=${1:?requirements file}
python -m pip install --quiet --requirement "${requirements}"

deps=$(python - <<'EOF'
import json
from pathlib import Path

import homeassistant.components

root = Path(homeassistant.components.__file__).parent
ours = json.loads(Path("custom_components/anon_presence/manifest.json").read_text())
todo = [*ours.get("dependencies", []), *ours.get("after_dependencies", [])]
seen: set[str] = set()
requirements: set[str] = set()
while todo:
    domain = todo.pop()
    if domain in seen:
        continue
    seen.add(domain)
    manifest = json.loads((root / domain / "manifest.json").read_text())
    requirements.update(manifest.get("requirements", []))
    todo.extend(manifest.get("dependencies", []))
print("\n".join(sorted(requirements)))
EOF
)
mapfile -t extra <<<"${deps}"

constraints=$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')
version=$(python -c 'from homeassistant.const import __version__; print(__version__)')
echo "Home Assistant ${version}; requirements of our dependencies: ${extra[*]}"
python -m pip install --quiet --constraint "${constraints}" "${extra[@]}"
