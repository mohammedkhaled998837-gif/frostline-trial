"""Fixed-asset register: registration, transfer, revaluation, disposal.

The depreciation maths lives in ``assets_depreciation`` (monthly
periods, exact cents, revaluation segments); this module owns the
register rows and their lifecycle. The schedule is recomputed from
the asset row plus its revaluation ledger on every read; nothing
derived is stored except the disposal gain/loss frozen at disposal
time. Revaluing a fully depreciated asset needs an explicit
remaining life to restart depreciation. An asset under a service
hold cannot be transferred until the hold is released.
"""

from __future__ import annotations

from datetime import date

from frostline import audit
from frostline import db as db_module
from frostline.assethold import refuse_if_asset_held
from frostline.assets_depreciation import book_value_at, build_schedule, round_half_up
from frostline.assets_schema import require_assets_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.sites_common import open_site_id
from frostline.timeutil import format_date, now_ts, today_utc
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_date,
    require_int_range,
    require_text,
)

__all__ = [
    "CATEGORIES",
    "DISPOSAL_KINDS",
    "METHODS",
    "STATUSES",
    "Connection",
    "Record",
    "asset_dict",
    "asset_row",
    "book_value_at",
    "build_schedule",
    "dispose_asset",
    "get_asset",
    "list_assets",
    "register_asset",
    "revaluations_for",
    "revalue_asset",
    "transfer_asset",
]

METHODS = ("straight_line", "declining_balance")
DISPOSAL_KINDS = ("sale", "scrap", "write_off")
MAX_COST_CENTS = 10**12
MAX_LIFE_MONTHS = 600


def _require_not_future(day: date, *, field: str) -> date:
    if day > today_utc():
        raise ValidationError(f"{field} must not be in the future, got {format_date(day)}")
    return day


_audit = audit.entity_recorder("fixed_asset", "asset")


def register_asset(
    conn: Connection,
    *,
    code: str,
    name: str,
    category: str,
    acquired_on: str,
    cost_cents: int,
    salvage_cents: int = 0,
    useful_life_months: int,
    method: str = "straight_line",
    declining_rate_bp: int | None = None,
    site_code: str | None = None,
    equipment_code: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Register one capitalised asset; codes are unique estate-wide."""
    require_assets_schema(conn)
    normalized = require_code(code, field="asset code")
    clean_name = require_text(name, field="asset name")
    clean_category = require_choice(category, CATEGORIES, field="asset category")
    clean_method = require_choice(method, METHODS, field="depreciation method")
    acquired = _require_not_future(
        require_date(acquired_on, field="acquired on"), field="acquired on"
    )
    cost = require_int_range(cost_cents, field="cost cents", minimum=1, maximum=MAX_COST_CENTS)
    salvage = require_int_range(
        salvage_cents, field="salvage cents", minimum=0, maximum=MAX_COST_CENTS
    )
    if salvage >= cost:
        raise ValidationError("salvage cents must be less than cost cents")
    life = require_int_range(
        useful_life_months, field="useful life months", minimum=1, maximum=MAX_LIFE_MONTHS
    )
    if clean_method == "declining_balance":
        if declining_rate_bp is None:
            # Double-declining default: twice the straight-line rate.
            rate_bp = min(10000, round_half_up(240000, life))
        else:
            rate_bp = require_int_range(
                declining_rate_bp, field="declining rate bp", minimum=1, maximum=10000
            )
    else:
        if declining_rate_bp is not None:
            if isinstance(declining_rate_bp, bool) or not isinstance(declining_rate_bp, int):
                raise ValidationError(
                    f"declining rate bp must be a whole number, got {declining_rate_bp!r}"
                )
            if declining_rate_bp != 0:
                raise ValidationError("declining rate bp only applies to declining_balance")
        rate_bp = 0
    equipment = (
        require_code(equipment_code, field="equipment code") if equipment_code is not None else ""
    )
    clean_note = optional_text(note, field="note")
    stamp = now_ts()
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM fixed_assets WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"asset code {normalized} already exists")
        site_id = open_site_id(conn, site_code, noun="assets")
        conn.execute(
            "INSERT INTO fixed_assets (code, name, category, site_id, equipment_code, "
            "acquired_on, cost_cents, salvage_cents, useful_life_months, method, "
            "declining_rate_bp, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                normalized,
                clean_name,
                clean_category,
                site_id,
                equipment,
                format_date(acquired),
                cost,
                salvage,
                life,
                clean_method,
                rate_bp,
                clean_note,
                stamp,
                stamp,
            ),
        )
        detail = {"category": clean_category, "cost_cents": cost, "method": clean_method}
        _audit(conn, actor, "register", normalized, detail)
        return asset_dict(conn, asset_row(conn, normalized), detail=True)


def transfer_asset(
    conn: Connection,
    code: str,
    *,
    site_code: str | None = None,
    clear_site: bool = False,
    actor: str | None = None,
) -> Record:
    """Move an active asset to another site (or unassign it)."""
    require_assets_schema(conn)
    if not isinstance(clear_site, bool):
        raise ValidationError(f"clear site must be true or false, got {clear_site!r}")
    if clear_site and site_code is not None:
        raise ValidationError("pass either a site code or clear_site, not both")
    if not clear_site and site_code is None:
        raise ValidationError("transfer needs a site code or clear_site")
    with db_module.transaction(conn):
        row = asset_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"asset {row['code']} is disposed and cannot be transferred")
        refuse_if_asset_held(conn, str(row["code"]))
        site_id = None if clear_site else open_site_id(conn, site_code, noun="assets")
        conn.execute(
            "UPDATE fixed_assets SET site_id = ?, updated_at = ? WHERE id = ?",
            (site_id, now_ts(), int(row["id"])),
        )
        detail = {"from_site": row["site_code"], "to_site": None if clear_site else site_code}
        _audit(conn, actor, "transfer", str(row["code"]), detail)
        return asset_dict(conn, asset_row(conn, str(row["code"])), detail=True)


# The read views live in ``assets_reads`` (split for size);
# re-exported here so callers see one asset register module. This
# import must come before the valuation import below, which reads
# the row helpers from this module.
from frostline.assets_reads import (  # noqa: E402, F401
    _SELECT,
    CATEGORIES,
    STATUSES,
    Connection,
    Record,
    asset_dict,
    asset_row,
    get_asset,
    list_assets,
    revaluations_for,
)

# Revaluation and disposal live in ``assets_valuation`` (split for
# size); re-exported here so callers see one asset register module.
from frostline.assets_valuation import dispose_asset, revalue_asset  # noqa: E402
