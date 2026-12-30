"""File-import and invoice pages for the local Frostline screen.

Rendering only, like the rest of the screen: the import page shows
the check-first result and its per-row guidance, and the invoice
pages show totals, lines, and the issue/void buttons for the
invoice's current state. Actions live in :mod:`frostline.webui`
and :mod:`frostline.webui_billing`. These pages are re-exported
from :mod:`frostline.webui_pages`.
"""

from __future__ import annotations

from urllib.parse import quote

from frostline.webui_pages_common import (
    Record,
    banner,
    esc,
    invoice_status_label,
    link,
    money,
    table,
    token_field,
)

__all__ = ["import_page", "invoice_page", "invoices_page"]


def import_page(
    *,
    entities: tuple[str, ...],
    summary: Record | None = None,
    message: str = "",
    error: bool = False,
) -> str:
    """CSV upload with check-first default and per-row error guidance."""
    # After a check, keep what the operator stated selected: fixing
    # the file and checking again must not mean restating the file
    # kind, entry kind, and reference -- or ticking Apply on a form
    # that silently reset to the first file kind.
    chosen_entity = str(summary.get("entity", "")) if summary else ""
    chosen_kind = str(summary.get("entry_kind", "")) if summary else ""
    chosen_reference = str(summary.get("authorization_number", "")) if summary else ""
    options = "".join(
        f"<option value='{esc(name)}'"
        f"{' selected' if name == chosen_entity else ''}>{esc(name)}</option>"
        for name in entities
    )
    result = ""
    if summary is not None:
        errors = summary.get("errors", [])
        error_rows: list[list[object]] = [
            [
                entry.get("line", entry.get("row", "")),
                entry.get("error", ""),
                entry.get("guidance", ""),
            ]
            for entry in errors
        ]
        if summary.get("applied"):
            counts = (
                f"{esc(summary.get('created', 0))} created, "
                f"{esc(summary.get('updated', 0))} updated, "
                f"{esc(summary.get('skipped', 0))} skipped, "
            )
            applied = "applied to the warehouse"
        else:
            counts = "check only: nothing was created, "
            applied = "not applied"
        stated = ""
        if summary.get("entity") == "stock":
            stated = (
                f"<p>Stated as {esc(summary.get('entry_kind', ''))}"
                + (
                    f" under reference {esc(summary.get('authorization_number', ''))}"
                    if summary.get("authorization_number")
                    else ""
                )
                + (", with receiving fees charged" if summary.get("charge_receiving") else "")
                + ".</p>"
            )
        warnings = "".join(
            f"<p>Warning: {esc(warning)}.</p>" for warning in summary.get("warnings", [])
        )
        if (
            summary.get("applied")
            and errors
            and summary.get("entity") == "stock"
            and summary.get("entry_kind") == "receiving"
        ):
            # Applying the good rows spends the authorization: the
            # corrected file cannot reuse it, so say so while the
            # operator can still see which rows remain.
            warnings += (
                f"<p>Warning: reference "
                f"{esc(summary.get('authorization_number', ''))} is now spent -- "
                "an authorization number can be received only once, so the "
                "corrected file cannot be imported under it again. Receive "
                "only the remaining rows, under a new authorization number "
                "from the delivery paperwork.</p>"
            )
        result = (
            f"<h2>Result for {esc(summary.get('entity', ''))}</h2>"
            + stated
            + f"<p>{esc(summary.get('total_rows', 0))} rows read, "
            + counts
            + f"{len(errors)} row(s) with problems. This import was {applied}.</p>"
            + warnings
            + table(["CSV line", "Problem", "How to fix it"], error_rows)
        )
    return (
        banner(message, error=error)
        # The result first: after pressing Check the page reloads at
        # the top, and the problems are what the operator came for.
        + result
        + "<p>Upload a CSV file from a spreadsheet. Frostline checks every row "
        "first and tells you the line number of each problem. Nothing is "
        "changed unless you choose to apply it.</p>"
        + "<form method='post' action='/import' enctype='multipart/form-data'>"
        + token_field()
        + f"<label>What is in the file? <select name='entity'>{options}</select></label>"
        + "<fieldset><legend>Stock files only: say what this file is</legend>"
        + "<label>Entry kind <select name='entry_kind'>"
        + "<option value=''>Choose for a stock file</option>"
        + "<option value='receiving'"
        + (" selected" if chosen_kind == "receiving" else "")
        + ">Receiving: a delivery</option>"
        + "<option value='opening'"
        + (" selected" if chosen_kind == "opening" else "")
        + ">Opening balance</option>"
        + "</select></label>"
        + "<label>Reference / authorization number "
        + f"<input name='reference' value='{esc(chosen_reference)}' "
        + "autocomplete='off'></label>"
        + "<p>For a delivery, the reference is the authorization number on "
        + "its paperwork; it can be received only once. For opening balance, "
        + "name the reference the opening stock is booked under.</p>"
        + "<label><input type='checkbox' name='charge_receiving' value='1' "
        + ("checked " if summary and summary.get("charge_receiving") else "")
        + "style='min-width:auto'> Charge receiving fees for this opening "
        + "balance (opening balance only)</label></fieldset>"
        + "<label>CSV file <input type='file' name='csv_file' accept='.csv,text/csv'></label>"
        + "<label>Or paste the CSV here <textarea name='csv_text' rows='8' cols='70'>"
        + "</textarea></label>"
        + "<label><input type='checkbox' name='apply' value='1' style='min-width:auto'> "
        + "Apply the good rows (leave unticked to only check the file)</label>"
        + "<button>Check / import file</button></form>"
    )


