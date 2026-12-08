"""Load engine.py by file path, so these tests need no Home Assistant.

Importing `custom_components.anon_presence.engine` would run the package's
`__init__.py`, which imports Home Assistant. Loading the file directly proves
the engine stands on its own; the tests import it as `anon_presence_engine`.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

_ENGINE = (
    Path(__file__).resolve().parents[2]
    / "custom_components"
    / "anon_presence"
    / "engine.py"
)

if "anon_presence_engine" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("anon_presence_engine", _ENGINE)
    assert _spec is not None
    assert _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["anon_presence_engine"] = _module
    _spec.loader.exec_module(_module)
