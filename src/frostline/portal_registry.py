"""Statement pack registry: numbering, presentation, registration.

The registry half of :mod:`frostline.portal`: allocating the next
``PACK-YYYY-NNNN`` number, presenting a registered pack row with
its customer code, and inserting or reusing the registry row keyed
on customer + period + content hash, so a regeneration over
unchanged data reuses the existing pack number. Pack export stays
in the parent module, which re-exports these helpers (and the
shared ``Connection`` / ``Record`` aliases) so existing imports --
including ``portal_verify`` reading ``_present_pack`` back through
``portal`` -- keep working.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog import require_customer
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import actor_name

Connection = sqlite3.Connection
Record = dict[str, Any]


def _next_number(conn: Connection, period_end: str) -> str:
    """Next ``PACK-YYYY-NNNN`` for the period-end year.

    Reconciled against numbers already issued; imported suffixes that
    are not plain short digits are ignored rather than crashing the
    numbering (the claims precedent).
    """
    prefix = f"PACK-{period_end[:4]}-"
    rows = conn.execute(
        "SELECT number FROM portal_packs WHERE number LIKE ?", (prefix + "%",)
    ).fetchall()
    highest = max(
        (
            int(str(row["number"])[len(prefix) :])
            for row in rows
            if str(row["number"])[len(prefix) :].isdigit()
            and len(str(row["number"])[len(prefix) :]) <= 10
        ),
        default=0,
    )
    return f"{prefix}{highest + 1:04d}"


def _present_pack(conn: Connection, row: sqlite3.Row) -> Record:
    result = row_to_dict(row)
    customer = conn.execute(
        "SELECT code FROM customers WHERE id = ?", (row["customer_id"],)
    ).fetchone()
    result["customer_code"] = str(customer["code"]) if customer is not None else None
    return result


def _register_pack(
    conn: Connection,
    document: Record,
    manifest: Record,
    *,
    directory: str,
    actor: str | None,
) -> tuple[Record, bool]:
    """Insert or reuse the registry row; returns (pack, regenerated)."""
    customer = require_customer(conn, str(document["customer"]["code"]))
    statement = document["statement"]
    existing = conn.execute(
        "SELECT * FROM portal_packs WHERE customer_id = ? AND period_start = ? "
        "AND period_end = ? AND content_sha256 = ?",
        (
            int(customer["id"]),
            document["period_start"],
            document["period_end"],
            manifest["content_sha256"],
        ),
    ).fetchone()
    stamp = now_ts()
    if existing is not None:
        conn.execute(
            "UPDATE portal_packs SET directory = ?, updated_at = ? WHERE id = ?",
            (directory, stamp, int(existing["id"])),
        )
        row = conn.execute(
            "SELECT * FROM portal_packs WHERE id = ?", (int(existing["id"]),)
        ).fetchone()
        return _present_pack(conn, row), True
    number = _next_number(conn, str(document["period_end"]))
    cursor = conn.execute(
        "INSERT INTO portal_packs (number, customer_id, period_start, period_end, "
        "content_sha256, file_count, total_bytes, opening_balance_cents, "
        "closing_balance_cents, net_owed_cents, directory, generated_by, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            number,
            int(customer["id"]),
            document["period_start"],
            document["period_end"],
            manifest["content_sha256"],
            len(manifest["files"]),
            sum(int(entry["bytes"]) for entry in manifest["files"]),
            int(statement["opening_balance_cents"]),
            int(statement["closing_balance_cents"]),
            int(statement["net_owed_cents"]),
            directory,
            actor_name(actor),
            stamp,
            stamp,
        ),
    )
    row = conn.execute(
        "SELECT * FROM portal_packs WHERE id = ?", (int(cursor.lastrowid or 0),)
    ).fetchone()
    return _present_pack(conn, row), False
