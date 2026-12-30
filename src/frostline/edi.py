"""Inbound EDI 940 warehouse shipping orders: parse, stage, apply.

Depositors that run an ERP do not type orders into a CLI; they drop a
940 file. This module accepts the Frostline 940 profile below,
stages exactly what the file asked for (with a per-segment error
report), and only then maps clean staged orders to draft orders
through the normal orders service. Confirmation, FEFO allocation,
and the credit guard stay operator decisions, exactly as with bulk
order import.

Segment format (X12-style): ``*`` separates elements, ``~``
terminates a segment, newlines are ignored. One interchange holds
one functional group of 940 transactions::

    ISA*00**00**ZZ*SENDER*ZZ*FROSTLINE*261226*0930*U*00401*000000001*0*P*:~
    GS*OW*SENDER*FROSTLINE*20261226*0930*1*X*004010~
    ST*940*0001~
    W05*N*ORD-1001~
    N1*DE*Acme Foods*92*ACME~
    N1*ST*Acme Depot 4*92*DEPOT-4~
    G62*10*20261228~
    N9*PO*PO-778~
    W27*M*FASTCOLD~
    NTE*GEN*Keep at -18C~
    LX*1~
    W01*40*CA*SK*SKU-1~
    LX*2~
    W01*12*CA*VN*SKU-2~
    SE*13*0001~
    GE*1*1~
    IEA*1*000000001~

Profile rules:

- ``ISA`` opens the file. ISA06 is the sender id, ISA08 the
  receiver, ISA09/ISA10 the interchange date/time (``YYMMDD`` /
  ``HHMM``, UTC), ISA13 the interchange control number. The pair
  ``(sender, control number)`` may be staged only once: re-sending
  the same file is a conflict, never a silent double-booking.
- ``GS`` functional id must be ``OW`` (940). ``ST``/``SE`` wrap each
  order; SE01 must count the segments from ST through SE and SE02
  must repeat ST02. ``GE``/``IEA`` counts and control numbers must
  agree with ``GS``/``ISA``. Envelope disagreements (missing or
  mismatched ``GE``/``IEA``) stage the file as ``rejected`` for
  inspection and it cannot be applied.
- ``W05*N*<reference>`` starts an order (``N`` = new; other
  reporting codes are staged as errors). ``N1*DE*<name>*92*<code>``
  names the depositor by Frostline customer code and is required;
  ``N1*ST`` ship-to is recorded in the order note. ``G62*10`` is the
  requested ship date (``YYYYMMDD``). ``N9*PO`` and ``NTE`` text join
  the note. ``W27*M*<carrier>`` sets the carrier.
- Each ``LX*<n>`` line carries one ``W01*<qty>*<uom>*<qualifier>*
  <sku>``; the qualifier is ``SK`` or ``VN`` and the id is the
  customer's SKU. Quantities are whole units.
- Unknown segments, malformed elements, unknown customers or SKUs,
  closed customers, inactive products, and references that already
  exist are recorded as per-segment errors against that order. An
  order with errors is staged but never applied; clean orders in
  the same file apply independently (per-order atomicity).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from frostline.edi_parse import parse_940
from frostline.errors import ValidationError

__all__ = ["apply_interchange", "parse_940", "stage_940", "stage_940_file"]


def stage_940_file(
    conn: sqlite3.Connection, path: str | Path, *, actor: str | None = None
) -> dict[str, Any]:
    """Stage a 940 file from disk."""
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValidationError(f"EDI file path must be a path, got {path!r}")
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValidationError(f"EDI file not found: {source}")
    try:
        text = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"cannot read EDI file {source}: {exc}") from exc
    return stage_940(conn, text, source_name=source.name, actor=actor)


# Staging lives in ``edi_staging`` (split for size); re-exported
# here so callers see one EDI module. Load-bearing order: this
# import comes first because ``edi_apply`` reads ``_audit`` and
# ``_insert_error`` back from this module.
from frostline.edi_staging import _audit as _audit  # noqa: E402, I001, PLC0414
from frostline.edi_staging import _insert_error as _insert_error  # noqa: E402, PLC0414
from frostline.edi_staging import stage_940  # noqa: E402

# Applying staged interchanges lives in ``edi_apply`` (split for
# size); re-exported here so callers see one EDI module.
from frostline.edi_apply import apply_interchange  # noqa: E402

# Catalog resolution checks live in ``edi_resolution`` (split for
# size); re-exported here so callers see one EDI module.
from frostline.edi_resolution import (  # noqa: E402
    _customer_id,  # noqa: F401
    _line_errors,  # noqa: F401
    _reference_errors,  # noqa: F401
    _resolution_errors,  # noqa: F401
)
