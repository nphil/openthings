"""Let pure-logic tests run without Home Assistant installed.

When ``homeassistant`` is importable (CI), the real package ``__init__`` is used.
Otherwise ``custom_components.openthings`` is registered as a bare namespace so
modules with no HA imports (sleep_engine, dual_mat_fusion, presence helpers) load.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if importlib.util.find_spec("homeassistant") is None:
    for name, path in (
        ("custom_components", ROOT / "custom_components"),
        ("custom_components.openthings", ROOT / "custom_components" / "openthings"),
    ):
        if name not in sys.modules:
            mod = types.ModuleType(name)
            mod.__path__ = [str(path)]
            sys.modules[name] = mod
