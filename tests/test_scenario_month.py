"""Month-end scenario: every module against one file database.

One operating cycle across two sites and two customers — receiving,
an excursion, an inter-site transfer, FEFO fulfilment, a cycle count,
damage, a quality inspection with a corrective action, maintenance,
the billing run, a credit note, statements, a snapshot round-trip,
and backup/restore. The assertions are the cross-module invariants:
the movement ledger reconciles after every phase, FEFO drains the
short-dated lot first, and the money is exact to the cent because
end-of-day stored units are known by construction.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

from frostline import (
    backup,
    billing,
    billing_extras,
    billing_extras_apply,
    billing_extras_runs,
    billing_extras_statements,
    catalog,
    chambers,
    chambers_monitoring,
    counts,
    counts_damage,
    interchange,
    inventory,
    locations,
    maintenance,
    maintenance_work,
    orders,
    orders_fulfilment,
    quality,
    quality_actions,
    receiving,
    reports,
    sites,
    sites_transfers,
)
from frostline import db as db_module
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import format_date, today_utc

TODAY = format_date(today_utc())
YESTERDAY = format_date(today_utc() - timedelta(days=1))


def build_sites(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Europe/Berlin")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Africa/Cairo")
    for code, site in (("FZ-N", "NORTH"), ("FZ-S", "SOUTH")):
        chambers.create_chamber(
            conn,
            code=code,
            name=f"Freezer {code}",
            kind="freezer",
            temp_min_milli=-25_000,
            temp_max_milli=-18_000,
            target_milli=-21_000,
        )
        sites.assign_chamber(conn, code, site)
    locations.create_location(conn, chamber_code="FZ-N", code="A-01-1", capacity_units=500)
    locations.create_location(conn, chamber_code="FZ-N", code="A-01-2", capacity_units=500)
    locations.create_location(
        conn, chamber_code="FZ-N", code="Q-N", kind="quarantine", capacity_units=100
    )
    locations.create_location(conn, chamber_code="FZ-S", code="B-01-1", capacity_units=500)
    locations.create_location(
        conn, chamber_code="FZ-S", code="Q-S", kind="quarantine", capacity_units=100
    )
    chambers.add_sensor(conn, chamber_code="FZ-N", code="FZ-N-S1", actor="sam")
    catalog.create_customer(
        conn, code="ACME", name="Acme Foods", email="ops@acme.example", billing_terms_days=30
    )
    catalog.create_customer(
        conn, code="BETA", name="Beta Frozen", email="ops@beta.example", billing_terms_days=30
    )
    catalog.create_product(
        conn,
        customer_code="ACME",
        sku="PEAS-1KG",
        name="Frozen peas 1kg",
        temp_class="frozen",
        allowed_chamber_kinds=("freezer",),
    )
    catalog.create_product(
        conn,
        customer_code="BETA",
        sku="CORN-1KG",
        name="Frozen corn 1kg",
        temp_class="frozen",
        allowed_chamber_kinds=("freezer",),
    )
    for customer in ("ACME", "BETA"):
        billing.create_rate_card(
            conn,
            name=f"{customer} standard",
            effective_from=TODAY,
            customer_code=customer,
            storage_cents_per_unit_day=10,
            receiving_cents_per_unit=50,
            picking_cents_per_unit=30,
            shipping_cents_per_order=500,
            tax_rate_bps=1000,
        )


def receive_stock(conn: sqlite3.Connection) -> None:
    """ACME: 100 peas in two lots at NORTH. BETA: 50 corn at SOUTH."""
    today = today_utc()
    receiving.create_receipt(
        conn,
        reference="RCV-ACME",
        customer_code="ACME",
        lines=(
            ReceiptLineInput(
                sku="PEAS-1KG",
                lot_code="LOT-LATE",
                expected_qty=60,
                expiry_date=format_date(today + timedelta(days=300)),
            ),
            ReceiptLineInput(
                sku="PEAS-1KG",
                lot_code="LOT-EARLY",
                expected_qty=40,
                expiry_date=format_date(today + timedelta(days=30)),
            ),
        ),
    )
    receiving.arrive_receipt(conn, reference="RCV-ACME", dock_door="D3")
    receiving.start_receiving(conn, reference="RCV-ACME")
    lines = {
        line["lot_code"]: line
        for line in receiving.get_receipt(conn, reference="RCV-ACME")["lines"]
    }
    receiving.receive_line(
        conn, reference="RCV-ACME", line_id=lines["LOT-LATE"]["id"], qty=60, location_code="A-01-1"
    )
    receiving.receive_line(
        conn, reference="RCV-ACME", line_id=lines["LOT-EARLY"]["id"], qty=40, location_code="A-01-2"
    )
    assert receiving.complete_receipt(conn, reference="RCV-ACME")["status"] == "completed"

    receiving.create_receipt(
        conn,
        reference="RCV-BETA",
        customer_code="BETA",
        lines=(
            ReceiptLineInput(
                sku="CORN-1KG",
                lot_code="LOT-CORN",
                expected_qty=50,
                expiry_date=format_date(today + timedelta(days=200)),
            ),
        ),
    )
    receiving.arrive_receipt(conn, reference="RCV-BETA", dock_door="D1")
    receiving.start_receiving(conn, reference="RCV-BETA")
    line = receiving.get_receipt(conn, reference="RCV-BETA")["lines"][0]
    receiving.receive_line(
        conn, reference="RCV-BETA", line_id=line["id"], qty=50, location_code="B-01-1"
    )
    assert receiving.complete_receipt(conn, reference="RCV-BETA")["status"] == "completed"


def run_excursion(conn: sqlite3.Connection) -> None:
    """Yesterday the north freezer warmed to -10C, then recovered."""
    opened = chambers_monitoring.record_reading(
        conn, sensor_code="FZ-N-S1", temp_milli=-10_000, recorded_at=f"{YESTERDAY}T02:00:00Z"
    )
    excursion_id = int(opened["excursion_id"])
    chambers_monitoring.acknowledge_excursion(conn, excursion_id, actor="lee")
    chambers_monitoring.record_reading(
        conn, sensor_code="FZ-N-S1", temp_milli=-20_000, recorded_at=f"{YESTERDAY}T05:00:00Z"
    )
    resolved = chambers_monitoring.resolve_excursion(
        conn, excursion_id, note="compressor restarted", actor="lee"
    )
    assert resolved["status"] == "resolved"
    assert reports.dashboard(conn)["open_excursions"] == 0


def run_transfer(conn: sqlite3.Connection) -> None:
    """20 late-lot peas NORTH -> SOUTH; 18 land, 2 arrive damaged."""
    transfer = sites_transfers.create_transfer(
        conn,
        from_site_code="NORTH",
        to_site_code="SOUTH",
        lines=[
            {
                "customer_code": "ACME",
                "sku": "PEAS-1KG",
                "lot_code": "LOT-LATE",
                "from_location_code": "A-01-1",
                "to_location_code": "B-01-1",
                "qty": 20,
            }
        ],
    )
    dispatched = sites_transfers.dispatch_transfer(conn, transfer["reference"])
    assert dispatched["total_in_transit_units"] == 20
    assert inventory.verify_inventory(conn)["ok"]
    arrived = sites_transfers.arrive_transfer(
        conn,
        transfer["reference"],
        [
            {
                "line_id": dispatched["lines"][0]["id"],
                "qty_received": 18,
                "qty_damaged": 2,
                "quarantine_location_code": "Q-S",
            }
        ],
        damage_reason="crushed corner",
    )
    assert arrived["status"] == "received"
    assert arrived["total_short_units"] == 0


def run_order_count_damage(conn: sqlite3.Connection) -> None:
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 45)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocations = [a for line in confirmed["lines"] for a in line["allocations"]]
    by_lot: dict[str, int] = {}
    for alloc in allocations:
        by_lot[alloc["lot_code"]] = by_lot.get(alloc["lot_code"], 0) + alloc["qty_units"]
    # FEFO drains the short-dated lot before touching the late lot,
    # and quarantined damaged units are never promised.
    assert by_lot == {"LOT-EARLY": 40, "LOT-LATE": 5}
    for alloc in allocations:
        orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=alloc["id"])
    orders_fulfilment.pack_order(conn, "ORD-1")
    shipped = orders_fulfilment.ship_order(conn, "ORD-1", carrier="ColdHaul", tracking="CH-9")
    assert shipped["status"] == "shipped"

    # Count the south location: corn is 2 short, peas exact.
    started = counts.start_count(conn, location_code="B-01-1", counted_by="sam")
    counts.record_count_line(
        conn, started["id"], lot_reference="BETA:CORN-1KG:LOT-CORN", counted_qty=48
    )
    counts.record_count_line(
        conn, started["id"], lot_reference="ACME:PEAS-1KG:LOT-LATE", counted_qty=18
    )
    assert counts.complete_count(conn, started["id"])["status"] == "completed"

    event = counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS-1KG:LOT-LATE",
        location_code="A-01-1",
        qty=3,
        reason="torn bags",
    )
    assert event["quarantine_location_code"] == "Q-N"


def run_quality_and_maintenance(conn: sqlite3.Connection) -> None:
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
    inspection = quality.schedule_inspection(
        conn,
        checklist_code="DAILY-PROBE",
        scheduled_for=TODAY,
        chamber_code="FZ-N",
        assigned_to="sam",
        actor="sam",
    )
    quality_actions.record_result(
        conn, inspection["id"], item_position=1, measured_milli=-10_000, actor="sam"
    )
    quality_actions.record_result(conn, inspection["id"], item_position=2, outcome="pass")
    completed = quality_actions.complete_inspection(conn, inspection["id"], actor="sam")
    assert completed["result"] == "fail"
    assert len(completed["raised_ncr_ids"]) == 1
    ncr_id = completed["raised_ncr_ids"][0]
    quality_actions.contain_nonconformance(conn, ncr_id, note="stock verified", actor="sam")
    action = quality_actions.add_corrective_action(
        conn, ncr_id, title="Service compressor", owner="sam", due_date=TODAY
    )
    quality_actions.start_corrective_action(conn, action["id"], actor="sam")
    quality_actions.complete_corrective_action(
        conn, action["id"], note="compressor serviced", actor="sam"
    )
    verified = quality_actions.verify_corrective_action(
        conn, action["id"], note="holding -21C", actor="qa"
    )
    assert verified["status"] == "closed"
    assert quality_actions.close_nonconformance(conn, ncr_id, note="verified")["status"] == "closed"

    maintenance.create_equipment(
        conn,
        code="COMP-N",
        name="North compressor",
        kind="compressor",
        chamber_code="FZ-N",
        site_code="NORTH",
    )
    maintenance.create_plan(
        conn,
        code="COMP-Q",
        equipment_code="COMP-N",
        title="Quarterly service",
        interval_days=90,
        last_done_on=YESTERDAY,
    )
    work = maintenance_work.create_work_order(
        conn,
        title="Compressor service",
        equipment_code="COMP-N",
        plan_code="COMP-Q",
        priority="high",
        assignee="sam",
    )
    done = maintenance_work.complete_work_order(
        conn,
        work["number"],
        cost_cents=45_000,
        downtime_minutes=180,
        resolution_note="replaced fan motor",
        complete_plan_too=True,
        actor="sam",
    )
    assert done["status"] == "done"
    downtime = maintenance_work.log_downtime(
        conn,
        reason="compressor fault",
        equipment_code="COMP-N",
        started_at=f"{YESTERDAY}T02:00:00Z",
        ended_at=f"{YESTERDAY}T05:00:00Z",
    )
    assert downtime["minutes"] == 180
    calibration = maintenance.record_calibration(
        conn,
        "FZ-N-S1",
        calibrated_at=f"{TODAY}T00:00:00Z",
        interval_days=180,
        certificate_ref="CERT-1",
        actor="qa",
    )
    assert calibration["certificate_ref"] == "CERT-1"


def run_billing_close(conn: sqlite3.Connection) -> None:
    run = billing_extras_runs.billing_run(conn, period_start=TODAY, period_end=TODAY, issue=True)
    outcomes = {o["customer_code"]: o for o in run["outcomes"]}
    assert outcomes["ACME"]["outcome"] == "generated"
    assert outcomes["BETA"]["outcome"] == "generated"
    # ACME: storage 55x10 + receiving 100x50 + picking 45x30 +
    # shipping 500 = 7400, tax 10% = 740.
    assert outcomes["ACME"]["total_cents"] == 8140
    # BETA: storage 48x10 + receiving 50x50 = 2980, tax 298.
    assert outcomes["BETA"]["total_cents"] == 3278
    assert run["generated_total_cents"] == 8140 + 3278

    acme_invoice = outcomes["ACME"]["invoice_number"]
    note = billing_extras.issue_credit_note(
        conn, acme_invoice, reason="excursion goodwill", amount_cents=1000, actor="qa"
    )
    applied = billing_extras_apply.apply_credit(conn, note["number"], acme_invoice)
    assert applied["status"] == "applied"
    position = billing_extras_apply.customer_position(conn, "ACME")
    assert position["net_owed_cents"] == 8140 - 1000
    statement = billing_extras_statements.customer_statement(
        conn, "ACME", period_start=TODAY, period_end=TODAY
    )
    assert statement["opening_balance_cents"] == 0
    assert statement["invoiced_cents"] == 8140
    assert statement["closing_balance_cents"] == 7140
    assert statement["net_owed_cents"] == 7140


def run_snapshot_roundtrip(conn: sqlite3.Connection) -> None:
    """Snapshot round-trip into a fresh database preserves stock."""
    snapshot = interchange.export_snapshot(conn)
    fresh = db_module.connect(":memory:")
    try:
        interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert inventory.verify_inventory(fresh)["ok"]
        assert reports.dashboard(fresh)["units_on_hand"] == 103
        again = interchange.export_snapshot(fresh)
        for entity, rows in snapshot.items():
            if entity != "exported_at":
                assert again[entity] == rows, entity
    finally:
        fresh.close()


def test_month_end_close(tmp_path: Path) -> None:
    conn = db_module.connect(tmp_path / "month.db")
    try:
        build_sites(conn)
        receive_stock(conn)
        assert inventory.verify_inventory(conn)["ok"]
        run_excursion(conn)
        run_transfer(conn)
        run_order_count_damage(conn)
        verification = inventory.verify_inventory(conn)
        assert verification["ok"], verification["drifted"]
        run_quality_and_maintenance(conn)
        assert inventory.verify_inventory(conn)["ok"]

        # End-of-day units by construction: ACME 100 received - 45
        # shipped = 55 (damaged/quarantined units are still stored);
        # BETA 50 received - 2 count shortage = 48.
        dashboard = reports.dashboard(conn)
        assert dashboard["units_on_hand"] == 103
        assert dashboard["units_reserved"] == 0

        run_billing_close(conn)
        run_snapshot_roundtrip(conn)

        manifest = backup.create_backup(conn, directory=tmp_path / "backups", label="month-end")
        assert manifest["table_counts"]["customers"] == 2
        assert manifest["table_counts"]["invoices"] == 2
    finally:
        conn.close()

    restored = tmp_path / "restored.db"
    result = backup.restore_backup(manifest["path"], restored, actor="sam")
    assert result["safety_copy"] == "" or Path(result["safety_copy"]).exists()
    check = db_module.connect(restored)
    try:
        assert inventory.verify_inventory(check)["ok"]
        assert reports.dashboard(check)["units_on_hand"] == 103
        position = billing_extras_apply.customer_position(check, "ACME")
        assert position["net_owed_cents"] == 7140
        actions = {str(row[0]) for row in check.execute("SELECT DISTINCT action FROM audit_log")}
        # Every module left an audit trail in the restored database.
        for prefix in ("chamber.", "receipt.", "order.", "invoice.", "backup."):
            assert any(action.startswith(prefix) for action in actions), prefix
    finally:
        check.close()


def test_month_end_rerun_is_idempotent_for_billing(tmp_path: Path) -> None:
    """A second billing run for the same period overlaps, never doubles."""
    conn = db_module.connect(tmp_path / "month.db")
    try:
        build_sites(conn)
        receive_stock(conn)
        first = billing_extras_runs.billing_run(
            conn, period_start=TODAY, period_end=TODAY, issue=True
        )
        assert first["generated_total_cents"] > 0
        second = billing_extras_runs.billing_run(
            conn, period_start=TODAY, period_end=TODAY, issue=True
        )
        assert second["generated_total_cents"] == 0
        assert {o["outcome"] for o in second["outcomes"]} == {"skipped_overlap"}
        assert inventory.verify_inventory(conn)["ok"]
    finally:
        conn.close()
