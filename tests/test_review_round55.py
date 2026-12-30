"""Review round 55: consolidated hold health/doctor checks.

Rounds 76-77 folded thirteen thin hold-health modules and seven
hold-doctor modules onto spec tables. These pins hold the
consolidation to the pre-merge surface: every register present
exactly once, names and docstrings preserved, SQL constants
resolving, degraded logic and stranded warnings intact, and
table-absence skipping so older databases still report.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from frostline import backup_doctor_holds, catalog, credithold
from frostline import backup_doctor_ops as doctor_ops
from frostline import observability_health_holds as health_holds

UTC = timezone.utc

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
TODAY = "2026-12-28"

# ops number, health check name, stranded key, health docstring,
# doctor docstring.
REGISTERS = [
    (
        26,
        "customer_credit_holds_alerts",
        "closed_customer_holds",
        "Hold coherence plus active holds left on closed customers.",
        "Customer credit hold findings.",
    ),
    (
        27,
        "location_quarantine_holds_alerts",
        "decommissioned_location_holds",
        "Hold coherence plus active holds left on decommissioned locations.",
        "Location quarantine hold findings.",
    ),
    (
        28,
        "supplier_quality_holds_alerts",
        "closed_supplier_holds",
        "Hold coherence plus active holds left on closed suppliers.",
        "Supplier quality hold findings.",
    ),
    (
        29,
        "chamber_access_holds_alerts",
        "decommissioned_chamber_holds",
        "Hold coherence plus active holds left on decommissioned chambers.",
        "Chamber access hold findings.",
    ),
    (
        30,
        "dock_door_holds_alerts",
        "retired_door_holds",
        "Hold coherence plus active holds left on retired doors.",
        "Dock door access hold findings.",
    ),
    (
        31,
        "sensor_holds_alerts",
        "retired_sensor_holds",
        "Hold coherence plus active holds left on retired sensors.",
        "Sensor hold findings.",
    ),
    (
        32,
        "customer_holds_alerts",
        "closed_customer_holds",
        "Hold coherence plus active holds left on closed customers.",
        "Customer hold findings.",
    ),
    (
        33,
        "location_holds_alerts",
        "decommissioned_location_holds",
        "Hold coherence plus active holds left on decommissioned locations.",
        "Location hold findings.",
    ),
    (
        34,
        "asset_holds_alerts",
        "disposed_asset_holds",
        "Hold coherence plus active holds left on disposed assets.",
        "Asset hold findings.",
    ),
    (
        35,
        "vehicle_holds_alerts",
        "retired_vehicle_holds",
        "Hold coherence plus active holds left on retired vehicles.",
        "Vehicle hold findings.",
    ),
    (
        36,
        "pallet_holds_alerts",
        "retired_type_holds",
        "Hold coherence plus active holds left on retired pallet types.",
        "Pallet hold findings.",
    ),
    (
        37,
        "container_holds_alerts",
        "retired_container_holds",
        "Hold coherence plus active holds left on retired containers.",
        "Container hold findings.",
    ),
    (
        38,
        "site_holds_alerts",
        "closed_site_holds",
        "Hold coherence plus active holds left on closed sites.",
        "Site hold findings.",
    ),
]


def _health_checks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for ops, *_rest in REGISTERS:
        checks = getattr(health_holds, f"ops{ops}_health_checks")
        found.extend(checks(conn, today=TODAY, moment=NOW))
    return found


def _doctor_findings(conn: sqlite3.Connection) -> list[tuple[str, str, str, int]]:
    found: list[tuple[str, str, str, int]] = []

    def add(severity: str, check: str, message: str, count: int) -> None:
        if count > 0:
            found.append((severity, check, message, count))

    for ops, *_rest in REGISTERS:
        findings = getattr(doctor_ops, f"ops{ops}_findings")
        findings(conn, add, moment=NOW)
    return found


def test_every_register_present_exactly_once(conn: sqlite3.Connection) -> None:
    checks = _health_checks(conn)
    assert [check["name"] for check in checks] == [row[1] for row in REGISTERS]
    for check, row in zip(checks, REGISTERS, strict=True):
        assert check["status"] == "ok"
        assert check["incoherent_holds"] == 0
        assert check[row[2]] == 0
        assert check["detail"].startswith("0 ")
        assert ", 0 active hold(s) sit on " in check["detail"]
    # A clean register reports no doctor findings at all.
    assert _doctor_findings(conn) == []


def test_names_docstrings_and_sql_constants() -> None:
    for ops, _name, _key, health_doc, doctor_doc in REGISTERS:
        checks = getattr(health_holds, f"ops{ops}_health_checks")
        assert checks.__name__ == f"ops{ops}_health_checks"
        assert checks.__qualname__ == f"ops{ops}_health_checks"
        assert checks.__doc__ == health_doc
        findings = getattr(doctor_ops, f"ops{ops}_findings")
        assert findings.__name__ == f"ops{ops}_findings"
        assert findings.__qualname__ == f"ops{ops}_findings"
        assert findings.__doc__ == doctor_doc
    sql_names = [name for name in dir(backup_doctor_holds) if name.endswith("_SQL")]
    # Seven consolidated registers, four shared counts each; the
    # remaining registers join the same table as they consolidate.
    assert len(sql_names) >= 28
    assert len(sql_names) % 4 == 0
    for name in sql_names:
        sql = getattr(backup_doctor_holds, name)
        assert isinstance(sql, str)
        assert sql.startswith("SELECT COUNT(*)")


def test_absent_hold_table_is_skipped(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE customer_credit_holds")
    conn.commit()
    checks = health_holds.ops26_health_checks(conn, today=TODAY, moment=NOW)
    assert checks == []
    assert _doctor_findings(conn) == []


def test_absent_register_table_skips_orphan_and_stranded(
    conn: sqlite3.Connection,
) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    credithold.place_hold(conn, "ACME", "Invoices overdue", actor="ops")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("DROP TABLE customers")
    conn.commit()
    # The hold table still judges its own shapes; only the
    # register-dependent counts are skipped, not crashed on.
    checks = health_holds.ops26_health_checks(conn, today=TODAY, moment=NOW)
    assert checks[0]["status"] == "ok"
    assert checks[0]["incoherent_holds"] == 0
    assert checks[0]["closed_customer_holds"] == 0
    assert _doctor_findings(conn) == []


def test_stranded_and_incoherent_degrade_and_warn(
    conn: sqlite3.Connection,
) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    credithold.place_hold(conn, "ACME", "Invoices overdue", actor="ops")
    conn.execute("UPDATE customers SET status = 'closed' WHERE code = 'ACME'")
    conn.commit()

    checks = health_holds.ops26_health_checks(conn, today=TODAY, moment=NOW)
    detail = "0 customer credit hold(s) disagree, 1 active hold(s) sit on closed customers"
    assert checks == [
        {
            "name": "customer_credit_holds_alerts",
            "status": "degraded",
            "detail": detail,
            "incoherent_holds": 0,
            "closed_customer_holds": 1,
        }
    ]
    assert _doctor_findings(conn) == [
        (
            "warning",
            "customer_credit_hold_closed_customer",
            "active customer credit holds on closed customers",
            1,
        )
    ]

    # A shape the service would never store is an error, and the
    # health verdict counts the same row as incoherent.
    conn.execute("UPDATE customer_credit_holds SET reason = 'Invoices  overdue'")
    conn.commit()
    checks = health_holds.ops26_health_checks(conn, today=TODAY, moment=NOW)
    assert checks[0]["status"] == "degraded"
    assert checks[0]["incoherent_holds"] == 1
    assert _doctor_findings(conn) == [
        (
            "error",
            "customer_credit_hold_incoherent",
            "customer credit holds whose reason, exposure, or stamps "
            "disagree, a second active hold on one customer, or an "
            "unknown customer",
            1,
        ),
        (
            "warning",
            "customer_credit_hold_closed_customer",
            "active customer credit holds on closed customers",
            1,
        ),
    ]
