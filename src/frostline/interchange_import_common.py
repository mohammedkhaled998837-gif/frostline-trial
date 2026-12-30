"""Shared row-field helpers for snapshot import handlers.

Snapshot rows are untrusted JSON objects: every field is type-checked
here before a handler touches the database, so a hostile or corrupt
document produces a typed per-row error instead of a crash or a
silently coerced value. The terminal-state guards and upsert shapes
live in ``interchange_import_guards`` and are re-exported here so
handlers keep one import.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_guards import (
    _check_retired,
    _child_upsert,
    _consume_sibling,
    _consumed_existing,
    _existing_id,
    _field_upsert,
    _guard_child,
    _guard_closed_customer,
    _guard_numbered_parent,
    _guard_terminal,
    _history_field_upsert,
    _history_guard,
    _pick_candidate,
    _refuse_door_window_overlap,
    _siblings,
    _stamped_upsert,
    _terminal_field_upsert,
    _terminal_guard,
    _terminal_stamped_upsert,
    _text,
    _timestamp,
)
from frostline.schema_common import tables_present
from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import normalize_ts, parse_date
from frostline.validation import (
    actor_name,
    refuse_folding_lookalikes,
    refuse_hostile_text,
    require_choice,
    require_code,
)

__all__ = [
    "_canonical",
    "_canonical_actor",
    "_canonical_stamps",
    "_check_retired",
    "_check_stamps",
    "_child_upsert",
    "_consume_sibling",
    "_consumed_existing",
    "_date",
    "_existing_id",
    "_existing_row",
    "_field_upsert",
    "_flag",
    "_guard_child",
    "_guard_closed_customer",
    "_guard_numbered_parent",
    "_guard_terminal",
    "_history_field_upsert",
    "_history_guard",
    "_int",
    "_judge_actor",
    "_judge_exported_at",
    "_load_snapshot_file",
    "_lookup",
    "_opt_date",
    "_opt_int",
    "_opt_timestamp",
    "_optional_code",
    "_parent_row",
    "_pick_candidate",
    "_reference_pair",
    "_refuse_door_window_overlap",
    "_require_register_asset",
    "_require_register_chamber",
    "_require_register_customer",
    "_require_register_door",
    "_require_register_location",
    "_require_register_pallet",
    "_require_register_sensor",
    "_require_register_site",
    "_require_register_supplier",
    "_required_timestamp",
    "_resolve",
    "_resolve_code",
    "_resolve_code_optional",
    "_resolve_lot",
    "_resolve_optional",
    "_siblings",
    "_site_chamber",
    "_stamped_upsert",
    "_terminal_field_upsert",
    "_terminal_guard",
    "_terminal_stamped_upsert",
    "_text",
    "_timestamp",
]


def _require_register_row(  # noqa: PLR0917 - register wording travels together
    imp: Any, code: str, table: str, noun: str, register_noun: str, identity_noun: str, restore: str
) -> None:
    """A register-keyed row must name a real entry when the register exists.

    Without the register the code alone records, as at creation; a
    retired entry still restores its rows, so only absence and
    duplicate identity refuse, in the handler's wording.
    """
    table = sql_identifier(table, field="table")
    if not tables_present(imp.conn, (table,)):
        return
    rows = imp.conn.execute(
        f"SELECT code FROM {table} WHERE code = ? COLLATE NOCASE",  # noqa: S608
        (code,),
    ).fetchall()
    if not rows:
        raise ValidationError(
            f"{noun} names {register_noun} {code}, which is not in the {register_noun} "
            f"register; restore the {register_noun} before its {restore}"
        )
    if len(rows) > 1:
        raise ValidationError(f"{identity_noun} {code} is incoherent: duplicate identity rows")


def _require_register_asset(imp: Any, asset: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, asset, "fixed_assets", noun, "asset", "asset", restore)


def _require_register_chamber(imp: Any, chamber: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, chamber, "chambers", noun, "chamber", "chamber", restore)


def _require_register_door(imp: Any, door: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, door, "dock_doors", noun, "door", "dock door", restore)


def _require_register_customer(imp: Any, customer: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, customer, "customers", noun, "customer", "customer", restore)


def _require_register_location(imp: Any, location: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, location, "locations", noun, "location", "location", restore)


def _require_register_pallet(imp: Any, pallet: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, pallet, "pallet_types", noun, "pallet type", "pallet type", restore)


def _require_register_sensor(imp: Any, sensor: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, sensor, "sensors", noun, "sensor", "sensor", restore)


def _require_register_site(imp: Any, site: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, site, "sites", noun, "site", "site", restore)


def _require_register_supplier(imp: Any, supplier: str, *, noun: str, restore: str) -> None:
    _require_register_row(imp, supplier, "suppliers", noun, "supplier", "supplier", restore)


def _int(row: dict[str, Any], field: str, *, default: int = 0) -> int:
    value = row.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number, got {value!r}")
    return value


def _opt_int(row: dict[str, Any], field: str) -> int | None:
    """A nullable whole number: absent or JSON null reads as None."""
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number or null, got {value!r}")
    return value


def _flag(row: dict[str, Any], field: str, *, default: int = 1) -> int:
    """A 0/1 flag; JSON booleans are accepted as their integer value."""
    value = row.get(field, default)
    if isinstance(value, bool):
        return int(value)
    if not isinstance(value, int) or value not in (0, 1):
        raise ValidationError(f"{field} must be 0 or 1, got {value!r}")
    return value


def _canonical(row: dict[str, Any], field: str, cleaned: str) -> str:
    """A field already spelled exactly as the service stores it."""
    raw = _text(row, field)
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _canonical_actor(row: dict[str, Any], field: str, clean: Callable[[str], str]) -> str:
    # The service's own actor judgement, lookalikes included, so a
    # restored row never reads back incoherent.
    return _canonical(row, field, clean(_text(row, field)))


def _canonical_stamps(
    row: dict[str, Any], label: str, clean: Callable[[str], str]
) -> tuple[str, str, str, str]:
    created = _required_timestamp(row, "created_at")
    updated = _required_timestamp(row, "updated_at")
    if updated < created:
        raise ValidationError(f"{label} was updated before it was created")
    return (
        created,
        _canonical_actor(row, "created_by", clean),
        updated,
        _canonical_actor(row, "updated_by", clean),
    )


def _opt_timestamp(row: dict[str, Any], field: str) -> str:
    """An optional timestamp: empty stays empty, present is normalized."""
    raw = _text(row, field)
    return normalize_ts(raw, field=field) if raw else ""


def _date(row: dict[str, Any], field: str) -> str:
    raw = _text(row, field)
    if not raw:
        raise ValidationError(f"{field} must be a date like 2026-12-26, got {raw!r}")
    return parse_date(raw, field=field).isoformat()


def _opt_date(row: dict[str, Any], field: str) -> str:
    raw = _text(row, field)
    return parse_date(raw, field=field).isoformat() if raw else ""


def _optional_code(row: dict[str, Any], field: str) -> str:
    """An optional operator code: empty means unlinked, else canonical."""
    raw = _text(row, field)
    return require_code(raw, field=field) if raw.strip() else ""


def _lookup(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> int | None:
    row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row is not None else None


def _resolve(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...], entity: str, key: str
) -> int:
    """Resolve a code reference to an id or raise a typed not-found."""
    found = _lookup(conn, sql, params)
    if found is None:
        raise NotFoundError(entity, key)
    return found


def _resolve_optional(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...], entity: str, key: str
) -> int | None:
    """Resolve an optional code reference; an empty key means unlinked."""
    if not key:
        return None
    return _resolve(conn, sql, params, entity, key)


def _resolve_code(conn: sqlite3.Connection, table: str, entity: str, code: str) -> int:
    """Resolve a ``code`` column reference to its id."""
    table = sql_identifier(table, field="table")
    return _resolve(conn, f"SELECT id FROM {table} WHERE code = ?", (code,), entity, code)  # noqa: S608


def _resolve_code_optional(
    conn: sqlite3.Connection, table: str, entity: str, code: str
) -> int | None:
    """Optional variant of :func:`_resolve_code`; empty code is unlinked."""
    if not code:
        return None
    return _resolve_code(conn, table, entity, code)


def _existing_row(
    conn: sqlite3.Connection, table: str, column: str, key: object
) -> sqlite3.Row | None:
    """The row a natural key already names, or None for a new key."""
    table = sql_identifier(table, field="table")
    column = sql_identifier(column, field="column")
    query = f"SELECT * FROM {table} WHERE {column} = ?"  # noqa: S608
    row: sqlite3.Row | None = conn.execute(query, (key,)).fetchone()
    return row


def _reference_pair(row: dict[str, Any], kinds: tuple[str, ...]) -> tuple[str, str]:
    """A kind-plus-code document reference, both halves or neither."""
    kind = _text(row, "reference_kind").strip().lower()
    code = _text(row, "reference_code").strip()
    if bool(kind) != bool(code):
        raise ValidationError("reference kind and reference code must be given together")
    if not kind:
        return "", ""
    return (
        require_choice(kind, kinds, field="reference kind"),
        require_code(code, field="reference code"),
    )


def _required_timestamp(row: dict[str, Any], field: str) -> str:
    """A lifecycle stamp that must be present, normalized."""
    raw = _text(row, field)
    if not raw:
        raise ValidationError(f"{field} must be a timestamp, got {raw!r}")
    return normalize_ts(raw, field=field)


def _check_stamps(
    label: str,
    status: str,
    stamps: dict[str, str],
    required: dict[str, tuple[str, ...]],
) -> None:
    """Status and lifecycle stamps must tell the same story.

    ``required`` maps each stamp field to the statuses that carry it;
    a stamp present outside those statuses, or missing inside them,
    is a document the service could never have produced.
    """
    for field, statuses in required.items():
        if status in statuses and not stamps[field]:
            raise ValidationError(f"{label} is {status} but has no {field}")
        if status not in statuses and stamps[field]:
            raise ValidationError(f"{label} is {status} but carries a {field}")


def _parent_row(
    conn: sqlite3.Connection, table: str, column: str, key: object, entity: str
) -> sqlite3.Row:
    """The parent row a child names, or a typed not-found."""
    row = _existing_row(conn, table, column, key)
    if row is None:
        raise NotFoundError(entity, str(key))
    return row


def _resolve_lot(conn: sqlite3.Connection, customer_code: str, sku: str, lot_code: str) -> int:
    """Resolve a lot by its product's customer, SKU, and lot code."""
    return _resolve(
        conn,
        "SELECT lo.id FROM lots lo "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "WHERE c.code = ? AND p.sku = ? AND lo.lot_code = ?",
        (customer_code, sku, lot_code),
        "lot",
        f"{customer_code}/{sku}/{lot_code}",
    )


