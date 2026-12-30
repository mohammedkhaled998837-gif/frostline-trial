"""Customer portal bundle: export and verification.

Split from :mod:`frostline.sla_reports`. The bundle is a directory a
customer can be sent as-is: a JSON document, CSV extracts (stock,
open orders, invoices, SLA summary), and a manifest with SHA-256
checksums for every file.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.catalog import require_customer
from frostline.errors import ConflictError
from frostline.render import rows_to_dicts
from frostline.sla_reports import OPEN_ORDER_STATUSES, evaluate_customer
from frostline.sla_schema import require_sla_schema
from frostline.timeutil import now_ts

Connection = sqlite3.Connection
Record = dict[str, Any]

_audit_customer = audit.entity_recorder("customer", "portal")


def _portal_rows(conn: Connection, customer_id: int) -> dict[str, tuple[list[str], list[Record]]]:
    stock = rows_to_dicts(
        list(
            conn.execute(
                "SELECT p.sku, p.name AS product_name, l.lot_code, l.expiry_date, "
                "l.status AS lot_status, loc.code AS location_code, "
                "c.code AS chamber_code, s.qty_units, s.reserved_units, "
                "s.qty_units - s.reserved_units AS available_units "
                "FROM stock s JOIN lots l ON l.id = s.lot_id "
                "JOIN products p ON p.id = l.product_id "
                "JOIN locations loc ON loc.id = s.location_id "
                "JOIN chambers c ON c.id = loc.chamber_id "
                "WHERE p.customer_id = ? AND s.qty_units > 0 "
                "ORDER BY p.sku, l.expiry_date, loc.code",
                (customer_id,),
            )
        )
    )
    orders = rows_to_dicts(
        list(
            conn.execute(
                "SELECT reference, status, requested_ship_at, shipped_at, carrier, "  # noqa: S608
                "tracking, priority, created_at FROM orders WHERE customer_id = ? "
                f"AND status IN ({','.join('?' * len(OPEN_ORDER_STATUSES))}) "
                "ORDER BY created_at, reference",
                (customer_id, *OPEN_ORDER_STATUSES),
            )
        )
    )
    invoices = rows_to_dicts(
        list(
            conn.execute(
                "SELECT number, status, period_start, period_end, issued_at, due_at, "
                "subtotal_cents, tax_cents, total_cents, paid_cents, "
                "total_cents - paid_cents AS balance_cents FROM invoices "
                "WHERE customer_id = ? AND status <> 'void' ORDER BY created_at, number",
                (customer_id,),
            )
        )
    )
    return {
        "stock.csv": (
            [
                "sku",
                "product_name",
                "lot_code",
                "expiry_date",
                "lot_status",
                "location_code",
                "chamber_code",
                "qty_units",
                "reserved_units",
                "available_units",
            ],
            stock,
        ),
        "open_orders.csv": (
            [
                "reference",
                "status",
                "requested_ship_at",
                "shipped_at",
                "carrier",
                "tracking",
                "priority",
                "created_at",
            ],
            orders,
        ),
        "invoices.csv": (
            [
                "number",
                "status",
                "period_start",
                "period_end",
                "issued_at",
                "due_at",
                "subtotal_cents",
                "tax_cents",
                "total_cents",
                "paid_cents",
                "balance_cents",
            ],
            invoices,
        ),
    }


def export_portal_bundle(
    conn: Connection,
    customer_code: str,
    out_dir: str | Path,
    *,
    start: str,
    end: str,
    overwrite: bool = False,
    actor: str | None = None,
) -> Record:
    """Write a customer portal bundle directory with a checksum manifest."""
    require_sla_schema(conn)
    customer = require_customer(conn, customer_code)
    evaluation = evaluate_customer(conn, str(customer["code"]), start=start, end=end)
    target = Path(out_dir).expanduser()
    if target.exists() and any(target.iterdir()) and not overwrite:
        raise ConflictError(f"portal directory {target} is not empty; pass overwrite to replace it")
    target.mkdir(parents=True, exist_ok=True)
    tables = _portal_rows(conn, int(customer["id"]))
    sla_rows = [
        {
            "metric": "otif",
            "value_bp": evaluation["orders"]["otif_bp"],
            "target_bp": evaluation["service_level"]["otif_target_bp"],
        },
        {
            "metric": "fill_rate",
            "value_bp": evaluation["orders"]["fill_rate_bp"],
            "target_bp": "",
        },
        {
            "metric": "excursion_exposure_minutes",
            "value_bp": evaluation["excursion_exposure"]["exposure_minutes"],
            "target_bp": evaluation["service_level"]["excursion_tolerance_minutes"],
        },
        {"metric": "breach_count", "value_bp": evaluation["breach_count"], "target_bp": 0},
    ]
    tables["sla_summary.csv"] = (["metric", "value_bp", "target_bp"], sla_rows)
    document = {
        "customer": {
            "code": str(customer["code"]),
            "name": str(customer["name"]),
            "status": str(customer["status"]),
        },
        "generated_at": now_ts(),
        "period_start": start,
        "period_end": end,
        "service_level": evaluation["service_level"],
        "sla_evaluation": evaluation,
        "stock": tables["stock.csv"][1],
        "open_orders": tables["open_orders.csv"][1],
        "invoices": tables["invoices.csv"][1],
    }
    files: dict[str, str] = {"portal.json": json.dumps(document, indent=2, sort_keys=True) + "\n"}
    for name, (columns, rows) in tables.items():
        files[name] = _csv_text(columns, rows)
    manifest_files: list[Record] = []
    for name in sorted(files):
        payload = files[name].encode("utf-8")
        (target / name).write_bytes(payload)
        manifest_files.append(
            {
                "name": name,
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    manifest = {
        "customer_code": str(customer["code"]),
        "generated_at": document["generated_at"],
        "period_start": start,
        "period_end": end,
        "files": manifest_files,
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    with db_module.transaction(conn):
        _audit_customer(
            conn,
            actor,
            "export",
            str(customer["code"]),
            {"directory": str(target), "files": [f["name"] for f in manifest_files]},
        )
    return {"directory": str(target), **manifest}


# CSV rendering and bundle verification live in sla_portal_verify
# (split for size); re-exported here so callers keep one import
# point. Load-bearing: export_portal_bundle above reads _csv_text
# back at call time, and sla_reports reads verify_portal_bundle
# back from this module, so this import must stay at the bottom
# and run before this module finishes loading.
from frostline.sla_portal_verify import _csv_text as _csv_text  # noqa: E402, PLC0414
from frostline.sla_portal_verify import _safe_cell as _safe_cell  # noqa: E402, PLC0414
from frostline.sla_portal_verify import verify_portal_bundle as verify_portal_bundle  # noqa: E402, PLC0414
