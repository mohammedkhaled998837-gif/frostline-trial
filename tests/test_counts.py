"""Service tests for cycle counts."""

from __future__ import annotations

import sqlite3

import pytest

from counts_helpers import AS_OF, add_lot, lot_status, stock_qty, warehouse
from frostline import counts
from frostline.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = ["warehouse"]


# ---------------------------------------------------------------- counts


def test_start_count_snapshots_expected_quantities(warehouse: sqlite3.Connection) -> None:
    result = counts.start_count(warehouse, location_code="a-01-1", counted_by="sam")
    assert result["status"] == "open"
    assert result["location_code"] == "A-01-1"
    assert result["counted_by"] == "sam"
    expected = {line["lot_code"]: line["expected_qty"] for line in result["lines"]}
    assert expected == {"LOT-9": 40, "LOT-3": 25}
    assert result["summary"]["uncounted_lines"] == 2


def test_start_count_rejects_second_open_count(warehouse: sqlite3.Connection) -> None:
    counts.start_count(warehouse, location_code="A-01-1")
    with pytest.raises(ConflictError, match="already has open count"):
        counts.start_count(warehouse, location_code="A-01-1")


def test_start_count_rejects_decommissioned_and_unknown(
    warehouse: sqlite3.Connection,
) -> None:
    with pytest.raises(StateError, match="decommissioned"):
        counts.start_count(warehouse, location_code="OLD-01")
    with pytest.raises(NotFoundError):
        counts.start_count(warehouse, location_code="ZZ-99")


def test_blind_sheet_hides_expected_quantities(warehouse: sqlite3.Connection) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1")
    blind = counts.get_count(warehouse, started["id"], blind=True)
    assert blind["blind"] is True
    assert "summary" not in blind
    for line in blind["lines"]:
        assert "expected_qty" not in line
        assert "variance" not in line
        assert line["counted_qty"] is None


def test_complete_count_applies_variances_and_movements(
    warehouse: sqlite3.Connection,
) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1", actor="sam")
    counts.record_count_line(
        warehouse, started["id"], lot_reference="ACME:PEAS:LOT-9", counted_qty=38
    )
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-3", counted_qty=25)
    completed = counts.complete_count(warehouse, started["id"], actor="sam")
    assert completed["status"] == "completed"
    assert completed["completed_at"]
    assert completed["summary"]["exact_lines"] == 1
    assert completed["summary"]["net_variance_units"] == -2
    assert completed["summary"]["accuracy_pct"] == 50.0
    assert stock_qty(warehouse, 1, 1) == 38
    assert stock_qty(warehouse, 2, 1) == 25
    movements = warehouse.execute("SELECT * FROM movements WHERE kind = 'count'").fetchall()
    assert len(movements) == 1
    assert movements[0]["qty_units"] == -2
    assert movements[0]["reference"] == f"count:{started['id']}"
    audit = warehouse.execute(
        "SELECT action FROM audit_log WHERE entity = 'count' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "count.start",
        "count.record",
        "count.record",
        "count.complete",
    ]


def test_count_finds_unexpected_lot_and_missing_lot(
    warehouse: sqlite3.Connection,
) -> None:
    add_lot(warehouse, lot_id=3, product_id=1, lot_code="LOT-7")
    started = counts.start_count(warehouse, location_code="A-01-1")
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-7", counted_qty=6)
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=0)
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-3", counted_qty=25)
    completed = counts.complete_count(warehouse, started["id"])
    variances = {line["lot_code"]: line["variance"] for line in completed["lines"]}
    assert variances == {"LOT-7": 6, "LOT-9": -40, "LOT-3": 0}
    assert stock_qty(warehouse, 3, 1) == 6
    assert stock_qty(warehouse, 1, 1) == 0
    assert lot_status(warehouse, 1) == "depleted"


def test_complete_count_requires_all_lines_counted(
    warehouse: sqlite3.Connection,
) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1")
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=40)
    with pytest.raises(StateError, match="uncounted"):
        counts.complete_count(warehouse, started["id"])
    completed = counts.complete_count(warehouse, started["id"], allow_uncounted=True)
    assert completed["status"] == "completed"
    assert stock_qty(warehouse, 2, 1) == 25


def test_complete_count_rejects_variance_below_reserved(
    warehouse: sqlite3.Connection,
) -> None:
    warehouse.execute("UPDATE stock SET reserved_units = 35 WHERE lot_id = 1")
    warehouse.commit()
    started = counts.start_count(warehouse, location_code="A-01-1")
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=30)
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-3", counted_qty=25)
    with pytest.raises(StateError, match="reserved"):
        counts.complete_count(warehouse, started["id"])
    # Nothing was applied and the count is still open for a recount.
    assert stock_qty(warehouse, 1, 1) == 40
    assert counts.get_count(warehouse, started["id"])["status"] == "open"


