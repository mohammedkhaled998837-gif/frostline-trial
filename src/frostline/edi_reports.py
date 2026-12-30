"""EDI read side: staged interchanges and traffic summary.

Staging and applying live in :mod:`frostline.edi`; this module lists
and shows staged interchanges with their per-segment errors and
summarizes EDI traffic. The outbound 945 warehouse shipping advice
lives in :mod:`frostline.edi_advice` and is re-exported here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.edi_schema import require_edi_schema
from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.validation import presented_page, require_positive_int, status_search_clauses

INTERCHANGE_STATUSES = ("staged", "partial", "applied", "rejected")


def list_interchanges(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Staged interchanges, newest first, with order outcome counts."""
    require_edi_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=INTERCHANGE_STATUSES,
        field="status",
        search=search,
        search_columns=("sender_id", "control_number", "source_name"),
    )
    return presented_page(
        conn,
        "SELECT i.*, "
        "(SELECT COUNT(*) FROM edi_staged_orders s WHERE s.interchange_id = i.id) "
        "AS order_count, "
        "(SELECT COUNT(*) FROM edi_staged_orders s WHERE s.interchange_id = i.id "
        "AND s.status = 'applied') AS applied_count, "
        "(SELECT COUNT(*) FROM edi_staged_orders s WHERE s.interchange_id = i.id "
        "AND s.status = 'error') AS error_order_count "
        "FROM edi_interchanges i",
        clauses,
        params,
        order_by="i.id DESC",
        limit=limit,
        offset=offset,
        present=row_to_dict,
    )


def get_interchange(conn: sqlite3.Connection, interchange_id: int) -> dict[str, Any]:
    """One interchange with staged orders, lines, and segment errors."""
    require_edi_schema(conn)
    interchange_id = require_positive_int(interchange_id, field="interchange id")
    row = conn.execute("SELECT * FROM edi_interchanges WHERE id = ?", (interchange_id,)).fetchone()
    if row is None:
        raise NotFoundError("edi interchange", interchange_id)
    result = row_to_dict(row)
    orders: list[dict[str, Any]] = []
    for staged in conn.execute(
        "SELECT * FROM edi_staged_orders WHERE interchange_id = ? ORDER BY id",
        (interchange_id,),
    ):
        entry = row_to_dict(staged)
        entry["lines"] = [
            row_to_dict(line)
            for line in conn.execute(
                "SELECT line_number, sku, qty_units, uom FROM edi_staged_lines "
                "WHERE staged_order_id = ? ORDER BY line_number, id",
                (staged["id"],),
            )
        ]
        orders.append(entry)
    result["orders"] = orders
    result["errors"] = [
        row_to_dict(error)
        for error in conn.execute(
            "SELECT staged_order_id, segment_index, segment_tag, segment_text, "
            "message FROM edi_segment_errors WHERE interchange_id = ? "
            "ORDER BY segment_index, id",
            (interchange_id,),
        )
    ]
    return result


def edi_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Traffic summary: interchanges and staged orders by status."""
    require_edi_schema(conn)
    by_status = dict.fromkeys(INTERCHANGE_STATUSES, 0)
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM edi_interchanges GROUP BY status"):
        by_status[str(row["status"])] = int(row["n"])
    staged = {"staged": 0, "error": 0, "applied": 0}
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM edi_staged_orders GROUP BY status"):
        staged[str(row["status"])] = int(row["n"])
    totals = conn.execute(
        "SELECT (SELECT COUNT(*) FROM edi_segment_errors) AS segment_errors, "
        "(SELECT COUNT(*) FROM edi_acknowledgements) AS acknowledgements"
    ).fetchone()
    return {
        "interchanges": by_status,
        "interchange_count": sum(by_status.values()),
        "staged_orders": staged,
        "segment_errors": int(totals["segment_errors"]),
        "acknowledgements": int(totals["acknowledgements"]),
    }


from frostline.edi_advice import DEFAULT_SENDER_ID as DEFAULT_SENDER_ID  # noqa: E402, PLC0414
from frostline.edi_advice import _audit_order as _audit_order  # noqa: E402, PLC0414
from frostline.edi_advice import _edi_id as _edi_id  # noqa: E402, PLC0414
from frostline.edi_advice import _edi_text as _edi_text  # noqa: E402, PLC0414
from frostline.edi_advice import _receiver_for as _receiver_for  # noqa: E402, PLC0414
from frostline.edi_advice import generate_945 as generate_945  # noqa: E402, PLC0414
from frostline.edi_advice import list_acknowledgements as list_acknowledgements  # noqa: E402, PLC0414
