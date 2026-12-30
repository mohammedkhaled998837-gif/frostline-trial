"""Breaker-18 stop: snapshot location with no kind guessed pallet.

A snapshot location whose ``kind`` key was missing entirely
imported cleanly as ``pallet`` -- a concrete kind nobody stated,
silently changing a shelf slot's meaning -- while the same row
with a blank kind was refused. Missing and blank are the same
silence: a new location must state its kind, and a row updating
a stored location keeps the kind already on file.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import interchange
from helpers import seed_chamber, seed_location


def _snapshot_with_location(conn: sqlite3.Connection) -> dict[str, Any]:
    chamber_id = seed_chamber(conn, "FZ-01", now="2026-01-01T00:00:00Z")
    seed_location(conn, chamber_id, "SNAP18-01-1", kind="shelf", now="2026-01-01T00:00:00Z")
    snapshot: dict[str, Any] = interchange.export_snapshot(conn)
    return snapshot


def test_missing_kind_for_new_location_is_refused_not_pallet(
    conn: sqlite3.Connection,
) -> None:
    snapshot = _snapshot_with_location(conn)
    row = snapshot["locations"][0]
    row["code"] = "SNAP18-02-1"
    del row["kind"]
    summary = interchange.import_snapshot(conn, snapshot)
    assert summary["applied"] is False
    assert len(summary["errors"]) == 1
    assert "kind is required for a new location" in summary["errors"][0]["error"]
    assert "not guessed" in summary["errors"][0]["error"]
    stored = conn.execute("SELECT kind FROM locations WHERE code = 'SNAP18-02-1'").fetchone()
    assert stored is None


def test_blank_kind_for_new_location_is_the_same_refusal(
    conn: sqlite3.Connection,
) -> None:
    snapshot = _snapshot_with_location(conn)
    row = snapshot["locations"][0]
    row["code"] = "SNAP18-03-1"
    row["kind"] = ""
    summary = interchange.import_snapshot(conn, snapshot)
    assert summary["applied"] is False
    assert "kind is required for a new location" in summary["errors"][0]["error"]
    stored = conn.execute("SELECT kind FROM locations WHERE code = 'SNAP18-03-1'").fetchone()
    assert stored is None


def test_missing_kind_on_update_keeps_the_stated_kind(
    conn: sqlite3.Connection,
) -> None:
    snapshot = _snapshot_with_location(conn)
    row = snapshot["locations"][0]
    del row["kind"]
    row["capacity_units"] = 40
    summary = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert summary["applied"] is True
    stored = conn.execute(
        "SELECT kind, capacity_units FROM locations WHERE code = 'SNAP18-01-1'"
    ).fetchone()
    assert stored["kind"] == "shelf"
    assert stored["capacity_units"] == 40
