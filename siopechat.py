#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 TahsinCr
"""Source checkout launcher for Linux and macOS."""

import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent
if os.environ.get("SIOPECHAT_PORTABLE", "").strip().lower() in {"1", "true", "yes"}:
    os.environ.setdefault("SIOPECHAT_PORTABLE_ROOT", str(_REPO_ROOT))

sys.path.insert(0, str(_REPO_ROOT / "src"))
from bootstrap import main  # noqa: E402

raise SystemExit(main())
