"""Fixed-asset revaluation and disposal (split from assets)."""

from __future__ import annotations

from frostline import db as db_module
from frostline.assets import (
    DISPOSAL_KINDS,
    MAX_COST_CENTS,
    MAX_LIFE_MONTHS,
    Connection,
    Record,
    _audit,
    _require_not_future,
    asset_dict,
    asset_row,
    revaluations_for,
)
from frostline.assets_depreciation import book_value_at, month_index, period_label, simulate
from frostline.assets_schema import require_assets_schema
from frostline.errors import ConflictError, DatabaseError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_date,
    require_int_range,
    require_text,
)


def revalue_asset(
    conn: Connection,
    code: str,
    *,
    revalued_on: str,
    new_book_cents: int,
    reason: str,
    remaining_life_months: int | None = None,
    actor: str | None = None,
) -> Record:
    """Restate book value from the start of the revaluation month."""
    require_assets_schema(conn)
    when = _require_not_future(require_date(revalued_on, field="revalued on"), field="revalued on")
    new_book = require_int_range(
        new_book_cents, field="new book cents", minimum=0, maximum=MAX_COST_CENTS
    )
    clean_reason = require_text(reason, field="revaluation reason")
    remaining = (
        require_int_range(
            remaining_life_months,
            field="remaining life months",
            minimum=1,
            maximum=MAX_LIFE_MONTHS,
        )
        if remaining_life_months is not None
        else None
    )
    with db_module.transaction(conn):
        row = asset_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"asset {row['code']} is disposed and cannot be revalued")
        acquired = require_date(str(row["acquired_on"]), field="acquired on")
        if when < acquired:
            raise ValidationError("revalued on must not be before the acquisition date")
        if new_book < int(row["salvage_cents"]):
            raise ValidationError("new book cents must not be below salvage cents")
        existing = revaluations_for(conn, int(row["id"]))
        month = month_index(when)
        for prior in existing:
            prior_month = month_index(require_date(str(prior["revalued_on"]), field="revalued on"))
            if prior_month == month:
                raise ConflictError(
                    f"asset {row['code']} already has a revaluation in {period_label(month)}"
                )
            if prior_month > month:
                raise ConflictError(
                    "revaluations must be recorded in month order; "
                    f"{period_label(prior_month)} is already recorded"
                )
        _, state = simulate(row_to_dict(row), existing, state_at_month=month)
        if state is None:
            raise DatabaseError("depreciation state missing at revaluation month")
        previous_book = int(state["book_cents"])
        if remaining is None:
            left = int(state["segment_total_months"]) - int(state["segment_elapsed_months"])
            if left <= 0:
                raise StateError(
                    f"asset {row['code']} is fully depreciated by {period_label(month)}; "
                    "supply remaining_life_months to restart depreciation"
                )
        conn.execute(
            "INSERT INTO asset_revaluations (asset_id, revalued_on, previous_book_cents, "
            "new_book_cents, delta_cents, remaining_life_months, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                format_date(when),
                previous_book,
                new_book,
                new_book - previous_book,
                remaining,
                clean_reason,
                now_ts(),
            ),
        )
        conn.execute(
            "UPDATE fixed_assets SET updated_at = ? WHERE id = ?", (now_ts(), int(row["id"]))
        )
        _audit(
            conn,
            actor,
            "revalue",
            str(row["code"]),
            {
                "revalued_on": format_date(when),
                "previous_book_cents": previous_book,
                "new_book_cents": new_book,
                "delta_cents": new_book - previous_book,
            },
        )
        return asset_dict(conn, asset_row(conn, str(row["code"])), detail=True)


def dispose_asset(
    conn: Connection,
    code: str,
    *,
    disposed_on: str,
    kind: str,
    proceeds_cents: int = 0,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Dispose of an asset, freezing gain/loss against book value."""
    require_assets_schema(conn)
    when = _require_not_future(require_date(disposed_on, field="disposed on"), field="disposed on")
    clean_kind = require_choice(kind, DISPOSAL_KINDS, field="disposal kind")
    proceeds = require_int_range(
        proceeds_cents, field="proceeds cents", minimum=0, maximum=MAX_COST_CENTS
    )
    clean_note = optional_text(note, field="disposal note")
    with db_module.transaction(conn):
        row = asset_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"asset {row['code']} is already disposed")
        acquired = require_date(str(row["acquired_on"]), field="acquired on")
        if when < acquired:
            raise ValidationError("disposed on must not be before the acquisition date")
        existing = revaluations_for(conn, int(row["id"]))
        for prior in existing:
            if when < require_date(str(prior["revalued_on"]), field="revalued on"):
                raise ValidationError(
                    "disposed on must not be before the latest revaluation "
                    f"({prior['revalued_on']}); the register already carries it"
                )
        record = row_to_dict(row)
        record["disposed_on"] = format_date(when)
        values = book_value_at(record, existing, when)
        gain_loss = proceeds - int(values["book_value_cents"])
        cursor = conn.execute(
            "UPDATE fixed_assets SET status = 'disposed', disposed_on = ?, "
            "disposal_kind = ?, proceeds_cents = ?, gain_loss_cents = ?, "
            "disposal_note = ?, updated_at = ? WHERE id = ? AND status = 'active'",
            (
                format_date(when),
                clean_kind,
                proceeds,
                gain_loss,
                clean_note,
                now_ts(),
                int(row["id"]),
            ),
        )
        if cursor.rowcount != 1:
            raise StateError(f"asset {row['code']} is already disposed")
        _audit(
            conn,
            actor,
            "dispose",
            str(row["code"]),
            {
                "kind": clean_kind,
                "disposed_on": format_date(when),
                "proceeds_cents": proceeds,
                "book_value_cents": int(values["book_value_cents"]),
                "gain_loss_cents": gain_loss,
            },
        )
        return asset_dict(conn, asset_row(conn, str(row["code"])), detail=True)
