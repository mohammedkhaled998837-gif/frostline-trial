"""Deep guard boundaries for snapshot v25 import.

The ops20 suite pins the round trip and the headline row guards;
this file works the edges around them: document shape, version and
counts judgement, duplicate natural keys under each conflict
policy, dry-run and atomicity, and the canonicality contract the
site-hours handlers share with the service -- a restored row must
read back through the service, never land incoherent.
"""

from __future__ import annotations

import copy
import sqlite3
from typing import Any

import pytest

from frostline import db as db_module
from frostline import interchange, sitehours
from frostline.errors import ValidationError

STAMP = "2026-12-26T00:00:00Z"


def profile(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "site_code": "NORTH",
        "timezone": "Africa/Cairo",
        "note": "Gate hours",
        "created_at": STAMP,
        "created_by": "ops",
        "updated_at": STAMP,
        "updated_by": "ops",
    }
    row.update(overrides)
    return row


def window(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "site_code": "NORTH",
        "weekday": 0,
        "opens_at": "08:00",
        "closes_at": "17:00",
        "created_at": STAMP,
        "created_by": "ops",
        "updated_at": STAMP,
        "updated_by": "ops",
    }
    row.update(overrides)
    return row


def document(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format": "frostline-snapshot",
        "schema_version": 25,
        "sites": [{"code": "NORTH", "name": "North", "timezone": "Africa/Cairo"}],
        "site_hours_profiles": [profile()],
        "site_opening_hours": [window()],
    }
    doc.update(overrides)
    return doc


def import_fresh(doc: dict[str, Any], **kwargs: Any) -> tuple[sqlite3.Connection, dict[str, Any]]:
    conn = db_module.connect(":memory:")
    return conn, interchange.import_snapshot(conn, doc, **kwargs)


def rejected(doc: dict[str, Any]) -> str:
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        conn.close()


# -- document shape ---------------------------------------------------


@pytest.mark.parametrize(
    "doc",
    [
        [],
        "snapshot",
        None,
        {"schema_version": 25},
        {"format": "other", "schema_version": 25},
        {"format": "frostline-snapshot"},
        {"format": "frostline-snapshot", "schema_version": 0},
        # One past the current snapshot version: a future document
        # this build cannot judge, however far the format advances.
        {
            "format": "frostline-snapshot",
            "schema_version": interchange.SNAPSHOT_SCHEMA_VERSION + 1,
        },
        {"format": "frostline-snapshot", "schema_version": True},
        {"format": "frostline-snapshot", "schema_version": "25"},
        {"format": "frostline-snapshot", "schema_version": 25.0},
        {"format": "frostline-snapshot", "schema_version": 25, "mystery": []},
        {"format": "frostline-snapshot", "schema_version": 25, "sites": {}},
        {"format": "frostline-snapshot", "schema_version": 25, "counts": []},
        {"format": "frostline-snapshot", "schema_version": 25, "counts": {"mystery": 0}},
        {"format": "frostline-snapshot", "schema_version": 25, "counts": {"sites": -1}},
        {"format": "frostline-snapshot", "schema_version": 25, "counts": {"sites": True}},
        {"format": "frostline-snapshot", "schema_version": 25, "counts": {"sites": 1}},
    ],
)
def test_malformed_documents_raise_typed(conn: sqlite3.Connection, doc: Any) -> None:
    with pytest.raises(ValidationError):
        interchange.import_snapshot(conn, doc)


def test_oldest_and_empty_documents_import(conn: sqlite3.Connection) -> None:
    for version in (1, 25):
        summary = interchange.import_snapshot(
            conn, {"format": "frostline-snapshot", "schema_version": version}
        )
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_hours_profiles"]["created"] == 0


def test_partial_counts_and_exported_at_are_tolerated() -> None:
    doc = document(counts={"site_hours_profiles": 1}, exported_at=STAMP)
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is True, summary["errors"]
    finally:
        conn.close()


