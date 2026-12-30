"""Review fix 3: a late out-of-band reading still raises an alert.

However late the evidence arrives -- typed in backdated or loaded
from a logger file -- a reading outside the chamber limits opens an
excursion that a named operator must acknowledge and resolve with a
note, and the compliance (proof) report lists it.
"""

from __future__ import annotations

import sqlite3

from chambers_helpers import T0, make_chamber, make_sensor, read
from frostline import chambers_monitoring, monitoring_compliance, transfer


def test_backdated_breach_opens_excursion_closed_with_note(
    conn: sqlite3.Connection,
) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -20_000, T0)
    read(conn, -20_000, "2026-12-20T02:00:00Z")
    # The 01:00 breach only reaches the operator after the 02:00
    # in-range reading is already recorded.
    late = read(conn, -14_000, "2026-12-20T01:00:00Z")
    assert late["excursion_id"] is not None
    excursion = chambers_monitoring.get_excursion(conn, late["excursion_id"])
    assert excursion["started_at"] == "2026-12-20T01:00:00Z"
    assert excursion["ended_at"] == "2026-12-20T02:00:00Z"
    assert excursion["peak_milli"] == -14_000
    assert excursion["status"] == "open"  # awaiting a human, not buried
    chambers_monitoring.acknowledge_excursion(
        conn, late["excursion_id"], actor="lee", note="seen on the logger dump"
    )
    resolved = chambers_monitoring.resolve_excursion(
        conn, late["excursion_id"], actor="lee", note="door ajar during loading"
    )
    assert resolved["status"] == "resolved"
    assert resolved["resolution_note"] == "door ajar during loading"


def test_backdated_breach_before_ongoing_excursion_is_its_own_alert(
    conn: sqlite3.Connection,
) -> None:
    make_chamber(conn)
    make_sensor(conn)
    ongoing = read(conn, -14_000, "2026-12-20T04:00:00Z")
    read(conn, -20_000, "2026-12-20T02:00:00Z")
    late = read(conn, -15_000, "2026-12-20T01:00:00Z")
    assert late["excursion_id"] is not None
    assert late["excursion_id"] != ongoing["excursion_id"]
    late_excursion = chambers_monitoring.get_excursion(conn, late["excursion_id"])
    assert late_excursion["started_at"] == "2026-12-20T01:00:00Z"
    assert late_excursion["ended_at"] == "2026-12-20T02:00:00Z"
    assert late_excursion["status"] == "open"
    still_ongoing = chambers_monitoring.get_excursion(conn, ongoing["excursion_id"])
    assert still_ongoing["ongoing"] is True
    assert still_ongoing["started_at"] == "2026-12-20T04:00:00Z"


def test_imported_breach_opens_excursion_and_duplicate_does_not(
    conn: sqlite3.Connection,
) -> None:
    make_chamber(conn)
    make_sensor(conn)
    text = (
        "sensor_code,recorded_at,temp_c\n"
        "FZ-01-S1,2026-12-20T00:00:00Z,-20.0\n"
        "FZ-01-S1,2026-12-20T01:00:00Z,-14.0\n"
        "FZ-01-S1,2026-12-20T02:00:00Z,-20.0\n"
    )
    summary = transfer.import_csv(conn, "readings", text, actor="sam")
    assert summary["created"] == 3
    excursions = chambers_monitoring.list_excursions(conn)
    assert len(excursions) == 1
    assert excursions[0]["started_at"] == "2026-12-20T01:00:00Z"
    assert excursions[0]["ended_at"] == "2026-12-20T02:00:00Z"
    assert excursions[0]["status"] == "open"
    # Re-importing the same logger file is duplicates, not new alerts.
    again = transfer.import_csv(conn, "readings", text, actor="sam")
    assert again["skipped"] == 3
    assert len(chambers_monitoring.list_excursions(conn)) == 1


def test_compliance_proof_lists_late_excursion(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -20_000, T0)
    read(conn, -20_000, "2026-12-20T02:00:00Z")
    late = read(conn, -14_000, "2026-12-20T01:00:00Z")
    report = monitoring_compliance.chamber_compliance(
        conn,
        chamber_code="FZ-01",
        since=T0,
        until="2026-12-20T03:00:00Z",
        max_gap_minutes=60,
    )
    row = report["chambers"][0]
    assert row["excursion_count"] == 1
    assert row["unresolved_excursion_count"] == 1
    assert [entry["id"] for entry in row["excursions"]] == [late["excursion_id"]]
    assert row["excursions"][0]["status"] == "open"
    assert row["excursions"][0]["started_at"] == "2026-12-20T01:00:00Z"
