"""Acknowledgement tracking for approved documents.

When a procedure changes, the people who work to it must read the
new version. A requirement row is created per worker per version;
the worker's confirmation stamps it. A new version starts a fresh
set of requirements -- yesterday's acknowledgement of version 3
says nothing about version 4 -- and the old rows stay as history.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_one, transaction
from frostline.documents_common import _audit, _row
from frostline.documents_schema import require_documents_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import require_code


def _worker_row(conn: sqlite3.Connection, worker_code: str) -> sqlite3.Row:
    code = require_code(worker_code, field="worker code")
    row = fetch_one(conn, "SELECT * FROM labour_workers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError("worker", code)
    return row


def _approved_document_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """The document row, refusing unless it is approved.

    Both requiring and recording an acknowledgement apply to the
    approved current version only, with the same refusal.
    """
    row = _row(conn, number)
    if row["status"] != "approved":
        raise StateError(
            f"document {row['number']} is {row['status']}; "
            "only an approved document can be acknowledged"
        )
    return row


def _require_active_worker(worker: sqlite3.Row, refusal: str) -> None:
    """Refuse a non-active worker; ``refusal`` completes the message."""
    if worker["status"] != "active":
        raise StateError(f"worker {worker['code']} is {worker['status']} {refusal}")


def require_acknowledgements(
    conn: sqlite3.Connection,
    number: str,
    *,
    worker_codes: list[str],
    actor: str | None = None,
) -> dict[str, Any]:
    """Require named workers to acknowledge the current version.

    Only an approved document can be acknowledged. Workers already
    required for this version are skipped and counted, so re-running
    a team list after adding one person is safe.
    """
    require_documents_schema(conn)
    if not isinstance(worker_codes, list) or not worker_codes:
        raise ValidationError("worker_codes must be a non-empty list of worker codes")
    if len(worker_codes) > 1000:
        raise ValidationError("at most 1000 workers per acknowledgement request")
    stamp = now_ts()
    with transaction(conn):
        row = _approved_document_row(conn, number)
        created = 0
        skipped = 0
        seen: set[str] = set()
        for worker_code in worker_codes:
            worker = _worker_row(conn, worker_code)
            if str(worker["code"]) in seen:
                skipped += 1
                continue
            seen.add(str(worker["code"]))
            _require_active_worker(worker, "and cannot be required to acknowledge")
            cursor = conn.execute(
                "INSERT OR IGNORE INTO document_acknowledgements "
                "(document_id, version_no, worker_id, required_at) VALUES (?, ?, ?, ?)",
                (row["id"], row["current_version"], worker["id"], stamp),
            )
            if cursor.rowcount == 1:
                created += 1
            else:
                skipped += 1
        _audit(
            conn,
            actor,
            "documents.ack.require",
            str(row["number"]),
            {"version_no": int(row["current_version"]), "created": created, "skipped": skipped},
        )
        return {
            "number": row["number"],
            "version_no": int(row["current_version"]),
            "created": created,
            "skipped": skipped,
        }


def acknowledge(
    conn: sqlite3.Connection,
    number: str,
    *,
    worker_code: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Stamp one worker's acknowledgement of the current version."""
    require_documents_schema(conn)
    stamp = now_ts()
    with transaction(conn):
        row = _approved_document_row(conn, number)
        worker = _worker_row(conn, worker_code)
        _require_active_worker(worker, "and cannot acknowledge")
        ack = fetch_one(
            conn,
            "SELECT * FROM document_acknowledgements "
            "WHERE document_id = ? AND version_no = ? AND worker_id = ?",
            (row["id"], row["current_version"], worker["id"]),
        )
        if ack is None:
            raise StateError(
                f"worker {worker['code']} is not required to acknowledge "
                f"document {row['number']} version {row['current_version']}"
            )
        if ack["acknowledged_at"]:
            raise ConflictError(
                f"worker {worker['code']} already acknowledged document "
                f"{row['number']} version {row['current_version']}"
            )
        cursor = conn.execute(
            "UPDATE document_acknowledgements SET acknowledged_at = ? "
            "WHERE id = ? AND acknowledged_at = ''",
            (stamp, ack["id"]),
        )
        if cursor.rowcount != 1:
            raise StateError("acknowledgement changed underneath this operation")
        _audit(
            conn,
            actor,
            "documents.ack.record",
            str(row["number"]),
            {"version_no": int(row["current_version"]), "worker_code": worker["code"]},
        )
        return {
            "number": row["number"],
            "version_no": int(row["current_version"]),
            "worker_code": worker["code"],
            "acknowledged_at": stamp,
        }
