"""Depreciation engine: schedules and book values in exact cents.

Convention (monthly periods, full-month):

- The acquisition month is the first depreciation month; there is
  no pro-rating inside a month.
- Straight-line spreads ``book - salvage`` over the segment's
  remaining months with cumulative half-up rounding, so charges sum
  to the depreciable amount to the cent and the final month lands
  exactly on salvage value.
- Declining-balance charges ``book * annual_rate_bp / 120000``
  half-up each month, never below salvage, with the segment's final
  month plugging whatever remains above salvage.
- A revaluation takes effect at the start of its month: book value
  is restated before that month's charge and a new segment begins,
  over the supplied remaining life or whatever was left of the old
  segment.
- The disposal month itself carries no charge.

Everything here is a pure function of an asset mapping plus its
revaluation ledger, so the register, the book-value report, and the
journal export can never disagree.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from frostline.errors import DatabaseError
from frostline.validation import require_date

Record = dict[str, Any]

__all__ = ["book_value_at", "build_schedule", "month_index", "period_label", "round_half_up"]


def month_index(day: date) -> int:
    return day.year * 12 + (day.month - 1)


def period_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def round_half_up(numerator: int, denominator: int) -> int:
    """Half-up rounding of a non-negative rational to an integer."""
    return (2 * numerator + denominator) // (2 * denominator)


def _month_charge(
    *,
    method: str,
    rate_bp: int,
    book: int,
    salvage: int,
    seg_total: int,
    seg_elapsed: int,
    seg_depreciable: int,
) -> int:
    if seg_elapsed >= seg_total or book <= salvage:
        return 0
    if method == "straight_line":
        return round_half_up(seg_depreciable * (seg_elapsed + 1), seg_total) - round_half_up(
            seg_depreciable * seg_elapsed, seg_total
        )
    if seg_elapsed == seg_total - 1:
        return book - salvage
    return min(book - salvage, round_half_up(book * rate_bp, 120000))


def simulate(
    asset: Mapping[str, Any],
    revaluations: Sequence[Mapping[str, Any]],
    *,
    through_month: int | None = None,
    state_at_month: int | None = None,
) -> tuple[list[Record], Record | None]:
    """Walk depreciation months; optionally capture state at a month.

    Rows run from the acquisition month to the segment end, the
    disposal month (exclusive), or ``through_month``, whichever
    comes first. ``state_at_month`` captures book value and segment
    position at the start of that month, before any revaluation
    effective that month or that month's charge.
    """
    start = month_index(require_date(str(asset["acquired_on"]), field="acquired on"))
    salvage = int(asset["salvage_cents"])
    disposed_on = str(asset.get("disposed_on") or "")
    disposal_month = (
        month_index(require_date(disposed_on, field="disposed on")) if disposed_on else None
    )
    pending: dict[int, Mapping[str, Any]] = {}
    for entry in revaluations:
        month = month_index(require_date(str(entry["revalued_on"]), field="revalued on"))
        if through_month is None or month <= through_month:
            pending[month] = entry

    book = int(asset["cost_cents"])
    accumulated = 0
    seg_total = int(asset["useful_life_months"])
    seg_elapsed = 0
    seg_depreciable = book - salvage
    rows: list[Record] = []
    state: Record | None = None
    month = start
    # The walk must reach the last month anything can happen in: a
    # heritage asset revalued centuries after acquisition has a long
    # zero-charge gap, and a fixed iteration cap would silently
    # truncate its schedule before the revaluation.
    last_month = max(
        [
            start + seg_total,
            *(c for c in (disposal_month, through_month, state_at_month) if c is not None),
            *(
                pending_month
                + (
                    int(entry["remaining_life_months"])
                    if entry.get("remaining_life_months")
                    else 600
                )
                for pending_month, entry in pending.items()
            ),
        ]
    )
    for _ in range(last_month - start + 2):
        if state_at_month is not None and month >= state_at_month and state is None:
            state = {
                "book_cents": book,
                "accumulated_cents": accumulated,
                "segment_total_months": seg_total,
                "segment_elapsed_months": seg_elapsed,
            }
        if disposal_month is not None and month >= disposal_month:
            break
        if through_month is not None and month > through_month:
            break
        if seg_elapsed >= seg_total and not any(m >= month for m in pending):
            break
        delta = 0
        revaluation: Mapping[str, Any] | None = pending.pop(month, None)
        if revaluation is not None:
            new_book = int(revaluation["new_book_cents"])
            delta = new_book - book
            book = new_book
            remaining = revaluation.get("remaining_life_months")
            seg_total = int(remaining) if remaining else max(seg_total - seg_elapsed, 0)
            seg_elapsed = 0
            seg_depreciable = book - salvage
        charge = _month_charge(
            method=str(asset["method"]),
            rate_bp=int(asset["declining_rate_bp"]),
            book=book,
            salvage=salvage,
            seg_total=seg_total,
            seg_elapsed=seg_elapsed,
            seg_depreciable=seg_depreciable,
        )
        # The segment clock advances every month even once book
        # reaches salvage (early via rounding, a fast declining
        # rate, or a write-down): otherwise the walk never ends.
        if seg_elapsed < seg_total:
            seg_elapsed += 1
        book -= charge
        accumulated += charge
        rows.append(
            {
                "period": period_label(month),
                "charge_cents": charge,
                "accumulated_cents": accumulated,
                "revaluation_delta_cents": delta,
                "book_value_cents": book,
            }
        )
        month += 1
    if state_at_month is not None and state is None:
        state = {
            "book_cents": book,
            "accumulated_cents": accumulated,
            "segment_total_months": seg_total,
            "segment_elapsed_months": seg_elapsed,
        }
    return rows, state


def build_schedule(
    asset: Mapping[str, Any], revaluations: Sequence[Mapping[str, Any]]
) -> list[Record]:
    """The full depreciation schedule, month by month, exact cents."""
    rows, _ = simulate(asset, revaluations)
    return rows


def book_value_at(
    asset: Mapping[str, Any], revaluations: Sequence[Mapping[str, Any]], as_of: date
) -> Record:
    """Accumulated depreciation and book value as of a date.

    Charges count for every period month up to and including the
    as-of month; a disposed asset freezes at its disposal book value
    once the as-of date reaches the disposal.
    """
    acquired = require_date(str(asset["acquired_on"]), field="acquired on")
    if as_of < acquired:
        return {"accumulated_cents": 0, "book_value_cents": int(asset["cost_cents"])}
    disposed_on = str(asset.get("disposed_on") or "")
    if disposed_on and as_of >= require_date(disposed_on, field="disposed on"):
        disposal_month = month_index(require_date(disposed_on, field="disposed on"))
        _, state = simulate(asset, revaluations, state_at_month=disposal_month)
        if state is None:
            raise DatabaseError("depreciation state missing at disposal month")
        book = int(state["book_cents"])
        for revaluation in revaluations:
            month = month_index(require_date(str(revaluation["revalued_on"]), field="revalued on"))
            if month == disposal_month:
                book = int(revaluation["new_book_cents"])
        return {"accumulated_cents": int(state["accumulated_cents"]), "book_value_cents": book}
    rows, _ = simulate(asset, revaluations, through_month=month_index(as_of))
    if not rows:
        return {"accumulated_cents": 0, "book_value_cents": int(asset["cost_cents"])}
    last = rows[-1]
    return {
        "accumulated_cents": int(last["accumulated_cents"]),
        "book_value_cents": int(last["book_value_cents"]),
    }
