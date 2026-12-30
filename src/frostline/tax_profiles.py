"""Customer tax profiles: jurisdiction pointer and exemption.

Split from :mod:`frostline.tax` at the profile seam. A profile
points a customer at a jurisdiction with an optional exemption
certificate and expiry; ``tax`` re-exports these functions so it
stays the one import surface for the domain.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.billing_rates import get_customer
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.tax import _jurisdiction_row
from frostline.tax_billing import PROFILE_SELECT
from frostline.tax_schema import require_tax_schema
from frostline.timeutil import format_date, now_ts
from frostline.validation import optional_text, require_date

_audit = audit.entity_recorder("customer", "tax.profile")


def _profile_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    result["customer_code"] = str(row["customer_code"])
    result["jurisdiction_code"] = str(row["jurisdiction_code"])
    result["exempt"] = bool(row["exempt"])
    return result


def get_profile(conn: sqlite3.Connection, customer_code: str) -> dict[str, Any] | None:
    """The customer's tax profile, or ``None`` when none is set."""
    require_tax_schema(conn)
    customer = get_customer(conn, customer_code)
    row = conn.execute(
        PROFILE_SELECT + "WHERE customer_tax_profiles.customer_id = ?",
        (int(customer["id"]),),
    ).fetchone()
    return _profile_dict(row) if row is not None else None


def set_profile(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    jurisdiction_code: str,
    exempt: bool = False,
    exemption_certificate: str = "",
    exemption_expires_on: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Point a customer at a jurisdiction, replacing any prior profile.

    Exemption needs both the certificate reference and its expiry:
    an undated exemption is exactly the kind that outlives its
    paperwork. Certificate fields on a non-exempt profile are
    refused rather than stored, so the record never implies an
    exemption that is not in force.
    """
    require_tax_schema(conn)
    if not isinstance(exempt, bool):
        raise ValidationError(f"exempt must be true or false, got {exempt!r}")
    certificate = optional_text(
        exemption_certificate, field="exemption certificate", max_length=120
    )
    expires = (
        format_date(require_date(exemption_expires_on, field="exemption expires on"))
        if exemption_expires_on
        else ""
    )
    if exempt and (not certificate or not expires):
        raise ValidationError(
            "an exempt profile needs both an exemption certificate and its expiry date"
        )
    if not exempt and (certificate or expires):
        raise ValidationError(
            "exemption certificate fields need exempt=true; clear them or mark the profile exempt"
        )
    clean_note = optional_text(note, field="note")
    with db.transaction(conn):
        customer = get_customer(conn, customer_code)
        jurisdiction = _jurisdiction_row(conn, jurisdiction_code)
        if jurisdiction["status"] != "active":
            raise StateError(
                f"tax jurisdiction {jurisdiction['code']} is retired; "
                "new profiles cannot point at it"
            )
        conn.execute(
            "INSERT INTO customer_tax_profiles (customer_id, jurisdiction_id, exempt, "
            "exemption_certificate, exemption_expires_on, note, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(customer_id) DO UPDATE SET "
            "jurisdiction_id = excluded.jurisdiction_id, exempt = excluded.exempt, "
            "exemption_certificate = excluded.exemption_certificate, "
            "exemption_expires_on = excluded.exemption_expires_on, "
            "note = excluded.note, updated_at = excluded.updated_at",
            (
                int(customer["id"]),
                int(jurisdiction["id"]),
                1 if exempt else 0,
                certificate,
                expires,
                clean_note,
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "set",
            str(customer["code"]),
            {
                "jurisdiction_code": str(jurisdiction["code"]),
                "exempt": exempt,
                "exemption_certificate": certificate,
                "exemption_expires_on": expires,
            },
        )
    profile = get_profile(conn, str(customer["code"]))
    if profile is None:  # just written in this transaction
        raise DatabaseError("tax profile vanished inside its transaction")
    return profile


def clear_profile(
    conn: sqlite3.Connection, customer_code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Remove a customer's profile; tax falls back to the rate card."""
    require_tax_schema(conn)
    with db.transaction(conn):
        customer = get_customer(conn, customer_code)
        cursor = conn.execute(
            "DELETE FROM customer_tax_profiles WHERE customer_id = ?",
            (int(customer["id"]),),
        )
        cleared = cursor.rowcount > 0
        if cleared:
            _audit(conn, actor, "clear", str(customer["code"]), {})
    return {"customer_code": str(customer["code"]), "cleared": cleared}
