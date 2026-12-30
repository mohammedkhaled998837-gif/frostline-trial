"""Fixed-asset handlers for snapshot import (format version 12).

Assets are keyed by code and revaluations by asset and
revaluation date (one per asset per month, as the service
enforces). A disposed asset is terminal: an identical re-import
converges, any rewrite is refused, and new revaluations cannot
land under a pre-existing disposed asset. Frozen figures are
re-judged, never trusted: each revaluation's previous book and
delta, and a disposal's gain or loss, must match the
depreciation engine run over the asset and its ledger.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.assets import (
    CATEGORIES,
    DISPOSAL_KINDS,
    MAX_COST_CENTS,
    MAX_LIFE_MONTHS,
    METHODS,
    STATUSES,
)
from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _child_upsert,
    _date,
    _existing_row,
    _int,
    _opt_date,
    _opt_int,
    _optional_code,
    _parent_row,
    _resolve_code_optional,
    _terminal_stamped_upsert,
    _text,
    _timestamp,
)
from frostline.timeutil import parse_date, today_utc
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _cents(row: dict[str, Any], field: str, *, minimum: int = 0) -> int:
    value = _int(row, field)
    if not minimum <= value <= MAX_COST_CENTS:
        raise ValidationError(f"{field} must be between {minimum} and {MAX_COST_CENTS} cents")
    return value


def import_fixed_assets(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "category",
        "status",
        "site_id",
        "equipment_code",
        "acquired_on",
        "cost_cents",
        "salvage_cents",
        "useful_life_months",
        "method",
        "declining_rate_bp",
        "disposed_on",
        "disposal_kind",
        "proceeds_cents",
        "gain_loss_cents",
        "disposal_note",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="asset code")
        status = require_choice(_text(row, "status", default="active"), STATUSES, field="status")
        method = require_choice(
            _text(row, "method", default="straight_line"), METHODS, field="method"
        )
        rate = _int(row, "declining_rate_bp")
        if method == "declining_balance" and not 1 <= rate <= 10000:
            raise ValidationError("declining-balance rate must be 1 to 10000 basis points")
        if method == "straight_line" and rate != 0:
            raise ValidationError("a straight-line asset carries no declining rate")
        cost = _cents(row, "cost_cents", minimum=1)
        salvage = _cents(row, "salvage_cents")
        if salvage >= cost:
            raise ValidationError("salvage cents must be below cost cents")
        life = _int(row, "useful_life_months")
        if not 1 <= life <= MAX_LIFE_MONTHS:
            raise ValidationError(f"useful life must be 1 to {MAX_LIFE_MONTHS} months")
        acquired_on = _date(row, "acquired_on")
        disposed_on = _opt_date(row, "disposed_on")
        for field, day in (("acquired_on", acquired_on), ("disposed_on", disposed_on)):
            if day and parse_date(day, field=field) > today_utc():
                raise ValidationError(f"asset {code} {field} {day} is in the future")
        _check_stamps(
            f"asset {code}", status, {"disposed_on": disposed_on}, {"disposed_on": ("disposed",)}
        )
        if disposed_on and disposed_on < acquired_on:
            raise ValidationError(f"asset {code} was disposed before it was acquired")
        disposal_kind = _text(row, "disposal_kind").strip().lower()
        if disposal_kind:
            disposal_kind = require_choice(disposal_kind, DISPOSAL_KINDS, field="disposal kind")
        if (status == "disposed") != bool(disposal_kind):
            raise ValidationError(f"asset {code} is {status} but its disposal kind disagrees")
        gain_loss = _opt_int(row, "gain_loss_cents")
        if (status == "disposed") != (gain_loss is not None):
            raise ValidationError(f"asset {code} is {status} but its gain/loss disagrees")
        site_code = _optional_code(row, "site_code")
        values = (
            require_text(_text(row, "name"), field="name"),
            require_choice(_text(row, "category"), CATEGORIES, field="category"),
            status,
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            optional_text(_text(row, "equipment_code"), field="equipment code"),
            acquired_on,
            cost,
            salvage,
            life,
            method,
            rate,
            disposed_on,
            disposal_kind,
            _cents(row, "proceeds_cents"),
            gain_loss,
            optional_text(_text(row, "disposal_note"), field="disposal note", max_length=1000),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "fixed_assets", "code", code)
        _terminal_stamped_upsert(
            imp,
            "fixed_assets",
            code,
            existing_row,
            row=row,
            table="fixed_assets",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            prefix_values=(code,),
            label=f"asset {code}",
            terminal_statuses=("disposed",),
            include_updated_at=True,
        )

    imp._each("fixed_assets", rows, handle)


def import_asset_revaluations(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "previous_book_cents",
        "new_book_cents",
        "delta_cents",
        "remaining_life_months",
        "reason",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "asset_code"), field="asset code")
        asset = _parent_row(imp.conn, "fixed_assets", "code", code, "fixed asset")
        revalued_on = _date(row, "revalued_on")
        if parse_date(revalued_on, field="revalued_on") > today_utc():
            raise ValidationError(f"asset {code} revalued_on {revalued_on} is in the future")
        if revalued_on < str(asset["acquired_on"]):
            raise ValidationError(f"asset {code} was revalued before it was acquired")
        new_book = _cents(row, "new_book_cents")
        if new_book < int(asset["salvage_cents"]):
            raise ValidationError("new book cents must not be below salvage cents")
        remaining = _opt_int(row, "remaining_life_months")
        if remaining is not None and not 1 <= remaining <= MAX_LIFE_MONTHS:
            raise ValidationError(f"remaining life must be 1 to {MAX_LIFE_MONTHS} months")
        values = (
            _cents(row, "previous_book_cents"),
            new_book,
            _int(row, "delta_cents"),
            remaining,
            require_text(_text(row, "reason"), field="revaluation reason"),
        )
        if values[2] != new_book - values[0]:
            raise ValidationError("delta cents must equal new book minus previous book")
        existing_row = imp.conn.execute(
            "SELECT * FROM asset_revaluations WHERE asset_id = ? AND revalued_on = ?",
            (int(asset["id"]), revalued_on),
        ).fetchone()
        _child_upsert(
            imp,
            "asset_revaluations",
            f"{code}@{revalued_on}",
            existing_row,
            parent=(
                "fixed_assets",
                code,
                str(asset["status"]),
                ("disposed",),
                f"asset {code} is disposed",
            ),
            table="asset_revaluations",
            fields=fields,
            values=values,
            insert_prefix=("asset_id", "revalued_on"),
            insert_suffix=("created_at",),
            insert_values=(int(asset["id"]), revalued_on, *values, _timestamp(row, "created_at")),
        )

    imp._each("asset_revaluations", rows, handle)


# Asset coherence lives in ``assets_import_coherence`` (split for
# size); re-exported here so snapshot import sees one fixed-asset
# handler module.
from frostline.assets_import_coherence import (  # noqa: E402
    validate_asset_coherence as validate_asset_coherence,  # noqa: PLC0414
)
