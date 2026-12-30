"""Budget handlers for snapshot import (format version 13).

Cost centres are keyed by code, budgets by year, lines by year,
centre, category, and month, revisions by year and revision
number. Actuals with a reference are keyed by year and reference
(the service's dedupe key); unreferenced postings are append-only
history consumed one-for-one identical. A closed centre and a
locked budget are terminal: an identical re-import converges,
any rewrite is refused, and new lines or actuals cannot land
under a pre-existing closed centre or locked budget. The
revision ledger is re-judged, never trusted: numbers run
contiguously from one, line revisions name their centre,
category, and month, and the approval and locking entries match
the budget's status and stamps.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.budgets_common import (
    BUDGET_STATUSES,
    CENTRE_KINDS,
    CENTRE_STATUSES,
    MAX_AMOUNT_CENTS,
    clean_category,
    clean_month,
    clean_year,
)
from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _child_upsert,
    _consume_sibling,
    _existing_id,
    _existing_row,
    _guard_child,
    _history_field_upsert,
    _history_guard,
    _int,
    _opt_int,
    _optional_code,
    _parent_row,
    _resolve_code_optional,
    _siblings,
    _stamped_upsert,
    _terminal_stamped_upsert,
    _text,
    _timestamp,
)
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

REVISION_KINDS = ("line_set", "line_removed", "approved", "locked")
ACTUAL_SOURCES = ("manual", "import")
_ACTUAL_FIELDS = (
    "cost_centre_id",
    "category",
    "month",
    "amount_cents",
    "source",
    "reference",
    "note",
    "created_at",
)


def _amount(row: dict[str, Any], field: str, *, signed: bool = False) -> int:
    value = _int(row, field)
    low = -MAX_AMOUNT_CENTS if signed else 0
    if not low <= value <= MAX_AMOUNT_CENTS:
        raise ValidationError(f"{field} must be between {low} and {MAX_AMOUNT_CENTS} cents")
    return value


def _budget_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    year = clean_year(_int(row, "budget_year"))
    return _parent_row(imp.conn, "budgets", "year", year, "budget")


def _centre_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    code = require_code(_text(row, "cost_centre_code"), field="cost centre code")
    return _parent_row(imp.conn, "cost_centres", "code", code, "cost centre")


def _guard_open_parents(
    imp: _Importer,
    *,
    budget: Any,
    centre: Any,
    label: str,
    existing_row: Any,
    fields: tuple[str, ...],
    incoming: tuple[Any, ...],
) -> None:
    """New or changed spend cannot land in a locked year or a
    closed centre that predates this document."""
    _guard_child(
        imp,
        parent_entity="budgets",
        parent_key=str(budget["year"]),
        parent_status=str(budget["status"]),
        terminal_statuses=("locked",),
        label=f"budget {budget['year']} is locked",
        existing_row=existing_row,
        fields=fields,
        incoming=incoming,
    )
    _guard_child(
        imp,
        parent_entity="cost_centres",
        parent_key=str(centre["code"]),
        parent_status=str(centre["status"]),
        terminal_statuses=("closed",),
        label=f"{label}; cost centre {centre['code']} is closed",
        existing_row=existing_row,
        fields=fields,
        incoming=incoming,
    )


def import_cost_centres(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "kind", "status", "site_id", "manager", "note")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="cost centre code")
        site_code = _optional_code(row, "site_code")
        values = (
            require_text(_text(row, "name"), field="cost centre name"),
            require_choice(_text(row, "kind", default="operations"), CENTRE_KINDS, field="kind"),
            require_choice(_text(row, "status", default="active"), CENTRE_STATUSES, field="status"),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            optional_text(_text(row, "manager"), field="manager", max_length=120),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "cost_centres", "code", code)
        _terminal_stamped_upsert(
            imp,
            "cost_centres",
            code,
            existing_row,
            row=row,
            table="cost_centres",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            prefix_values=(code,),
            label=f"cost centre {code}",
            terminal_statuses=("closed",),
            include_updated_at=True,
        )

    imp._each("cost_centres", rows, handle)


def import_budgets(imp: _Importer, rows: list[Any]) -> None:
    fields = ("status", "approved_at", "approved_by", "locked_at", "locked_by", "note")

    def handle(row: dict[str, Any]) -> None:
        year = clean_year(_int(row, "year"))
        status = require_choice(
            _text(row, "status", default="draft"), BUDGET_STATUSES, field="status"
        )
        approved_at = _text(row, "approved_at")
        locked_at = _text(row, "locked_at")
        stamps = {
            "approved_at": _timestamp(row, "approved_at") if approved_at else "",
            "locked_at": _timestamp(row, "locked_at") if locked_at else "",
        }
        _check_stamps(
            f"budget {year}",
            status,
            stamps,
            {"approved_at": ("approved", "locked"), "locked_at": ("locked",)},
        )
        if stamps["locked_at"] and stamps["locked_at"] < stamps["approved_at"]:
            raise ValidationError(f"budget {year} was locked before it was approved")
        values = (
            status,
            stamps["approved_at"],
            optional_text(_text(row, "approved_by"), field="approved by", max_length=120),
            stamps["locked_at"],
            optional_text(_text(row, "locked_by"), field="locked by", max_length=120),
            optional_text(_text(row, "note"), field="note"),
        )
        if status == "draft" and values[2]:
            raise ValidationError(f"budget {year} is draft but names an approver")
        if status != "locked" and values[4]:
            raise ValidationError(f"budget {year} is {status} but names who locked it")
        existing_row = _existing_row(imp.conn, "budgets", "year", year)
        _terminal_stamped_upsert(
            imp,
            "budgets",
            str(year),
            existing_row,
            row=row,
            table="budgets",
            fields=fields,
            values=values,
            insert_prefix=("year",),
            prefix_values=(year,),
            label=f"budget {year}",
            terminal_statuses=("locked",),
            include_updated_at=True,
        )

    imp._each("budgets", rows, handle)


def import_budget_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("amount_cents",)

    def handle(row: dict[str, Any]) -> None:
        budget = _budget_parent(imp, row)
        centre = _centre_parent(imp, row)
        category = clean_category(_text(row, "category"))
        month = clean_month(_int(row, "month"))
        values = (_amount(row, "amount_cents"),)
        existing_row = imp.conn.execute(
            "SELECT * FROM budget_lines WHERE budget_id = ? "
            "AND cost_centre_id = ? AND category = ? AND month = ?",
            (int(budget["id"]), int(centre["id"]), category, month),
        ).fetchone()
        _guard_open_parents(
            imp,
            budget=budget,
            centre=centre,
            label=f"budget {budget['year']} line",
            existing_row=existing_row,
            fields=(*fields, "updated_at"),
            incoming=(*values, _timestamp(row, "updated_at")),
        )
        _stamped_upsert(
            imp,
            "budget_lines",
            f"{budget['year']}/{centre['code']}/{category}/{month}",
            _existing_id(existing_row),
            row=row,
            table="budget_lines",
            fields=fields,
            values=values,
            insert_prefix=("budget_id", "cost_centre_id", "category", "month"),
            prefix_values=(int(budget["id"]), int(centre["id"]), category, month),
        )

    imp._each("budget_lines", rows, handle)


def import_budget_actuals(imp: _Importer, rows: list[Any]) -> None:
    fields = _ACTUAL_FIELDS
    consumed: dict[int, set[int]] = {}
    # Siblings are read once per budget, before this import adds
    # its own rows: identical unreferenced postings in one
    # document are two postings, not one posting seen twice.
    siblings_by_budget: dict[int, list[Any]] = {}

    def handle(row: dict[str, Any]) -> None:
        budget = _budget_parent(imp, row)
        centre = _centre_parent(imp, row)
        amount = _amount(row, "amount_cents", signed=True)
        if amount == 0:
            raise ValidationError("amount cents must not be zero")
        values = (
            int(centre["id"]),
            clean_category(_text(row, "category")),
            clean_month(_int(row, "month")),
            amount,
            require_choice(_text(row, "source", default="manual"), ACTUAL_SOURCES, field="source"),
            optional_text(_text(row, "reference"), field="reference", max_length=120),
            optional_text(_text(row, "note"), field="note"),
            _timestamp(row, "created_at"),
        )
        if values[5]:
            existing_row = imp.conn.execute(
                "SELECT * FROM budget_actuals WHERE budget_id = ? AND reference = ?",
                (int(budget["id"]), values[5]),
            ).fetchone()
            key = f"{budget['year']}/{values[5]}"
        else:
            siblings = siblings_by_budget.setdefault(
                int(budget["id"]),
                _siblings(imp.conn, "budget_actuals", "budget_id", int(budget["id"])),
            )
            existing_row = _consume_sibling(
                siblings, consumed.setdefault(int(budget["id"]), set()), fields, values
            )
            key = f"{budget['year']}/unreferenced"
        _guard_open_parents(
            imp,
            budget=budget,
            centre=centre,
            label=f"budget {budget['year']} actual",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _history_field_upsert(
            imp,
            "budget_actuals",
            key,
            existing_row,
            table="budget_actuals",
            fields=fields,
            values=values,
            insert_prefix=("budget_id",),
            insert_values=(int(budget["id"]), *values),
            label="a budget actual",
        )

    imp._each("budget_actuals", rows, handle)


def import_budget_revisions(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "kind",
        "cost_centre_code",
        "category",
        "month",
        "old_amount_cents",
        "new_amount_cents",
        "reason",
        "actor",
        "created_at",
    )

    def handle(row: dict[str, Any]) -> None:
        budget = _budget_parent(imp, row)
        revision_no = _int(row, "revision_no")
        if revision_no < 1:
            raise ValidationError("revision number must be at least 1")
        kind = require_choice(_text(row, "kind"), REVISION_KINDS, field="revision kind")
        centre_code = _optional_code(row, "cost_centre_code")
        category = _text(row, "category")
        month = _int(row, "month")
        old_amount = _opt_int(row, "old_amount_cents")
        new_amount = _opt_int(row, "new_amount_cents")
        for amount in (old_amount, new_amount):
            if amount is not None and not 0 <= amount <= MAX_AMOUNT_CENTS:
                raise ValidationError(f"revision amounts must be 0 to {MAX_AMOUNT_CENTS} cents")
        if kind in ("line_set", "line_removed"):
            if not centre_code or not category:
                raise ValidationError(f"a {kind} revision names its centre and category")
            category = clean_category(category)
            month = clean_month(month)
            if kind == "line_set" and new_amount is None:
                raise ValidationError("a line_set revision carries the new amount")
            if kind == "line_removed" and (old_amount is None or new_amount is not None):
                raise ValidationError("a line_removed revision carries only the old amount")
        elif centre_code or category or month or old_amount is not None or new_amount is not None:
            raise ValidationError(f"an {kind} revision carries no line details")
        values = (
            kind,
            centre_code,
            category,
            month,
            old_amount,
            new_amount,
            optional_text(_text(row, "reason"), field="revision reason"),
            optional_text(_text(row, "actor"), field="actor", max_length=120),
            _timestamp(row, "created_at"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM budget_revisions WHERE budget_id = ? AND revision_no = ?",
            (int(budget["id"]), revision_no),
        ).fetchone()
        _child_upsert(
            imp,
            "budget_revisions",
            f"{budget['year']}#{revision_no}",
            existing_row,
            parent=(
                "budgets",
                str(budget["year"]),
                str(budget["status"]),
                ("locked",),
                f"budget {budget['year']} is locked",
            ),
            table="budget_revisions",
            fields=fields,
            values=values,
            insert_prefix=("budget_id", "revision_no"),
            insert_values=(int(budget["id"]), revision_no, *values),
            before_update=_history_guard(
                existing_row, label="a budget revision", fields=fields, values=values
            ),
        )

    imp._each("budget_revisions", rows, handle)


def _budget_problems(conn: Any, budget: Any) -> list[str]:
    """Ledger disagreements between a budget and its revisions."""
    revisions = conn.execute(
        "SELECT * FROM budget_revisions WHERE budget_id = ? ORDER BY revision_no",
        (int(budget["id"]),),
    ).fetchall()
    problems: list[str] = []
    numbers = [int(entry["revision_no"]) for entry in revisions]
    if numbers != list(range(1, len(numbers) + 1)):
        problems.append(f"revision numbers {numbers} do not run contiguously from 1")
    kinds = [str(entry["kind"]) for entry in revisions]
    status = str(budget["status"])
    if kinds.count("approved") != (0 if status == "draft" else 1):
        problems.append(f"a {status} budget carries {kinds.count('approved')} approval entries")
    if kinds.count("locked") != (1 if status == "locked" else 0):
        problems.append(f"a {status} budget carries {kinds.count('locked')} locking entries")
    if kinds and kinds[-1] == "locked" and status != "locked":
        problems.append("the locking entry is not the budget's last word")
    if status == "locked" and (not kinds or kinds[-1] != "locked"):
        problems.append("a locked budget's last revision is not its locking entry")
    if status != "draft":
        lines = conn.execute(
            "SELECT COUNT(*) AS n FROM budget_lines WHERE budget_id = ?",
            (int(budget["id"]),),
        ).fetchone()
        if int(lines["n"]) == 0:
            problems.append(f"a {status} budget has no lines")
    if status == "draft":
        actuals = conn.execute(
            "SELECT COUNT(*) AS n FROM budget_actuals WHERE budget_id = ?",
            (int(budget["id"]),),
        ).fetchone()
        if int(actuals["n"]):
            problems.append("actuals post against a draft budget")
    return problems


def validate_budget_coherence(imp: _Importer, budget_rows: list[Any]) -> None:
    """Re-judge the revision ledger for budgets this import touched.

    Revision numbers run contiguously from one; an approved or
    locked budget carries exactly one approval entry (and a locked
    one exactly one locking entry, last), a draft carries neither,
    and actuals never post against a draft.
    """
    years = {clean_year(_int(row, "year")) for row in budget_rows if isinstance(row, dict)}
    years |= {
        int(key.split("#", 1)[0].split("/", 1)[0])
        for entity, key in imp.created_keys
        if entity in ("budget_lines", "budget_actuals", "budget_revisions")
        and key.split("#", 1)[0].split("/", 1)[0].isdigit()
    }
    for year in sorted(years):
        touched = imp.was_created("budgets", str(year)) or any(
            imp.was_created(entity, key)
            for entity, key in imp.created_keys
            if entity in ("budget_lines", "budget_actuals", "budget_revisions")
            and key.split("#", 1)[0].split("/", 1)[0] == str(year)
        )
        if not touched:
            continue
        budget = _existing_row(imp.conn, "budgets", "year", year)
        if budget is None:
            continue
        problems = _budget_problems(imp.conn, budget)
        for problem in problems:
            imp.errors.append(
                {"entity": "budgets", "key": str(year), "error": f"budget {year}: {problem}"}
            )