def test_unknown_conflict_policy_raises(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        interchange.import_snapshot(conn, document(), on_conflict="merge")


def test_row_must_be_an_object() -> None:
    doc = document(site_hours_profiles=["NORTH"], site_opening_hours=[])
    assert "row must be an object" in rejected(doc)


def test_every_bad_row_is_reported() -> None:
    doc = document(
        site_hours_profiles=[profile(timezone="Nowhere"), profile(site_code="GHOST")],
        site_opening_hours=[],
    )
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is False
        assert [error["key"] for error in summary["errors"]] == ["#0", "#1"]
    finally:
        conn.close()


# -- atomicity, dry run, audit ----------------------------------------


def test_one_bad_window_rolls_back_the_whole_document() -> None:
    doc = document(site_opening_hours=[window(weekday=9)])
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is False
        for table in ("sites", "site_hours_profiles", "site_opening_hours"):
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count == 0, table
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'import.snapshot'"
        ).fetchone()[0]
        assert audits == 0
    finally:
        conn.close()


def test_dry_run_counts_without_persisting() -> None:
    conn, summary = import_fresh(document(), dry_run=True)
    try:
        assert summary["applied"] is False
        assert summary["dry_run"] is True
        assert summary["errors"] == []
        assert summary["counts"]["site_hours_profiles"]["created"] == 1
        assert conn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 0
    finally:
        conn.close()


def test_applied_import_writes_one_audit_entry() -> None:
    conn, summary = import_fresh(document(), actor="sam")
    try:
        assert summary["applied"] is True, summary["errors"]
        rows = conn.execute(
            "SELECT actor FROM audit_log WHERE action = 'import.snapshot'"
        ).fetchall()
        assert [row[0] for row in rows] == ["sam"]
    finally:
        conn.close()


# -- duplicate natural keys -------------------------------------------


def test_duplicate_profile_under_each_policy() -> None:
    doc = document(
        site_hours_profiles=[profile(), profile(timezone="Europe/Berlin", note="Second")],
        site_opening_hours=[],
    )
    conn, summary = import_fresh(copy.deepcopy(doc))
    try:
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_hours_profiles"] == {
            "created": 1,
            "updated": 0,
            "skipped": 1,
        }
        assert sitehours.get_hours(conn, "NORTH")["timezone"] == "Africa/Cairo"
    finally:
        conn.close()

    conn, summary = import_fresh(copy.deepcopy(doc), on_conflict="update")
    try:
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_hours_profiles"]["updated"] == 1
        hours = sitehours.get_hours(conn, "NORTH")
        assert hours["timezone"] == "Europe/Berlin"
        assert hours["note"] == "Second"
    finally:
        conn.close()

    conn, summary = import_fresh(copy.deepcopy(doc), on_conflict="fail")
    try:
        assert summary["applied"] is False
        assert "already exists" in " ".join(e["error"] for e in summary["errors"])
        assert conn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 0
    finally:
        conn.close()


def test_duplicate_window_same_weekday_reconciles() -> None:
    doc = document(site_opening_hours=[window(), window(opens_at="09:00")])
    conn, summary = import_fresh(doc, on_conflict="update")
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["days"][0]["opens_at"] == "09:00"
    finally:
        conn.close()


def test_existing_profile_skip_update_fail() -> None:
    conn, summary = import_fresh(document())
    try:
        assert summary["applied"] is True, summary["errors"]
        changed = document(site_hours_profiles=[profile(timezone="Europe/Berlin")])
        skipped = interchange.import_snapshot(conn, copy.deepcopy(changed))
        assert skipped["counts"]["site_hours_profiles"]["skipped"] == 1
        assert sitehours.get_hours(conn, "NORTH")["timezone"] == "Africa/Cairo"

        failed = interchange.import_snapshot(conn, copy.deepcopy(changed), on_conflict="fail")
        assert failed["applied"] is False
        assert sitehours.get_hours(conn, "NORTH")["timezone"] == "Africa/Cairo"

        updated = interchange.import_snapshot(conn, changed, on_conflict="update")
        assert updated["applied"] is True, updated["errors"]
        assert sitehours.get_hours(conn, "NORTH")["timezone"] == "Europe/Berlin"
    finally:
        conn.close()


