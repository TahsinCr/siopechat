"""Custom setuptools build hook bundling root CHANGELOG.md into tui.assets."""

from __future__ import annotations

import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py


class BuildPyWithChangelog(_build_py):
    """Copy repository CHANGELOG.md into built tui.assets package data."""

    def run(self) -> None:
        super().run()
        changelog = Path(__file__).resolve().parent / "CHANGELOG.md"
        if changelog.is_file():
            target = Path(self.build_lib) / "tui" / "assets" / "CHANGELOG.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(changelog, target)


setup(cmdclass={"build_py": BuildPyWithChangelog})
