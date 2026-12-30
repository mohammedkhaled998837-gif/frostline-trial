"""CLI group: assets (fixed-asset register and depreciation).

Examples:
    frostline assets add COMP-01 "Blast freezer compressor" refrigeration \\
        --acquired 2026-01-15 --cost-cents 12000000 --salvage-cents 1200000 \\
        --life-months 120 --site NORTH --equipment COMP-01
    frostline assets add FORK-02 "Reach truck" handling \\
        --acquired 2026-02-01 --cost-cents 4500000 --life-months 84 \\
        --method declining_balance
    frostline assets schedule COMP-01
    frostline assets revalue COMP-01 --on 2027-01-01 \\
        --new-book-cents 9000000 --reason "Insurance valuation"
    frostline assets dispose FORK-02 --on 2028-06-30 --kind sale \\
        --proceeds-cents 1500000
    frostline assets report book --as-of 2026-12-31
    frostline assets report journal --from 2026-01 --to 2026-12

Money is exact integer cents. Depreciation is monthly from the
acquisition month; the disposal month carries no charge.
"""

from __future__ import annotations

from typing import Any

from frostline import assets, assets_reports
from frostline.command_common import (
    document_handler,
    group,
    leaf,
    list_handler,
    report_handler,
    result_handler,
)

ASSET_COLUMNS = [
    "code",
    "name",
    "category",
    "status",
    "site_code",
    "acquired_on",
    "cost_cents",
    "accumulated_cents",
    "book_value_cents",
]
SCHEDULE_COLUMNS = [
    "period",
    "charge_cents",
    "accumulated_cents",
    "revaluation_delta_cents",
    "book_value_cents",
]
BOOK_COLUMNS = [
    "asset_code",
    "category",
    "site_code",
    "status_at_as_of",
    "cost_cents",
    "accumulated_cents",
    "book_value_cents",
]
JOURNAL_COLUMNS = [
    "period",
    "asset_code",
    "kind",
    "debit_account",
    "credit_account",
    "amount_cents",
]
REVALUATION_COLUMNS = [
    "revalued_on",
    "previous_book_cents",
    "new_book_cents",
    "delta_cents",
    "remaining_life_months",
    "reason",
]


