"""Boundary and seeded-invariant tests for insurance claims and waves.

The service suites sample the happy paths; these pin the exact edges:
deductible and limit equality, aggregate-limit exhaustion across
claims, partial payout sums settling to the cent, basis-point
flooring, wave release retry after a shortfall, short-pick status
derivation, and aging bucket boundaries. Seeded runs replay an
independent model alongside the services and require agreement.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import claims, claims_reports, orders, orders_fulfilment, waves, waves_reports
from frostline.claims_schema import apply_claims_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.waves_schema import apply_waves_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

# ---------------------------------------------------------------- claims


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Claims schema plus one lot a claim line can link to."""
    apply_claims_schema(conn)
    customer = seed_customer(conn, "ACME")
    product = seed_product(conn, customer, "PEAS")
    seed_lot(conn, product, "LOT-9", status="damaged")
    yield conn


def lot_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT id FROM lots WHERE lot_code = 'LOT-9'").fetchone()[0])


def make_policy(
    conn: sqlite3.Connection,
    *,
    code: str = "EXC-2026",
    deductible_cents: int = 50_000,
    limit_cents: int = 1_000_000,
    valid_from: str = "2026-01-01",
    valid_to: str = "2026-12-31",
) -> None:
    claims.create_policy(
        conn,
        code=code,
        insurer="Northgate Insurance",
        coverage_kind="excursion",
        deductible_cents=deductible_cents,
        limit_cents=limit_cents,
        valid_from=valid_from,
        valid_to=valid_to,
    )


def claim_for(
    conn: sqlite3.Connection,
    claimed_cents: int,
    *,
    policy_code: str = "EXC-2026",
    submit: bool = True,
) -> str:
    """A claim whose single lot line declares exactly ``claimed_cents``."""
    number = claims.create_claim(
        conn,
        policy_code=policy_code,
        cause="excursion",
        incident_start_at="2026-12-20T02:00:00Z",
        incident_end_at="2026-12-20T09:30:00Z",
    )["number"]
    claims.add_line(conn, number, qty_units=1, unit_value_cents=claimed_cents, lot_id=lot_id(conn))
    if submit:
        claims.submit_claim(conn, number)
    return str(number)


@pytest.mark.parametrize(
    ("claimed", "expected_net", "expected_applied"),
    [
        (49_999, 0, 49_999),  # one cent under the deductible
        (50_000, 0, 50_000),  # exactly the deductible nets zero
        (50_001, 1, 50_000),  # one cent over nets one cent
        (1_000_000, 950_000, 50_000),  # claimed exactly at the limit
        (1_000_001, 950_000, 50_000),  # one cent over the limit is capped
        (2_000_000, 950_000, 50_000),  # cap applies before the deductible
    ],
)
def test_net_claimed_deductible_and_limit_equality(
    cconn: sqlite3.Connection, claimed: int, expected_net: int, expected_applied: int
) -> None:
    make_policy(cconn)
    claim = claims.get_claim(cconn, claim_for(cconn, claimed))
    assert claim["claimed_cents"] == claimed
    assert claim["deductible_applied_cents"] == expected_applied
    assert claim["net_claimed_cents"] == expected_net


def test_approve_one_cent_net_and_partial_edges(cconn: sqlite3.Connection) -> None:
    make_policy(cconn)
    number = claim_for(cconn, 50_001)  # net is a single cent
    claim = claims.approve_claim(cconn, number)
    assert claim["status"] == "approved"
    assert claim["approved_cents"] == 1
    claim = claims.record_payout(cconn, number, amount_cents=1, payout_date="2026-12-24")
    assert claim["status"] == "paid"
    assert claim["outstanding_cents"] == 0

    other = claim_for(cconn, 150_000)  # net 100_000
    with pytest.raises(ValidationError, match="exceeds the net claimed"):
        claims.approve_claim(cconn, other, approved_cents=100_001)
    claim = claims.approve_claim(cconn, other, approved_cents=99_999)
    assert claim["status"] == "partially_approved"  # one cent short is partial


