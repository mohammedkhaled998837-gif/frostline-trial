"""Channel handlers for address-book snapshot import.

Split out of ``interchange_import_contacts`` for size;
re-exported there so callers have one import. A contact's
channels are an ordered list, so a method is named by its
contact, type, and position slot: editing or reordering the
list converges slot by slot under ``update``, while a channel
the snapshot no longer carries is left in place, as with every
other child set. Row shapes are judged canonical, exactly as
the service stores them: spacing-collapsed names, lower-cased
emails, and digit-only phones.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.contacts import KINDS, MAX_CHANNELS, _clean_email, _clean_name, _clean_phone
from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import _int, _text
from frostline.validation import require_choice, require_int_range

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_METHOD_TYPES = ("email", "phone")


def _contact_name(row: dict[str, Any], field: str = "name") -> str:
    raw = _text(row, field)
    cleaned = _clean_name(raw)
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _contact_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    name = _contact_name(row, "contact_name")
    kind = require_choice(_text(row, "contact_kind"), KINDS, field="contact_kind")
    found = imp.conn.execute(
        "SELECT id, name, kind FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ?",
        (name, kind),
    ).fetchone()
    if found is None:
        raise NotFoundError("contact", f"{name}/{kind}")
    return found


def _method_row(row: dict[str, Any]) -> tuple[str, str, str, str, int]:
    name = _contact_name(row, "contact_name")
    kind = require_choice(_text(row, "contact_kind"), KINDS, field="contact_kind")
    method_type = require_choice(_text(row, "method_type"), _METHOD_TYPES, field="method_type")
    raw = _text(row, "value")
    value = _clean_email(raw) if method_type == "email" else _clean_phone(raw)
    if raw != value:
        raise ValidationError(f"contact {name}/{kind} {method_type} {raw!r} is not canonical")
    position = require_int_range(
        _int(row, "position"), field="position", minimum=0, maximum=MAX_CHANNELS - 1
    )
    return name, kind, method_type, value, position


def import_contact_methods(imp: _Importer, rows: list[Any]) -> None:
    # Pre-scan the document: which slots it claims per contact and
    # type, and whether it carries one value twice. A value found
    # in the database at a claimed slot is mid-reorder, not a
    # duplicate; a value carried twice by the document is refused.
    claimed: dict[tuple[str, str, str], set[int]] = {}
    carried: dict[tuple[str, str, str, str], int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            name, kind, method_type, value, position = _method_row(row)
        except ValidationError:
            continue  # the row handler records the error
        claimed.setdefault((name.lower(), kind, method_type), set()).add(position)
        key = (name.lower(), kind, method_type, value)
        carried[key] = carried.get(key, 0) + 1

    def handle(row: dict[str, Any]) -> None:
        name, kind, method_type, value, position = _method_row(row)
        parent = _contact_parent(imp, row)
        label = f"contact {parent['name']}/{parent['kind']}"
        if carried.get((name.lower(), kind, method_type, value), 0) > 1:
            raise ValidationError(
                f"{label} already carries {method_type} {value!r} twice in the snapshot"
            )
        contact_id = int(parent["id"])
        existing_row = imp.conn.execute(
            "SELECT id, value FROM contact_methods WHERE contact_id = ? "
            "AND method_type = ? AND position = ?",
            (contact_id, method_type, position),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        clash = imp.conn.execute(
            "SELECT id, position FROM contact_methods WHERE contact_id = ? "
            "AND method_type = ? AND value = ? AND position != ?",
            (contact_id, method_type, value, position),
        ).fetchone()
        if clash is not None:
            slots = claimed.get((name.lower(), kind, method_type), set())
            if int(clash["position"]) not in slots:
                raise ValidationError(
                    f"{label} already carries {method_type} {value!r} "
                    f"at position {clash['position']}"
                )
            if imp.on_conflict == "update":
                # Mid-reorder: park the clashing row on a temporary
                # value inside this transaction so the unique index
                # never sees the value twice; its own row, claimed
                # above, overwrites the placeholder when it lands.
                parked = f"{value}#reorder-{int(clash['id'])}"
                imp.conn.execute(
                    "UPDATE contact_methods SET value = ? WHERE id = ?",
                    (parked, int(clash["id"])),
                )
        imp.upsert(
            "contact_methods",
            f"{label}/{method_type}/{position}",
            existing,
            insert_sql=(
                "INSERT INTO contact_methods (contact_id, method_type, "
                "value, position) VALUES (?, ?, ?, ?)"
            ),
            insert_params=(contact_id, method_type, value, position),
            update_sql="UPDATE contact_methods SET value = ? WHERE id = ?",
            update_params=(value, existing),
        )

    imp._each("contact_methods", rows, handle)