_add = result_handler(
    assets.register_asset,
    [
        ("code", "code"),
        ("name", "name"),
        ("category", "category"),
        ("acquired_on", "acquired"),
        ("cost_cents", "cost_cents"),
        ("salvage_cents", "salvage_cents"),
        ("useful_life_months", "life_months"),
        ("method", "method"),
        ("declining_rate_bp", "rate_bp"),
        ("site_code", "site"),
        ("equipment_code", "equipment"),
        ("note", "note"),
    ],
)
_list = list_handler(
    assets.list_assets,
    ASSET_COLUMNS,
    [("status", "status"), ("category", "category"), ("site_code", "site"), ("as_of", "as_of")],
)
_show = document_handler(
    assets.get_asset,
    [("as_of", "as_of")],
    positional=("code",),
    exclude=("revaluations",),
    sections=(("Revaluations", "revaluations", REVALUATION_COLUMNS),),
)
_schedule = document_handler(
    assets_reports.depreciation_schedule,
    positional=("code",),
    exclude=("rows",),
    sections=((None, "rows", SCHEDULE_COLUMNS),),
)
_transfer = result_handler(
    assets.transfer_asset,
    [("site_code", "site"), ("clear_site", "clear_site")],
    positional=("code",),
)
_revalue = result_handler(
    assets.revalue_asset,
    [
        ("revalued_on", "on"),
        ("new_book_cents", "new_book_cents"),
        ("reason", "reason"),
        ("remaining_life_months", "remaining_life_months"),
    ],
    positional=("code",),
)
_dispose = result_handler(
    assets.dispose_asset,
    [
        ("disposed_on", "on"),
        ("kind", "kind"),
        ("proceeds_cents", "proceeds_cents"),
        ("note", "note"),
    ],
    positional=("code",),
)
_report_book = report_handler(
    assets_reports.book_value_report,
    BOOK_COLUMNS,
    rows_key="rows",
    filters=[
        ("as_of", "as_of"),
        ("category", "category"),
        ("site_code", "site"),
        ("include_disposed", "include_disposed"),
    ],
)
_report_journal = report_handler(
    assets_reports.depreciation_journal,
    JOURNAL_COLUMNS,
    rows_key="rows",
    filters=[("period_from", "period_from"), ("period_to", "period_to")],
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "assets", "fixed-asset register and depreciation")
    add = leaf(leaves, "add", "register a capitalised asset", _add)
    add.add_argument("code", help="asset code, unique estate-wide")
    add.add_argument("name")
    add.add_argument("category", choices=assets.CATEGORIES)
    add.add_argument("--acquired", required=True, help="acquisition date YYYY-MM-DD")
    add.add_argument("--cost-cents", type=int, required=True, help="cost in exact cents")
    add.add_argument("--salvage-cents", type=int, default=0, help="residual value in cents")
    add.add_argument("--life-months", type=int, required=True, help="useful life in months (1-600)")
    add.add_argument("--method", choices=assets.METHODS, default="straight_line")
    add.add_argument(
        "--rate-bp",
        type=int,
        help="declining-balance annual rate in basis points (default double-declining)",
    )
    add.add_argument("--site", help="site code where the asset lives")
    add.add_argument("--equipment", help="maintenance equipment code for the same machine (text)")
    add.add_argument("--note", default="")
    listing = leaf(leaves, "list", "list assets with book values", _list)
    listing.add_argument("--status", choices=assets.STATUSES)
    listing.add_argument("--category", choices=assets.CATEGORIES)
    listing.add_argument("--site", help="only assets at this site code")
    listing.add_argument("--as-of", help="book values as of YYYY-MM-DD (default today UTC)")
    show = leaf(leaves, "show", "show one asset and its revaluations", _show)
    show.add_argument("code")
    show.add_argument("--as-of", help="book value as of YYYY-MM-DD (default today UTC)")
    schedule = leaf(leaves, "schedule", "full depreciation schedule for one asset", _schedule)
    schedule.add_argument("code")
    transfer = leaf(leaves, "transfer", "move an asset to another site", _transfer)
    transfer.add_argument("code")
    transfer.add_argument("--site", help="destination site code")
    transfer.add_argument("--clear-site", action="store_true", help="unassign the site")
    revalue = leaf(leaves, "revalue", "restate book value from a month", _revalue)
    revalue.add_argument("code")
    revalue.add_argument("--on", required=True, help="revaluation date YYYY-MM-DD")
    revalue.add_argument("--new-book-cents", type=int, required=True)
    revalue.add_argument("--reason", required=True)
    revalue.add_argument(
        "--remaining-life-months",
        type=int,
        help="reset remaining life (required once fully depreciated)",
    )
    dispose = leaf(leaves, "dispose", "dispose of an asset (terminal)", _dispose)
    dispose.add_argument("code")
    dispose.add_argument("--on", required=True, help="disposal date YYYY-MM-DD")
    dispose.add_argument("--kind", choices=assets.DISPOSAL_KINDS, default="sale")
    dispose.add_argument("--proceeds-cents", type=int, default=0)
    dispose.add_argument("--note", default="")
    report = group(leaves, "report", "book value and depreciation journal")
    book = leaf(report, "book", "book value of the register as of a date", _report_book)
    book.add_argument("--as-of", help="as of YYYY-MM-DD (default today UTC)")
    book.add_argument("--category", choices=assets.CATEGORIES)
    book.add_argument("--site", help="only assets at this site code")
    book.add_argument(
        "--include-disposed",
        action="store_true",
        help="also count assets disposed on or before the date",
    )
    journal = leaf(report, "journal", "depreciation journal export rows", _report_journal)
    journal.add_argument("--from", dest="period_from", required=True, help="first period YYYY-MM")
    journal.add_argument("--to", dest="period_to", required=True, help="last period YYYY-MM")