def test_window_for_preexisting_profile_without_profile_row() -> None:
    conn, summary = import_fresh(document(site_opening_hours=[]))
    try:
        assert summary["applied"] is True, summary["errors"]
        doc = document(
            sites=[],
            site_hours_profiles=[],
            site_opening_hours=[window(weekday=6, opens_at="22:00", closes_at="06:00")],
        )
        summary = interchange.import_snapshot(conn, doc)
        assert summary["applied"] is True, summary["errors"]
        sunday = sitehours.get_hours(conn, "NORTH")["days"][6]
        assert sunday["overnight"] is True
    finally:
        conn.close()


# -- profile canonicality ---------------------------------------------


@pytest.mark.parametrize("zone", ["localtime", "Factory", "posixrules"])
def test_host_dependent_zones_are_refused(zone: str) -> None:
    # ZoneInfo resolves these, but they name the host machine's own
    # zone; the service refuses them, so import must too, or the
    # restored profile reads back incoherent.
    assert "IANA" in rejected(document(site_hours_profiles=[profile(timezone=zone)]))


@pytest.mark.parametrize(
    "zone", ["africa/cairo", "Africa/Cairo ", "UTC+02", "", "A" * 65, "Africa//Cairo"]
)
def test_noncanonical_zones_are_refused(zone: str) -> None:
    assert rejected(document(site_hours_profiles=[profile(timezone=zone)]))


@pytest.mark.parametrize("zone", ["UTC", "Etc/UTC", "Africa/Cairo", "Pacific/Kiritimati"])
def test_real_zones_import_and_read_back(zone: str) -> None:
    conn, summary = import_fresh(document(site_hours_profiles=[profile(timezone=zone)]))
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["timezone"] == zone
    finally:
        conn.close()


@pytest.mark.parametrize(
    "actor",
    ["", " ops", "ops ", "x" * 81, "\u212aevin", "op\u200bs", "op\u202es", "op\x01s"],
)
def test_noncanonical_actors_are_refused(actor: str) -> None:
    # The Kelvin sign shadows the ASCII spelling in the audit trail;
    # the service refuses lookalike actors, so import must too.
    doc = document(site_hours_profiles=[profile(created_by=actor)], site_opening_hours=[])
    assert rejected(doc)


def test_actor_at_length_bound_and_genuine_non_ascii() -> None:
    doc = document(
        site_hours_profiles=[profile(created_by="x" * 80, updated_by="سارة")],
        site_opening_hours=[],
    )
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is True, summary["errors"]
        hours = sitehours.get_hours(conn, "NORTH")
        assert hours["created_by"] == "x" * 80
        assert hours["updated_by"] == "سارة"
    finally:
        conn.close()


@pytest.mark.parametrize(
    "note",
    [" padded", "padded ", "x" * 501, "gate\u202ehours"],
)
def test_noncanonical_notes_are_refused(note: str) -> None:
    doc = document(site_hours_profiles=[profile(note=note)], site_opening_hours=[])
    assert rejected(doc)


def test_note_at_bound_and_null_note() -> None:
    conn, summary = import_fresh(
        document(site_hours_profiles=[profile(note="x" * 500)], site_opening_hours=[])
    )
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["note"] == "x" * 500
    finally:
        conn.close()
    conn, summary = import_fresh(
        document(site_hours_profiles=[profile(note=None)], site_opening_hours=[])
    )
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["note"] == ""
    finally:
        conn.close()


@pytest.mark.parametrize("code", ["north", " NORTH", "NORTH ", "-NORTH", "NO RTH", "N" * 65, ""])
def test_noncanonical_site_codes_are_refused(code: str) -> None:
    doc = document(site_hours_profiles=[profile(site_code=code)], site_opening_hours=[])
    assert rejected(doc)


def test_missing_profile_fields_are_refused() -> None:
    for field in ("site_code", "timezone", "created_at", "created_by", "updated_at", "updated_by"):
        row = profile()
        del row[field]
        doc = document(site_hours_profiles=[row], site_opening_hours=[])
        assert rejected(doc), field


