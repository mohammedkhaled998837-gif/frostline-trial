"""Payment recording and backup forms for the local operator screen.

Issuing an invoice from the screen was only half the money story:
recording that the customer actually paid still needed the command
line, and so did taking a backup and proving it restores. This
module closes both gaps with the same domain services the CLI
calls, so the screen can never accept a payment or a backup the
CLI would refuse. Overpayment is refused with the exact balance,
never held silently as credit.

Routing (wired by :mod:`frostline.webui`):

- ``GET /payments`` -> ``payments_page(conn)``
- ``POST /payments/record`` -> ``handle_payment(conn, form, actor)``
- ``POST /backup/create`` -> ``handle_backup(conn, form, actor)``
- ``POST /backup/trial-restore`` ->
  ``handle_trial_restore(conn, form, actor)``

The trial restore restores the chosen backup into a throwaway
temporary database and compares per-table row counts with the
backup itself. The live warehouse file is never opened for
writing, replaced, or downgraded by a trial; the temporary copy
is deleted afterwards either way.

Every handler raises :class:`~frostline.errors.FrostlineError`
with a plain-language message on refusal, exactly like the other
screen actions, and changes nothing when it refuses.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from frostline import backup as backup_module
from frostline import db, webui_pages
from frostline.billing_invoice_lifecycle import (
    OPEN_STATUSES,
    PAYMENT_METHODS,
    list_payments,
    record_payment,
)
from frostline.billing_invoices import list_invoices
from frostline.errors import DatabaseError, ValidationError
from frostline.money import parse_cents
from frostline.timeutil import parse_date

Record = dict[str, Any]
Form = dict[str, str]

_METHOD_LABELS = {
    "bank": "Bank transfer",
    "card": "Card",
    "cash": "Cash",
    "check": "Check",
    "credit": "Credit note",
}
# Restoring writes one audit row into the restored copy recording
# the restore itself, so its count is expected to be one higher.
_AUDIT_TABLE = "audit_log"
# The folder the operator last created a backup in, remembered so
# reloading Payments lists that folder again instead of silently
# falling back to "backups" and offering older backups there.
_BACKUP_DIRECTORY_SETTING = "webui_backup_directory"


def _esc(value: object) -> str:
    return webui_pages.esc(value)


def _open_invoices(conn: sqlite3.Connection) -> list[Record]:
    invoices: list[Record] = []
    for status in OPEN_STATUSES:
        invoices.extend(list_invoices(conn, status=status, limit=100))
    invoices.sort(key=lambda row: str(row.get("due_at") or row.get("number", "")))
    return invoices


def handle_payment(conn: sqlite3.Connection, form: Form, actor: str) -> str:
    """Record one payment against an open invoice; returns page body."""
    number = form.get("number", "").strip()
    if not number:
        raise ValidationError("choose the invoice this payment belongs to first")
    raw_amount = form.get("amount", "").strip()
    if not raw_amount:
        raise ValidationError(
            "amount is blank; type how much the customer paid, for example 100.00"
        )
    amount_cents = parse_cents(raw_amount, field="payment amount")
    if amount_cents <= 0:
        raise ValidationError(f"payment amount must be more than zero, got {raw_amount!r}")
    received_on = form.get("received_on", "").strip()
    received_at: str | None = None
    if received_on:
        day = parse_date(received_on, field="received date")
        received_at = f"{day.isoformat()}T00:00:00Z"
    payment = record_payment(
        conn,
        number,
        amount_cents=amount_cents,
        method=form.get("method", "").strip() or "bank",
        reference=form.get("reference", "").strip(),
        received_at=received_at,
        actor=actor,
    )
    invoice = next(
        (row for row in list_invoices(conn, limit=200) if row["number"] == number),
        None,
    )
    paid = webui_pages.money(invoice["paid_cents"]) if invoice else "?"
    message = (
        f"Payment of {webui_pages.money(payment['amount_cents'])} recorded on "
        f"invoice {payment['invoice_number']} by "
        f"{_METHOD_LABELS.get(str(payment['method']), payment['method'])}; "
        f"paid {paid}, remaining {webui_pages.money(payment['balance_cents'])} "
        f"(invoice is now "
        f"{webui_pages.invoice_status_label(invoice) if invoice else payment['invoice_status']})."
    )
    return payments_page(conn, message=message)


def _remembered_backup_directory(conn: sqlite3.Connection) -> str:
    """Folder of the last backup created here, or the plain default."""
    return db.get_setting(conn, _BACKUP_DIRECTORY_SETTING) or "backups"


def handle_backup(conn: sqlite3.Connection, form: Form, actor: str) -> str:
    """Create a verified backup file; returns page body."""
    directory = form.get("backup_directory", "").strip() or "backups"
    manifest = backup_module.create_backup(
        conn,
        directory=directory,
        actor=actor,
        label=form.get("label", "").strip(),
    )
    # Remember the chosen folder only once a backup really landed
    # there, so a later reload lists today's backup, not whatever
    # older files sit in the default folder.
    db.set_setting(conn, _BACKUP_DIRECTORY_SETTING, directory)
    message = (
        f"Backup created and verified: {manifest['filename']} "
        f"({manifest['size_bytes']} bytes) in {directory}. "
        "Use Trial restore below to prove it restores before you rely on it."
    )
    return payments_page(conn, message=message, backup_directory=directory)


def handle_trial_restore(conn: sqlite3.Connection, form: Form, actor: str) -> str:
    """Prove a backup restores, into a throwaway copy only.

    The live database behind ``conn`` is never touched: the backup
    is restored to a temporary file, its table counts are compared
    with the backup's own counts, and the copy is deleted.
    """
    raw_path = form.get("backup_path", "").strip()
    if not raw_path:
        raise ValidationError("choose a backup file to trial-restore first")
    source = Path(raw_path).expanduser()
    verification = backup_module.verify_database_file(source)
    if not verification["ok"]:
        raise DatabaseError(
            f"trial restore refused: {source.name} is not a usable backup "
            f"({'; '.join(verification['problems'])}); nothing was changed"
        )
    expected: dict[str, int] = dict(verification["table_counts"])
    with tempfile.TemporaryDirectory(prefix="frostline-trial-") as folder:
        trial = Path(folder) / "trial-restore.db"
        restored = backup_module.restore_backup(source, trial, actor=actor)
        actual: dict[str, int] = dict(restored["table_counts"])
        # restore_backup verified the source, then audited into the
        # copy; recount the copy itself for an honest comparison.
        recount = backup_module.verify_database_file(trial)
        if not recount["ok"]:
            raise DatabaseError(
                "trial restore failed: the restored copy did not verify "
                f"({'; '.join(recount['problems'])}); the live warehouse "
                "was not touched"
            )
        actual = dict(recount["table_counts"])
    mismatched = [
        f"{table}: backup {expected.get(table, 0)}, restored {actual.get(table, 0)}"
        for table in sorted(set(expected) | set(actual))
        if table != _AUDIT_TABLE and expected.get(table, 0) != actual.get(table, 0)
    ]
    if mismatched:
        raise DatabaseError(
            "trial restore failed: row counts differ ("
            + "; ".join(mismatched)
            + "); the live warehouse was not touched"
        )
    total_rows = sum(count for table, count in expected.items() if table != _AUDIT_TABLE)
    highlights = ", ".join(
        f"{table} {expected[table]}"
        for table in ("customers", "invoices", "payments", "lots", "orders")
        if expected.get(table)
    )
    message = (
        f"Trial restore passed for {source.name} in {source.parent}: "
        "restored into a temporary "
        f"copy, {len(expected)} tables checked and counts match "
        f"({total_rows} rows{'; ' + highlights if highlights else ''}). "
        "The live warehouse was not touched and the temporary copy was deleted."
    )
    return payments_page(conn, message=message, backup_directory=str(source.parent))


def _invoice_rows(conn: sqlite3.Connection) -> list[list[object]]:
    return [
        [
            webui_pages.link(f"/invoice?number={_esc(row['number'])}", str(row["number"])),
            row.get("customer_code", ""),
            webui_pages.invoice_status_label(row),
            row.get("due_at") or "",
            webui_pages.money(row.get("total_cents")),
            webui_pages.money(row.get("paid_cents")),
            webui_pages.money(row.get("balance_cents")),
        ]
        for row in _open_invoices(conn)
    ]


def _payment_form(conn: sqlite3.Connection) -> str:
    open_invoices = _open_invoices(conn)
    if not open_invoices:
        return (
            "<h2>Record a payment</h2>"
            "<p>No issued invoices are waiting for payment. Issue an "
            "invoice on the Billing page first.</p>"
        )
    options = "".join(
        f"<option value='{_esc(row['number'])}'>{_esc(row['number'])} - "
        f"{_esc(row.get('customer_code', ''))}, remaining "
        f"{webui_pages.money(row.get('balance_cents'))}</option>"
        for row in open_invoices
    )
    methods = "".join(
        f"<option value='{_esc(method)}'>{_esc(_METHOD_LABELS.get(method, method))}</option>"
        for method in PAYMENT_METHODS
    )
    return (
        "<h2>Record a payment</h2>"
        "<form method='post' action='/payments/record'>"
        + webui_pages.token_field()
        + f"<label>Invoice <select name='number'>{options}</select></label>"
        "<label>Amount paid <input name='amount' placeholder='100.00'></label>"
        "<label>Date received (YYYY-MM-DD, blank = today) "
        "<input name='received_on'></label>"
        f"<label>How they paid <select name='method'>{methods}</select></label>"
        "<label>Reference (bank reference, check number) "
        "<input name='reference'></label>"
        "<button>Record payment</button></form>"
        "<p>Paying more than the remaining balance is refused with the "
        "exact balance shown; credit the difference on a future invoice.</p>"
    )


def _recent_payments(conn: sqlite3.Connection) -> str:
    rows: list[list[object]] = [
        [
            str(row.get("received_at", ""))[:10],
            row.get("invoice_number", ""),
            row.get("customer_code", ""),
            _METHOD_LABELS.get(str(row.get("method", "")), row.get("method", "")),
            row.get("reference", ""),
            webui_pages.money(row.get("amount_cents")),
        ]
        for row in list_payments(conn, limit=20)
    ]
    return "<h2>Recent payments</h2>" + webui_pages.table(
        ["Received", "Invoice", "Customer", "Method", "Reference", "Amount"], rows
    )


def _backup_section(backup_directory: str) -> str:
    entries = backup_module.list_backups(backup_directory)
    rows: list[list[object]] = []
    for index, entry in enumerate(entries):
        trial_form = webui_pages.Safe(
            "<form method='post' action='/backup/trial-restore'>"
            + webui_pages.token_field()
            + f"<input type='hidden' name='backup_path' value='{_esc(entry['path'])}'>"
            "<button>Trial restore</button></form>"
        )
        # Newest first; say so on the row itself so nobody proves an
        # older backup by mistake after reloading the page.
        filename = str(entry.get("filename", ""))
        if index == 0:
            filename += " (newest)"
        rows.append(
            [
                filename,
                entry.get("modified_at", ""),
                entry.get("size_bytes", ""),
                "verified" if entry.get("manifest_ok") else "check needed",
                trial_form,
            ]
        )
    listing_note = (
        f"<p>Showing backups in folder {_esc(backup_directory)}, "
        "newest first. Trial restore proves the file named on its "
        "own row.</p>"
        if entries
        else f"<p>No backups found in folder {_esc(backup_directory)} yet.</p>"
    )
    return (
        "<h2>Backup</h2>"
        "<p>A backup is a verified copy of the whole warehouse database. "
        "Trial restore proves a backup opens and restores into a temporary "
        "copy with matching row counts; it never touches the live warehouse.</p>"
        + listing_note
        + "<form method='post' action='/backup/create'>"
        + webui_pages.token_field()
        + "<label>Backup folder <input name='backup_directory' "
        f"value='{_esc(backup_directory)}'></label>"
        "<label>Label (optional, for example month end) <input name='label'></label>"
        "<button>Create backup</button></form>"
        + webui_pages.table(["Backup file", "Created", "Bytes", "Manifest", "Prove it"], rows)
    )


def payments_page(
    conn: sqlite3.Connection,
    *,
    message: str = "",
    backup_directory: str | None = None,
) -> str:
    """Payments page body: open invoices, payment form, backup tools.

    With no folder named, the folder of the last backup created on
    this screen is shown again, so reloading the page cannot swap
    today's backup for older ones in the default folder.
    """
    if backup_directory is None:
        backup_directory = _remembered_backup_directory(conn)
    body = webui_pages.banner(message)
    body += "<h2>Invoices waiting for payment</h2>" + webui_pages.table(
        ["Invoice", "Customer", "Status", "Due", "Total", "Paid", "Remaining"],
        _invoice_rows(conn),
    )
    body += _payment_form(conn)
    body += _recent_payments(conn)
    body += _backup_section(backup_directory)
    return body
