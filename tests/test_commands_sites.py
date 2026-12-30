import json
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline import sites_schema

NOW = "2026-12-26T00:00:00Z"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (NOW,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_location_add_show_list_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "location",
            "add",
            "a-01-1",
            "--chamber",
            "FZ-01",
            # The operator states the slot kind; it is never guessed.
            "--kind",
            "pallet",
            "--capacity",
            "40",
            "--aisle",
            "A",
            "--rack",
            "01",
            "--level",
            "1",
            "--json",
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["code"] == "A-01-1"
    assert created["kind"] == "pallet"
    assert created["free_capacity"] == 40

    assert run(db_path, "location", "show", "A-01-1") == 0
    shown = capsys.readouterr().out
    assert "A-01-1" in shown
    assert "chamber_code" in shown

    assert run(db_path, "location", "list", "--chamber", "FZ-01") == 0
    listing = capsys.readouterr().out
    assert "code" in listing
    assert "A-01-1" in listing


def test_location_bulk_add_find_occupancy(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "location",
            "bulk-add",
            "--chamber",
            "FZ-01",
            "--kind",
            "pallet",
            "--aisle",
            "A",
            "--racks",
            "1-2",
            "--levels",
            "1-2",
            "--capacity",
            "10",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "created 4 locations" in out
    assert "A-02-2" in out

    assert run(db_path, "location", "find", "--chamber", "FZ-01", "--units", "5", "--json") == 0
    found = json.loads(capsys.readouterr().out)
    assert [row["code"] for row in found] == ["A-01-1", "A-01-2", "A-02-1", "A-02-2"]

    assert run(db_path, "location", "occupancy", "--chamber", "FZ-01") == 0
    assert "A-01-1" in capsys.readouterr().out

    # Re-running the same bulk-add clashes and creates nothing new.
    assert (
        run(
            db_path,
            "location",
            "bulk-add",
            "--chamber",
            "FZ-01",
            "--kind",
            "pallet",
            "--aisle",
            "A",
            "--racks",
            "1-2",
            "--levels",
            "1-2",
        )
        == 4
    )  # ConflictError exit code
    assert "already exist" in capsys.readouterr().err


def test_location_update_and_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "location", "add", "A-01-1", "--chamber", "FZ-01", "--kind", "pallet") == 0
    capsys.readouterr()
    assert run(db_path, "location", "update", "A-01-1", "--status", "blocked", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"

    assert run(db_path, "location", "show", "NOPE") == 3  # NotFoundError
    assert "not found" in capsys.readouterr().err
    assert run(db_path, "location", "add", "A-01-1", "--chamber", "FZ-01", "--kind", "pallet") == 4
    capsys.readouterr()
    assert (
        run(
            db_path,
            "location",
            "bulk-add",
            "--chamber",
            "FZ-01",
            "--kind",
            "pallet",
            "--aisle",
            "B",
            "--racks",
            "x-y",
            "--levels",
            "1-2",
        )
        == 2
    )  # ValidationError
    assert "range like 1-12" in capsys.readouterr().err


def test_customer_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "customer",
            "add",
            "ACME",
            "--name",
            "Acme Foods",
            "--email",
            "ops@acme.example",
            "--credit-limit",
            "5000.00",
            "--terms-days",
            "14",
            "--json",
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["credit_limit_cents"] == 500_000
    assert created["credit_limit"] == "USD 5000.00"

    assert run(db_path, "customer", "list", "--search", "acme") == 0
    assert "ACME" in capsys.readouterr().out

    assert run(db_path, "customer", "update", "ACME", "--credit-limit", "1,250.50", "--json") == 0
    assert json.loads(capsys.readouterr().out)["credit_limit_cents"] == 125_050

    assert run(db_path, "customer", "summary", "ACME", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["stock_units"] == 0
    assert summary["credit_available_cents"] == 125_050

    assert run(db_path, "customer", "status", "ACME", "suspended", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "suspended"
    # Suspending twice is a state error with its own exit code.
    assert run(db_path, "customer", "status", "ACME", "suspended") == 5
    assert "already suspended" in capsys.readouterr().err

    assert (
        run(
            db_path,
            "customer",
            "add",
            "BETA",
            "--name",
            "Beta",
            "--terms-days",
            "30",
            "--credit-limit",
            "abc",
        )
        == 2
    )
    assert "money amount" in capsys.readouterr().err


def test_product_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(db_path, "customer", "add", "ACME", "--name", "Acme Foods", "--terms-days", "30") == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "product",
            "add",
            "ACME",
            "PEAS",
            "--name",
            "Frozen peas",
            "--temp-class",
            "frozen",
            "--allowed-chamber-kinds",
            "freezer,blast",
            "--shelf-life-days",
            "365",
            "--json",
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["allowed_chamber_kinds"] == ["freezer", "blast"]

    assert run(db_path, "product", "list", "--customer", "ACME") == 0
    assert "PEAS" in capsys.readouterr().out

    assert run(db_path, "product", "show", "ACME", "PEAS", "--json") == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Frozen peas"

    assert (
        run(db_path, "product", "update", "ACME", "PEAS", "--weight-grams", "10000", "--json") == 0
    )
    assert json.loads(capsys.readouterr().out)["weight_grams"] == 10000

    assert run(db_path, "product", "summary", "ACME", "PEAS", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["units_on_hand"] == 0
    assert summary["earliest_expiry"] is None

    assert run(db_path, "product", "status", "ACME", "PEAS", "discontinued", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "discontinued"
    assert run(db_path, "product", "list", "--status", "active", "--json") == 0
    assert json.loads(capsys.readouterr().out) == []


def test_actor_is_recorded(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "customer",
            "add",
            "ACME",
            "--name",
            "Acme Foods",
            "--terms-days",
            "30",
            "--actor",
            "sam",
        )
        == 0
    )
    capsys.readouterr()
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT actor, action FROM audit_log WHERE entity = 'customer'"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("sam", "customer.create")


# --- multi-site CLI (sites + inter-site transfers) -------------------------
#
# The tests above cover locations/customers/products; the ones below
# cover the site and transfer command groups. They need migration 3,
# which the builder wires into the registry; until then the fixture
# applies it directly, exactly as a migrated database would look.


@pytest.fixture()
def site_db_path(tmp_path: Path) -> str:
    path = tmp_path / "sites.db"
    conn = db_module.connect(path)
    sites_schema.apply_migration_3(conn)
    conn.executemany(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (?, ?, 'freezer', -25000, -18000, -21000, ?)",
        [("FZ-N", "North freezer", NOW), ("FZ-S", "South freezer", NOW)],
    )
    conn.executemany(
        "INSERT INTO locations (chamber_id, code, kind, capacity_units, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            (1, "A-01-1", "pallet", 100, NOW),
            (2, "B-01-1", "pallet", 50, NOW),
            (2, "Q-01", "quarantine", 0, NOW),
        ],
    )
    conn.execute(
        "INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme Foods', ?)",
        (NOW,),
    )
    # Allowed chamber kinds come from the product specification; a
    # product whose kinds were never stated is refused at putaway,
    # including the destination slot of a transfer.
    conn.execute(
        "INSERT INTO products (customer_id, sku, name, temp_class, "
        "allowed_chamber_kinds, created_at) "
        "VALUES (1, 'PEAS', 'Frozen peas', 'frozen', 'freezer', ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO lots (product_id, lot_code, expiry_date, created_at) "
        "VALUES (1, 'LOT-1', '2027-06-01', ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, updated_at) VALUES (1, 1, 60, ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO movements (kind, lot_id, to_location_id, qty_units, reference, "
        "created_at) VALUES ('receive', 1, 1, 60, 'RCV-1', ?)",
        (NOW,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_site_commands(site_db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            site_db_path,
            "site",
            "add",
            "north",
            "--name",
            "North store",
            "--timezone",
            "Europe/Berlin",
            "--json",
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["code"] == "NORTH"
    assert created["timezone"] == "Europe/Berlin"

    assert run(site_db_path, "site", "add", "SOUTH", "--name", "South store") == 0
    capsys.readouterr()
    assert run(site_db_path, "site", "add", "NORTH", "--name", "Again") == 4  # conflict
    capsys.readouterr()
    assert (
        run(site_db_path, "site", "add", "EAST", "--name", "East", "--timezone", "Nowhere/Special")
        == 2
    )  # validation
    capsys.readouterr()

    assert run(site_db_path, "site", "assign", "FZ-N", "--site", "NORTH", "--json") == 0
    assert json.loads(capsys.readouterr().out)["site_code"] == "NORTH"
    assert run(site_db_path, "site", "assign", "FZ-S", "--site", "SOUTH") == 0
    capsys.readouterr()
    assert run(site_db_path, "site", "assign", "FZ-N") == 2  # neither --site nor --clear
    capsys.readouterr()

    assert run(site_db_path, "site", "list", "--json") == 0
    assert [row["code"] for row in json.loads(capsys.readouterr().out)] == ["NORTH", "SOUTH"]
    assert run(site_db_path, "site", "show", "NORTH") == 0
    assert "North store" in capsys.readouterr().out
    assert run(site_db_path, "site", "summary", "NORTH", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["occupied_units"] == 60
    assert summary["open_excursions"] == 0
    assert run(site_db_path, "site", "occupancy") == 0
    assert "NORTH" in capsys.readouterr().out
    assert run(site_db_path, "site", "stock", "NORTH", "--json") == 0
    stock = json.loads(capsys.readouterr().out)
    assert stock[0]["lot_code"] == "LOT-1"
    assert run(site_db_path, "site", "status", "SOUTH", "inactive", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "inactive"
    assert run(site_db_path, "site", "status", "SOUTH", "active") == 0
    capsys.readouterr()


def test_transfer_commands_end_to_end(
    site_db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for code, chamber in (("NORTH", "FZ-N"), ("SOUTH", "FZ-S")):
        assert run(site_db_path, "site", "add", code, "--name", f"{code} store") == 0
        assert run(site_db_path, "site", "assign", chamber, "--site", code) == 0
    capsys.readouterr()

    assert (
        run(
            site_db_path,
            "transfer",
            "create",
            "--from",
            "NORTH",
            "--to",
            "SOUTH",
            "--line",
            "ACME:PEAS:LOT-1:A-01-1:B-01-1:40",
            "--json",
        )
        == 0
    )
    transfer = json.loads(capsys.readouterr().out)
    reference = transfer["reference"]
    line_id = transfer["lines"][0]["id"]
    assert transfer["status"] == "draft"

    assert run(site_db_path, "transfer", "dispatch", reference) == 0
    assert "in transit 40" in capsys.readouterr().out
    assert run(site_db_path, "transfer", "in-transit", "--site", "SOUTH", "--json") == 0
    transit = json.loads(capsys.readouterr().out)
    assert transit[0]["in_transit_units"] == 40

    assert (
        run(
            site_db_path,
            "transfer",
            "arrive",
            reference,
            "--line",
            f"{line_id}:35:5:Q-01",
            "--json",
        )
        == 0
    )
    arrived = json.loads(capsys.readouterr().out)
    assert arrived["status"] == "received"
    assert arrived["total_damaged_units"] == 5

    assert run(site_db_path, "transfer", "show", reference) == 0
    assert "received 35" in capsys.readouterr().out
    assert run(site_db_path, "transfer", "list", "--status", "received", "--json") == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert run(site_db_path, "site", "stock", "SOUTH", "--json") == 0
    locations = {
        row["location_code"]: row["qty_units"] for row in json.loads(capsys.readouterr().out)
    }
    assert locations == {"B-01-1": 35, "Q-01": 5}


def test_transfer_command_errors(site_db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            site_db_path,
            "transfer",
            "create",
            "--from",
            "NORTH",
            "--to",
            "SOUTH",
            "--line",
            "not-a-line",
        )
        == 2
    )
    capsys.readouterr()
    assert run(site_db_path, "transfer", "show", "TRF-1999-9999") == 3  # not found
    capsys.readouterr()
    assert run(site_db_path, "transfer", "arrive", "TRF-1999-9999", "--line", "1:two:0") == 2
    capsys.readouterr()
