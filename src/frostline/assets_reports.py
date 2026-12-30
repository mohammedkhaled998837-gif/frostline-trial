"""Asset reports: schedules, book value as-of, depreciation journal.

All three read the same recomputed schedule the register uses, so a
journal total, a book-value total, and an asset's own schedule can
never disagree by a cent.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from frostline import assets
from frostline.assets_schema import require_assets_schema
from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, today_utc
from frostline.validation import require_choice, require_code, require_date

Connection = sqlite3.Connection
Record = dict[str, Any]

__all__ = ["book_value_report", "depreciation_journal", "depreciation_schedule"]

_PERIOD_RE = re.compile(r"^([0-9]{4})-([0-9]{2})$")
MAX_JOURNAL_MONTHS = 120


def _period_index(value: object, *, field: str) -> int:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a YYYY-MM period, got {value!r}")
    match = _PERIOD_RE.match(value.strip())
    if match is None or not 1 <= int(match.group(2)) <= 12 or int(match.group(1)) < 1:
        raise ValidationError(f"{field} must be a YYYY-MM period, got {value!r}")
    return int(match.group(1)) * 12 + int(match.group(2)) - 1


def _period_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def depreciation_schedule(conn: Connection, code: str) -> Record:
    """One asset's full month-by-month schedule with totals."""
    require_assets_schema(conn)
    row = assets.asset_row(conn, code)
    record = row_to_dict(row)
    rows = assets.build_schedule(record, assets.revaluations_for(conn, int(row["id"])))
    return {
        "asset_code": record["code"],
        "method": record["method"],
        "cost_cents": record["cost_cents"],
        "salvage_cents": record["salvage_cents"],
        "rows": rows,
        "total_charge_cents": sum(int(r["charge_cents"]) for r in rows),
        "total_revaluation_delta_cents": sum(int(r["revaluation_delta_cents"]) for r in rows),
        "final_book_value_cents": (
            int(rows[-1]["book_value_cents"]) if rows else int(record["cost_cents"])
        ),
    }


def book_value_report(
    conn: Connection,
    *,
    as_of: str | None = None,
    category: str | None = None,
    site_code: str | None = None,
    include_disposed: bool = False,
) -> Record:
    """Book value of the register as of a date, totalled by category.

    Assets acquired after the date are absent. An asset disposed
    after the date still counts (it was owned then); one disposed on
    or before the date counts only with ``include_disposed``, frozen
    at its disposal book value.
    """
    require_assets_schema(conn)
    if not isinstance(include_disposed, bool):
        raise ValidationError(f"include disposed must be true or false, got {include_disposed!r}")
    when = require_date(as_of, field="as of") if as_of is not None else today_utc()
    clauses = ["a.acquired_on <= ?"]
    params: list[Any] = [format_date(when)]
    if category is not None:
        clauses.append("a.category = ?")
        params.append(require_choice(category, assets.CATEGORIES, field="asset category"))
    if site_code is not None:
        clauses.append("s.code = ?")
        params.append(require_code(site_code, field="site code"))
    sql = (
        "SELECT a.*, s.code AS site_code FROM fixed_assets a "  # noqa: S608
        "LEFT JOIN sites s ON s.id = a.site_id WHERE " + " AND ".join(clauses)
    )
    rows: list[Record] = []
    by_category: dict[str, Record] = {}
    for row in conn.execute(sql + " ORDER BY a.code", params).fetchall():
        record = row_to_dict(row)
        disposed_on = str(record["disposed_on"] or "")
        disposed_by_then = bool(disposed_on) and disposed_on <= format_date(when)
        if disposed_by_then and not include_disposed:
            continue
        values = assets.book_value_at(record, assets.revaluations_for(conn, int(row["id"])), when)
        entry = {
            "asset_code": record["code"],
            "name": record["name"],
            "category": record["category"],
            "site_code": record["site_code"],
            "status_at_as_of": "disposed" if disposed_by_then else "active",
            "cost_cents": int(record["cost_cents"]),
            "accumulated_cents": int(values["accumulated_cents"]),
            "book_value_cents": int(values["book_value_cents"]),
        }
        rows.append(entry)
        bucket = by_category.setdefault(
            str(record["category"]),
            {
                "category": record["category"],
                "asset_count": 0,
                "cost_cents": 0,
                "accumulated_cents": 0,
                "book_value_cents": 0,
            },
        )
        bucket["asset_count"] += 1
        for key in ("cost_cents", "accumulated_cents", "book_value_cents"):
            bucket[key] += entry[key]
    totals = {
        "asset_count": len(rows),
        "cost_cents": sum(r["cost_cents"] for r in rows),
        "accumulated_cents": sum(r["accumulated_cents"] for r in rows),
        "book_value_cents": sum(r["book_value_cents"] for r in rows),
    }
    return {
        "as_of": format_date(when),
        "rows": rows,
        "by_category": [by_category[key] for key in sorted(by_category)],
        "totals": totals,
    }


def depreciation_journal(conn: Connection, *, period_from: str, period_to: str) -> Record:
    """Journal export rows for depreciation in a period range.

    One row per asset per month with a non-zero charge, ready to
    post: debit depreciation expense, credit accumulated
    depreciation. Revaluation deltas in range are exported as their
    own rows against a revaluation reserve so the book movement for
    the period reconciles from the journal alone.
    """
    require_assets_schema(conn)
    start = _period_index(period_from, field="period from")
    end = _period_index(period_to, field="period to")
    if end < start:
        raise ValidationError(
            f"period to {_period_label(end)} is before period from {_period_label(start)}"
        )
    if end - start + 1 > MAX_JOURNAL_MONTHS:
        raise ValidationError(f"journal period is longer than {MAX_JOURNAL_MONTHS} months")
    rows: list[Record] = []
    asset_rows = conn.execute(
        "SELECT a.*, s.code AS site_code FROM fixed_assets a "
        "LEFT JOIN sites s ON s.id = a.site_id ORDER BY a.code"
    ).fetchall()
    for row in asset_rows:
        record = row_to_dict(row)
        schedule = assets.build_schedule(record, assets.revaluations_for(conn, int(row["id"])))
        for entry in schedule:
            index = _period_index(str(entry["period"]), field="period")
            if not start <= index <= end:
                continue
            charge = int(entry["charge_cents"])
            if charge:
                rows.append(
                    {
                        "period": entry["period"],
                        "asset_code": record["code"],
                        "kind": "depreciation",
                        "debit_account": "Depreciation expense",
                        "credit_account": "Accumulated depreciation",
                        "amount_cents": charge,
                    }
                )
            delta = int(entry["revaluation_delta_cents"])
            if delta:
                upward = delta > 0
                rows.append(
                    {
                        "period": entry["period"],
                        "asset_code": record["code"],
                        "kind": "revaluation",
                        "debit_account": "Fixed assets" if upward else "Revaluation reserve",
                        "credit_account": "Revaluation reserve" if upward else "Fixed assets",
                        "amount_cents": abs(delta),
                    }
                )
    rows.sort(key=lambda r: (str(r["period"]), str(r["asset_code"]), str(r["kind"])))
    return {
        "period_from": _period_label(start),
        "period_to": _period_label(end),
        "rows": rows,
        "total_depreciation_cents": sum(
            int(r["amount_cents"]) for r in rows if r["kind"] == "depreciation"
        ),
        "total_revaluation_delta_cents": sum(
            int(r["amount_cents"])
            if r["debit_account"] == "Fixed assets"
            else -int(r["amount_cents"])
            for r in rows
            if r["kind"] == "revaluation"
        ),
    }