def _judge_actor(actor: str | None) -> None:
    """Judge the importing actor before any row lands.

    The audit entry is written after the import runs, so without an
    upfront check a hostile actor would either be stored verbatim
    (bidi/lookalike spoofing of the audit identity) or fail the
    whole import only after every row was applied and rolled back.
    A blank actor keeps the ``operator`` contract.
    """
    actor_name(actor)
    if isinstance(actor, str) and actor.strip():
        refuse_hostile_text(actor, field="actor", refuse_invisible=True)
        refuse_folding_lookalikes(actor, field="actor")


def _judge_exported_at(snapshot: dict[str, Any]) -> None:
    """The envelope stamp, when present, must be a real timestamp."""
    exported = snapshot.get("exported_at")
    if exported is None:
        return
    if not isinstance(exported, str) or not exported.strip():
        raise ValidationError(f"snapshot exported_at must be a timestamp, got {exported!r}")
    normalize_ts(exported, field="exported_at")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A repeated JSON key must not silently discard its first value."""
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise ValidationError(
                f"snapshot file carries duplicate key {key!r}; "
                "the first copy would be silently dropped"
            )
        document[key] = value
    return document


def _refuse_constant(name: str) -> Any:
    """NaN and Infinity are not JSON values an exporter produced."""
    raise ValidationError(f"snapshot file is not valid JSON: {name} is not a JSON value")


def _load_snapshot_file(source: Path) -> Any:
    """Read a snapshot file strictly: UTF-8 JSON, no duplicate keys."""
    try:
        text = source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"snapshot file is not valid UTF-8: {exc}") from exc
    except OSError as exc:
        raise ValidationError(f"snapshot file cannot be read: {exc}") from exc
    try:
        return json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_refuse_constant
        )
    except json.JSONDecodeError as exc:
        raise ValidationError(f"snapshot file is not valid JSON: {exc}") from exc
    except RecursionError as exc:
        raise ValidationError("snapshot file is nested too deeply to be a snapshot") from exc


def _site_chamber(
    imp: Any, row: dict[str, Any], *, noun: str, number: str
) -> tuple[str, str, int | None]:
    """Optional site/chamber codes, with the chamber on that site.

    A chamber named alongside a site must belong to that site (or
    to no site); naming a chamber of another site is a document
    the service could never have produced.
    """
    site_code = _optional_code(row, "site_code")
    chamber_code = _optional_code(row, "chamber_code")
    chamber_id = _resolve_code_optional(imp.conn, "chambers", "chamber", chamber_code)
    if chamber_id is not None and site_code:
        chamber_site = imp.conn.execute(
            "SELECT COALESCE(s.code, '') AS code FROM chambers ch "
            "LEFT JOIN sites s ON s.id = ch.site_id WHERE ch.id = ?",
            (chamber_id,),
        ).fetchone()
        if chamber_site is not None and str(chamber_site["code"]) not in ("", site_code):
            raise ValidationError(
                f"{noun} {number} chamber {chamber_code} belongs to site "
                f"{chamber_site['code']}, not {site_code}"
            )
    return site_code, chamber_code, chamber_id