def test_aggregate_limit_exhausts_exactly_across_claims(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=0, limit_cents=300_000)
    for _ in range(3):
        claims.approve_claim(cconn, claim_for(cconn, 100_000))
    utilization = claims_reports.policy_utilization(cconn)[0]
    assert utilization["approved_cents"] == 300_000
    assert utilization["remaining_limit_cents"] == 0
    assert utilization["utilization_bp"] == 10_000
    # The limit is exactly spent: even one more cent conflicts, and
    # the refused approval leaves the claim submitted, not approved.
    fourth = claim_for(cconn, 1)
    with pytest.raises(ConflictError, match="0 remaining"):
        claims.approve_claim(cconn, fourth, approved_cents=1)
    assert claims.get_claim(cconn, fourth)["status"] == "submitted"
    # Amending the limit to exactly what is held is fine; one cent
    # below what is held is not.
    claims.update_policy(cconn, "EXC-2026", limit_cents=300_000)
    with pytest.raises(ConflictError, match="below the"):
        claims.update_policy(cconn, "EXC-2026", limit_cents=299_999)


def test_paid_and_closed_claims_still_hold_the_limit(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=0, limit_cents=100_000)
    first = claim_for(cconn, 100_000)
    claims.approve_claim(cconn, first)
    claims.record_payout(cconn, first, amount_cents=100_000, payout_date="2026-12-24")
    claims.close_claim(cconn, first)
    # Settlement does not refund aggregate limit.
    second = claim_for(cconn, 1)
    with pytest.raises(ConflictError, match="aggregate limit"):
        claims.approve_claim(cconn, second, approved_cents=1)


def test_undecided_claims_do_not_hold_the_limit(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=0, limit_cents=100_000)
    first = claim_for(cconn, 100_000)
    second = claim_for(cconn, 100_000)
    claims.start_review(cconn, second)
    # Both net the whole limit, but only the first approval holds it.
    claims.approve_claim(cconn, first)
    with pytest.raises(ConflictError, match="aggregate limit"):
        claims.approve_claim(cconn, second)


def test_partial_payouts_settle_to_the_cent(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=0)
    number = claim_for(cconn, 100_001)
    claims.approve_claim(cconn, number)
    claim = claims.record_payout(cconn, number, amount_cents=1, payout_date="2026-12-21")
    assert claim["outstanding_cents"] == 100_000
    assert claim["status"] == "approved"
    claim = claims.record_payout(cconn, number, amount_cents=99_999, payout_date="2026-12-22")
    assert claim["outstanding_cents"] == 1
    # One cent over the remaining balance is refused and changes nothing.
    with pytest.raises(ValidationError, match="above the approved"):
        claims.record_payout(cconn, number, amount_cents=2, payout_date="2026-12-23")
    assert claims.get_claim(cconn, number)["payout_cents"] == 100_000
    claim = claims.record_payout(cconn, number, amount_cents=1, payout_date="2026-12-24")
    assert claim["status"] == "paid"
    assert claim["payout_cents"] == 100_001
    with pytest.raises(StateError):
        claims.record_payout(cconn, number, amount_cents=1, payout_date="2026-12-24")


@pytest.mark.parametrize("amount", [0, -1])
def test_payout_amount_must_be_positive(cconn: sqlite3.Connection, amount: int) -> None:
    make_policy(cconn, deductible_cents=0)
    number = claim_for(cconn, 100)
    claims.approve_claim(cconn, number)
    with pytest.raises(ValidationError):
        claims.record_payout(cconn, number, amount_cents=amount, payout_date="2026-12-24")
    assert claims.get_claim(cconn, number)["payout_cents"] == 0


@pytest.mark.parametrize(
    ("claimed", "payout", "expected_bp"),
    [
        (3, 1, 3333),  # 3333.33 floors
        (3, 2, 6666),  # 6666.66 floors, never rounds up
        (7, 1, 1428),
        (7, 6, 8571),
        (10_000, 9_999, 9_999),
        (10_000, 10_000, 10_000),
        (1, 1, 10_000),
    ],
)
def test_recovery_rate_bp_floors(
    cconn: sqlite3.Connection, claimed: int, payout: int, expected_bp: int
) -> None:
    make_policy(cconn, deductible_cents=0)
    number = claim_for(cconn, claimed)
    claims.approve_claim(cconn, number, approved_cents=payout)
    claim = claims.record_payout(cconn, number, amount_cents=payout, payout_date="2026-12-24")
    assert claim["recovery_rate_bp"] == expected_bp


