"""Audit trail filter construction.

Split from :mod:`frostline.audit_query` at the filter seam: the
filter set every audit read accepts and the WHERE clauses built
from it live here; query, export, and summary live there.
``audit_query`` re-exports these names so existing callers keep
one import path.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any, TypedDict

from frostline.errors import ValidationError
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import optional_text, where_clause


class AuditFilterKwargs(TypedDict, total=False):
    """The filter set every audit read accepts, as keyword arguments."""

    actor: str | None
    actor_prefix: str | None
    action_prefix: str | None
    entity: str | None
    entity_id: str | None
    since: str | None
    until: str | None


@dataclass(frozen=True)
class AuditFilters:
    """One audit filter set, carried between query/export/summary."""

    actor: str | None = None
    actor_prefix: str | None = None
    action_prefix: str | None = None
    entity: str | None = None
    entity_id: str | None = None
    since: str | None = None
    until: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def _prefix_clause(column: str, prefix: str) -> tuple[str, list[object]]:
    """Case-sensitive literal prefix match.

    ``LIKE`` is case-insensitive for ASCII in SQLite, so ``OPS-``
    would match ``ops-alice`` while exact-actor matching would not;
    ``substr`` comparison keeps both filters telling the same story
    and needs no wildcard escaping at all.
    """
    return f"substr({column}, 1, ?) = ?", [len(prefix), prefix]


def _window_clauses(since: str | None, until: str | None) -> tuple[list[str], list[object]]:
    """Inclusive time window; a bare ``until`` date covers its whole day."""
    clauses: list[str] = []
    params: list[object] = []
    start_ts: str | None = None
    if since is not None:
        start_ts = format_ts(parse_ts(since, field="since"))
        clauses.append("created_at >= ?")
        params.append(start_ts)
    if until is not None:
        end_moment = parse_ts(until, field="until")
        if "T" not in until.strip() and " " not in until.strip():
            # Bare date: the whole day is inside the window. The last
            # representable day has no next midnight; cap at its end.
            try:
                end_ts = format_ts(end_moment + timedelta(days=1))
            except OverflowError:
                end_ts = "9999-12-31T23:59:59Z"
                if start_ts is not None and end_ts < start_ts:
                    raise ValidationError(f"until {until!r} is before since {since!r}") from None
                clauses.append("created_at <= ?")
                params.append(end_ts)
                return clauses, params
            if start_ts is not None and end_ts <= start_ts:
                raise ValidationError(f"until {until!r} is not after since {since!r}")
            clauses.append("created_at < ?")
            params.append(end_ts)
        else:
            end_ts = format_ts(end_moment)
            if start_ts is not None and end_ts < start_ts:
                raise ValidationError(f"until {until!r} is before since {since!r}")
            clauses.append("created_at <= ?")
            params.append(end_ts)
    return clauses, params


def _filter_clauses(filters: AuditFilters) -> tuple[list[str], list[object]]:
    """WHERE clauses shared by query, export, and summary."""
    if filters.actor is not None and filters.actor_prefix is not None:
        raise ValidationError("use either actor or actor_prefix, not both")
    clauses, params = _window_clauses(filters.since, filters.until)
    if filters.actor is not None:
        clauses.append("actor = ?")
        params.append(optional_text(filters.actor, field="actor", max_length=80))
    for column, value in (
        ("actor", filters.actor_prefix),
        ("action", filters.action_prefix),
    ):
        if value is not None:
            prefix = optional_text(value, field=f"{column}_prefix", max_length=80)
            clause, clause_params = _prefix_clause(column, prefix)
            clauses.append(clause)
            params.extend(clause_params)
    if filters.entity is not None:
        clauses.append("entity = ?")
        params.append(optional_text(filters.entity, field="entity", max_length=80).lower())
    if filters.entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(str(filters.entity_id))
    return clauses, params


def _where_and_total(
    conn: sqlite3.Connection, filters: AuditFilters
) -> tuple[str, list[object], int]:
    """WHERE clause, params, and total match count for the filters."""
    clauses, params = _filter_clauses(filters)
    where = where_clause(clauses)
    total_row = conn.execute(
        f"SELECT COUNT(*) AS n FROM audit_log {where}",  # noqa: S608
        params,
    ).fetchone()
    return where, params, int(total_row["n"])


def _grouped_counts(
    conn: sqlite3.Connection,
    where: str,
    params: list[object],
    key: str,
    *,
    limit: int | None = None,
    busiest_first: bool = True,
) -> list[dict[str, Any]]:
    """Entry counts grouped by one audit column, busiest first.

    ``key`` is the output name; the grouped expression is the column
    itself, except ``day``, which groups by the date part and stays
    chronological (``busiest_first=False``).
    """
    expression = "substr(created_at, 1, 10)" if key == "day" else key
    order = f"n DESC, {key} ASC" if busiest_first else f"{key} ASC"
    sql = (
        f"SELECT {expression} AS {key}, COUNT(*) AS n FROM audit_log {where} "  # noqa: S608
        f"GROUP BY {expression} ORDER BY {order}"
    )
    bound: list[object] = list(params)
    if limit is not None:
        sql += " LIMIT ?"
        bound.append(limit)
    return [{key: str(row[key]), "entries": int(row["n"])} for row in conn.execute(sql, bound)]
