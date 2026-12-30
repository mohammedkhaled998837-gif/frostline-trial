"""CSV export definitions for labour, dock, and tempering billing.

Split out of :mod:`frostline.transfer_export` the same way the
snapshot handlers split by domain: column order is fixed, rows are
code-keyed and sorted, and money stays exact integer cents. A
task's shift is named by its worker and start, matching the
snapshot format, since a shift has no operator code of its own.
"""

from __future__ import annotations

from frostline.interchange_snapshot import _SNAPSHOT_QUERIES


def _cols(names: str) -> tuple[str, ...]:
    """Column names in export order, written as one readable line."""
    return tuple(names.split())


WORKFORCE_EXPORT_QUERIES: dict[str, tuple[tuple[str, ...], str]] = {
    # Queries reuse the snapshot definitions verbatim: the CSV row
    # shape and the snapshot entity shape are the same record.
    "labour_workers": (
        _cols("code name role hourly_rate_cents status note created_at status_changed_at"),
        _SNAPSHOT_QUERIES["labour_workers"],
    ),
    "labour_shifts": (
        _cols(
            "worker_code starts_at ends_at break_minutes "
            "standard_minutes overtime_multiplier_bps "
            "hourly_rate_cents note created_at"
        ),
        _SNAPSHOT_QUERIES["labour_shifts"],
    ),
    "labour_tasks": (
        _cols(
            "number kind title reference_kind reference_code "
            "planned_minutes priority status worker_code "
            "shift_worker_code shift_starts_at window_start "
            "window_end started_at completed_at actual_minutes "
            "note created_at"
        ),
        _SNAPSHOT_QUERIES["labour_tasks"],
    ),
    "dock_doors": (
        _cols("code name site_code kind status note created_at retired_at"),
        _SNAPSHOT_QUERIES["dock_doors"],
    ),
    "dock_carriers": (
        _cols(
            "code name contact_name contact_email contact_phone status note created_at closed_at"
        ),
        _SNAPSHOT_QUERIES["dock_carriers"],
    ),
    "dock_appointments": (
        _cols(
            "number door_code carrier_code kind status window_start "
            "window_end reference_kind reference_code "
            "detention_rate_cents_per_minute arrived_at "
            "loading_started_at departed_at closed_at note created_at"
        ),
        _SNAPSHOT_QUERIES["dock_appointments"],
    ),
    "tempering_billing": (
        _cols(
            "job_number invoice_number charge_cents billed_at "
            "billed_by released_at released_by release_reason"
        ),
        "SELECT j.number AS job_number, i.number AS invoice_number, "
        "b.charge_cents, b.billed_at, b.billed_by, b.released_at, "
        "b.released_by, b.release_reason "
        "FROM tempering_job_billing b "
        "JOIN tempering_jobs j ON j.id = b.job_id "
        "JOIN invoices i ON i.id = b.invoice_id "
        "ORDER BY j.number, b.billed_at, i.number",
    ),
}

WORKFORCE_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = {
    "labour_workers": ("labour_workers",),
    "labour_shifts": ("labour_shifts", "labour_workers"),
    "labour_tasks": ("labour_tasks", "labour_workers", "labour_shifts"),
    "dock_doors": ("dock_doors", "sites"),
    "dock_carriers": ("dock_carriers",),
    "dock_appointments": ("dock_appointments", "dock_doors", "dock_carriers"),
    "tempering_billing": ("tempering_job_billing", "tempering_jobs", "invoices"),
}
