"""Chamber energy budget handlers for snapshot import (version 30).

A budget is named by its chamber code and period month
(``YYYY-MM``), the table's own unique key. Row shapes are judged
canonical, exactly as the service stores them -- an upper-case
chamber code, a real calendar month, a ceiling of 1-10^12 exact
milli-kWh, an alert share of 1-200 percent, a trimmed note free
of hostile or lookalike text, and a 0/1 enabled flag -- so a
restored ceiling judges the same month the source one did.
Nothing here is terminal: deleting a budget is outright and
disabling only parks it, so rows reconcile normally under every
conflict policy and a parked budget restores parked. When the
chamber register is present the chamber must be real (a
decommissioned chamber still restores its recorded budgets; the
variance report reads them as history); without the register
the code alone is recorded, as at creation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.chamberbudget_common import (
    _clean_alert,
    _clean_budget,
    _clean_month,
    _clean_note,
)
from frostline.errors import ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.interchange_import_common import (
    _canonical,
    _canonical_stamps,
    _flag,
    _int,
    _require_register_chamber,
    _text,
)
from frostline.validation import require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _required_int(row: dict[str, Any], field: str) -> int:
    if field not in row:
        raise ValidationError(f"{field} is required, got no {field}")
    return _int(row, field)


def _budget_row(row: dict[str, Any]) -> tuple[Any, ...]:
    chamber = _canonical(
        row, "chamber_code", require_code(_text(row, "chamber_code"), field="chamber code")
    )
    month = _canonical(row, "period_month", _clean_month(_text(row, "period_month")))
    budget = _clean_budget(_required_int(row, "budget_milli_kwh"))
    alert = _clean_alert(_required_int(row, "alert_percent"))
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    enabled = _flag(row, "enabled", default=1)
    label = f"chamber energy budget {chamber}/{month}"
    return (
        chamber,
        month,
        budget,
        alert,
        note,
        enabled,
        *_canonical_stamps(row, label, clean_actor),
    )


def import_chamber_energy_budgets(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _budget_row(row)
        _require_register_chamber(
            imp, str(values[0]), noun="chamber energy budget", restore="energy budgets"
        )
        existing = imp.conn.execute(
            "SELECT id FROM chamber_energy_budgets WHERE chamber_code = ? "
            "COLLATE NOCASE AND period_month = ?",
            (values[0], values[1]),
        ).fetchall()
        if len(existing) > 1:
            raise ValidationError(
                f"chamber energy budget {values[0]}/{values[1]} is incoherent: "
                "duplicate identity rows"
            )
        existing_id = int(existing[0]["id"]) if existing else None
        imp.upsert(
            "chamber_energy_budgets",
            f"{values[0]}/{values[1]}",
            existing_id,
            insert_sql=(
                "INSERT INTO chamber_energy_budgets (chamber_code, period_month, "
                "budget_milli_kwh, alert_percent, note, enabled, created_at, "
                "created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE chamber_energy_budgets SET chamber_code = ?, "
                "period_month = ?, budget_milli_kwh = ?, alert_percent = ?, "
                "note = ?, enabled = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("chamber_energy_budgets", rows, handle)
