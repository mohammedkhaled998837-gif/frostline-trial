"""Tempering handlers for snapshot import (format versions 4-5).

Chamber limits are keyed by chamber code, jobs by number, job lines
by job plus lot. A completed, failed, or cancelled job is terminal:
an identical re-import converges, any rewrite is refused, and new or
changed lines cannot be added under a pre-existing terminal job
(restoring finished history into a fresh database still works,
because the job arrives in the same document). Validation mirrors
the tempering service: chamber kind and band must suit the job kind
and target, the scheduled window is exactly the planned minutes,
and a completed job's achieved core temperature must actually meet
its target -- a miss is a failed job, never a completed one.

Version 5 adds the billing link, keyed by job plus invoice number.
Invoices are not snapshot entities, so a link imports only when its
invoice already exists for the job's customer and carries the
matching ``tempering`` line for the exact charge. Links are
history: identical rows converge, an active link may gain its
release, and a second active link for one job is refused typed.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_billing import (
    _BILLING_LINK_TAIL,
    _billed_tail,
    _import_billing_link,
    _link_invoice,
    _require_charge_line,
)
from frostline.interchange_import_common import (
    _existing_row,
    _flag,
    _int,
    _lookup,
    _opt_int,
    _opt_timestamp,
    _resolve_code,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.tempering_reports import JOB_KINDS, JOB_STATUSES, KIND_CHAMBERS
from frostline.timeutil import format_ts, normalize_ts, parse_ts, require_not_future
from frostline.validation import (
    actor_name,
    format_temp,
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_temp_milli,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL = ("completed", "failed", "cancelled")


def import_tempering_chamber_limits(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber_code")
        chamber_id = _resolve_code(imp.conn, "chambers", "chamber", chamber_code)
        values = (
            require_positive_int(_int(row, "max_concurrent_jobs"), field="max_concurrent_jobs"),
            actor_name(_text(row, "updated_by", default="operator")),
        )
        existing = _lookup(
            imp.conn,
            "SELECT chamber_id FROM tempering_chamber_limits WHERE chamber_id = ?",
            (chamber_id,),
        )
        imp.upsert(
            "tempering_chamber_limits",
            chamber_code,
            existing,
            insert_sql=(
                "INSERT INTO tempering_chamber_limits (chamber_id, "
                "max_concurrent_jobs, updated_by, updated_at) "
                "VALUES (?, ?, ?, ?)"
            ),
            insert_params=(chamber_id, *values, _timestamp(row, "updated_at")),
            update_sql=(
                "UPDATE tempering_chamber_limits SET "
                "max_concurrent_jobs = ?, updated_by = ?, updated_at = ? "
                "WHERE chamber_id = ?"
            ),
            update_params=(*values, _timestamp(row, "updated_at"), existing),
        )

    imp._each("tempering_chamber_limits", rows, handle)


def _target_met(kind: str, target: int, tolerance: int, achieved: int) -> bool:
    if kind == "blast_freeze":
        return achieved <= target
    return abs(achieved - target) <= tolerance


def _check_chamber_suits(chamber: Any, kind: str, target: int) -> None:
    allowed = KIND_CHAMBERS[kind]
    if str(chamber["kind"]) not in allowed:
        raise ValidationError(
            f"chamber {chamber['code']} is a {chamber['kind']} chamber; "
            f"{kind} jobs need a {' or '.join(allowed)} chamber"
        )
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    if kind == "blast_freeze":
        if target >= 0:
            raise ValidationError(
                f"blast-freeze target core {format_temp(target)} must be below 0.0C"
            )
        if band_min > target:
            raise ValidationError(
                f"chamber {chamber['code']} only reaches {format_temp(band_min)}; "
                f"it cannot drive core temperature to {format_temp(target)}"
            )
    elif not band_min <= target <= band_max:
        raise ValidationError(
            f"temper target core {format_temp(target)} is outside chamber "
            f"{chamber['code']}'s band {format_temp(band_min)} to "
            f"{format_temp(band_max)}"
        )


def _check_job_state(
    number: str,
    *,
    kind: str,
    status: str,
    target: int,
    tolerance: int,
    started_at: str,
    finished_at: str,
    achieved: int | None,
    charge: int | None,
    failure_reason: str,
) -> None:
    """Status, stamps, achieved temperature, and charge must agree."""
    if status in ("scheduled", "cancelled") and (
        started_at or finished_at or achieved is not None or charge is not None
    ):
        raise ValidationError(f"job {number} is {status} but carries run results")
    if status == "running":
        if not started_at or finished_at or achieved is not None or charge is not None:
            raise ValidationError(f"job {number} is running but its stamps/results disagree")
    elif status == "completed":
        if not started_at or not finished_at or achieved is None or charge is None:
            raise ValidationError(
                f"job {number} is completed but is missing its finish, "
                "achieved temperature, or charge"
            )
        if not _target_met(kind, target, tolerance, achieved):
            raise ValidationError(
                f"job {number} is completed but achieved core "
                f"{format_temp(achieved)} misses target {format_temp(target)}; "
                "a miss is a failed job"
            )
    elif status == "failed":
        if not started_at or not finished_at or not failure_reason:
            raise ValidationError(f"job {number} is failed but is missing its finish or reason")
        if charge not in (None, 0):
            raise ValidationError(f"job {number} is failed but carries a charge")
        if achieved is not None and _target_met(kind, target, tolerance, achieved):
            raise ValidationError(
                f"job {number} is failed but achieved core "
                f"{format_temp(achieved)} meets target {format_temp(target)}"
            )
    if status not in ("failed", "cancelled") and failure_reason:
        raise ValidationError(f"job {number} is {status} but carries a failure reason")
    if started_at and finished_at and finished_at < started_at:
        raise ValidationError(f"job {number} finished before it started")


def import_tempering_jobs(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "kind",
        "chamber_id",
        "customer_id",
        "status",
        "target_core_milli",
        "tolerance_milli",
        "planned_minutes",
        "rate_cents_per_unit_hour",
        "scheduled_start_at",
        "scheduled_end_at",
        "started_at",
        "finished_at",
        "achieved_core_milli",
        "charge_cents",
        "failure_reason",
        "note",
        "created_by",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="job number")
        kind = require_choice(_text(row, "kind"), JOB_KINDS, field="kind")
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber_code")
        chamber = _existing_row(imp.conn, "chambers", "code", chamber_code)
        if chamber is None:
            raise NotFoundError("chamber", chamber_code)
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        status = require_choice(
            _text(row, "status", default="scheduled"), JOB_STATUSES, field="status"
        )
        target = require_temp_milli(_int(row, "target_core_milli"), field="target core temperature")
        _check_chamber_suits(chamber, kind, target)
        tolerance = require_non_negative_int(_int(row, "tolerance_milli"), field="tolerance_milli")
        planned = require_positive_int(_int(row, "planned_minutes"), field="planned_minutes")
        scheduled_start = normalize_ts(_text(row, "scheduled_start_at"), field="scheduled_start_at")
        scheduled_end = normalize_ts(_text(row, "scheduled_end_at"), field="scheduled_end_at")
        expected_end = format_ts(parse_ts(scheduled_start) + timedelta(minutes=planned))
        if scheduled_end != expected_end:
            raise ValidationError(
                f"job {number}: scheduled window must be exactly the planned {planned} minutes"
            )
        started_at = _opt_timestamp(row, "started_at")
        finished_at = _opt_timestamp(row, "finished_at")
        for field, stamp in (("started_at", started_at), ("finished_at", finished_at)):
            if stamp:
                require_not_future(stamp, field=field)
        achieved_raw = _opt_int(row, "achieved_core_milli")
        achieved = (
            require_temp_milli(achieved_raw, field="achieved core temperature")
            if achieved_raw is not None
            else None
        )
        charge_raw = _opt_int(row, "charge_cents")
        charge = (
            require_non_negative_int(charge_raw, field="charge_cents")
            if charge_raw is not None
            else None
        )
        failure_reason = optional_text(
            _text(row, "failure_reason"), field="failure_reason", max_length=2000
        )
        _check_job_state(
            number,
            kind=kind,
            status=status,
            target=target,
            tolerance=tolerance,
            started_at=started_at,
            finished_at=finished_at,
            achieved=achieved,
            charge=charge,
            failure_reason=failure_reason,
        )
        values = (
            kind,
            int(chamber["id"]),
            customer_id,
            status,
            target,
            tolerance,
            planned,
            require_non_negative_int(
                _int(row, "rate_cents_per_unit_hour"), field="rate_cents_per_unit_hour"
            ),
            scheduled_start,
            scheduled_end,
            started_at,
            finished_at,
            achieved,
            charge,
            failure_reason,
            optional_text(_text(row, "note"), field="note", max_length=2000),
            actor_name(_text(row, "created_by", default="operator")),
        )
        existing_row = _existing_row(imp.conn, "tempering_jobs", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if (
            status in ("scheduled", "running")
            and str(chamber["status"]) != "active"
            and not imp.was_created("chambers", chamber_code)
            and (existing is None or imp.on_conflict == "update")
        ):
            current = (
                tuple(existing_row[field] for field in fields) if existing_row is not None else None
            )
            if values != current:
                raise StateError(
                    f"chamber {chamber_code} is {chamber['status']}; "
                    "open tempering jobs need an active chamber"
                )
        _terminal_field_upsert(
            imp,
            "tempering_jobs",
            number,
            existing_row,
            label=f"tempering job {number}",
            terminal_statuses=_TERMINAL,
            table="tempering_jobs",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            insert_suffix=("created_at",),
            insert_values=(number, *values, _timestamp(row, "created_at")),
        )

    imp._each("tempering_jobs", rows, handle)


def import_tempering_job_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = ("units", "quality_hold", "lot_quarantined")

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "job_number"), field="job_number")
        job = _existing_row(imp.conn, "tempering_jobs", "number", number)
        if job is None:
            raise NotFoundError("tempering job", number)
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        lot_code = require_code(_text(row, "lot_code"), field="lot_code")
        product_id = imp._product_id(customer_code, sku)
        lot_id = _lookup(
            imp.conn,
            "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?",
            (product_id, lot_code),
        )
        if lot_id is None:
            raise NotFoundError("lot", f"{customer_code}/{sku}/{lot_code}")
        if int(job["customer_id"]) != _lookup(
            imp.conn, "SELECT id FROM customers WHERE code = ?", (customer_code,)
        ):
            raise ValidationError(
                f"tempering job {number} serves another customer, not {customer_code}"
            )
        values = (
            require_positive_int(_int(row, "units"), field="units"),
            _flag(row, "quality_hold", default=0),
            _flag(row, "lot_quarantined", default=0),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM tempering_job_lines WHERE job_id = ? AND lot_id = ?",
            (int(job["id"]), lot_id),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        terminal = str(job["status"]) in _TERMINAL and not imp.was_created("tempering_jobs", number)
        if existing is None and terminal:
            raise StateError(
                f"tempering job {number} is {job['status']}; lines cannot be added to it"
            )

        def before_update() -> None:
            if terminal and values != tuple(existing_row[field] for field in fields):
                raise StateError(
                    f"tempering job {number} is {job['status']}; its lines cannot be rewritten"
                )

        imp.upsert(
            "tempering_job_lines",
            f"{number}/{customer_code}/{sku}/{lot_code}",
            existing,
            insert_sql=(
                "INSERT INTO tempering_job_lines (job_id, lot_id, units, "
                "quality_hold, lot_quarantined) VALUES (?, ?, ?, ?, ?)"
            ),
            insert_params=(int(job["id"]), lot_id, *values),
            update_sql=(
                "UPDATE tempering_job_lines SET units = ?, "
                "quality_hold = ?, lot_quarantined = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("tempering_job_lines", rows, handle)


def import_tempering_job_billing(imp: _Importer, rows: list[Any]) -> None:
    fields = _BILLING_LINK_TAIL

    def handle(row: dict[str, Any]) -> None:
        job_number = require_code(_text(row, "job_number"), field="job_number")
        job = _existing_row(imp.conn, "tempering_jobs", "number", job_number)
        if job is None:
            raise NotFoundError("tempering job", job_number)
        invoice, invoice_number = _link_invoice(
            imp,
            row,
            customer_id=int(job["customer_id"]),
            owner_phrase=f"the customer of tempering job {job_number}",
        )
        charge = require_positive_int(_int(row, "charge_cents"), field="charge_cents")
        if str(job["status"]) != "completed" or int(job["charge_cents"] or 0) != charge:
            raise ValidationError(
                f"tempering job {job_number} is {job['status']} with "
                f"charge {job['charge_cents']}; only a completed job "
                "bills, at its exact charge"
            )
        _require_charge_line(
            imp,
            invoice_id=int(invoice["id"]),
            invoice_number=invoice_number,
            kind="tempering",
            charge=charge,
            owner_phrase=f"job {job_number}",
        )
        _import_billing_link(
            imp,
            table="tempering_job_billing",
            key=f"{job_number}/{invoice_number}",
            fields=fields,
            values=(charge, *_billed_tail(row)),
            insert_prefix=("job_id", "invoice_id"),
            prefix_values=(int(job["id"]), int(invoice["id"])),
            existing_where="job_id = ? AND invoice_id = ?",
            existing_params=(int(job["id"]), int(invoice["id"])),
            active_where="b.job_id = ?",
            active_params=(int(job["id"]), int(invoice["id"])),
            conflict_phrase=f"tempering job {job_number} already holds an active billing link",
            history_label=(
                f"billing link for tempering job {job_number} on invoice {invoice_number}"
            ),
        )

    imp._each("tempering_job_billing", rows, handle)
