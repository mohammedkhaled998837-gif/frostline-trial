"""Document handlers for snapshot import (format version 14).

Retention policies are keyed by category, documents by number,
versions by document and version number, and acknowledgements by
document, version, and worker. An obsolete or disposed document
is terminal: an identical re-import converges, any rewrite is
refused, and new versions or acknowledgements under a
pre-existing terminal document are refused unless the document
arrives in the same document. The disposition due date is
derived from the obsolete date and the current policy, so it is
never carried; a legal hold and a disposition must each tell
their whole story or neither. Coherence re-judges the version
ledger for documents the snapshot names: versions run
contiguously to the current version and only the current one
stands unsuperseded.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.documents_common import (
    DISPOSITION_ACTIONS,
    DISPOSITION_METHODS,
    DOCUMENT_STATUSES,
    add_months,
)
from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_id,
    _existing_row,
    _field_upsert,
    _flag,
    _guard_child,
    _int,
    _opt_date,
    _optional_code,
    _parent_row,
    _resolve_code,
    _resolve_code_optional,
    _stamped_upsert,
    _text,
    _timestamp,
)
from frostline.timeutil import parse_date
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_document_retention_policies(imp: _Importer, rows: list[Any]) -> None:
    fields = ("retention_years", "disposition_action", "description")

    def handle(row: dict[str, Any]) -> None:
        category = require_code(_text(row, "category"), field="category")
        values = (
            require_int_range(
                _int(row, "retention_years"), field="retention years", minimum=1, maximum=100
            ),
            require_choice(
                _text(row, "disposition_action"),
                DISPOSITION_ACTIONS,
                field="disposition action",
            ),
            optional_text(_text(row, "description"), field="description"),
        )
        existing_row = _existing_row(imp.conn, "document_retention_policies", "category", category)
        _stamped_upsert(
            imp,
            "document_retention_policies",
            category,
            _existing_id(existing_row),
            row=row,
            table="document_retention_policies",
            fields=fields,
            values=values,
            insert_prefix=("category",),
            prefix_values=(category,),
        )

    imp._each("document_retention_policies", rows, handle)


def _check_document_approval(
    number: str,
    *,
    status: str,
    interval: int,
    effective_date: str,
    review_due_date: str,
    approved_at: str,
    approved_by: str,
    obsolete_date: str,
    obsolete_reason: str,
) -> None:
    """Approval, review-cycle, and obsolescence stamps agree."""
    if status == "approved" and (not approved_at or not effective_date):
        raise ValidationError(
            f"document {number} is approved but has no approval stamp or effective date"
        )
    if bool(approved_at) != bool(approved_by):
        raise ValidationError(f"document {number} approval carries both its stamp and who approved")
    if bool(effective_date) != bool(review_due_date):
        raise ValidationError(
            f"document {number} carries its effective and review due dates together"
        )
    if effective_date:
        expected_due = add_months(parse_date(effective_date), interval).isoformat()
        if review_due_date != expected_due:
            raise ValidationError(
                f"document {number} review due date {review_due_date} is not "
                f"the effective date plus {interval} month(s)"
            )
    if (status == "obsolete") != bool(obsolete_date):
        raise ValidationError(f"document {number} is {status} but its obsolete_date disagrees")
    if obsolete_reason and status != "obsolete":
        raise ValidationError(f"document {number} is {status} but carries an obsolete reason")


def _check_document_retention(
    number: str,
    *,
    status: str,
    obsolete_date: str,
    legal_hold: int,
    legal_hold_reason: str,
    legal_hold_at: str,
    disposed_date: str,
    disposition_method: str,
    disposed_by: str,
) -> None:
    """Legal hold and disposition each tell their whole story."""
    if legal_hold and (not legal_hold_reason or not legal_hold_at):
        raise ValidationError(
            f"document {number} is on legal hold but the hold has no reason or stamp"
        )
    if not legal_hold and (legal_hold_reason or legal_hold_at):
        raise ValidationError(f"document {number} is not on legal hold but carries hold details")
    if not disposed_date:
        if disposition_method or disposed_by:
            raise ValidationError(
                f"document {number} is not disposed but carries disposition details"
            )
        return
    if status != "obsolete":
        raise ValidationError(f"document {number} is disposed but is not obsolete")
    if legal_hold:
        raise ValidationError(f"document {number} is disposed but stands on legal hold")
    if not disposition_method or not disposed_by:
        raise ValidationError(f"document {number} disposition carries its method and who disposed")
    if disposed_date < obsolete_date:
        raise ValidationError(f"document {number} was disposed before it was obsolete")


def import_documents(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "title",
        "category",
        "owner",
        "site_id",
        "status",
        "current_version",
        "review_interval_months",
        "effective_date",
        "review_due_date",
        "approved_at",
        "approved_by",
        "obsolete_date",
        "obsolete_reason",
        "legal_hold",
        "legal_hold_reason",
        "legal_hold_at",
        "disposed_date",
        "disposition_method",
        "disposed_by",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="document number")
        status = require_choice(
            _text(row, "status", default="draft"), DOCUMENT_STATUSES, field="status"
        )
        interval = require_int_range(
            _int(row, "review_interval_months", default=12),
            field="review interval months",
            minimum=1,
            maximum=120,
        )
        effective_date = _opt_date(row, "effective_date")
        review_due_date = _opt_date(row, "review_due_date")
        approved_at = _timestamp(row, "approved_at") if _text(row, "approved_at") else ""
        approved_by = optional_text(_text(row, "approved_by"), field="approved by", max_length=120)
        obsolete_date = _opt_date(row, "obsolete_date")
        obsolete_reason = optional_text(_text(row, "obsolete_reason"), field="obsolete reason")
        legal_hold = _flag(row, "legal_hold", default=0)
        legal_hold_reason = optional_text(
            _text(row, "legal_hold_reason"), field="legal hold reason"
        )
        legal_hold_at = _timestamp(row, "legal_hold_at") if _text(row, "legal_hold_at") else ""
        disposed_date = _opt_date(row, "disposed_date")
        disposition_method = _text(row, "disposition_method").strip()
        if disposition_method:
            disposition_method = require_choice(
                disposition_method, DISPOSITION_METHODS, field="disposition method"
            )
        disposed_by = optional_text(_text(row, "disposed_by"), field="disposed by", max_length=120)
        _check_document_approval(
            number,
            status=status,
            interval=interval,
            effective_date=effective_date,
            review_due_date=review_due_date,
            approved_at=approved_at,
            approved_by=approved_by,
            obsolete_date=obsolete_date,
            obsolete_reason=obsolete_reason,
        )
        _check_document_retention(
            number,
            status=status,
            obsolete_date=obsolete_date,
            legal_hold=legal_hold,
            legal_hold_reason=legal_hold_reason,
            legal_hold_at=legal_hold_at,
            disposed_date=disposed_date,
            disposition_method=disposition_method,
            disposed_by=disposed_by,
        )
        site_code = _optional_code(row, "site_code")
        values = (
            require_text(_text(row, "title"), field="title", max_length=300),
            require_code(_text(row, "category"), field="category"),
            require_text(_text(row, "owner"), field="owner", max_length=120),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            status,
            require_int_range(
                _int(row, "current_version", default=1),
                field="current version",
                minimum=1,
                maximum=100000,
            ),
            interval,
            effective_date,
            review_due_date,
            approved_at,
            approved_by,
            obsolete_date,
            obsolete_reason,
            legal_hold,
            legal_hold_reason,
            legal_hold_at,
            disposed_date,
            disposition_method,
            disposed_by,
        )
        existing_row = _existing_row(imp.conn, "documents", "number", number)

        def guard_terminal() -> None:
            if existing_row is None:
                return
            if str(existing_row["status"]) != "obsolete" and not str(existing_row["disposed_date"]):
                return
            incoming = (*values, _timestamp(row, "updated_at"))
            current = tuple(existing_row[field] for field in (*fields, "updated_at"))
            if incoming != current:
                raise StateError(
                    f"document {number} is {existing_row['status']}"
                    f"{' and disposed' if existing_row['disposed_date'] else ''}; "
                    "snapshot import cannot modify or reopen it"
                )

        _stamped_upsert(
            imp,
            "documents",
            number,
            _existing_id(existing_row),
            row=row,
            table="documents",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            prefix_values=(number,),
            before_update=guard_terminal,
        )

    imp._each("documents", rows, handle)


def _document_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "document_number"), field="document number")
    return _parent_row(imp.conn, "documents", "number", number, "document")


def _guard_document_child(
    imp: _Importer,
    document: Any,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    _guard_child(
        imp,
        parent_entity="documents",
        parent_key=str(document["number"]),
        parent_status=str(document["status"]),
        terminal_statuses=("obsolete",),
        label=f"document {document['number']} is obsolete",
        existing_row=existing_row,
        fields=fields,
        incoming=values,
    )


def import_document_versions(imp: _Importer, rows: list[Any]) -> None:
    fields = ("change_summary", "author", "created_at", "superseded_at")

    def handle(row: dict[str, Any]) -> None:
        document = _document_parent(imp, row)
        version_no = require_int_range(
            _int(row, "version_no"), field="version number", minimum=1, maximum=100000
        )
        values = (
            require_text(_text(row, "change_summary"), field="change summary", max_length=1000),
            require_text(_text(row, "author"), field="author", max_length=120),
            _timestamp(row, "created_at"),
            _timestamp(row, "superseded_at") if _text(row, "superseded_at") else "",
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM document_versions WHERE document_id = ? AND version_no = ?",
            (int(document["id"]), version_no),
        ).fetchone()
        _guard_document_child(imp, document, existing_row, fields, values)
        _field_upsert(
            imp,
            "document_versions",
            f"{document['number']}/v{version_no}",
            _existing_id(existing_row),
            table="document_versions",
            fields=fields,
            values=values,
            insert_prefix=("document_id", "version_no"),
            insert_values=(int(document["id"]), version_no, *values),
        )

    imp._each("document_versions", rows, handle)


def import_document_acknowledgements(imp: _Importer, rows: list[Any]) -> None:
    fields = ("required_at", "acknowledged_at")

    def handle(row: dict[str, Any]) -> None:
        document = _document_parent(imp, row)
        version_no = require_int_range(
            _int(row, "version_no"), field="version number", minimum=1, maximum=100000
        )
        worker_code = require_code(_text(row, "worker_code"), field="worker code")
        worker_id = _resolve_code(imp.conn, "labour_workers", "worker", worker_code)
        required_at = _timestamp(row, "required_at")
        acknowledged_at = (
            _timestamp(row, "acknowledged_at") if _text(row, "acknowledged_at") else ""
        )
        if acknowledged_at and acknowledged_at < required_at:
            raise ValidationError(
                f"document {document['number']} was acknowledged before it was required"
            )
        values = (required_at, acknowledged_at)
        existing_row = imp.conn.execute(
            "SELECT * FROM document_acknowledgements "
            "WHERE document_id = ? AND version_no = ? AND worker_id = ?",
            (int(document["id"]), version_no, worker_id),
        ).fetchone()
        _guard_document_child(imp, document, existing_row, fields, values)
        _field_upsert(
            imp,
            "document_acknowledgements",
            f"{document['number']}/v{version_no}/{worker_code}",
            _existing_id(existing_row),
            table="document_acknowledgements",
            fields=fields,
            values=values,
            insert_prefix=("document_id", "version_no", "worker_id"),
            insert_values=(int(document["id"]), version_no, worker_id, *values),
        )

    imp._each("document_acknowledgements", rows, handle)


def validate_document_coherence(imp: _Importer, document_rows: list[Any]) -> None:
    """Re-judge the version ledger for documents the snapshot names.

    Versions run contiguously from 1 to the document's current
    version, every earlier version stands superseded, the current
    one does not, and acknowledgements name a version that
    exists.
    """
    numbers = {
        str(row.get("number"))
        for row in document_rows
        if isinstance(row, dict) and row.get("number")
    }
    for number in sorted(numbers):
        document = _existing_row(imp.conn, "documents", "number", number)
        if document is None:
            continue
        versions = imp.conn.execute(
            "SELECT version_no, superseded_at FROM document_versions "
            "WHERE document_id = ? ORDER BY version_no",
            (int(document["id"]),),
        ).fetchall()
        current = int(document["current_version"])
        present = [int(version["version_no"]) for version in versions]
        problems: list[str] = []
        if present != list(range(1, current + 1)):
            problems.append(
                f"versions {present} do not run contiguously to current version {current}"
            )
        for version in versions:
            superseded = bool(str(version["superseded_at"]))
            if int(version["version_no"]) < current and not superseded:
                problems.append(f"version {version['version_no']} was never superseded")
            if int(version["version_no"]) == current and superseded:
                problems.append("the current version stands superseded")
        stray = imp.conn.execute(
            "SELECT COUNT(*) AS n FROM document_acknowledgements a "
            "WHERE a.document_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM document_versions v "
            "WHERE v.document_id = a.document_id "
            "AND v.version_no = a.version_no)",
            (int(document["id"]),),
        ).fetchone()
        if int(stray["n"]):
            problems.append("acknowledgements name a version that does not exist")
        for problem in problems:
            imp.errors.append(
                {"entity": "documents", "key": number, "error": f"document {number}: {problem}"}
            )
