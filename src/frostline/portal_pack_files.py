"""Statement pack member files and their manifest.

The rendering half of :mod:`frostline.portal`: turning a built
statement-pack document into the exact member files (JSON, plain
text, and CSV extracts) and the checksum manifest that describes
them. Everything here is a pure function of the document, so the
same document always renders byte-identical files and the same
content hash.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from frostline import billing_extras_statements
from frostline.portal_document import PACK_KIND
from frostline.sla_portal import _csv_text

Record = dict[str, Any]

# The exact member set a statement pack carries; verify refuses a
# manifest that strips, duplicates, or invents entries, so a pack
# cannot be made to "verify" by emptying its own file list.
PACK_FILES = (
    "credit_notes.csv",
    "entries.csv",
    "invoice_lines.csv",
    "invoices.csv",
    "open_invoices.csv",
    "payments.csv",
    "sla_summary.csv",
    "statement.json",
    "statement.txt",
    "storage_lots.csv",
)


def _pack_files(document: Record) -> dict[str, str]:
    statement = document["statement"]
    invoice_lines = [
        {"invoice_number": invoice["number"], **line}
        for invoice in document["invoices"]
        for line in invoice["lines"]
    ]
    sla = document["sla"]
    sla_rows = (
        [
            {"metric": "otif", "value_bp": sla["otif_bp"], "target_bp": sla["otif_target_bp"]},
            {"metric": "fill_rate", "value_bp": sla["fill_rate_bp"], "target_bp": ""},
            {
                "metric": "excursion_exposure_minutes",
                "value_bp": sla["excursion_exposure_minutes"],
                "target_bp": sla["excursion_tolerance_minutes"],
            },
            {"metric": "breach_count", "value_bp": sla["breach_count"], "target_bp": 0},
        ]
        if sla["available"]
        else [{"metric": "available", "value_bp": 0, "target_bp": ""}]
    )
    # Column specs are space-separated names, in file order.
    tables: dict[str, tuple[str, list[Record]]] = {
        "entries.csv": (
            "date kind reference description amount_cents running_balance_cents",
            statement["entries"],
        ),
        "invoices.csv": (
            "number status period_start period_end issued_at due_at subtotal_cents "
            "tax_cents total_cents paid_cents balance_cents",
            document["invoices"],
        ),
        "invoice_lines.csv": (
            "invoice_number kind description qty_units unit_cents amount_cents",
            invoice_lines,
        ),
        "open_invoices.csv": (
            "number status issued_at due_at total_cents paid_as_of_cents "
            "balance_as_of_cents overdue_as_of",
            document["open_invoices"],
        ),
        "credit_notes.csv": (
            "number invoice_number status amount_cents applied_cents refunded_cents "
            "unapplied_cents reason issued_at",
            document["credit_notes"],
        ),
        "payments.csv": (
            "date invoice_number method reference amount_cents received_at",
            document["payments"],
        ),
        "storage_lots.csv": (
            "lot_code sku opening_units closing_units unit_days",
            document["storage"]["lots"],
        ),
        "sla_summary.csv": ("metric value_bp target_bp", sla_rows),
    }
    files = {
        "statement.json": json.dumps(document, indent=2, sort_keys=True) + "\n",
        "statement.txt": billing_extras_statements.render_statement_text(statement),
    }
    for name, (columns, rows) in tables.items():
        files[name] = _csv_text(columns.split(), rows)
    return files


def _content_hash(manifest_files: list[Record]) -> str:
    canonical = "".join(
        f"{entry['name']} {entry['sha256']} {entry['bytes']}\n"
        for entry in sorted(manifest_files, key=lambda e: str(e["name"]))
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _manifest_for(document: Record, files: dict[str, str]) -> tuple[Record, list[Record]]:
    manifest_files = [
        {
            "name": name,
            "bytes": len(files[name].encode("utf-8")),
            "sha256": hashlib.sha256(files[name].encode("utf-8")).hexdigest(),
        }
        for name in sorted(files)
    ]
    manifest = {
        "kind": PACK_KIND,
        "customer_code": document["customer"]["code"],
        "period_start": document["period_start"],
        "period_end": document["period_end"],
        "content_sha256": _content_hash(manifest_files),
        "files": manifest_files,
    }
    return manifest, manifest_files
