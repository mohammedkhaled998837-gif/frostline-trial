"""Review round 54: adversarial snapshot v44 site holds.

The register fences a whole site, so import must never create
two active holds, rewrite or resurrect a released one, accept a
hostile or unknown site code, or lose the fence on a closed
site's history. Counts and the CSV shape are pinned exactly.
"""

from __future__ import annotations

import copy
import csv
import io
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from frostline import db as db_module
from frostline import interchange, sitehold, sites, transfer
from frostline.errors import ValidationError

UTC = timezone.utc


def _seed(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    sitehold.place_hold(
        conn,
        "NORTH",
        "Roof leak, chamber row",
        category="maintenance",
        severity="critical",
        note='Bay "2" cordoned',
        review_by="2027-01-15",
        actor="ops",
    )
    first = sitehold.place_hold(conn, "SOUTH", "Gate motor fault", actor="ops")
    sitehold.release_hold(conn, first["id"], note="Motor replaced", actor="ops")
    sitehold.place_hold(conn, "SOUTH", "Yard gate locked", actor="ops")


def _active(document: dict, site: str = "NORTH") -> dict:
    return next(
        row
        for row in document["site_holds"]
        if row["site_code"] == site and row["status"] == "active"
    )


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False, summary
        # A rejected document leaves no fence behind at all.
        assert sitehold.list_holds(fresh) == []
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_v44_counts_summary_and_csv_shape(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["site_holds"] == 3

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_holds"] == {
            "created": 3,
            "updated": 0,
            "skipped": 0,
        }
        restored = interchange.export_snapshot(fresh)
        assert restored["site_holds"] == snapshot["site_holds"]
        assert restored["counts"]["site_holds"] == 3

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["site_holds"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["site_holds"]["skipped"] == 3
    finally:
        fresh.close()

    rows = list(csv.reader(io.StringIO(transfer.export_csv(conn, "site_holds"))))
    assert rows[0] == [
        "site_code",
        "category",
        "severity",
        "reason",
        "note",
        "review_by",
        "status",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
        "released_at",
        "released_by",
        "release_note",
    ]
    assert len(rows) == 4
    north = next(row for row in rows[1:] if row[0] == "NORTH")
    # Commas and quotes survive CSV quoting verbatim.
    assert north[3] == "Roof leak, chamber row"
    assert north[4] == 'Bay "2" cordoned'
    assert north[5] == "2027-01-15"
    assert north[6] == "active"


def test_v44_two_active_and_duplicate_rows_refused(
    conn: sqlite3.Connection,
) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)

    def second_active(document: dict) -> None:
        row = copy.deepcopy(_active(document))
        row["created_at"] = "2026-12-27T00:00:00Z"
        row["updated_at"] = "2026-12-27T00:00:00Z"
        row["reason"] = "Second hold, same site"
        document["site_holds"].append(row)
        document["counts"]["site_holds"] += 1

    assert "already has active" in _rejected_fresh(snapshot, second_active)

    def duplicate_identical(document: dict) -> None:
        document["site_holds"].append(copy.deepcopy(_active(document)))
        document["counts"]["site_holds"] += 1

    assert _rejected_fresh(snapshot, duplicate_identical)

    # An incoming active hold also refuses against a different
    # active hold already standing in the target. Fixed stamps
    # cover both the same second and a different second, so the
    # result never depends on how fast the machine runs.
    for local_created in ("2026-12-30T07:00:00Z", "2026-12-30T07:00:01Z"):
        document = copy.deepcopy(snapshot)
        incoming = _active(document)
        incoming["created_at"] = "2026-12-30T07:00:00Z"
        incoming["updated_at"] = "2026-12-30T07:00:00Z"
        fresh = db_module.connect(":memory:")
        try:
            sites.create_site(fresh, code="NORTH", name="North cold store")
            sites.create_site(fresh, code="SOUTH", name="South cold store")
            local = sitehold.place_hold(fresh, "NORTH", "Local fence", actor="ops")
            fresh.execute(
                "UPDATE site_holds SET created_at = ?, updated_at = ? WHERE id = ?",
                (local_created, local_created, local["id"]),
            )
            fresh.commit()
            summary = interchange.import_snapshot(fresh, document, on_conflict="update")
            assert summary["applied"] is False
            assert "already has active" in " ".join(e["error"] for e in summary["errors"])
            assert sitehold.check_site_hold(fresh, "NORTH")["hold"]["reason"] == "Local fence"
        finally:
            fresh.close()

    # Rewording that same hold from the same source still lands:
    # only the reason changes, every other placing field agrees.
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        reworded = copy.deepcopy(snapshot)
        _active(reworded)["reason"] = "Roof leak, chamber row cordoned"
        summary = interchange.import_snapshot(fresh, reworded, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert (
            sitehold.check_site_hold(fresh, "NORTH")["hold"]["reason"]
            == "Roof leak, chamber row cordoned"
        )
    finally:
        fresh.close()


def test_v44_released_terminal_and_resurrection(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]

        # A released hold differing in any field is never rewritten.
        differing = copy.deepcopy(snapshot)
        released = next(r for r in differing["site_holds"] if r["status"] == "released")
        released["release_note"] = "Rewritten history"
        summary = interchange.import_snapshot(fresh, differing, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(e["error"] for e in summary["errors"])

        # The source releasing the NORTH fence releases it here;
        # the older active document cannot resurrect it.
        released_doc = copy.deepcopy(snapshot)
        row = _active(released_doc)
        # The seed stamps the hold with the real clock, so the
        # release must be derived from its created_at, never a
        # fixed calendar date that the clock eventually passes.
        released_at = (
            datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            + timedelta(hours=1)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        row["status"] = "released"
        row["updated_at"] = released_at
        row["updated_by"] = "crew"
        row["released_at"] = released_at
        row["released_by"] = "crew"
        row["release_note"] = "Roof repaired and tested"
        summary = interchange.import_snapshot(fresh, released_doc, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert sitehold.check_site_hold(fresh, "NORTH")["on_hold"] is False

        summary = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert summary["applied"] is False
        assert "cannot modify or reopen" in " ".join(e["error"] for e in summary["errors"])
        assert sitehold.check_site_hold(fresh, "NORTH")["on_hold"] is False
    finally:
        fresh.close()


def test_v44_closed_site_history_and_unknown_site(
    conn: sqlite3.Connection,
) -> None:
    _seed(conn)
    sites.set_site_status(conn, "NORTH", "closed")
    snapshot = interchange.export_snapshot(conn)
    north = next(row for row in snapshot["sites"] if row["code"] == "NORTH")
    assert north["status"] == "closed"

    # A closed parent still restores its standing fence.
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert sitehold.check_site_hold(fresh, "NORTH")["on_hold"] is True
    finally:
        fresh.close()

    def unknown_site(document: dict) -> None:
        _active(document)["site_code"] = "GHOST"

    assert "not in the site register" in _rejected_fresh(snapshot, unknown_site)


def test_v44_hostile_codes_and_fields_refused(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_code(document: dict) -> None:
        _active(document)["site_code"] = "north"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_code)

    def padded_code(document: dict) -> None:
        _active(document)["site_code"] = " NORTH"

    assert _rejected_fresh(snapshot, padded_code)

    def kelvin_code(document: dict) -> None:
        _active(document)["site_code"] = "\u212aORTH"

    assert _rejected_fresh(snapshot, kelvin_code)

    def bidi_reason(document: dict) -> None:
        _active(document)["reason"] = "Roof \u202eleak"

    assert _rejected_fresh(snapshot, bidi_reason)

    def invisible_note(document: dict) -> None:
        _active(document)["note"] = "Bay\u200b 2"

    assert _rejected_fresh(snapshot, invisible_note)

    def lookalike_actor(document: dict) -> None:
        _active(document)["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def bogus_category(document: dict) -> None:
        _active(document)["category"] = "cosmetic"

    assert _rejected_fresh(snapshot, bogus_category)

    def bogus_severity(document: dict) -> None:
        _active(document)["severity"] = "fatal"

    assert _rejected_fresh(snapshot, bogus_severity)

    def impossible_review_date(document: dict) -> None:
        _active(document)["review_by"] = "2027-02-30"

    assert _rejected_fresh(snapshot, impossible_review_date)


def test_v43_document_and_counts_mismatch(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)

    # A v43 document (no site_holds section) still imports and
    # creates no holds; the sites themselves restore.
    older = copy.deepcopy(snapshot)
    older["schema_version"] = 43
    del older["site_holds"]
    del older["counts"]["site_holds"]
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, older, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_holds"]["created"] == 0
        assert sitehold.list_holds(fresh) == []
    finally:
        fresh.close()

    # Declared counts that disagree with the rows refuse the file.
    lying = copy.deepcopy(snapshot)
    lying["counts"]["site_holds"] = 2
    with pytest.raises(ValidationError, match="counts for site_holds"):
        interchange.import_snapshot(conn, lying)


def test_v44_duplicate_released_and_twin_register(
    conn: sqlite3.Connection,
) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)

    def duplicate_released(document: dict) -> None:
        released = next(r for r in document["site_holds"] if r["status"] == "released")
        document["site_holds"].append(copy.deepcopy(released))
        document["counts"]["site_holds"] += 1

    assert _rejected_fresh(snapshot, duplicate_released)

    # A case-fold twin in the site register is incoherent, so a
    # hold naming that site refuses instead of picking a twin.
    fresh = db_module.connect(":memory:")
    try:
        sites.create_site(fresh, code="NORTH", name="North cold store")
        fresh.execute(
            "INSERT INTO sites (code, name, status, created_at) "
            "VALUES ('north', 'Twin', 'active', '2026-12-26T00:00:00Z')"
        )
        fresh.commit()
        document = {
            "format": "frostline-snapshot",
            "schema_version": 44,
            "counts": {"site_holds": len(snapshot["site_holds"])},
            "site_holds": snapshot["site_holds"],
        }
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        assert "duplicate identity" in " ".join(e["error"] for e in summary["errors"])
    finally:
        fresh.close()


def test_v44_missing_table_and_dry_run(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, dry_run=True)
        assert summary["applied"] is False
        assert summary["errors"] == []
        assert sitehold.list_holds(fresh) == []
    finally:
        fresh.close()

    conn.execute("DROP TABLE site_holds")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["site_holds"] == []
    assert exported["counts"]["site_holds"] == 0
    with pytest.raises(ValidationError, match="site_holds"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="site_holds"):
        transfer.export_csv(conn, "site_holds")