def invoices_page(*, invoices: list[Record]) -> str:
    rows: list[list[object]] = [
        [
            link(
                f"/invoice?number={quote(str(row.get('number', '')))}", str(row.get("number", ""))
            ),
            row.get("customer_code", ""),
            invoice_status_label(row),
            f"{row.get('period_start', '')} to {row.get('period_end', '')}",
            money(row.get("total_cents")),
            money(row.get("paid_cents")),
        ]
        for row in invoices
    ]
    return "<h2>Invoices</h2>" + table(
        ["Invoice", "Customer", "Status", "Period", "Total", "Paid"], rows
    )


def invoice_page(*, invoice: Record) -> str:
    line_rows: list[list[object]] = [
        [
            line.get("kind", ""),
            line.get("description", ""),
            line.get("qty_units", ""),
            money(line.get("unit_cents")),
            money(line.get("amount_cents")),
        ]
        for line in invoice.get("lines", [])
    ]
    due = str(invoice.get("due_at") or "")
    due_line = f"Issued {esc(str(invoice.get('issued_at') or '')[:10])}, " if due else ""
    if due:
        due_line += f"<strong>payment due {esc(due)}</strong><br>"
    return (
        f"<p>Customer {esc(invoice.get('customer_code', ''))} - "
        f"status <strong>{esc(invoice_status_label(invoice))}</strong><br>"
        f"Period {esc(invoice.get('period_start', ''))} to "
        f"{esc(invoice.get('period_end', ''))}<br>"
        + due_line
        + f"Subtotal {money(invoice.get('subtotal_cents'))}, "
        f"tax {money(invoice.get('tax_cents'))}, "
        f"<strong>total {money(invoice.get('total_cents'))}</strong>, "
        f"paid {money(invoice.get('paid_cents'))}</p>"
        "<p>Billing days are counted in UTC and end at midnight UTC.</p>"
        + table(["Kind", "Description", "Units", "Unit price", "Amount"], line_rows)
        + _issue_form(invoice)
        + _void_form(invoice)
    )


def _issue_form(invoice: Record) -> str:
    """Issue button on a draft, where creating the draft lands you."""
    if invoice.get("status") != "draft":
        return ""
    number = esc(invoice.get("number", ""))
    return (
        "<p>This invoice is still a draft. Check the lines above, then "
        "issue it to send it to the customer.</p>"
        "<form method='post' action='/billing/issue'>"
        + token_field()
        + f"<input type='hidden' name='number' value='{number}'>"
        "<button>Issue invoice</button></form>"
    )


def _void_form(invoice: Record) -> str:
    """Void button on an unpaid invoice, the correction path.

    A draft made for the wrong period blocks billing that period
    again until it is voided, so the way out belongs on the invoice
    itself. Paid or part-paid invoices get no button: money already
    received needs a refund trail, not a void.
    """
    if invoice.get("status") not in ("draft", "issued", "overdue"):
        return ""
    if int(invoice.get("paid_cents") or 0) > 0:
        return ""
    number = esc(invoice.get("number", ""))
    return (
        "<p>Wrong period or wrong charges? Void this invoice, then "
        "bill the period again from the Billing page. The voided "
        "invoice stays on record.</p>"
        "<form method='post' action='/billing/void'>"
        + token_field()
        + f"<input type='hidden' name='number' value='{number}'>"
        "<button>Void invoice</button></form>"
    )
