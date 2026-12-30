"""Adversarial review round 29: holiday packs."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import holidaypack, holidays, sites
from frostline.errors import DatabaseError, ValidationError
from frostline.holidaypack_schema import apply_holidaypack_schema

STAMP = "2026-12-26T00:00:00Z"


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_holidaypack_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    yield conn


def _pack(conn: sqlite3.Connection) -> None:
    holidaypack.create_pack(conn, "EG-2027", "Egypt 2027", actor="ops")
    holidaypack.add_entry(conn, "EG-2027", "2027-01-07", "Coptic Christmas", recurring=True)


def _raw_entry(
    conn: sqlite3.Connection,
    code: str,
    day: str,
    name: str,
    *,
    recurring: int = 0,
    note: str = "",
) -> None:
    conn.execute(
        "INSERT INTO holiday_pack_entries (pack_code, holiday_date, name, recurring, note, "
        "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (code, day, name, recurring, note, STAMP, "ops", STAMP, "ops"),
    )
    conn.commit()


def test_orphan_entries_are_not_adopted_on_create(pconn: sqlite3.Connection) -> None:
    _raw_entry(pconn, "EG-2027", "2027-01-07", "Coptic Christmas", recurring=1)
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027")
    assert holidaypack.list_packs(pconn) == []


def test_duplicate_pack_twins_fail_closed_in_list(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    pconn.execute(
        "INSERT INTO holiday_packs (code, name, description, source, created_at, created_by, "
        "updated_at, updated_by) VALUES ('eg-2027', 'Twin', '', '', ?, 'ops', ?, 'ops')",
        (STAMP, STAMP),
    )
    pconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.list_packs(pconn)


def test_casefold_duplicate_entries_fail_closed(pconn: sqlite3.Connection) -> None:
    holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027")
    holidaypack.add_entry(pconn, "EG-2027", "2027-05-01", "Émile Day")
    _raw_entry(pconn, "EG-2027", "2027-05-01", "émile Day")
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.get_pack(pconn, "EG-2027")
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.apply_pack(pconn, "EG-2027")
    assert holidays.list_holidays(pconn) == []


def test_colliding_entries_fail_closed(pconn: sqlite3.Connection) -> None:
    _pack(pconn)  # recurring Coptic Christmas from 2027
    _raw_entry(pconn, "EG-2027", "2028-01-07", "Coptic Christmas")
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.apply_pack(pconn, "EG-2027")
    assert holidays.list_holidays(pconn) == []


def test_remove_entry_matches_casefold_identity(pconn: sqlite3.Connection) -> None:
    holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027")
    holidaypack.add_entry(pconn, "EG-2027", "2027-05-01", "Émile Day")
    removed = holidaypack.remove_entry(pconn, "EG-2027", "2027-05-01", "émile day")
    assert removed["deleted"] is True
    assert holidaypack.list_entries(pconn, "EG-2027") == []


def test_lookalike_actor_and_source_refused(pconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="lookalike"):
        holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027", actor="\u212aevin")
    with pytest.raises(ValidationError, match="lookalike"):
        holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027", source="Official \u212aazette")
    # Genuine non-ASCII provenance still works.
    created = holidaypack.create_pack(pconn, "EG-2027", "Egypt 2027", source="الجريدة الرسمية")
    assert created["source"] == "الجريدة الرسمية"


def test_update_judges_entries_before_writing(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    pconn.execute("UPDATE holiday_pack_entries SET note = ' padded '")
    pconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.update_pack(pconn, "EG-2027", description="National days")
    row = pconn.execute("SELECT description FROM holiday_packs").fetchone()
    assert row["description"] == ""


def test_apply_judges_every_same_name_holiday(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    # Identical stored row plus a hand-restored recurring twin whose
    # occurrence collides: outcome must not depend on row order.
    holidays.create_holiday(pconn, "2027-01-07", "Coptic Christmas", recurring=True)
    pconn.execute(
        "INSERT INTO holidays (holiday_date, name, site_code, recurring, note, created_at, "
        "created_by, updated_at, updated_by) VALUES ('2026-01-07', 'Coptic Christmas', '', 1, "
        "'', ?, 'ops', ?, 'ops')",
        (STAMP, STAMP),
    )
    pconn.commit()
    result = holidaypack.apply_pack(pconn, "EG-2027", dry_run=True)
    assert result["conflict_count"] == 1
    assert result["skipped_count"] == 0


def test_list_entry_count_judges_entries(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    pconn.execute("UPDATE holiday_pack_entries SET pack_code = 'eg-2027'")
    pconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.list_packs(pconn)
