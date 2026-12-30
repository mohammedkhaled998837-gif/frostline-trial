"""Claim evidence: citing the records behind a spoilage incident.

Split from ``claims``: that module keeps claim creation and the
policy, lifecycle, and line-editing re-exports, while citing an
excursion, nonconformance, or other record as evidence for a claim
lives here. ``claims`` re-exports ``add_evidence``, so existing
imports keep working.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import (
    EVIDENCE_KINDS,
    TERMINAL_STATUSES,
    _audit,
    _claim_dict,
    _claim_row,
    require_str,
)
from frostline.claims_schema import require_claims_schema
from frostline.errors import ConflictError, NotFoundError, StateError
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_choice, require_text

__all__ = [
    "add_evidence",
]


def add_evidence(
    conn: sqlite3.Connection,
    number: str,
    *,
    kind: str,
    reference: str,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Cite an excursion, nonconformance, or other record as evidence.

    References are stored as data exactly as cited. An excursion
    reference that names an existing excursion id is also linked, so
    the file can be followed back into the monitoring history; an
    NCR reference must name a nonconformance on record.
    """
    require_claims_schema(conn)
    clean_kind = require_choice(
        require_str(kind, field="evidence kind"), EVIDENCE_KINDS, field="evidence kind"
    )
    clean_ref = require_text(
        require_str(reference, field="evidence reference"),
        field="evidence reference",
        max_length=200,
    )
    clean_note = optional_text(require_str(note, field="note"), field="note")
    with db.transaction(conn):
        claim = _claim_row(conn, number)
        if claim["status"] in TERMINAL_STATUSES or claim["status"] == "paid":
            raise StateError(
                f"claim {claim['number']} is {claim['status']}; evidence can no longer be added"
            )
        excursion_id: int | None = None
        # Normalize "001" to "1" so the same excursion cannot be cited
        # twice; absurd digit strings stay plain data and never reach
        # int() or a SQLite binding.
        if (
            clean_kind == "excursion"
            and clean_ref.isascii()
            and clean_ref.isdigit()
            and len(clean_ref) <= 18
        ):
            clean_ref = str(int(clean_ref))
            found = conn.execute(
                "SELECT id FROM excursions WHERE id = ?", (int(clean_ref),)
            ).fetchone()
            excursion_id = int(found["id"]) if found is not None else None
        if clean_kind == "ncr":
            found = conn.execute(
                "SELECT id FROM quality_nonconformances WHERE number = ?",
                (clean_ref.upper(),),
            ).fetchone()
            if found is None:
                raise NotFoundError("nonconformance", clean_ref)
            clean_ref = clean_ref.upper()
        duplicate = conn.execute(
            "SELECT id FROM insurance_claim_evidence "
            "WHERE claim_id = ? AND kind = ? AND reference = ?",
            (int(claim["id"]), clean_kind, clean_ref),
        ).fetchone()
        if duplicate is not None:
            raise ConflictError(
                f"{clean_kind} evidence {clean_ref!r} is already cited on claim {claim['number']}"
            )
        conn.execute(
            "INSERT INTO insurance_claim_evidence (claim_id, kind, reference, "
            "excursion_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(claim["id"]),
                clean_kind,
                clean_ref,
                excursion_id,
                clean_note,
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "claims.evidence.add",
            "insurance_claim",
            claim["number"],
            {"kind": clean_kind, "reference": clean_ref},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))
