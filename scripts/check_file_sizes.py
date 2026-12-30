#!/usr/bin/env python3
"""Enforce the 500-line limit on source files.

Every Python file under ``src/`` must be at most ``LIMIT`` lines.
Split an oversized module at a real seam and re-export from the
original module so the public API does not move; never compress
lines to fit.

The one deliberate exception is ``db_migrations.py``: the
append-only migration registry, whose order is its whole content.

Three files are currently over the limit and are recorded below at
their exact sizes until they are split. They are debt, not further
exceptions: a recorded file may not grow, its recorded size must
ratchet down in the same change that shrinks it, and its entry
must be removed once a split brings it under the limit. No new
file may join the recorded list; the check fails on any other
file over the limit.

Usage: python scripts/check_file_sizes.py [REPO_ROOT]
Exit code 0 when the tree obeys the limit, 1 when it does not.
"""

from __future__ import annotations

import sys
from pathlib import Path

LIMIT = 500

# The sole deliberate exception, with the reason it stays whole.
EXEMPTIONS = {
    "src/frostline/db_migrations.py": (
        "append-only migration registry; migration order is its whole content"
    ),
}

# Files currently over the limit, at their exact recorded sizes.
# Split them; do not add to this list and do not raise a size.
KNOWN_OVER_LIMIT = {
    "src/frostline/holidays.py": 520,
    "src/frostline/interchange_import_yard_stays.py": 501,
    "src/frostline/interchange_snapshot.py": 504,
}


def line_count(path: Path) -> int:
    """Physical lines in one file, as ``wc -l`` counts them."""
    return len(path.read_text(encoding="utf-8").splitlines())


def check(root: Path) -> list[str]:
    """Problems with the source tree under ``root``, empty when clean."""
    problems: list[str] = []
    seen: set[str] = set()
    for path in sorted((root / "src").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        seen.add(relative)
        lines = line_count(path)
        if relative in EXEMPTIONS:
            continue
        recorded = KNOWN_OVER_LIMIT.get(relative)
        if recorded is None:
            if lines > LIMIT:
                problems.append(
                    f"{relative}: {lines} lines, over the {LIMIT}-line limit; "
                    "split it at a real seam and re-export from the original module"
                )
        elif lines > recorded:
            problems.append(
                f"{relative}: {lines} lines, grown past its recorded {recorded}; "
                "a file already over the limit may not grow, split it instead"
            )
        elif lines <= LIMIT:
            problems.append(
                f"{relative}: {lines} lines, now under the {LIMIT}-line limit; "
                "remove its KNOWN_OVER_LIMIT entry in scripts/check_file_sizes.py"
            )
        elif lines < recorded:
            problems.append(
                f"{relative}: {lines} lines, below its recorded {recorded}; "
                "lower the recorded size in scripts/check_file_sizes.py "
                "so the ratchet keeps the gain"
            )
    problems.extend(
        f"{relative}: listed in scripts/check_file_sizes.py but not in the tree; "
        "remove the stale entry"
        for relative in sorted(set(EXEMPTIONS) | set(KNOWN_OVER_LIMIT))
        if relative not in seen
    )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path(__file__).resolve().parent.parent
    problems = check(root)
    if problems:
        print(f"file size gate failed ({len(problems)} problem(s)):")
        for problem in problems:
            print(f"  {problem}")
        return 1
    known = ", ".join(f"{name} ({size})" for name, size in sorted(KNOWN_OVER_LIMIT.items()))
    print(
        f"file size gate ok: every source file is at most {LIMIT} lines, "
        f"except db_migrations.py (the deliberate exception) and the "
        f"recorded over-limit files awaiting a split: {known}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