def test_incident_window_policy_date_boundaries(cconn: sqlite3.Connection) -> None:
    # A fully past policy year, so the future-incident guard cannot
    # mask the validity-boundary behaviour under test.
    make_policy(cconn, valid_from="2025-01-01", valid_to="2025-12-31")

    def file(start: str, end: str) -> dict:
        return claims.create_claim(
            cconn,
            policy_code="EXC-2026",
            cause="excursion",
            incident_start_at=start,
            incident_end_at=end,
        )

    # The first and last instants of the validity dates are inside.
    file("2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z")
    file("2025-12-31T23:59:59Z", "2025-12-31T23:59:59Z")
    with pytest.raises(ValidationError, match="outside policy"):
        file("2024-12-31T23:59:59Z", "2025-01-01T01:00:00Z")
    with pytest.raises(ValidationError, match="outside policy"):
        file("2025-12-31T23:00:00Z", "2026-01-01T00:00:00Z")


def test_deductible_snapshot_survives_policy_amendment(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=50_000)
    filed = claim_for(cconn, 150_000)
    claims.update_policy(cconn, "EXC-2026", deductible_cents=90_000)
    # The filed claim keeps the deductible it was filed under...
    claim = claims.get_claim(cconn, filed)
    assert claim["deductible_cents"] == 50_000
    assert claim["net_claimed_cents"] == 100_000
    # ...while a claim filed after the amendment uses the new one.
    later = claims.get_claim(cconn, claim_for(cconn, 150_000))
    assert later["deductible_cents"] == 90_000
    assert later["net_claimed_cents"] == 60_000


def test_claim_numbers_are_sequential_and_distinct(cconn: sqlite3.Connection) -> None:
    make_policy(cconn)
    numbers = [claim_for(cconn, 100, submit=False) for _ in range(3)]
    suffixes = [int(number.rsplit("-", 1)[1]) for number in numbers]
    assert suffixes == [suffixes[0], suffixes[0] + 1, suffixes[0] + 2]
    assert len(set(numbers)) == 3


def test_reports_reconcile_across_statuses(cconn: sqlite3.Connection) -> None:
    make_policy(cconn, deductible_cents=10_000, limit_cents=1_000_000)
    paid = claim_for(cconn, 110_000)  # net 100_000
    claims.approve_claim(cconn, paid)
    claims.record_payout(cconn, paid, amount_cents=40_000, payout_date="2026-12-24")
    denied = claim_for(cconn, 60_000)
    claims.deny_claim(cconn, denied, reason="excluded cause")
    claim_for(cconn, 30_000)  # left submitted, net 20_000

    summary = claims_reports.recovery_summary(cconn)
    assert summary["claims"] == 3
    assert summary["open_claims"] == 2  # denied is not open
    assert summary["claimed_cents"] == 200_000  # denied still counts as claimed
    assert summary["net_claimed_cents"] == 120_000  # but not toward net
    assert summary["approved_cents"] == 100_000
    assert summary["payout_cents"] == 40_000
    assert summary["outstanding_cents"] == 60_000
    assert summary["recovery_rate_bp"] == 2000

    by_status = claims_reports.claims_by_status(cconn)
    assert sum(row["claims"] for row in by_status) == summary["claims"]
    assert sum(row["claimed_cents"] for row in by_status) == summary["claimed_cents"]
    assert sum(row["payout_cents"] for row in by_status) == summary["payout_cents"]


