"""CSV export/import behavior, including rollback and skip modes."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import transfer
from frostline.errors import ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

SEED_NOW = "2026-01-01T00:00:00Z"


def seed_site(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ1", name="Freezer 1", now=SEED_NOW)
    conn.execute(
        "INSERT INTO sensors (id, chamber_id, code, created_at) VALUES (1, 1, 'FZ1-S1', ?)",
        (SEED_NOW,),
    )
    seed_location(conn, 1, "FZ1-A01", capacity_units=100, now=SEED_NOW)
    seed_location(conn, 1, "FZ1-B01", capacity_units=10, status="blocked", now=SEED_NOW)
    seed_customer(conn, "ACME", name="Acme, Inc.", now=SEED_NOW)
    seed_product(conn, 1, "PEAS", name="Frozen peas", now=SEED_NOW)


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_export_customers_quotes_commas(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    text = transfer.export_csv(conn, "customers")
    lines = text.strip().split("\n")
    assert lines[0].startswith("code,name,email")
    assert '"Acme, Inc."' in lines[1]


def test_export_unknown_entity_lists_choices(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="customers"):
        transfer.export_csv(conn, "widgets")


def test_export_all_entities_have_headers(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    for entity in transfer.EXPORT_ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.endswith("\n")
        assert "," in text.split("\n")[0]


def test_export_to_file_audits(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_site(conn)
    target = tmp_path / "out" / "customers.csv"
    summary = transfer.export_to_file(conn, "customers", target, actor="sam")
    assert summary["rows"] == 1
    assert "ACME" in target.read_text(encoding="utf-8")
    row = conn.execute("SELECT actor, action FROM audit_log").fetchone()
    assert (row["actor"], row["action"]) == ("sam", "export.csv")


def test_import_customers_creates_then_updates(conn: sqlite3.Connection) -> None:
    text = "code,name,email,billing_terms_days\nacme,Acme Foods,ops@acme.example,14\n"
    first = transfer.import_csv(conn, "customers", text, actor="sam")
    assert first["applied"] is True
    assert (first["created"], first["updated"]) == (1, 0)
    second = transfer.import_csv(
        conn, "customers", "code,name,status\nACME,Acme Renamed,suspended\n"
    )
    assert (second["created"], second["updated"]) == (0, 1)
    row = conn.execute("SELECT name, status, billing_terms_days FROM customers").fetchone()
    # The update file omits terms, so the agreed 14 days stand; import
    # never resets them to an assumed value.
    assert tuple(row) == ("Acme Renamed", "suspended", 14)
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["import.csv", "import.csv"]


def test_import_header_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="missing required columns: name"):
        transfer.import_csv(conn, "customers", "code\nACME\n")
    with pytest.raises(ValidationError, match="unknown columns: nickname"):
        transfer.import_csv(conn, "customers", "code,name,nickname\nACME,Acme,Ace\n")
    with pytest.raises(ValidationError, match="expected header"):
        transfer.import_csv(conn, "customers", "")


def test_import_all_or_nothing_rolls_back(conn: sqlite3.Connection) -> None:
    text = (
        "code,name,email,billing_terms_days\n"
        "ACME,Acme,ops@acme.example,14\n"
        "BETA,Beta,not-an-email,14\n"
        "GAMMA,Gamma,g@gamma.example,14\n"
    )
    summary = transfer.import_csv(conn, "customers", text)
    assert summary["applied"] is False
    assert summary["created"] == 0
    assert summary["errors"][0]["row"] == 3
    assert "email" in summary["errors"][0]["error"]
    assert count(conn, "customers") == 0


def test_import_skip_errors_applies_good_rows(conn: sqlite3.Connection) -> None:
    text = "code,name,billing_terms_days\nACME,Acme,14\n,Broken,14\nGAMMA,Gamma,14\n\n"
    summary = transfer.import_csv(conn, "customers", text, skip_errors=True)
    assert summary["applied"] is True
    assert summary["created"] == 2
    assert summary["total_rows"] == 3
    assert [error["row"] for error in summary["errors"]] == [3]
    assert count(conn, "customers") == 2


def test_import_dry_run_counts_without_persisting(conn: sqlite3.Connection) -> None:
    summary = transfer.import_csv(
        conn, "customers", "code,name,billing_terms_days\nACME,Acme,14\n", dry_run=True
    )
    assert summary["created"] == 1
    assert summary["applied"] is False
    assert count(conn, "customers") == 0
    assert count(conn, "audit_log") == 0


def test_import_products_requires_known_customer(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    summary = transfer.import_csv(
        conn,
        "products",
        "customer_code,sku,name,temp_class\nACME,CORN,Corn,frozen\nNOPE,X,X,frozen\n",
        skip_errors=True,
    )
    assert summary["created"] == 1
    assert "customer not found" in summary["errors"][0]["error"]


def test_import_locations_upsert(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    text = (
        "code,chamber_code,aisle,rack,kind,capacity_units\n"
        "FZ1-A02,FZ1,A,02,pallet,80\n"
        "FZ1-A01,FZ1,A,01,pallet,120\n"
    )
    summary = transfer.import_csv(conn, "locations", text)
    assert (summary["created"], summary["updated"]) == (1, 1)
    row = conn.execute("SELECT capacity_units FROM locations WHERE code = 'FZ1-A01'").fetchone()
    assert row[0] == 120


def test_import_readings_skips_duplicates_and_raises_excursion(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    text = (
        "sensor_code,recorded_at,temp_c\n"
        "FZ1-S1,2026-12-25T00:00:00Z,-21.5\n"
        "FZ1-S1,2026-12-25T01:00:00Z,-5.0\n"
        "FZ1-S1,2026-12-25T01:00:00Z,-5.0\n"
    )
    summary = transfer.import_csv(conn, "readings", text)
    assert (summary["created"], summary["skipped"]) == (2, 1)
    rows = conn.execute("SELECT temp_milli, source FROM readings ORDER BY id").fetchall()
    assert [(r["temp_milli"], r["source"]) for r in rows] == [(-21500, "import"), (-5000, "import")]
    # Late evidence is still an incident: the out-of-band imported
    # reading raises one excursion to acknowledge and resolve with
    # a note; the duplicate row raises nothing more.
    assert count(conn, "excursions") == 1


def test_import_readings_rejects_ambiguous_temperature(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    summary = transfer.import_csv(
        conn,
        "readings",
        "sensor_code,recorded_at,temp_c,temp_milli\nFZ1-S1,2026-12-25T00:00:00Z,-21,-21000\n",
    )
    assert summary["applied"] is False
    assert "exactly one" in summary["errors"][0]["error"]


def test_import_opening_stock_creates_lot_and_movement(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    text = (
        "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
        "ACME,PEAS,LOT1,2027-03-01,FZ1-A01,40\n"
    )
    summary = transfer.import_csv(conn, "stock", text, actor="sam", entry_kind="opening")
    assert summary["created"] == 1
    stock = conn.execute("SELECT qty_units FROM stock").fetchone()
    assert stock[0] == 40
    movement = conn.execute("SELECT kind, reference, actor, qty_units FROM movements").fetchone()
    assert tuple(movement) == ("opening", "OPENING-STOCK", "sam", 40)
    # Additive: a second opening file adds to the same lot/location.
    transfer.import_csv(conn, "stock", text.replace(",40", ",10"), entry_kind="opening")
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 50


def test_import_stock_duplicate_row_is_an_error_not_a_merge(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    header = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
    row = "ACME,PEAS,LOT1,2027-03-01,FZ1-A01,40\n"
    # Dry run: the repeat is reported and nothing is applied.
    dry = transfer.import_csv(conn, "stock", header + row + row, dry_run=True, entry_kind="opening")
    assert dry["applied"] is False
    assert dry["errors"] == [
        {
            "row": 3,
            "error": "duplicate stock row: lot LOT1 at FZ1-A01 repeats row 2 "
            "exactly; importing both would double-count the quantity, "
            "so remove the repeated row",
        }
    ]
    assert count(conn, "stock") == 0
    # Default all-or-nothing: one duplicate rolls the whole file back.
    summary = transfer.import_csv(conn, "stock", header + row + row, entry_kind="opening")
    assert summary["applied"] is False
    assert "duplicate stock row" in summary["errors"][0]["error"]
    assert count(conn, "stock") == 0
    # Skip-errors: the first row lands once, the repeat is refused,
    # so the quantity is 40, never silently doubled to 80.
    skipped = transfer.import_csv(
        conn, "stock", header + row + row, skip_errors=True, entry_kind="opening"
    )
    assert skipped["applied"] is True
    assert skipped["created"] == 1
    assert skipped["errors"][0]["row"] == 3
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 40


def test_import_stock_same_lot_different_qty_is_flagged(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    header = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
    text = header + "ACME,PEAS,LOT1,2027-03-01,FZ1-A01,40\n"
    text += "ACME,PEAS,LOT1,2027-03-01,FZ1-A01,10\n"
    summary = transfer.import_csv(conn, "stock", text, skip_errors=True, entry_kind="opening")
    assert summary["created"] == 1
    assert summary["errors"][0]["row"] == 3
    error = summary["errors"][0]["error"]
    assert "already listed on row 2" in error
    assert "qty_units 40" in error
    assert "qty_units 10" in error
    assert "combine them into one row" in error
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 40
    # The same lot split across two locations is legitimate.
    seed_location(conn, 1, "FZ1-A02", capacity_units=100, now=SEED_NOW)
    split = header + "ACME,PEAS,LOT2,2027-03-01,FZ1-A01,5\n"
    split += "ACME,PEAS,LOT2,2027-03-01,FZ1-A02,7\n"
    split_summary = transfer.import_csv(conn, "stock", split, entry_kind="opening")
    assert split_summary["errors"] == []
    assert split_summary["created"] == 2


def test_import_stock_guards(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    header = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
    over = transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,2027-01-01,FZ1-A01,101\n", entry_kind="opening"
    )
    assert "exceeds capacity" in over["errors"][0]["error"]
    blocked = transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,2027-01-01,FZ1-B01,5\n", entry_kind="opening"
    )
    assert "blocked" in blocked["errors"][0]["error"]
    transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,2027-01-01,FZ1-A01,5\n", entry_kind="opening"
    )
    mismatch = transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,2027-02-01,FZ1-A01,5\n", entry_kind="opening"
    )
    assert "already expires" in mismatch["errors"][0]["error"]
    assert conn.execute("SELECT qty_units FROM stock").fetchone()[0] == 5


def test_export_import_round_trip(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    exported = transfer.export_csv(conn, "customers")
    fresh = db_module.connect(":memory:")
    try:
        summary = transfer.import_csv(fresh, "customers", exported)
        assert summary["created"] == 1
        row = fresh.execute("SELECT code, name FROM customers").fetchone()
        assert tuple(row) == ("ACME", "Acme, Inc.")
    finally:
        fresh.close()


def test_import_file_missing(conn: sqlite3.Connection, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="not found"):
        transfer.import_file(conn, "customers", tmp_path / "nope.csv")


def test_import_unknown_entity_and_bad_integer(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="cannot import"):
        transfer.import_csv(conn, "widgets", "code,name\nX,Y\n")
    summary = transfer.import_csv(
        conn, "customers", "code,name,billing_terms_days\nACME,Acme,thirty\n"
    )
    assert "whole number" in summary["errors"][0]["error"]


def test_import_product_update_and_location_unknown_chamber(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    summary = transfer.import_csv(
        conn, "products", "customer_code,sku,name\nACME,PEAS,Peas renamed\n"
    )
    assert summary["updated"] == 1
    bad = transfer.import_csv(conn, "locations", "code,chamber_code\nX1,NOPE\n")
    assert "chamber not found" in bad["errors"][0]["error"]


def test_import_stock_unknown_refs_and_expiry_fill_in(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    header = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
    unknown = transfer.import_csv(
        conn, "stock", header + "ACME,CORN,L1,,FZ1-A01,5\n", entry_kind="opening"
    )
    assert "product not found" in unknown["errors"][0]["error"]
    unknown_loc = transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,,NOPE,5\n", entry_kind="opening"
    )
    assert "location not found" in unknown_loc["errors"][0]["error"]
    transfer.import_csv(conn, "stock", header + "ACME,PEAS,L1,,FZ1-A01,5\n", entry_kind="opening")
    transfer.import_csv(
        conn, "stock", header + "ACME,PEAS,L1,2027-05-01,FZ1-A01,5\n", entry_kind="opening"
    )
    row = conn.execute("SELECT expiry_date FROM lots WHERE lot_code = 'L1'").fetchone()
    assert row[0] == "2027-05-01"
