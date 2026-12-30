"""The outbound 945 warehouse shipping advice.

Generating and listing advices live here; the read side for staged
interchanges is :mod:`frostline.edi_reports`, and staging/applying
is :mod:`frostline.edi`. The 945 profile mirrors the inbound 940
profile documented on :mod:`frostline.edi`::

    ISA*00**00**ZZ*FROSTLINE*ZZ*ACME-ERP*261226*1405*U*00401*000000007*0*P*:~
    GS*SW*FROSTLINE*ACME-ERP*20261226*1405*7*X*004010~
    ST*945*0001~
    W06*ORD-1001*ACME~
    G62*11*20261226~
    W27*M*FASTCOLD~
    N9*BM*TRACK-99~
    LX*1~
    W12*CC*40*CA*SK*SKU-1*LT*LOT-9~
    SE*9*0001~
    GE*1*7~
    IEA*1*000000007~

``W06`` carries the depositor order reference and customer code,
``G62*11`` the ship date, ``W27`` the carrier, ``N9*BM`` the
tracking reference, and each ``LX``/``W12`` pair one shipped
SKU/lot quantity (``CC`` = shipped in full from that lot). Only a
shipped or delivered order can be advised. Every generation is
recorded with its outbound control number, allocated inside the
write transaction, so control numbers are never reused even when
the same order is advised twice.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.edi_schema import require_edi_schema
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, utcnow
from frostline.validation import pagination_params, require_code, where_clause

DEFAULT_SENDER_ID = "FROSTLINE"

_audit_order = audit.entity_recorder("order", "edi")


def _edi_id(value: str, *, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be 1-15 ASCII characters, got {value!r}")
    cleaned = value.strip().upper()
    if not cleaned or len(cleaned) > 15 or not cleaned.isascii():
        raise ValidationError(f"{field} must be 1-15 ASCII characters, got {value!r}")
    if any(char in cleaned for char in "*~:") or any(
        ord(char) < 32 or ord(char) == 127 or char.isspace() for char in cleaned
    ):
        raise ValidationError(
            f"{field} must not contain EDI separators, spaces, or control characters"
        )
    return cleaned


def _edi_text(value: str, *, max_length: int = 64) -> str:
    """Free text for an element: separators, controls, non-ASCII removed.

    Identity fields (order reference, SKU, lot) are codes capped at
    64 characters by validation, so the default never truncates one
    into a different identity; carrier/tracking pass their own cap.
    """
    cleaned = "".join(
        char
        for char in value.strip()
        if char.isascii() and char not in "*~" and 32 <= ord(char) != 127
    )
    return cleaned[:max_length]


def _receiver_for(conn: sqlite3.Connection, reference: str, customer_code: str) -> str:
    """The 940 sender that brought the order, else the customer code."""
    row = conn.execute(
        "SELECT i.sender_id, i.id FROM edi_staged_orders s "
        "JOIN edi_interchanges i ON i.id = s.interchange_id "
        "WHERE UPPER(s.order_reference) = ? AND s.status = 'applied' "
        "ORDER BY s.id DESC LIMIT 1",
        (reference.upper(),),
    ).fetchone()
    if row is not None:
        return str(row["sender_id"])
    return customer_code


def generate_945(
    conn: sqlite3.Connection,
    reference: str,
    *,
    sender_id: str = DEFAULT_SENDER_ID,
    receiver_id: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Generate (and record) a 945 shipping advice for a shipped order."""
    require_edi_schema(conn)
    ref = require_code(reference, field="order reference")
    sender = _edi_id(sender_id, field="sender id")
    order = conn.execute(
        "SELECT o.*, c.code AS customer_code FROM orders o "
        "JOIN customers c ON c.id = o.customer_id WHERE UPPER(o.reference) = ?",
        (ref,),
    ).fetchone()
    if order is None:
        raise NotFoundError("order", ref)
    if str(order["status"]) not in ("shipped", "delivered"):
        raise StateError(
            f"order {order['reference']} is {order['status']}; "
            "a 945 advice requires a shipped order"
        )
    receiver = _edi_id(
        receiver_id or _receiver_for(conn, ref, str(order["customer_code"])),
        field="receiver id",
    )
    shipped = list(
        conn.execute(
            "SELECT p.sku, l.lot_code, SUM(a.qty_units) AS qty_units "
            "FROM allocations a "
            "JOIN order_lines ol ON ol.id = a.order_line_id "
            "JOIN products p ON p.id = ol.product_id "
            "JOIN lots l ON l.id = a.lot_id "
            "WHERE ol.order_id = ? AND a.status = 'shipped' "
            "GROUP BY p.sku, l.lot_code ORDER BY p.sku, l.lot_code",
            (order["id"],),
        )
    )
    if not shipped:
        shipped = list(
            conn.execute(
                "SELECT p.sku, '' AS lot_code, ol.qty_shipped AS qty_units "
                "FROM order_lines ol JOIN products p ON p.id = ol.product_id "
                "WHERE ol.order_id = ? AND ol.qty_shipped > 0 ORDER BY p.sku",
                (order["id"],),
            )
        )
    moment = utcnow()
    ship_date = str(order["shipped_at"])[:10].replace("-", "") or moment.strftime("%Y%m%d")
    with db.transaction(conn):
        next_id = conn.execute(
            "SELECT COALESCE(MAX(id), 0) + 1 AS n FROM edi_acknowledgements"
        ).fetchone()
        control_number = f"{int(next_id['n']):09d}"
        group_control = str(int(next_id["n"]))
        body = [
            "ST*945*0001",
            f"W06*{_edi_text(str(order['reference']))}*{_edi_text(str(order['customer_code']))}",
            f"G62*11*{ship_date}",
        ]
        if str(order["carrier"]):
            body.append(f"W27*M*{_edi_text(str(order['carrier']), max_length=100)}")
        if str(order["tracking"]):
            body.append(f"N9*BM*{_edi_text(str(order['tracking']), max_length=100)}")
        for number, line in enumerate(shipped, start=1):
            body.append(f"LX*{number}")
            w12 = f"W12*CC*{int(line['qty_units'])}*CA*SK*{_edi_text(str(line['sku']))}"
            if str(line["lot_code"]):
                w12 += f"*LT*{_edi_text(str(line['lot_code']))}"
            body.append(w12)
        body.append(f"SE*{len(body) + 1}*0001")
        segments = [
            "ISA*00*          *00*          "
            f"*ZZ*{sender:<15}*ZZ*{receiver:<15}"
            f"*{moment.strftime('%y%m%d')}*{moment.strftime('%H%M')}"
            f"*U*00401*{control_number}*0*P*:",
            f"GS*SW*{sender}*{receiver}*{moment.strftime('%Y%m%d')}"
            f"*{moment.strftime('%H%M')}*{group_control}*X*004010",
            *body,
            f"GE*1*{group_control}",
            f"IEA*1*{control_number}",
        ]
        text = "".join(f"{segment}~\n" for segment in segments)
        staged = conn.execute(
            "SELECT interchange_id FROM edi_staged_orders "
            "WHERE UPPER(order_reference) = ? AND status = 'applied' "
            "ORDER BY id DESC LIMIT 1",
            (ref,),
        ).fetchone()
        conn.execute(
            "INSERT INTO edi_acknowledgements (order_reference, interchange_id, "
            "receiver_id, control_number, segment_count, generated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(order["reference"]),
                int(staged["interchange_id"]) if staged is not None else None,
                receiver,
                control_number,
                len(segments),
                now_ts(),
            ),
        )
        _audit_order(
            conn,
            actor,
            "ack945",
            str(order["reference"]),
            {"control_number": control_number, "receiver": receiver},
        )
    return {
        "order_reference": str(order["reference"]),
        "customer_code": str(order["customer_code"]),
        "sender_id": sender,
        "receiver_id": receiver,
        "control_number": control_number,
        "segment_count": len(segments),
        "text": text,
    }


def list_acknowledgements(
    conn: sqlite3.Connection,
    *,
    reference: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Generated 945 advices, newest first, optionally for one order."""
    require_edi_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if reference is not None:
        clauses.append("UPPER(order_reference) = ?")
        params.append(require_code(reference, field="order reference"))
    rows = conn.execute(
        "SELECT * FROM edi_acknowledgements "  # noqa: S608
        f"{where_clause(clauses)} ORDER BY id DESC LIMIT ? OFFSET ?",
        [*params, *pagination_params(limit, offset)],
    )
    return [row_to_dict(row) for row in rows]