def test_count_variance_applies_on_top_of_concurrent_movement(
    warehouse: sqlite3.Connection,
) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1")
    # Ten units legitimately leave while the count is open.
    warehouse.execute("UPDATE stock SET qty_units = 30 WHERE lot_id = 1")
    warehouse.commit()
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=38)
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-3", counted_qty=25)
    counts.complete_count(warehouse, started["id"])
    # Variance -2 applied to the current 30, not overwritten back to 38.
    assert stock_qty(warehouse, 1, 1) == 28


def test_record_line_guards(warehouse: sqlite3.Connection) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1")
    with pytest.raises(ValidationError):
        counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=-1)
    with pytest.raises(NotFoundError):
        counts.record_count_line(warehouse, started["id"], lot_reference="NOPE", counted_qty=1)
    counts.cancel_count(warehouse, started["id"], note="wrong aisle")
    with pytest.raises(StateError, match="cancelled"):
        counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=40)
    assert stock_qty(warehouse, 1, 1) == 40


def test_ambiguous_lot_code_names_candidates(warehouse: sqlite3.Connection) -> None:
    add_lot(warehouse, lot_id=4, product_id=2, lot_code="LOT-9")
    started = counts.start_count(warehouse, location_code="A-01-1")
    with pytest.raises(ConflictError, match=r"ACME:PEAS:LOT-9.*BETA:PEAS:LOT-9"):
        counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=40)
    # The qualified form and the numeric id both resolve.
    counts.record_count_line(
        warehouse, started["id"], lot_reference="beta:peas:lot-9", counted_qty=0
    )
    counts.record_count_line(warehouse, started["id"], lot_reference=1, counted_qty=40)


def test_counts_due_orders_never_counted_first(warehouse: sqlite3.Connection) -> None:
    warehouse.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at) VALUES "
        "(1, 'completed', '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z'), "
        "(2, 'completed', '2026-12-20T00:00:00Z', '2026-12-20T01:00:00Z')"
    )
    warehouse.commit()
    due = counts.counts_due(warehouse, days=90, as_of=AS_OF)
    codes = [entry["location_code"] for entry in due]
    assert codes[0] in ("C-01-1", "Q-01")  # never counted lead
    assert "A-01-1" in codes  # counted 359 days ago
    assert "A-01-2" not in codes  # counted 6 days ago
    assert "OLD-01" not in codes  # decommissioned
    stale = next(entry for entry in due if entry["location_code"] == "A-01-1")
    assert stale["days_since_count"] == 359
    assert stale["units_stored"] == 65
    never = next(entry for entry in due if entry["location_code"] == "Q-01")
    assert never["never_counted"] is True
    assert never["days_since_count"] is None


def test_accuracy_stats_over_period(warehouse: sqlite3.Connection) -> None:
    started = counts.start_count(warehouse, location_code="A-01-1")
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-9", counted_qty=39)
    counts.record_count_line(warehouse, started["id"], lot_reference="LOT-3", counted_qty=27)
    counts.complete_count(warehouse, started["id"])
    stats = counts.accuracy_stats(warehouse, period_start="2020-01-01", period_end="2030-01-01")
    assert stats["counts_completed"] == 1
    assert stats["lines_counted"] == 2
    assert stats["exact_lines"] == 0
    assert stats["net_variance_units"] == 1
    assert stats["gross_variance_units"] == 3
    assert stats["exact_match_rate_pct"] == 0.0
    empty = counts.accuracy_stats(warehouse, period_start="2020-01-01", period_end="2020-12-31")
    assert empty["exact_match_rate_pct"] is None
    with pytest.raises(ValidationError):
        counts.accuracy_stats(warehouse, period_start="2030-01-01", period_end="2020-01-01")


def test_list_counts_filters(warehouse: sqlite3.Connection) -> None:
    counts.start_count(warehouse, location_code="A-01-1")
    second = counts.start_count(warehouse, location_code="A-01-2")
    counts.cancel_count(warehouse, second["id"])
    open_counts = counts.list_counts(warehouse, status="open")
    assert [entry["location_code"] for entry in open_counts] == ["A-01-1"]
    by_location = counts.list_counts(warehouse, location_code="A-01-2")
    assert by_location[0]["status"] == "cancelled"
    with pytest.raises(ValidationError):
        counts.list_counts(warehouse, status="pending")
