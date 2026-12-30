"""Orders-file import on the operator screen.

Customers send orders as a spreadsheet file; before this page the
screen could only type one order at a time and the file had to go
through the command line. This module is the screen half only: it
renders the upload form and the per-row result, and hands the file
text to :func:`frostline.interchange_orders.import_orders`, the same
importer the CLI uses, so the screen can never accept an order the
CLI would refuse.

Check-first is the default: submitting the form validates every row
and creates nothing. Only ticking "create the good orders" applies
the file, and even then each order is created whole or not at all,
with every problem row listed next to plain-language fix guidance.

Routing (wired by the parent in :mod:`frostline.webui`):

- ``GET /orders/import`` -> :func:`orders_import_page`
- ``POST /orders/import`` -> :func:`handle_orders_import`
  (multipart or urlencoded form; fields ``csv_file``/``csv_text``,
  ``apply``, ``on_duplicate``)

Both return page-body HTML for ``webui_pages.page`` to wrap.
"""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import quote

from frostline import interchange_orders, webui_pages
from frostline.errors import ValidationError

Record = dict[str, Any]

_COLUMNS = "reference, customer_code, sku, qty"
_OPTIONAL_COLUMNS = "requested_ship_at, carrier, priority, note"


_GUIDANCE: tuple[tuple[str | tuple[str, ...], str], ...] = (
    (
        "duplicate of row",
        "This line is pasted twice in the file itself; nothing is "
        "recorded yet. Delete the repeated line and check again -- "
        "keeping both would double the quantity.",
    ),
    (
        "already exists",
        "This order reference is already recorded, so importing it again "
        "would double-book it. Remove the repeated rows, or tick "
        "'skip orders that already exist' if re-running the file is intended.",
    ),
    ("not found", "Check the customer or product code spelling, or add that record first."),
    (
        "whole number",
        "Quantities must be whole numbers; a blank quantity cell is not guessed.",
    ),
    (
        ("date", "timestamp", "ship"),
        "Write the ship time like 2026-12-29T14:00:00Z (year-month-day, then time).",
    ),
    ("contradicts", "Rows with the same order reference must name the same customer."),
    ("closed", "That customer account is closed; check with the office before ordering."),
    (
        ("column", "header", "empty"),
        f"The first row must name the columns: {_COLUMNS} (optional: {_OPTIONAL_COLUMNS}).",
    ),
)


def guidance(error: str) -> str:
    """Plain-language correction hint for one orders-file problem."""
    lowered = error.lower()
    for needles, hint in _GUIDANCE:
        if any(
            needle in lowered for needle in (needles if isinstance(needles, tuple) else (needles,))
        ):
            return hint
    return "Correct this order in the spreadsheet and check the file again."


def _result(summary: Record) -> str:
    errors = summary.get("errors", [])
    error_rows: list[list[object]] = [
        [entry.get("reference", ""), entry.get("error", ""), guidance(str(entry.get("error", "")))]
        for entry in errors
    ]
    created = [str(ref) for ref in summary.get("created", [])]
    skipped = [str(ref) for ref in summary.get("skipped", [])]
    if summary.get("dry_run"):
        outcome = (
            f"Check only: nothing was created. {len(created)} order(s) would be "
            f"created as drafts, {len(skipped)} skipped, {len(errors)} problem(s) found."
        )
    else:
        outcome = (
            f"{len(created)} draft order(s) created, {len(skipped)} skipped, "
            f"{len(errors)} problem(s). Created orders still need confirming "
            "before stock is reserved."
        )
    created_links = ""
    if created and not summary.get("dry_run"):
        links = ", ".join(str(webui_pages.link(f"/order?ref={quote(ref)}", ref)) for ref in created)
        created_links = f"<p>Created: {links}</p>"
    elif created:
        created_links = f"<p>Would create: {webui_pages.esc(', '.join(created))}</p>"
    skipped_text = (
        f"<p>Skipped (already recorded): {webui_pages.esc(', '.join(skipped))}</p>"
        if skipped
        else ""
    )
    return (
        "<h2>Result</h2>"
        f"<p>{webui_pages.esc(summary.get('total_orders', 0))} order(s) read from the file. "
        f"{webui_pages.esc(outcome)}</p>"
        + created_links
        + skipped_text
        + webui_pages.table(["Order", "Problem", "How to fix it"], error_rows)
    )


def orders_import_page(
    *,
    summary: Record | None = None,
    message: str = "",
    error: bool = False,
    skip_duplicates: bool = False,
) -> str:
    """Upload form for an orders CSV, check-first by default."""
    return (
        webui_pages.banner(message, error=error)
        # The result first: after pressing Check the page reloads at
        # the top, and the problems are what the operator came for.
        + (_result(summary) if summary is not None else "")
        + "<p>Upload the customer's orders file. One row per order line; rows "
        "with the same reference form one order. Frostline checks every row "
        "first and tells you which order each problem belongs to. Nothing is "
        "created unless you choose to apply it.</p>"
        + f"<p>Columns: <code>{_COLUMNS}</code>; optional: "
        + f"<code>{_OPTIONAL_COLUMNS}</code>.</p>"
        + "<form method='post' action='/orders/import' enctype='multipart/form-data'>"
        + webui_pages.token_field()
        + "<label>Orders CSV file <input type='file' name='csv_file' "
        + "accept='.csv,text/csv'></label>"
        + "<label>Or paste the CSV here <textarea name='csv_text' rows='8' cols='70'>"
        + "</textarea></label>"
        + "<label><input type='checkbox' name='apply' value='1' style='min-width:auto'> "
        + "Create the good orders as drafts (leave unticked to only check the file)</label>"
        + "<label><input type='checkbox' name='skip_duplicates' value='1' "
        + ("checked " if skip_duplicates else "")
        + "style='min-width:auto'> Skip orders that already exist instead of "
        + "reporting them as problems</label>"
        + "<button>Check / import orders file</button></form>"
    )


def handle_orders_import(conn: sqlite3.Connection, form: dict[str, str], actor: str) -> str:
    """Check or apply an uploaded orders CSV; returns the page body.

    ``form`` is the parsed form mapping (the parent's multipart parser
    already folds an uploaded ``csv_file`` into ``csv_text``). Raises
    :class:`ValidationError` for an empty upload or a file whose
    header cannot be read at all; per-order problems come back in the
    rendered result instead of raising.
    """
    text = form.get("csv_text", "")
    if not text.strip():
        raise ValidationError("choose an orders CSV file or paste the CSV text first")
    apply_rows = form.get("apply") == "1"
    skip_duplicates = form.get("skip_duplicates") == "1"
    summary = interchange_orders.import_orders(
        conn,
        text,
        feed_format="csv",
        on_duplicate="skip" if skip_duplicates else "error",
        dry_run=not apply_rows,
        actor=actor,
    )
    # Keep the skip choice for the retry; Apply deliberately starts
    # unticked again so creating drafts is always a fresh decision.
    return orders_import_page(summary=summary, skip_duplicates=skip_duplicates)


__all__ = ["guidance", "handle_orders_import", "orders_import_page"]
