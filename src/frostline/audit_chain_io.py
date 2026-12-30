"""Reading hash-chained audit export files, split from ``audit_export``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from frostline.errors import ConflictError

__all__ = ["parse_chain_line", "read_chain_lines"]

_MAX_LINE_CHARS = 16_000_000


def read_chain_lines(path: str | Path) -> list[str]:
    target = Path(path).expanduser()
    if target.is_symlink():
        raise ConflictError(f"chain file is a symlink: {target}")
    if not target.is_file():
        raise ConflictError(f"chain file does not exist: {target}")
    lines: list[str] = []
    try:
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            for line in handle:
                if len(line) > _MAX_LINE_CHARS:
                    raise ConflictError(f"chain file line is implausibly long: {target}")
                lines.append(line.rstrip("\n").rstrip("\r"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConflictError(f"cannot read chain file {target}: {exc}") from None
    return lines


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for key, value in pairs:
        if key in parsed:
            raise ValueError(f"duplicate key {key!r}")
        parsed[key] = value
    return parsed


def parse_chain_line(
    raw: str, lineno: int, problems: list[dict[str, Any]]
) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        problems.append({"line": lineno, "problem": f"not valid JSON: {exc}"})
        return None
    if not isinstance(parsed, dict):
        problems.append({"line": lineno, "problem": "line is not a JSON object"})
        return None
    return parsed
