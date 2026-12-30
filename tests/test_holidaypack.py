"""Service tests for public-holiday import packs."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import holidaypack, holidays, sites
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.holidaypack_schema import apply_holidaypack_schema


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_holidaypack_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    yield conn


def _pack(conn: sqlite3.Connection) -> dict:
    created = holidaypack.create_pack(
        conn,
        "eg-2027",
        "Egypt  public holidays 2027",
        source="Official gazette",
        actor="ops",
    )
    holidaypack.add_entry(
        conn, "EG-2027", "2027-01-07", "Coptic Christmas", recurring=True, actor="ops"
    )
    holidaypack.add_entry(conn, "EG-2027", "2027-04-25", "Sinai Liberation Day", actor="ops")
    return created


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS holiday_pack_entries")
    conn.execute("DROP TABLE IF EXISTS holiday_packs")
    conn.commit()
    with pytest.raises(DatabaseError, match="holiday pack tables are missing"):
        holidaypack.create_pack(conn, "EG-2027", "Egypt 2027")
    apply_holidaypack_schema(conn)
    apply_holidaypack_schema(conn)  # second apply is a no-op
    assert holidaypack.create_pack(conn, "EG-2027", "Egypt 2027")["code"] == "EG-2027"


def test_create_canonicalises_and_audits(pconn: sqlite3.Connection) -> None:
    created = _pack(pconn)
    assert created["code"] == "EG-2027"
    assert created["name"] == "Egypt public holidays 2027"
    assert created["entry_count"] == 0
    shown = holidaypack.get_pack(pconn, "eg-2027")
    assert shown["entry_count"] == 2
    assert [(entry["date"], entry["name"], entry["recurring"]) for entry in shown["entries"]] == [
        ("2027-01-07", "Coptic Christmas", True),
        ("2027-04-25", "Sinai Liberation Day", False),
    ]
    # Defining a pack changes no calendar until it is applied.
    assert holidays.list_holidays(pconn) == []
    audit = pconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'holiday_pack' ORDER BY id"
    ).fetchall()
    assert [entry["action"] for entry in audit] == [
        "holiday_pack.created",
        "holiday_pack.entry_added",
        "holiday_pack.entry_added",
    ]


def test_pack_identity_and_validation(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    with pytest.raises(ConflictError, match="already exists"):
        holidaypack.create_pack(pconn, "EG-2027", "Again")
    with pytest.raises(NotFoundError, match="holiday pack"):
        holidaypack.get_pack(pconn, "XX-2027")
    for bad_name in ("", "   ", "Bad\nname", "x" * 121, "Bad\u202ename"):
        with pytest.raises(ValidationError, match="pack name"):
            holidaypack.create_pack(pconn, "NEW-1", bad_name)
    with pytest.raises(ValidationError, match="pack source"):
        holidaypack.create_pack(pconn, "NEW-1", "Name", source="x" * 201)
    assert [pack["code"] for pack in holidaypack.list_packs(pconn)] == ["EG-2027"]


def test_entry_identity_and_collisions(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    with pytest.raises(ConflictError, match="already has"):
        holidaypack.add_entry(pconn, "EG-2027", "2027-01-07", "coptic christmas")
    # A one-off on a recurring entry's occurrence would list twice.
    with pytest.raises(ConflictError, match="already has"):
        holidaypack.add_entry(pconn, "EG-2027", "2028-01-07", "Coptic Christmas")
    with pytest.raises(NotFoundError, match="holiday pack"):
        holidaypack.add_entry(pconn, "XX-2027", "2027-01-01", "Day")
    with pytest.raises(ValidationError, match="recurring must be true or false"):
        holidaypack.add_entry(pconn, "EG-2027", "2027-05-01", "Labour Day", recurring=1)  # type: ignore[arg-type]
    removed = holidaypack.remove_entry(pconn, "EG-2027", "2027-04-25", "sinai liberation day")
    assert removed["deleted"] is True
    with pytest.raises(NotFoundError, match="holiday pack entry"):
        holidaypack.remove_entry(pconn, "EG-2027", "2027-04-25", "Sinai Liberation Day")
    assert [entry["name"] for entry in holidaypack.list_entries(pconn, "EG-2027")] == [
        "Coptic Christmas"
    ]


def test_update_and_delete_pack(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    unchanged = holidaypack.update_pack(pconn, "EG-2027", source="Official gazette")
    assert unchanged["changed"] == []
    updated = holidaypack.update_pack(pconn, "EG-2027", description="National days")
    assert updated["changed"] == ["description"]
    assert updated["entry_count"] == 2
    holidaypack.apply_pack(pconn, "EG-2027")
    deleted = holidaypack.delete_pack(pconn, "EG-2027")
    assert deleted["deleted"] is True
    assert deleted["entry_count"] == 2
    # Applied holidays live on after the pack is gone.
    assert len(holidays.list_holidays(pconn)) == 2
    with pytest.raises(NotFoundError, match="holiday pack"):
        holidaypack.get_pack(pconn, "EG-2027")


def test_apply_global_dry_run_and_reapply(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    preview = holidaypack.apply_pack(pconn, "EG-2027", dry_run=True)
    assert preview["dry_run"] is True
    assert preview["created_count"] == 2
    assert preview["site_code"] is None
    assert holidays.list_holidays(pconn) == []

    applied = holidaypack.apply_pack(pconn, "EG-2027", actor="ops")
    assert applied["created_count"] == 2
    assert applied["skipped_count"] == 0
    assert applied["conflict_count"] == 0
    calendar = holidays.list_holidays(pconn, year=2028)
    assert [(entry["date"], entry["name"]) for entry in calendar] == [
        ("2028-01-07", "Coptic Christmas")
    ]

    again = holidaypack.apply_pack(pconn, "EG-2027")
    assert again["created_count"] == 0
    assert again["skipped_count"] == 2
    audit = pconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'holiday_pack' "
        "AND action = 'holiday_pack.applied'"
    ).fetchall()
    assert len(audit) == 2  # the dry run wrote no audit entry


def test_apply_to_site_and_conflicts(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    # A different stored holiday under the same identity is a clash,
    # never overwritten; the other entry still applies.
    holidays.create_holiday(pconn, "2027-01-07", "Coptic Christmas", site_code="NORTH")
    result = holidaypack.apply_pack(pconn, "EG-2027", site_code="north")
    assert result["site_code"] == "NORTH"
    assert result["created_count"] == 1
    assert result["conflict_count"] == 1
    assert result["conflicts"][0]["name"] == "Coptic Christmas"
    stored = holidays.get_holiday(pconn, "2027-01-07", "Coptic Christmas", site_code="NORTH")
    assert stored["recurring"] is False  # the stored row kept its shape

    with pytest.raises(NotFoundError, match="site"):
        holidaypack.apply_pack(pconn, "EG-2027", site_code="EAST")
    holidaypack.create_pack(pconn, "EMPTY-1", "Nothing yet")
    with pytest.raises(ValidationError, match="no entries"):
        holidaypack.apply_pack(pconn, "EMPTY-1")


def test_corrupt_rows_fail_closed(pconn: sqlite3.Connection) -> None:
    _pack(pconn)
    pconn.execute("UPDATE holiday_packs SET name = 'Egypt  2027' WHERE code = 'EG-2027'")
    pconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.get_pack(pconn, "EG-2027")
    pconn.execute("UPDATE holiday_packs SET name = 'Egypt public holidays 2027'")
    pconn.execute(
        "UPDATE holiday_pack_entries SET holiday_date = '2027-1-7' WHERE name = 'Coptic Christmas'"
    )
    pconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidaypack.apply_pack(pconn, "EG-2027")
    assert holidays.list_holidays(pconn) == []