def test_seeded_claims_match_independent_model(cconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    make_policy(cconn, deductible_cents=7_500, limit_cents=400_000)
    held = 0
    for _ in range(12):
        claimed = rng.randrange(1, 120_000)
        net = max(0, min(claimed, 400_000) - 7_500)
        number = claim_for(cconn, claimed)
        if net == 0 or held >= 400_000:
            claims.deny_claim(cconn, number, reason="model: nothing approvable")
            continue
        approve = rng.randrange(1, min(net, 400_000 - held) + 1)
        claim = claims.approve_claim(cconn, number, approved_cents=approve)
        held += approve
        assert claim["net_claimed_cents"] == net
        assert claim["status"] == ("approved" if approve == net else "partially_approved")
        paid = 0
        while paid < approve:
            chunk = rng.randrange(1, approve - paid + 1)
            claim = claims.record_payout(
                cconn, number, amount_cents=chunk, payout_date="2026-12-24"
            )
            paid += chunk
            assert claim["payout_cents"] == paid
            assert claim["outstanding_cents"] == approve - paid
            assert claim["recovery_rate_bp"] == paid * 10_000 // claimed
        assert claim["status"] == "paid"
    utilization = claims_reports.policy_utilization(cconn)[0]
    assert utilization["approved_cents"] == held
    assert utilization["remaining_limit_cents"] == 400_000 - held


# ----------------------------------------------------------------- waves


@pytest.fixture()
def wh(conn: sqlite3.Connection) -> sqlite3.Connection:
    """One freezer location, one customer/product, 20 units of one lot."""
    apply_waves_schema(conn)
    chamber = seed_chamber(conn, "FZ-01")
    location = seed_location(conn, chamber, "FZ-A01-1", aisle="A", rack="01", level="1")
    customer = seed_customer(conn, "ACME")
    product = seed_product(conn, customer, "PEAS-1KG")
    lot = seed_lot(conn, product, "LOT-1", expiry_date="2027-06-15")
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=20)
    return conn


def make_order(conn: sqlite3.Connection, reference: str, qty: int) -> None:
    orders.create_order(conn, customer_code="ACME", reference=reference, lines=[("PEAS-1KG", qty)])


def member(wave: dict, reference: str) -> dict:
    return next(m for m in wave["orders"] if m["order_reference"] == reference)


def released_wave(conn: sqlite3.Connection, *order_qtys: tuple[str, int]) -> str:
    wave = waves.create_wave(conn)
    for reference, qty in order_qtys:
        make_order(conn, reference, qty)
        waves.add_order(conn, wave["number"], reference)
    waves.release_wave(conn, wave["number"])
    return str(wave["number"])


def pick_lines(conn: sqlite3.Connection, number: str) -> list[dict]:
    listing = waves.pick_list(conn, number)
    return [line for stop in listing["stops"] for line in stop["lines"]]


