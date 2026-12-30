"""Portal handlers for snapshot import (versions 8 and 15).

Packs are keyed by number. A pack row is registry history: the
balances and content hash it closed with never change, so an
identical re-import converges and any rewrite of those fields is
refused, exactly as regenerating a pack only refreshes where it
was written and when. The directory and updated stamp are the one
mutable pair, mirroring the service's regeneration path.

Validation mirrors the registry: the period is ordered, the
content hash is a SHA-256 hex digest, file and byte counts are
sane, and no second pack may claim the same customer, period, and
content hash under a different number.

Version 15 adds portal access tokens, their access log and daily
usage counters, and credit-note currency snapshots. Tokens are
bearer credentials, so a snapshot carries metadata only: no hash
is exported, a row that tries to smuggle credential material
(``token`` / ``token_hash``, or a token lookalike in free text) is
refused, and a restored token is inserted with a deterministic
unusable hash marker instead of a credential. Its record, scopes,
expiry, and revoked state restore exactly, and its log and usage
history link to it, but the plaintext the customer holds will
never verify against the restored row: the operator reissues the
token, and ``doctor`` warns while an active restored token still
carries the marker. Updating a token that already exists never
touches its stored hash, so reconciling a snapshot against the
live database cannot kill a working credential. A revoked token
is terminal, as in the service.

The access log is append-only evidence consumed one-for-one
identical, unknown-token attempts included; usage counters are
keyed by token and day and set absolutely under ``update``, like
stock. Credit-note currency snapshots are frozen history keyed
by note number (notes themselves are not snapshot entities): the
base figure must be the exact conversion of the note amount at
the recorded rate, and a differing existing snapshot is refused.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from frostline.errors import ConflictError, StateError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _existing_row,
    _int,
    _resolve_code,
    _stamped_upsert,
    _text,
)
from frostline.validation import actor_name, require_code, require_non_negative_int

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_HASH = re.compile(r"[0-9a-f]{64}")


def import_portal_packs(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "customer_id",
        "period_start",
        "period_end",
        "content_sha256",
        "file_count",
        "total_bytes",
        "opening_balance_cents",
        "closing_balance_cents",
        "net_owed_cents",
        "directory",
        "generated_by",
    )
    # Everything except the directory is registry history.
    history = tuple(field for field in fields if field != "directory")

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="pack number")
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        period_start = _date(row, "period_start")
        period_end = _date(row, "period_end")
        if period_end < period_start:
            raise ValidationError(f"pack {number} period ends {period_end} before it starts")
        content_sha256 = _text(row, "content_sha256").strip().lower()
        if _HASH.fullmatch(content_sha256) is None:
            raise ValidationError(f"pack {number} content hash is not a SHA-256 digest")
        file_count = _int(row, "file_count")
        if file_count <= 0:
            raise ValidationError(f"pack {number} file count must be positive")
        directory = _text(row, "directory")
        if len(directory) > 1000:
            raise ValidationError(f"pack {number} directory is implausibly long")
        values = (
            customer_id,
            period_start,
            period_end,
            content_sha256,
            file_count,
            require_non_negative_int(_int(row, "total_bytes"), field="total bytes"),
            _int(row, "opening_balance_cents"),
            _int(row, "closing_balance_cents"),
            _int(row, "net_owed_cents"),
            directory,
            actor_name(_text(row, "generated_by", default="operator")),
        )
        existing_row = _existing_row(imp.conn, "portal_packs", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        clash = imp.conn.execute(
            "SELECT number FROM portal_packs WHERE customer_id = ? "
            "AND period_start = ? AND period_end = ? "
            "AND content_sha256 = ? AND id <> ?",
            (
                customer_id,
                period_start,
                period_end,
                content_sha256,
                existing if existing is not None else -1,
            ),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"pack {number} duplicates {clash['number']}: same customer, "
                "period, and content hash"
            )

        def guard_history() -> None:
            if existing_row is None:
                return
            incoming = tuple(
                value for field, value in zip(fields, values, strict=True) if field in history
            )
            if incoming != tuple(existing_row[field] for field in history):
                raise StateError(
                    f"pack {number} is registered history; snapshot import "
                    "cannot rewrite its period, hash, or balances"
                )

        _stamped_upsert(
            imp,
            "portal_packs",
            number,
            existing,
            row=row,
            table="portal_packs",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            prefix_values=(number,),
            before_update=guard_history,
        )

    imp._each("portal_packs", rows, handle)
