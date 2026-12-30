"""Customer returns: authorization, receiving, inspection, credit.

A return authorization (RMA) is raised against a customer, optionally
linked to a shipped order, with one line per product. Returned units
are received into a quarantine location under a dedicated lot
(``<RMA number>-L<line id>``, status ``quarantine``) so nothing comes
back into sellable stock on trust. Inspection then dispositions
received units per line:

- ``restock`` moves units to a sibling ``-RST`` lot with status
  ``available``; an expiry date in the future is required, because a
  returned case with no date must not re-enter FEFO allocation.
- ``quarantine`` keeps units in the quarantine lot with a reason.
- ``dispose`` writes units off with a ``dispose`` ledger row and a
  resolved damage event, mirroring damaged-goods handling.

Order lines carry no goods price in Frostline (billing charges for
storage and handling), so the declared unit value is captured on the
return line at authorization time, from the customer's order or
invoice paperwork. The suggested credit is the restocked value less
the restocking fee (basis points, rounded half-up); quarantined and
disposed units earn no credit. Issuing the credit itself stays with
billing: the RMA only records the credit note number once issued,
after checking it belongs to the same customer.

Every state check is re-read inside the write transaction, and every
stock change writes a signed movement row, so ``verify_inventory``
reconciles return lots like any other. Authorization lives in
:mod:`frostline.returns_authorize`; row lookups and payload shaping
live in :mod:`frostline.returns_rows`,
reading and receiving live in :mod:`frostline.returns_receive` and
are re-exported here, inspection, closing, and credit-note recording
live in :mod:`frostline.returns_inspection`, reports in
:mod:`frostline.returns_reports`.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline.errors import StateError
from frostline.returns_rows import _line_dict  # noqa: F401
from frostline.returns_rows import _line_rows as _line_rows  # noqa: PLC0414
from frostline.returns_rows import _return_dict as _return_dict  # noqa: PLC0414
from frostline.returns_rows import _return_row as _return_row  # noqa: PLC0414
from frostline.returns_rows import _suggested_credit as _suggested_credit  # noqa: PLC0414
from frostline.timeutil import now_ts

RETURN_STATUSES = ("authorized", "received", "inspected", "closed", "cancelled")
DISPOSITIONS = ("restock", "quarantine", "dispose")
TERMINAL_STATUSES = ("closed", "cancelled")

audit_return = audit.entity_recorder("return_authorization", "return")


def _require_status(rma: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    if str(rma["status"]) not in allowed:
        raise StateError(
            f"return {rma['number']} is {rma['status']}; cannot {action} "
            f"(requires {' or '.join(allowed)})"
        )


def _refresh_status(conn: sqlite3.Connection, return_id: int) -> str:
    """Advance authorized -> received -> inspected from line counters."""
    rma = conn.execute(
        "SELECT status FROM return_authorizations WHERE id = ?", (return_id,)
    ).fetchone()
    current = str(rma["status"])
    if current in TERMINAL_STATUSES:
        return current
    totals = conn.execute(
        "SELECT COALESCE(SUM(expected_qty), 0) AS expected, "
        "COALESCE(SUM(received_qty), 0) AS received, "
        "COALESCE(SUM(restocked_qty + quarantined_qty + disposed_qty), 0) "
        "AS dispositioned FROM return_lines WHERE return_id = ?",
        (return_id,),
    ).fetchone()
    if int(totals["received"]) == 0:
        new_status = "authorized"
    elif int(totals["received"]) == int(totals["expected"]) and int(totals["dispositioned"]) == int(
        totals["received"]
    ):
        new_status = "inspected"
    else:
        new_status = "received"
    stamp = ""
    if new_status == "inspected" and current != "inspected":
        stamp = ", inspected_at = ?"
    params: list[object] = [new_status, now_ts()]
    if stamp:
        params.append(now_ts())
    params.append(return_id)
    conn.execute(
        f"UPDATE return_authorizations SET status = ?, updated_at = ?{stamp} "  # noqa: S608
        "WHERE id = ?",
        params,
    )
    return new_status


# Authorization lives in returns_authorize (split for size), which
# imports the audit recorder above from this module; reading and
# receiving live in returns_receive (split for size),
# which imports the row helpers above from this module; the re-export
# therefore has to come after those definitions.
from frostline.returns_authorize import (  # noqa: E402,F401
    _linked_order,
    _next_number,
    _prepare_lines,
)
from frostline.returns_authorize import authorize_return as authorize_return  # noqa: E402, PLC0414
from frostline.returns_receive import _line_for_sku as _line_for_sku  # noqa: E402, PLC0414
from frostline.returns_receive import get_return as get_return  # noqa: E402, PLC0414
from frostline.returns_receive import list_returns as list_returns  # noqa: E402, PLC0414
from frostline.returns_receive import receive_return as receive_return  # noqa: E402, PLC0414
