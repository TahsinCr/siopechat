#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 TahsinCr
"""Source checkout launcher for Linux and macOS."""

import os
import sys
from pathlib import Path

# Prevent Textual's Kitty mode (\x1b[>25u) from dropping Alt modifiers on 3-param CSI-u keys in Konsole
os.environ.setdefault("TEXTUAL_DISABLE_KITTY_KEY", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from bootstrap import main

raise SystemExit(main())
