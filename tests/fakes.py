"""Shared offline fake AsyncWebAIProvider test doubles for SiopeChat v2."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_FAKES_PATH = Path(__file__).resolve().parents[2] / "siopechat-backend" / "tests" / "fakes.py"
_SPEC = importlib.util.spec_from_file_location("_siopechat_backend_fakes", _FAKES_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE: Any = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)

FakeAsyncProvider = _MODULE.FakeAsyncProvider
FakeProviderRegistry = _MODULE.FakeProviderRegistry

__all__ = ["FakeAsyncProvider", "FakeProviderRegistry"]