def test_release_retry_reserves_after_stock_arrives(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-BIG", 25), ("ORD-OK", 5))
    wave = waves.get_wave(wh, number)
    assert member(wave, "ORD-BIG")["status"] == "failed"
    # Five more units arrive; re-release retries only the failure.
    wh.execute("UPDATE stock SET qty_units = qty_units + 10")
    wh.commit()
    retried = waves.release_wave(wh, number)
    outcomes = {o["order"]: o["outcome"] for o in retried["release_outcomes"]}
    assert outcomes == {"ORD-BIG": "reserved", "ORD-OK": "already_reserved"}
    assert member(retried, "ORD-BIG")["status"] == "reserved"
    assert member(retried, "ORD-BIG")["failure_reason"] == ""
    reserved = wh.execute("SELECT COALESCE(SUM(reserved_units), 0) AS n FROM stock").fetchone()
    assert int(reserved["n"]) == 30  # 25 + 5, reserved exactly once each
    # A third release is a no-op for both members.
    again = waves.release_wave(wh, number)
    assert {o["outcome"] for o in again["release_outcomes"]} == {"already_reserved"}
    reserved = wh.execute("SELECT COALESCE(SUM(reserved_units), 0) AS n FROM stock").fetchone()
    assert int(reserved["n"]) == 30


def test_release_retry_still_short_keeps_failure_reason(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-BIG", 25))
    retried = waves.release_wave(wh, number)
    assert retried["release_outcomes"][0]["outcome"] == "failed"
    assert member(retried, "ORD-BIG")["status"] == "failed"
    assert member(retried, "ORD-BIG")["failure_reason"]
    assert orders.get_order(wh, "ORD-BIG")["status"] == "draft"


@pytest.mark.parametrize("qty", [0, -1, 5])
def test_pick_qty_boundaries_leave_state_unchanged(wh: sqlite3.Connection, qty: int) -> None:
    number = released_wave(wh, ("ORD-1", 4))
    line = pick_lines(wh, number)[0]
    with pytest.raises((ValidationError, StateError)):
        waves.pick(wh, number, allocation_id=line["allocation_id"], qty=qty)
    wave = waves.get_wave(wh, number)
    assert wave["status"] == "released"
    assert member(wave, "ORD-1")["qty_picked"] == 0
    assert member(wave, "ORD-1")["qty_reserved"] == 4


def test_short_pick_syncs_member_only_when_order_closes(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-1", 5), ("ORD-2", 2))
    lines = {line["order_reference"]: line for line in pick_lines(wh, number)}
    result = waves.short_pick(
        wh,
        number,
        allocation_id=lines["ORD-1"]["allocation_id"],
        picked_qty=3,
        reason="two cases crushed",
    )
    # Nothing remains reserved for ORD-1, but picked < ordered, so the
    # member is picking, not done, until the order itself closes short.
    assert member(result, "ORD-1")["status"] == "picking"
    assert member(result, "ORD-1")["qty_reserved"] == 0
    assert result["status"] == "picking"
    orders_fulfilment.pack_order(wh, "ORD-1", allow_short=True, note="crushed")
    waves.pick(wh, number, allocation_id=lines["ORD-2"]["allocation_id"])
    done = waves.get_wave(wh, number)
    assert done["status"] == "completed"
    assert member(done, "ORD-1")["status"] == "done"
    assert member(done, "ORD-2")["status"] == "done"


def test_short_pick_zero_then_pack_short_completes(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-1", 4))
    line = pick_lines(wh, number)[0]
    result = waves.short_pick(
        wh, number, allocation_id=line["allocation_id"], picked_qty=0, reason="slot empty"
    )
    assert member(result, "ORD-1")["qty_picked"] == 0
    assert member(result, "ORD-1")["status"] == "picking"
    orders_fulfilment.pack_order(wh, "ORD-1", allow_short=True, note="empty slot")
    assert waves.complete_wave(wh, number)["status"] == "completed"


def test_remove_reserved_member_keeps_reservation_and_frees_order(
    wh: sqlite3.Connection,
) -> None:
    number = released_wave(wh, ("ORD-1", 4), ("ORD-2", 2))
    waves.remove_order(wh, number, "ORD-1", reason="replan")
    order = orders.get_order(wh, "ORD-1")
    assert order["status"] == "confirmed"
    assert order["lines"][0]["qty_reserved"] == 4
    fresh = waves.create_wave(wh)
    waves.add_order(wh, fresh["number"], "ORD-1")
    # The original wave now completes on its remaining member alone.
    line = pick_lines(wh, number)[0]
    waves.pick(wh, number, allocation_id=line["allocation_id"])
    assert waves.get_wave(wh, number)["status"] == "completed"


def test_remove_member_with_picked_units_refused(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-1", 4))
    line = pick_lines(wh, number)[0]
    waves.pick(wh, number, allocation_id=line["allocation_id"], qty=1)
    with pytest.raises(StateError, match="picked"):
        waves.remove_order(wh, number, "ORD-1", reason="replan")


def test_progress_picked_pct_rounding(wh: sqlite3.Connection) -> None:
    number = released_wave(wh, ("ORD-1", 3))
    line = pick_lines(wh, number)[0]
    waves.pick(wh, number, allocation_id=line["allocation_id"], qty=1)
    entry = waves_reports.wave_progress(wh)["waves"][0]
    assert entry["qty_ordered"] == 3
    assert entry["qty_picked"] == 1
    assert entry["qty_reserved"] == 2
    assert entry["picked_pct"] == 33.3
    assert entry["orders_by_status"] == {"picking": 1}


def test_aging_bucket_boundaries(wh: sqlite3.Connection) -> None:
    wave = waves.create_wave(wh)
    references = []
    for index in range(8):
        reference = f"ORD-{index}"
        make_order(wh, reference, 1)
        waves.add_order(wh, wave["number"], reference)
        references.append(reference)
    # Ages at as_of: 0d (23h59m), exactly 1d, 3d, 4d, 7d, 8d, plus a
    # removed and a done member that must not be aged at all.
    added = {
        "ORD-0": "2027-01-07T08:01:00Z",
        "ORD-1": "2027-01-07T08:00:00Z",
        "ORD-2": "2027-01-05T08:00:00Z",
        "ORD-3": "2027-01-04T08:00:00Z",
        "ORD-4": "2027-01-01T08:00:00Z",
        "ORD-5": "2026-12-31T08:00:00Z",
        "ORD-6": "2026-12-20T08:00:00Z",
        "ORD-7": "2026-12-20T08:00:00Z",
    }
    for reference, stamp in added.items():
        wh.execute(
            "UPDATE wave_orders SET added_at = ? WHERE order_id = "
            "(SELECT id FROM orders WHERE reference = ?)",
            (stamp, reference),
        )
    wh.execute(
        "UPDATE wave_orders SET status = 'removed' WHERE order_id = "
        "(SELECT id FROM orders WHERE reference = 'ORD-6')"
    )
    wh.execute(
        "UPDATE wave_orders SET status = 'done' WHERE order_id = "
        "(SELECT id FROM orders WHERE reference = 'ORD-7')"
    )
    wh.commit()
    aging = waves_reports.order_aging(wh, as_of="2027-01-08T08:00:00Z")
    assert aging["buckets"] == {
        "under_1_day": 1,
        "days_1_3": 2,
        "days_4_7": 2,
        "over_7_days": 1,
    }
    ages = {o["order_reference"]: o["age_days"] for o in aging["orders"]}
    assert ages == {"ORD-0": 0, "ORD-1": 1, "ORD-2": 3, "ORD-3": 4, "ORD-4": 7, "ORD-5": 8}


def test_aging_as_of_before_added_clamps_to_zero(wh: sqlite3.Connection) -> None:
    wave = waves.create_wave(wh)
    make_order(wh, "ORD-1", 1)
    waves.add_order(wh, wave["number"], "ORD-1")
    wh.execute("UPDATE wave_orders SET added_at = '2027-02-01T08:00:00Z'")
    wh.commit()
    aging = waves_reports.order_aging(wh, as_of="2027-01-08T08:00:00Z")
    assert aging["orders"][0]["age_days"] == 0
    assert aging["buckets"]["under_1_day"] == 1


def test_seeded_wave_pick_invariant(wh: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    wh.execute("UPDATE stock SET qty_units = 200")
    wh.commit()
    order_qtys = [(f"ORD-{index}", rng.randrange(1, 15)) for index in range(6)]
    number = released_wave(wh, *order_qtys)
    expected_picked = {reference: 0 for reference, _ in order_qtys}
    # Pick random partial quantities until the wave completes; after
    # every pick, picked + reserved must still equal ordered per member.
    for _ in range(200):
        if waves.get_wave(wh, number)["status"] == "completed":
            break
        lines = pick_lines(wh, number)
        if not lines:
            break
        line = rng.choice(lines)
        qty = rng.randrange(1, int(line["qty_units"]) + 1)
        wave = waves.pick(wh, number, allocation_id=line["allocation_id"], qty=qty)
        expected_picked[str(line["order_reference"])] += qty
        for reference, ordered in order_qtys:
            entry = member(wave, reference)
            assert entry["qty_picked"] == expected_picked[reference]
            assert entry["qty_picked"] + entry["qty_reserved"] == ordered
    done = waves.get_wave(wh, number)
    assert done["status"] == "completed"
    assert done["qty_picked"] == sum(qty for _, qty in order_qtys)
