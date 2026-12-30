"""Scheduling balance handlers for snapshot import (version 12).

Leave policies by worker and kind, the balance ledger consumed
one-for-one as append-only history, coverage requirements by
role, weekday, and start minute, and the coherence re-judging
for patterns and leave entries this import created.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _consumed_existing,
    _existing_row,
    _flag,
    _history_field_upsert,
    _int,
    _stamped_upsert,
    _text,
    _timestamp,
)
from frostline.interchange_import_scheduling import _MAX_MINUTES, _leave_id, _range, _worker_id
from frostline.scheduling_balances import LEAVE_KINDS
from frostline.scheduling_reports import MAX_HEADCOUNT, REQUIREMENT_STATUSES
from frostline.validation import optional_text, require_choice

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_LEDGER_KINDS = ("accrual", "usage", "adjustment", "reversal")


def import_scheduling_leave_policies(imp: _Importer, rows: list[Any]) -> None:
    fields = ("minutes_per_month", "cap_minutes", "enforce_balance", "status")

    def handle(row: dict[str, Any]) -> None:
        worker_id = _worker_id(imp, row)
        kind = require_choice(_text(row, "kind"), LEAVE_KINDS, field="leave kind")
        values = (
            _range(_int(row, "minutes_per_month"), "minutes per month", 0, _MAX_MINUTES),
            _range(_int(row, "cap_minutes"), "cap minutes", 0, _MAX_MINUTES),
            _flag(row, "enforce_balance"),
            require_choice(
                _text(row, "status", default="active"), REQUIREMENT_STATUSES, field="status"
            ),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM scheduling_leave_policies WHERE worker_id = ? AND kind = ?",
            (worker_id, kind),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _stamped_upsert(
            imp,
            "scheduling_leave_policies",
            f"{row.get('worker_code')}/{kind}",
            existing,
            row=row,
            table="scheduling_leave_policies",
            fields=fields,
            values=values,
            insert_prefix=("worker_id", "kind"),
            prefix_values=(worker_id, kind),
        )

    imp._each("scheduling_leave_policies", rows, handle)


def import_scheduling_leave_ledger(imp: _Importer, rows: list[Any]) -> None:
    fields = ("kind", "entry_kind", "minutes", "period", "leave_request_id", "note", "actor")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        worker_id = _worker_id(imp, row)
        kind = require_choice(_text(row, "kind"), LEAVE_KINDS, field="leave kind")
        entry_kind = require_choice(_text(row, "entry_kind"), _LEDGER_KINDS, field="entry kind")
        minutes = _int(row, "minutes")
        if minutes == 0 or abs(minutes) > _MAX_MINUTES:
            raise ValidationError(f"ledger minutes {minutes} are outside the allowed range")
        if entry_kind == "accrual" and minutes < 0:
            raise ValidationError("an accrual must credit minutes")
        if entry_kind == "usage" and minutes > 0:
            raise ValidationError("a usage must debit minutes")
        period = _text(row, "period").strip()
        if period and entry_kind != "accrual":
            raise ValidationError("only an accrual carries a period")
        if period and (
            len(period) != 7
            or period[4] != "-"
            or not period[:4].isdigit()
            or not period[5:].isdigit()
            or not 1 <= int(period[5:]) <= 12
        ):
            raise ValidationError(f"period must look like 2026-12, got {period!r}")
        leave_id = _leave_id(
            imp,
            row,
            worker_id,
            mismatch="leave {leave_number} does not match this ledger row",
            kind=kind,
        )
        values = (
            kind,
            entry_kind,
            minutes,
            period,
            leave_id,
            optional_text(_text(row, "note"), field="note"),
            optional_text(_text(row, "actor"), field="actor"),
        )
        created_at = _timestamp(row, "created_at")
        candidates = imp.conn.execute(
            "SELECT * FROM scheduling_leave_ledger WHERE worker_id = ? "
            "AND kind = ? AND entry_kind = ? AND minutes = ? AND period = ? "
            "AND leave_request_id IS ? AND note = ? AND actor = ? "
            "AND created_at = ? ORDER BY id",
            (worker_id, *values, created_at),
        ).fetchall()
        key = (worker_id, *values, created_at)
        existing_row = _consumed_existing(consumed, key, list(candidates))
        _history_field_upsert(
            imp,
            "scheduling_leave_ledger",
            f"{row.get('worker_code')}/{kind}/{entry_kind}@{created_at}",
            existing_row,
            table="scheduling_leave_ledger",
            fields=(*fields, "created_at"),
            values=(*values, created_at),
            insert_prefix=("worker_id",),
            insert_values=(worker_id, *values, created_at),
            label="leave ledger row",
        )

    imp._each("scheduling_leave_ledger", rows, handle)


def import_scheduling_coverage_requirements(imp: _Importer, rows: list[Any]) -> None:
    fields = ("required_headcount", "status")

    def handle(row: dict[str, Any]) -> None:
        role = optional_text(_text(row, "role"), field="role")
        weekday = _range(_int(row, "weekday"), "weekday", 0, 6)
        start = _range(_int(row, "start_minute"), "start minute", 0, 1439)
        values = (
            _range(_int(row, "required_headcount"), "required headcount", 0, MAX_HEADCOUNT),
            require_choice(
                _text(row, "status", default="active"), REQUIREMENT_STATUSES, field="status"
            ),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM scheduling_coverage_requirements "
            "WHERE role = ? AND weekday = ? AND start_minute = ?",
            (role, weekday, start),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _stamped_upsert(
            imp,
            "scheduling_coverage_requirements",
            f"{role or 'any'}/{weekday}@{start}",
            existing,
            row=row,
            table="scheduling_coverage_requirements",
            fields=fields,
            values=values,
            insert_prefix=("role", "weekday", "start_minute"),
            prefix_values=(role, weekday, start),
        )

    imp._each("scheduling_coverage_requirements", rows, handle)


def validate_scheduling_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge pattern completeness and leave links just restored.

    A pattern the service created carries exactly one day row per
    cycle day, and a roster entry marked leave links an approved
    request covering its work date; both are derived facts a
    hand-edited document must not assert falsely.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = _text(row, "code").strip().upper()
        if not code or not imp.was_created("scheduling_patterns", code):
            continue
        pattern = _existing_row(imp.conn, "scheduling_patterns", "code", code)
        if pattern is None:
            continue
        days = imp.conn.execute(
            "SELECT COUNT(*) AS n FROM scheduling_pattern_days WHERE pattern_id = ?",
            (int(pattern["id"]),),
        ).fetchone()
        if days is None or int(days["n"]) != int(pattern["cycle_days"]):
            imp.errors.append(
                {
                    "entity": "scheduling_patterns",
                    "key": code,
                    "error": f"pattern {code} cycle is {pattern['cycle_days']} days but "
                    f"carries {0 if days is None else days['n']} day rows",
                }
            )
    incoherent = imp.conn.execute(
        "SELECT w.code AS worker_code, e.work_date, e.starts_at, lr.number, lr.status "
        "FROM scheduling_roster_entries e "
        "JOIN labour_workers w ON w.id = e.worker_id "
        "JOIN scheduling_leave_requests lr ON lr.id = e.leave_request_id "
        "WHERE e.status = 'leave' AND (lr.status != 'approved' "
        "OR e.work_date < lr.starts_on OR e.work_date > lr.ends_on)"
    ).fetchall()
    for entry in incoherent:
        key = f"{entry['worker_code']}/{entry['work_date']}@{entry['starts_at']}"
        if imp.was_created("scheduling_roster_entries", key) or imp.was_created(
            "scheduling_leave_requests", str(entry["number"])
        ):
            imp.errors.append(
                {
                    "entity": "scheduling_roster_entries",
                    "key": key,
                    "error": f"roster entry {key} is marked leave but request "
                    f"{entry['number']} is {entry['status']} or does not cover it",
                }
            )
