"""Round-4 adversarial review: site/transfer and quality races.

Uses the shared harness in ``review_round4_helpers``: two writers
rendezvous at transaction entry, exactly one may win, and the loser
must get a typed Frostline error with stored state intact.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import quality, quality_actions, sites, sites_transfers
from frostline.errors import (
    CapacityError,
    ConflictError,
    FrostlineError,
    StateError,
    ValidationError,
)
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

# -- sites / transfers ---------------------------------------------------------
#
# Two sites with a freezer each; 60 units at NORTH A-01-1, destination
# SOUTH B-01-1 (capacity 50) plus quarantine Q-01.


def sites_db(tmp_path: Path, *, dispatched: bool = False) -> tuple[Path, str, int]:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Europe/Berlin")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Africa/Cairo")
    north_chamber = seed_chamber(conn, "FZ-N")
    south_chamber = seed_chamber(conn, "FZ-S")
    sites.assign_chamber(conn, "FZ-N", "NORTH")
    sites.assign_chamber(conn, "FZ-S", "SOUTH")
    source = seed_location(conn, north_chamber, "A-01-1", capacity_units=100)
    seed_location(conn, south_chamber, "B-01-1", capacity_units=50)
    seed_location(conn, south_chamber, "Q-01", kind="quarantine")
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product, expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot, location_id=source, qty=60)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('receive', ?, NULL, ?, 60, 'RCV-1', 'operator', '', '2026-12-26T00:00:00Z')",
        (lot, source),
    )
    conn.commit()
    transfer = sites_transfers.create_transfer(
        conn,
        from_site_code="NORTH",
        to_site_code="SOUTH",
        lines=[
            {
                "customer_code": "ACME",
                "sku": "SKU-1",
                "lot_code": "LOT-1",
                "from_location_code": "A-01-1",
                "to_location_code": "B-01-1",
                "qty": 40,
            }
        ],
    )
    reference = str(transfer["reference"])
    line_id = int(transfer["lines"][0]["id"])
    if dispatched:
        sites_transfers.dispatch_transfer(conn, reference)
    conn.close()
    return path, reference, line_id


def stock_at(path: Path, location_code: str) -> int:
    rows = query(
        path,
        "SELECT COALESCE(SUM(s.qty_units), 0) FROM stock s "
        "JOIN locations l ON l.id = s.location_id WHERE l.code = ?",
        (location_code,),
    )
    return int(rows[0][0])


def test_concurrent_dispatch_moves_stock_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, reference, _line_id = sites_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: sites_transfers.dispatch_transfer(conn, reference),
            lambda conn: sites_transfers.dispatch_transfer(conn, reference),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert stock_at(path, "A-01-1") == 20
    assert query(path, "SELECT status FROM site_transfers") == [("dispatched",)]
    assert query(path, "SELECT COUNT(*) FROM movements WHERE kind = 'move'") == [(1,)]


def test_dispatch_racing_cancel_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, reference, _line_id = sites_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: sites_transfers.dispatch_transfer(conn, reference),
            lambda conn: sites_transfers.cancel_transfer(conn, reference),
        ],
    )
    assert_one_winner(outcomes, StateError)
    status = query(path, "SELECT status FROM site_transfers")[0][0]
    assert status in ("dispatched", "cancelled")
    assert stock_at(path, "A-01-1") == (20 if status == "dispatched" else 60)


def test_concurrent_arrival_lands_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, reference, line_id = sites_db(tmp_path, dispatched=True)
    sync_at_transaction(monkeypatch)
    arrival = [{"line_id": line_id, "qty_received": 40}]
    outcomes = race(
        path,
        [
            lambda conn: sites_transfers.arrive_transfer(conn, reference, list(arrival)),
            lambda conn: sites_transfers.arrive_transfer(conn, reference, list(arrival)),
        ],
    )
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes
    assert stock_at(path, "B-01-1") == 40
    assert query(path, "SELECT status FROM site_transfers") == [("received",)]


def test_concurrent_create_transfer_same_reference_typed_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _reference, _line_id = sites_db(tmp_path)
    line = {
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-1",
        "from_location_code": "A-01-1",
        "to_location_code": "B-01-1",
        "qty": 10,
    }
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: sites_transfers.create_transfer(
                conn,
                from_site_code="NORTH",
                to_site_code="SOUTH",
                lines=[dict(line)],
                reference="TRF-DUP",
            ),
            lambda conn: sites_transfers.create_transfer(
                conn,
                from_site_code="NORTH",
                to_site_code="SOUTH",
                lines=[dict(line)],
                reference="TRF-DUP",
            ),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM site_transfers WHERE reference = 'TRF-DUP'") == [(1,)]


def test_concurrent_create_site_same_code_typed_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _reference, _line_id = sites_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: sites.create_site(conn, code="EAST", name="East depot"),
            lambda conn: sites.create_site(conn, code="EAST", name="East depot"),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM sites WHERE code = 'EAST'") == [(1,)]


def test_assign_racing_site_close_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    sites.create_site(conn, code="EAST", name="East depot")
    seed_chamber(conn, "FZ-E")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: sites.assign_chamber(conn, "FZ-E", "EAST"),
            lambda conn: sites.set_site_status(conn, "EAST", "closed"),
        ],
    )
    # Assign-first blocks the close (active chamber); close-first
    # refuses the assignment. Never a closed site holding a chamber
    # that was assigned after it closed.
    assert_one_winner(outcomes, StateError)
    status = query(path, "SELECT status FROM sites WHERE code = 'EAST'")[0][0]
    assigned = query(
        path,
        "SELECT site_id IS NOT NULL FROM chambers WHERE code = 'FZ-E'",
    )[0][0]
    assert (status, assigned) in (("active", 1), ("closed", 0)), outcomes


def test_reassign_chamber_mid_transfer_refuses_dispatch(tmp_path: Path) -> None:
    path, reference, _line_id = sites_db(tmp_path)
    conn = db_module.connect(path)
    sites.assign_chamber(conn, "FZ-N", "SOUTH")
    with pytest.raises(StateError):
        sites_transfers.dispatch_transfer(conn, reference)
    conn.close()
    assert stock_at(path, "A-01-1") == 60
    assert query(path, "SELECT status FROM site_transfers") == [("draft",)]


def test_reassign_destination_mid_transit_refuses_arrival(tmp_path: Path) -> None:
    path, reference, line_id = sites_db(tmp_path, dispatched=True)
    conn = db_module.connect(path)
    sites.assign_chamber(conn, "FZ-S", "NORTH")
    with pytest.raises(StateError):
        sites_transfers.arrive_transfer(conn, reference, [{"line_id": line_id, "qty_received": 40}])
    conn.close()
    assert stock_at(path, "B-01-1") == 0
    assert query(path, "SELECT status FROM site_transfers") == [("dispatched",)]


def test_close_site_refused_while_transfer_open(tmp_path: Path) -> None:
    path, _reference, _line_id = sites_db(tmp_path, dispatched=True)
    conn = db_module.connect(path)
    sites.assign_chamber(conn, "FZ-S", None)
    with pytest.raises(StateError):
        sites.set_site_status(conn, "SOUTH", "closed")
    conn.close()


def test_damaged_arrival_without_quarantine_is_disposed_not_stocked(tmp_path: Path) -> None:
    path, reference, line_id = sites_db(tmp_path, dispatched=True)
    conn = db_module.connect(path)
    result = sites_transfers.arrive_transfer(
        conn,
        reference,
        [{"line_id": line_id, "qty_received": 35, "qty_damaged": 5}],
        damage_reason="crushed cases",
    )
    conn.close()
    assert result["status"] == "received"
    assert stock_at(path, "B-01-1") == 35
    assert stock_at(path, "Q-01") == 0
    assert query(path, "SELECT qty_units, disposition FROM damage_events") == [(5, "dispose")]


# -- quality -------------------------------------------------------------------


def quality_db(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    seed_chamber(conn, "FZ-01")
    quality.create_checklist(
        conn,
        code="DAILY-PROBE",
        name="Daily probe checks",
        items=[
            {
                "prompt": "Freezer air temperature",
                "check_type": "numeric",
                "min_milli": -25_000,
                "max_milli": -18_000,
                "unit": "C",
                "severity_on_fail": "critical",
            },
            {"prompt": "Door seal intact", "severity_on_fail": "major"},
        ],
        actor="sam",
    )
    conn.close()
    return path


def scheduled_inspection(path: Path) -> int:
    conn = db_module.connect(path)
    inspection = quality.schedule_inspection(
        conn,
        checklist_code="DAILY-PROBE",
        scheduled_for="2026-12-26",
        chamber_code="FZ-01",
        assigned_to="sam",
        actor="sam",
    )
    conn.close()
    return int(inspection["id"])


def test_concurrent_complete_inspection_raises_ncrs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = quality_db(tmp_path)
    inspection_id = scheduled_inspection(path)
    conn = db_module.connect(path)
    quality_actions.record_result(
        conn, inspection_id, item_position=1, measured_milli=-10_000, actor="sam"
    )
    quality_actions.record_result(conn, inspection_id, item_position=2, outcome="pass", actor="sam")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: quality_actions.complete_inspection(conn, inspection_id, actor="sam"),
            lambda conn: quality_actions.complete_inspection(conn, inspection_id, actor="sam"),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT COUNT(*) FROM quality_nonconformances") == [(1,)]
    assert query(path, "SELECT status, result FROM quality_inspections") == [("completed", "fail")]


def test_self_verification_bypass_by_case_and_spacing_refused(tmp_path: Path) -> None:
    path = quality_db(tmp_path)
    conn = db_module.connect(path)
    ncr = quality_actions.raise_nonconformance(
        conn, title="Warm chamber", severity="major", actor="sam"
    )
    action = quality_actions.add_corrective_action(
        conn, int(ncr["id"]), title="Fix door seal", owner="sam", due_date="2027-01-05", actor="sam"
    )
    quality_actions.complete_corrective_action(
        conn, int(action["id"]), note="seal replaced", actor="Sam Smith"
    )
    for verifier in ("sam smith", " SAM  SMITH ", "Sam Smith"):
        with pytest.raises(ValidationError):
            quality_actions.verify_corrective_action(
                conn, int(action["id"]), note="looks good", actor=verifier
            )
    verified = quality_actions.verify_corrective_action(
        conn, int(action["id"]), note="checked", actor="lee"
    )
    conn.close()
    assert verified["status"] == "closed"


def test_verify_racing_reject_one_winner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = quality_db(tmp_path)
    conn = db_module.connect(path)
    ncr = quality_actions.raise_nonconformance(
        conn, title="Warm chamber", severity="major", actor="sam"
    )
    action = quality_actions.add_corrective_action(
        conn, int(ncr["id"]), title="Fix door seal", owner="sam", due_date="2027-01-05", actor="sam"
    )
    action_id = int(action["id"])
    quality_actions.complete_corrective_action(conn, action_id, note="done", actor="sam")
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: quality_actions.verify_corrective_action(
                conn, action_id, note="checked", actor="lee"
            ),
            lambda conn: quality_actions.reject_corrective_action(
                conn, action_id, note="not fixed", actor="lee"
            ),
        ],
    )
    assert_one_winner(outcomes, StateError)
    assert query(path, "SELECT status FROM quality_corrective_actions")[0][0] in (
        "closed",
        "in_progress",
    )


def test_add_checklist_item_refused_while_inspection_open(tmp_path: Path) -> None:
    # A template edit must not retroactively change what a scheduled
    # inspection has to evidence.
    path = quality_db(tmp_path)
    inspection_id = scheduled_inspection(path)
    conn = db_module.connect(path)
    with pytest.raises(StateError):
        quality.add_checklist_item(
            conn,
            "DAILY-PROBE",
            prompt="New required check",
            severity_on_fail="major",
            actor="sam",
        )
    quality_actions.cancel_inspection(conn, inspection_id, actor="sam")
    updated = quality.add_checklist_item(
        conn, "DAILY-PROBE", prompt="New required check", severity_on_fail="major", actor="sam"
    )
    conn.close()
    assert len(updated["items"]) == 3


def test_close_ncr_racing_add_action_never_closes_over_open_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = quality_db(tmp_path)
    conn = db_module.connect(path)
    ncr = quality_actions.raise_nonconformance(
        conn, title="Warm chamber", severity="major", actor="sam"
    )
    ncr_id = int(ncr["id"])
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: quality_actions.close_nonconformance(
                conn, ncr_id, note="sorted", actor="lee"
            ),
            lambda conn: quality_actions.add_corrective_action(
                conn,
                ncr_id,
                title="Fix door seal",
                owner="sam",
                due_date="2027-01-05",
                actor="sam",
            ),
        ],
    )
    assert_one_winner(outcomes, StateError)
    status = query(path, "SELECT status FROM quality_nonconformances")[0][0]
    open_actions = query(
        path,
        "SELECT COUNT(*) FROM quality_corrective_actions "
        "WHERE status IN ('open', 'in_progress', 'awaiting_verification')",
    )[0][0]
    assert not (status == "closed" and open_actions > 0), outcomes


def test_transfer_destination_capacity_is_cumulative_across_lines(tmp_path: Path) -> None:
    # Two 40-unit lines into one capacity-50 destination: each line
    # fits alone, together they overfill. Creation must refuse.
    path, _reference, _line_id = sites_db(tmp_path)
    conn = db_module.connect(path)
    product_id = int(conn.execute("SELECT id FROM products").fetchone()[0])
    source_id = int(conn.execute("SELECT id FROM locations WHERE code = 'A-01-1'").fetchone()[0])
    lot2 = seed_lot(conn, product_id, "LOT-2", expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot2, location_id=source_id, qty=60)
    lines = [
        {
            "customer_code": "ACME",
            "sku": "SKU-1",
            "lot_code": lot_code,
            "from_location_code": "A-01-1",
            "to_location_code": "B-01-1",
            "qty": 40,
        }
        for lot_code in ("LOT-1", "LOT-2")
    ]
    with pytest.raises(CapacityError):
        sites_transfers.create_transfer(
            conn, from_site_code="NORTH", to_site_code="SOUTH", lines=lines
        )
    conn.close()


def test_arrival_capacity_is_cumulative_across_lines(tmp_path: Path) -> None:
    path, _reference, _line_id = sites_db(tmp_path)
    conn = db_module.connect(path)
    product_id = int(conn.execute("SELECT id FROM products").fetchone()[0])
    source_id = int(conn.execute("SELECT id FROM locations WHERE code = 'A-01-1'").fetchone()[0])
    destination_id = int(
        conn.execute("SELECT id FROM locations WHERE code = 'B-01-1'").fetchone()[0]
    )
    lot2 = seed_lot(conn, product_id, "LOT-2", expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot2, location_id=source_id, qty=60)
    transfer = sites_transfers.create_transfer(
        conn,
        from_site_code="NORTH",
        to_site_code="SOUTH",
        lines=[
            {
                "customer_code": "ACME",
                "sku": "SKU-1",
                "lot_code": lot_code,
                "from_location_code": "A-01-1",
                "to_location_code": "B-01-1",
                "qty": 25,
            }
            for lot_code in ("LOT-1", "LOT-2")
        ],
    )
    reference = str(transfer["reference"])
    sites_transfers.dispatch_transfer(conn, reference)
    # Destination fills with other stock while the truck is out:
    # 20 stored + 25 + 25 arriving exceeds capacity 50, though each
    # line alone would fit.
    lot3 = seed_lot(conn, product_id, "LOT-3", expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot3, location_id=destination_id, qty=20)
    arrivals = [{"line_id": int(line["id"]), "qty_received": 25} for line in transfer["lines"]]
    with pytest.raises(CapacityError):
        sites_transfers.arrive_transfer(conn, reference, arrivals)
    conn.close()
    assert stock_at(path, "B-01-1") == 20


def test_quarantine_code_validated_even_without_damage(tmp_path: Path) -> None:
    path, reference, line_id = sites_db(tmp_path, dispatched=True)
    conn = db_module.connect(path)
    with pytest.raises(FrostlineError):
        sites_transfers.arrive_transfer(
            conn,
            reference,
            [
                {
                    "line_id": line_id,
                    "qty_received": 40,
                    "quarantine_location_code": "NOPE-404",
                }
            ],
        )
    conn.close()
    assert stock_at(path, "B-01-1") == 0


def test_lot_condemned_in_transit_refuses_arrival(tmp_path: Path) -> None:
    path, reference, line_id = sites_db(tmp_path, dispatched=True)
    conn = db_module.connect(path)
    conn.execute("UPDATE lots SET status = 'quarantine' WHERE lot_code = 'LOT-1'")
    conn.commit()
    with pytest.raises(StateError):
        sites_transfers.arrive_transfer(conn, reference, [{"line_id": line_id, "qty_received": 40}])
    conn.close()
    assert stock_at(path, "B-01-1") == 0


def test_numeric_check_needs_a_measurement_not_just_pass(tmp_path: Path) -> None:
    path = quality_db(tmp_path)
    inspection_id = scheduled_inspection(path)
    conn = db_module.connect(path)
    with pytest.raises(ValidationError):
        quality_actions.record_result(
            conn, inspection_id, item_position=1, outcome="pass", actor="sam"
        )
    recorded = quality_actions.record_result(
        conn, inspection_id, item_position=1, measured_milli=-20_000, actor="sam"
    )
    conn.close()
    assert recorded["status"] == "in_progress"
