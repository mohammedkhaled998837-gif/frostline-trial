"""Fixed-asset coherence check for snapshot import.

Split from :mod:`frostline.interchange_import_assets` (which keeps
the asset and revaluation handlers) so each module stays
reviewable. Frozen figures are re-judged, never trusted: each
revaluation's previous book and a disposal's gain or loss must
match the depreciation engine run over the asset and its ledger.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.assets_depreciation import book_value_at, month_index, period_label, simulate
from frostline.interchange_import_common import _existing_row, _text
from frostline.render import row_to_dict
from frostline.timeutil import parse_date

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _ledger_problems(record: dict[str, Any], ledger: list[dict[str, Any]]) -> list[str]:
    """Coherence problems in one asset's revaluation ledger."""
    problems: list[str] = []
    months: set[int] = set()
    for index, entry in enumerate(ledger):
        month = month_index(parse_date(str(entry["revalued_on"]), field="revalued on"))
        if month in months:
            problems.append(f"two revaluations in {period_label(month)}")
        months.add(month)
        _, state = simulate(record, ledger[:index], state_at_month=month)
        if state is None:
            problems.append(
                f"revaluation {entry['revalued_on']} has no engine state at {period_label(month)}"
            )
            continue
        if int(entry["previous_book_cents"]) != int(state["book_cents"]):
            problems.append(
                f"revaluation {entry['revalued_on']} previous book "
                f"{entry['previous_book_cents']} is not the engine's "
                f"{state['book_cents']}"
            )
        if entry["remaining_life_months"] is None:
            left = int(state["segment_total_months"]) - int(state["segment_elapsed_months"])
            if left <= 0:
                problems.append(
                    f"revaluation {entry['revalued_on']} restarts a fully "
                    "depreciated asset without a remaining life"
                )
    return problems


def validate_asset_coherence(imp: _Importer, asset_rows: list[Any], rows: list[Any]) -> None:
    """Re-judge frozen book figures for assets this import touched.

    Each revaluation's previous book must equal the engine's book
    value at the start of its month given the earlier ledger, one
    revaluation per month, and a disposal's gain or loss must
    equal proceeds minus book value at disposal.
    """
    codes = {_text(row, "asset_code").strip().upper() for row in rows if isinstance(row, dict)} | {
        _text(row, "code").strip().upper() for row in asset_rows if isinstance(row, dict)
    }
    codes |= {
        key.split("@", 1)[0] for entity, key in imp.created_keys if entity == "asset_revaluations"
    }
    for code in sorted(codes):
        if not code:
            continue
        touched = imp.was_created("fixed_assets", code) or any(
            imp.was_created("asset_revaluations", key)
            for entity, key in imp.created_keys
            if entity == "asset_revaluations" and key.startswith(f"{code}@")
        )
        if not touched:
            continue
        asset = _existing_row(imp.conn, "fixed_assets", "code", code)
        if asset is None:
            continue
        record = row_to_dict(asset)
        ledger = [
            row_to_dict(entry)
            for entry in imp.conn.execute(
                "SELECT * FROM asset_revaluations WHERE asset_id = ? ORDER BY revalued_on, id",
                (int(asset["id"]),),
            )
        ]
        problems = _ledger_problems(record, ledger)
        if str(asset["status"]) == "disposed":
            disposed = parse_date(str(asset["disposed_on"]), field="disposed on")
            book = int(book_value_at(record, ledger, disposed)["book_value_cents"])
            expected = int(asset["proceeds_cents"]) - book
            if int(asset["gain_loss_cents"]) != expected:
                problems.append(
                    f"gain/loss {asset['gain_loss_cents']} is not proceeds "
                    f"minus book value {expected}"
                )
        for problem in problems:
            imp.errors.append(
                {"entity": "fixed_assets", "key": code, "error": f"asset {code}: {problem}"}
            )