def test_wrong_field_types_are_refused() -> None:
    for overrides in (
        {"site_code": 7},
        {"timezone": 2},
        {"note": 3},
        {"created_by": ["ops"]},
        {"created_at": 0},
    ):
        doc = document(site_hours_profiles=[profile(**overrides)], site_opening_hours=[])
        assert rejected(doc), overrides


# -- stamps ------------------------------------------------------------


def test_offset_stamp_is_normalized_to_utc() -> None:
    doc = document(
        site_hours_profiles=[profile(created_at="2026-12-26T02:00:00+02:00")],
        site_opening_hours=[],
    )
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["created_at"] == STAMP
    finally:
        conn.close()


@pytest.mark.parametrize(
    "stamp",
    ["2026-12-26T00:00:00", "not a stamp", "", "2026-13-01T00:00:00Z"],
)
def test_bad_stamps_are_refused(stamp: str) -> None:
    doc = document(site_hours_profiles=[profile(created_at=stamp)], site_opening_hours=[])
    assert rejected(doc)


def test_equal_created_and_updated_stamps_import() -> None:
    conn, summary = import_fresh(document())
    try:
        assert summary["applied"] is True, summary["errors"]
    finally:
        conn.close()


# -- window canonicality ----------------------------------------------


def test_missing_weekday_is_refused_not_monday() -> None:
    row = window()
    del row["weekday"]
    assert "weekday" in rejected(document(site_opening_hours=[row]))


@pytest.mark.parametrize("weekday", [-1, 7, True, 1.0, "0", None, 10**20])
def test_bad_weekdays_are_refused(weekday: Any) -> None:
    assert rejected(document(site_opening_hours=[window(weekday=weekday)]))


@pytest.mark.parametrize("weekday", [0, 6])
def test_weekday_bounds_import(weekday: int) -> None:
    conn, summary = import_fresh(document(site_opening_hours=[window(weekday=weekday)]))
    try:
        assert summary["applied"] is True, summary["errors"]
        assert sitehours.get_hours(conn, "NORTH")["days"][weekday]["closed"] is False
    finally:
        conn.close()


@pytest.mark.parametrize(
    "opens,closes",
    [
        ("08:60", "17:00"),
        ("25:00", "17:00"),
        ("08:00:00", "17:00"),
        ("8am", "17:00"),
        ("08:00", "17:60"),
        ("00:00", "00:00"),
        ("23:59", "23:59"),
        (8, "17:00"),
        ("08:00", None),
    ],
)
def test_bad_windows_are_refused(opens: Any, closes: Any) -> None:
    doc = document(site_opening_hours=[window(opens_at=opens, closes_at=closes)])
    assert rejected(doc)


@pytest.mark.parametrize(
    "opens,closes,overnight",
    [
        ("00:00", "24:00", False),
        ("00:00", "00:01", False),
        ("23:59", "00:00", True),
        ("22:00", "06:00", True),
        ("08:00", "08:01", False),
    ],
)
def test_edge_windows_import(opens: str, closes: str, overnight: bool) -> None:
    doc = document(site_opening_hours=[window(opens_at=opens, closes_at=closes)])
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is True, summary["errors"]
        monday = sitehours.get_hours(conn, "NORTH")["days"][0]
        assert monday["opens_at"] == opens
        assert monday["closes_at"] == closes
        assert monday["overnight"] is overnight
    finally:
        conn.close()


def test_window_actor_and_stamp_guards_match_profile() -> None:
    assert rejected(document(site_opening_hours=[window(updated_by="\u212aevin")]))
    assert rejected(document(site_opening_hours=[window(created_at="2026-12-26T00:00:00")]))
    row = window()
    del row["opens_at"]
    assert rejected(document(site_opening_hours=[row]))


def test_extra_row_keys_are_ignored() -> None:
    doc = document(
        site_hours_profiles=[profile(future_field="x")],
        site_opening_hours=[window(future_field=1)],
    )
    conn, summary = import_fresh(doc)
    try:
        assert summary["applied"] is True, summary["errors"]
    finally:
        conn.close()
