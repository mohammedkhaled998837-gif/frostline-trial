"""The package version, lockfile, and changelog must agree.

A release tag names one version; if the files inside the tree name
another, nobody can tell which build they are running.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import frostline

ROOT = Path(__file__).resolve().parents[1]


def test_version_matches_lockfile_and_changelog() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = project["project"]["version"]
    assert frostline.__version__ == version

    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    locked = [p for p in lock["package"] if p["name"] == "frostline"]
    assert len(locked) == 1
    assert locked[0]["version"] == version

    changelog = (ROOT / "CHANGELOG.md").read_text()
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    assert released, "changelog names no released version"
    assert released[0] == version
