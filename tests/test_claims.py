"""Service tests for spoilage insurance policies, claims, and reports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import claims, claims_reports
from frostline.claims_schema import apply_claims_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

STAMP = "2026-12-20T10:00:00Z"


def seed_loss(conn: sqlite3.Connection, *, qty: int = 120) -> tuple[int, int]:
    """One lot and one damage event against it; returns (lot_id, event_id)."""
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ-1', 'Freezer 1', 'freezer', "
        "-25000, -18000, -22000, ?)",
        (STAMP,),
    )
    chamber_id = int(conn.execute("SELECT id FROM chambers").fetchone()[0])
    conn.execute(
        "INSERT INTO locations (chamber_id, code, kind, created_at) "
        "VALUES (?, 'FZ-1-Q', 'quarantine', ?)",
        (chamber_id, STAMP),
    )
    location_id = int(conn.execute("SELECT id FROM locations").fetchone()[0])
    conn.execute(
        "INSERT INTO customers (code, name, created_at) VALUES ('ACME', 'Acme', ?)",
        (STAMP,),
    )
    customer_id = int(conn.execute("SELECT id FROM customers").fetchone()[0])
    conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) "
        "VALUES (?, 'PEAS', 'Frozen peas', ?)",
        (customer_id, STAMP),
    )
    product_id = int(conn.execute("SELECT id FROM products").fetchone()[0])
    conn.execute(
        "INSERT INTO lots (product_id, lot_code, status, created_at) "
        "VALUES (?, 'LOT-9', 'damaged', ?)",
        (product_id, STAMP),
    )
    lot_id = int(conn.execute("SELECT id FROM lots").fetchone()[0])
    conn.execute(
        "INSERT INTO damage_events (lot_id, location_id, qty_units, reason, "
        "disposition, reported_at) VALUES (?, ?, ?, 'warmed above limit', "
        "'dispose', ?)",
        (lot_id, location_id, qty, STAMP),
    )
    event_id = int(conn.execute("SELECT id FROM damage_events").fetchone()[0])
    conn.commit()
    return lot_id, event_id


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_claims_schema(conn)
    claims.create_policy(
        conn,
        code="EXC-2026",
        insurer="Northgate Insurance",
        coverage_kind="excursion",
        deductible_cents=50_000,
        limit_cents=1_000_000,
        valid_from="2026-01-01",
        valid_to="2026-12-31",
    )
    yield conn


def open_claim(conn: sqlite3.Connection, **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "policy_code": "EXC-2026",
        "cause": "excursion",
        "incident_start_at": "2026-12-20T02:00:00Z",
        "incident_end_at": "2026-12-20T09:30:00Z",
    }
    defaults.update(kwargs)
    return claims.create_claim(conn, **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "insurance_claim_evidence",
        "insurance_claim_lines",
        "insurance_claims",
        "insurance_policies",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        claims_reports.list_policies(conn)
    apply_claims_schema(conn)
    apply_claims_schema(conn)  # idempotent
    assert claims_reports.list_policies(conn) == []
    conn.execute("DROP TABLE insurance_claims")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_claims_schema(conn)


def test_policy_validation_and_duplicates(cconn: sqlite3.Connection) -> None:
    policy = claims.get_policy(cconn, "exc-2026")
    assert policy["code"] == "EXC-2026"
    assert policy["expired"] is False
    with pytest.raises(ConflictError):
        claims.create_policy(
            cconn,
            code="EXC-2026",
            insurer="Other",
            coverage_kind="excursion",
            limit_cents=100,
            valid_from="2026-01-01",
            valid_to="2026-12-31",
        )
    with pytest.raises(ValidationError, match="deductible"):
        claims.create_policy(
            cconn,
            code="BAD-1",
            insurer="Other",
            coverage_kind="power",
            deductible_cents=200,
            limit_cents=100,
            valid_from="2026-01-01",
            valid_to="2026-12-31",
        )
    with pytest.raises(ValidationError, match="valid to"):
        claims.create_policy(
            cconn,
            code="BAD-2",
            insurer="Other",
            coverage_kind="power",
            limit_cents=100,
            valid_from="2026-12-31",
            valid_to="2026-01-01",
        )
    with pytest.raises(NotFoundError):
        claims.get_policy(cconn, "NOPE")


def test_claim_window_cause_and_cancelled_policy(cconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="outside policy"):
        open_claim(cconn, incident_start_at="2025-12-31T23:00:00Z")
    with pytest.raises(ValidationError, match="covers excursion"):
        open_claim(cconn, cause="power")
    with pytest.raises(ValidationError, match="before incident start"):
        open_claim(cconn, incident_end_at="2026-12-20T01:00:00Z")
    claim = open_claim(cconn)
    assert claim["number"].startswith("CLM-")
    assert claim["status"] == "draft"
    assert claim["deductible_cents"] == 50_000  # snapshotted from the policy
    assert claim["claimed_cents"] == 0
    assert claim["recovery_rate_bp"] is None
    claims.cancel_policy(cconn, "EXC-2026")
    with pytest.raises(StateError, match="cancelled"):
        open_claim(cconn)
    with pytest.raises(StateError, match="already cancelled"):
        claims.cancel_policy(cconn, "EXC-2026")
    with pytest.raises(StateError, match="cannot be amended"):
        claims.update_policy(cconn, "EXC-2026", limit_cents=2_000_000)


def test_full_lifecycle_deductible_payout_close(cconn: sqlite3.Connection) -> None:
    lot_id, event_id = seed_loss(cconn)
    claim = open_claim(cconn)
    number = claim["number"]
    claim = claims.add_line(
        cconn, number, qty_units=120, unit_value_cents=1850, damage_event_id=event_id
    )
    assert claim["claimed_cents"] == 222_000
    assert claim["lines"][0]["lot_id"] == lot_id  # derived from the event
    assert claim["lines"][0]["line_total_cents"] == 222_000
    assert claim["deductible_applied_cents"] == 50_000
    assert claim["net_claimed_cents"] == 172_000
    claim = claims.submit_claim(cconn, number)
    assert claim["status"] == "submitted"
    claim = claims.start_review(cconn, number)
    assert claim["status"] == "under_review"
    claim = claims.approve_claim(cconn, number)
    assert claim["status"] == "approved"
    assert claim["approved_cents"] == 172_000
    claim = claims.record_payout(
        cconn,
        number,
        amount_cents=100_000,
        payout_date="2026-12-22",
        reference="WIRE-1",
    )
    assert claim["status"] == "approved"  # not settled yet
    assert claim["outstanding_cents"] == 72_000
    claim = claims.record_payout(
        cconn,
        number,
        amount_cents=72_000,
        payout_date="2026-12-24",
        reference="WIRE-2",
    )
    assert claim["status"] == "paid"
    assert claim["recovery_rate_bp"] == 172_000 * 10000 // 222_000
    claim = claims.close_claim(cconn, number)
    assert claim["status"] == "closed"
    with pytest.raises(StateError):
        claims.record_payout(cconn, number, amount_cents=1)
    with pytest.raises(StateError):
        claims.add_evidence(cconn, number, kind="other", reference="late")


def test_partial_approval_and_overapproval_refused(cconn: sqlite3.Connection) -> None:
    _, event_id = seed_loss(cconn)
    number = open_claim(cconn)["number"]
    claims.add_line(cconn, number, qty_units=120, unit_value_cents=1850, damage_event_id=event_id)
    claims.submit_claim(cconn, number)
    with pytest.raises(ValidationError, match="exceeds the net claimed"):
        claims.approve_claim(cconn, number, approved_cents=172_001)
    claim = claims.approve_claim(cconn, number, approved_cents=100_000)
    assert claim["status"] == "partially_approved"
    with pytest.raises(ValidationError, match="above the approved"):
        claims.record_payout(cconn, number, amount_cents=100_001)
    with pytest.raises(StateError):
        claims.approve_claim(cconn, number)


def test_double_claimed_damage_event_and_denial_frees_it(
    cconn: sqlite3.Connection,
) -> None:
    _, event_id = seed_loss(cconn)
    first = open_claim(cconn)["number"]
    claims.add_line(cconn, first, qty_units=60, unit_value_cents=1850, damage_event_id=event_id)
    second = open_claim(cconn)["number"]
    with pytest.raises(ConflictError, match="already claimed"):
        claims.add_line(
            cconn, second, qty_units=60, unit_value_cents=1850, damage_event_id=event_id
        )
    claims.submit_claim(cconn, first)
    claims.deny_claim(cconn, first, reason="maintenance log incomplete")
    claim = claims.add_line(
        cconn, second, qty_units=120, unit_value_cents=1850, damage_event_id=event_id
    )
    assert claim["claimed_cents"] == 222_000
    with pytest.raises(StateError):
        claims.deny_claim(cconn, first, reason="again")


def test_line_guards(cconn: sqlite3.Connection) -> None:
    lot_id, event_id = seed_loss(cconn)
    number = open_claim(cconn)["number"]
    with pytest.raises(ValidationError, match="must link"):
        claims.add_line(cconn, number, qty_units=1, unit_value_cents=100)
    with pytest.raises(ValidationError, match="overstates the loss"):
        claims.add_line(
            cconn, number, qty_units=121, unit_value_cents=100, damage_event_id=event_id
        )
    with pytest.raises(ValidationError, match="belongs to lot"):
        claims.add_line(
            cconn,
            number,
            qty_units=1,
            unit_value_cents=100,
            damage_event_id=event_id,
            lot_id=lot_id + 99,
        )
    with pytest.raises(NotFoundError):
        claims.add_line(cconn, number, qty_units=1, unit_value_cents=100, damage_event_id=9999)
    claim = claims.add_line(cconn, number, qty_units=10, unit_value_cents=0, lot_id=lot_id)
    line_id = claim["lines"][0]["id"]
    with pytest.raises(ValidationError, match="declares no loss"):
        claims.submit_claim(cconn, number)
    claim = claims.remove_line(cconn, number, line_id)
    assert claim["lines"] == []
    with pytest.raises(NotFoundError):
        claims.remove_line(cconn, number, line_id)
    claims.add_line(cconn, number, qty_units=120, unit_value_cents=1850, damage_event_id=event_id)
    claims.submit_claim(cconn, number)
    with pytest.raises(StateError, match="draft"):
        claims.add_line(cconn, number, qty_units=1, unit_value_cents=100, lot_id=lot_id)


def test_aggregate_limit_across_claims(cconn: sqlite3.Connection) -> None:
    claims.update_policy(cconn, "EXC-2026", deductible_cents=0, limit_cents=300_000)
    _, event_id = seed_loss(cconn)
    first = open_claim(cconn)["number"]
    claims.add_line(cconn, first, qty_units=120, unit_value_cents=1850, damage_event_id=event_id)
    claims.submit_claim(cconn, first)
    claims.approve_claim(cconn, first)  # 222_000 of the 300_000 limit
    second = open_claim(cconn)["number"]
    claims.add_line(
        cconn,
        second,
        qty_units=120,
        unit_value_cents=1850,
        lot_id=claims.get_claim(cconn, first)["lines"][0]["lot_id"],
    )
    claims.submit_claim(cconn, second)
    with pytest.raises(ConflictError, match="aggregate limit"):
        claims.approve_claim(cconn, second)  # net 222_000, only 78_000 left
    claim = claims.approve_claim(cconn, second, approved_cents=78_000)
    assert claim["status"] == "partially_approved"
    with pytest.raises(ConflictError, match="below the"):
        claims.update_policy(cconn, "EXC-2026", limit_cents=299_999)


def test_deductible_swallows_small_claim(cconn: sqlite3.Connection) -> None:
    lot_id, _ = seed_loss(cconn)
    number = open_claim(cconn)["number"]
    claims.add_line(cconn, number, qty_units=10, unit_value_cents=1000, lot_id=lot_id)
    claim = claims.submit_claim(cconn, number)
    assert claim["net_claimed_cents"] == 0
    with pytest.raises(ValidationError, match="nets to zero"):
        claims.approve_claim(cconn, number)
    claim = claims.deny_claim(cconn, number, reason="below deductible")
    assert claim["status"] == "denied"
    assert claim["decision_note"] == "below deductible"


def test_evidence_citations(cconn: sqlite3.Connection) -> None:
    seed_loss(cconn)
    number = open_claim(cconn)["number"]
    claim = claims.add_evidence(cconn, number, kind="excursion", reference="7")
    assert claim["evidence"][0]["excursion_id"] is None  # cited as data
    with pytest.raises(ConflictError, match="already cited"):
        claims.add_evidence(cconn, number, kind="excursion", reference="7")
    with pytest.raises(NotFoundError):
        claims.add_evidence(cconn, number, kind="ncr", reference="NCR-2026-0001")


def test_reports(cconn: sqlite3.Connection) -> None:
    _, event_id = seed_loss(cconn)
    number = open_claim(cconn)["number"]
    claims.add_line(cconn, number, qty_units=120, unit_value_cents=1850, damage_event_id=event_id)
    claims.submit_claim(cconn, number)
    claims.approve_claim(cconn, number)
    claims.record_payout(cconn, number, amount_cents=172_000, payout_date="2026-12-24")
    by_status = {row["status"]: row for row in claims_reports.claims_by_status(cconn)}
    assert by_status["paid"]["claims"] == 1
    assert by_status["paid"]["claimed_cents"] == 222_000
    assert by_status["draft"]["claims"] == 0
    by_cause = {row["cause"]: row for row in claims_reports.claims_by_cause(cconn)}
    assert by_cause["excursion"]["payout_cents"] == 172_000
    assert by_cause["power"]["claims"] == 0
    summary = claims_reports.recovery_summary(cconn)
    assert summary["claimed_cents"] == 222_000
    assert summary["net_claimed_cents"] == 172_000
    assert summary["outstanding_cents"] == 0
    assert summary["recovery_rate_bp"] == 172_000 * 10000 // 222_000
    utilization = claims_reports.policy_utilization(cconn)
    assert utilization[0]["policy_code"] == "EXC-2026"
    assert utilization[0]["remaining_limit_cents"] == 1_000_000 - 172_000
    assert utilization[0]["utilization_bp"] == 172_000 * 10000 // 1_000_000
    listed = claims_reports.list_claims(cconn, status="paid", policy_code="EXC-2026")
    assert [row["number"] for row in listed] == [number]
    assert claims_reports.list_claims(cconn, status="draft") == []
