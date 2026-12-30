"""The package version, lockfile, changelog, and security policy agree.

A release tag names one version; if the files inside the tree name
another, nobody can tell which build they are running. The supported
versions table in SECURITY.md must name the current release line, so
readers are not told a line they cannot install is the supported one.
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 has no tomllib; tomli is its origin
    import tomli as tomllib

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


def test_security_supported_versions_match_package_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = project["project"]["version"]
    major, minor, _patch = version.split(".")
    release_line = f"{major}.{minor}"

    security = (ROOT / "SECURITY.md").read_text()
    supported = re.findall(r"^\|\s*(\d+\.\d+)\.x\s*\|\s*Yes\s*\|", security, re.MULTILINE)
    assert supported == [release_line], (
        "SECURITY.md supported versions must name the current "
        f"release line {release_line}.x for version {version}"
    )
    unsupported = re.findall(r"^\|\s*<\s*(\d+\.\d+)\s*\|\s*No\s*\|", security, re.MULTILINE)
    assert unsupported == [release_line]
