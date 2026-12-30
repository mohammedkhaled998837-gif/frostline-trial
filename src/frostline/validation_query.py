"""Query and paging helpers for Frostline list services.

Scalar input validation lives in :mod:`frostline.validation`; this
module builds on it to spell the list-query shape once: status and
text-search filters become WHERE clauses with bind parameters, limits
and offsets are validated before they reach SQL, and filtered SELECTs
run through one paging tail so list services cannot drift apart.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypedDict

from frostline.sql_identifiers import sql_identifier, sql_order_by
from frostline.validation import (
    require_int_range,
    require_non_negative_int,
    require_positive_int,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack


def require_limit(limit: int) -> int:
    """Validate a list query's LIMIT where zero means no rows."""
    return require_non_negative_int(limit, field="limit")


def capped_limit(limit: int, *, maximum: int = 1000) -> int:
    """Validate a list query's LIMIT against the standard ceiling."""
    return require_int_range(limit, field="limit", minimum=1, maximum=maximum)


def require_pagination(limit: int, offset: int) -> None:
    """Validate a list query's LIMIT/OFFSET pair."""
    require_positive_int(limit, field="limit")
    require_non_negative_int(offset, field="offset")


def pagination_params(limit: int, offset: int) -> list[int]:
    """Validated LIMIT/OFFSET bind values for a list query."""
    require_pagination(limit, offset)
    return [limit, offset]


class PageKwargs(TypedDict):
    """Ordering and paging arguments every paged list SELECT takes."""

    order_by: str
    limit: int
    offset: int


class CappedKwargs(TypedDict):
    """Ordering and cap arguments every capped list SELECT takes."""

    order_by: str
    limit: int


def paged_select(
    conn: sqlite3.Connection,
    select: str,
    clauses: list[str],
    params: list[object],
    **kwargs: Unpack[PageKwargs],
) -> list[sqlite3.Row]:
    """Run a filtered list SELECT with the standard paging tail.

    ``select`` is the fixed FROM/JOIN head a service owns; clauses,
    ordering, and paging are spelled once here so list services
    cannot drift on the WHERE/LIMIT/OFFSET shape.
    """
    return conn.execute(
        f"{select} {where_clause(clauses)} ORDER BY {sql_order_by(kwargs['order_by'])} "
        "LIMIT ? OFFSET ?",
        [*params, *pagination_params(kwargs["limit"], kwargs["offset"])],
    ).fetchall()


def presented_page(
    conn: sqlite3.Connection,
    select: str,
    clauses: list[str],
    params: list[object],
    *,
    present: Callable[[sqlite3.Row], dict[str, Any]],
    **kwargs: Unpack[PageKwargs],
) -> list[dict[str, Any]]:
    """One presented page of a filtered list SELECT (see paged_select)."""
    return [present(row) for row in paged_select(conn, select, clauses, params, **kwargs)]


def presented_capped(
    conn: sqlite3.Connection,
    select: str,
    clauses: list[str],
    params: list[object],
    *,
    present: Callable[[sqlite3.Row], dict[str, Any]],
    **kwargs: Unpack[CappedKwargs],
) -> list[dict[str, Any]]:
    """Presented rows of a capped list SELECT (see capped_select)."""
    return [present(row) for row in capped_select(conn, select, clauses, params, **kwargs)]


def presented_choice_page(
    conn: sqlite3.Connection,
    select: str,
    filters: tuple[tuple[str, str | None, tuple[str, ...], str], ...],
    *,
    present: Callable[[sqlite3.Row], dict[str, Any]],
    clauses: list[str] | None = None,
    params: list[object] | None = None,
    **kwargs: Unpack[PageKwargs],
) -> list[dict[str, Any]]:
    """One presented page filtered by exact-choice columns.

    Each filter is ``(column, value, choices, field)``: a ``None``
    value adds no clause, a given value is validated against
    ``choices`` (see :func:`choice_clause`). ``clauses``/``params``
    carry filters a service resolved itself; the choice filters are
    appended after them, so validation order matches the caller's
    own filters first, choices next, paging last.
    """
    clauses = [] if clauses is None else clauses
    params = [] if params is None else params
    for column, value, choices, field in filters:
        choice_clause(clauses, params, column, value, choices, field=field)
    return presented_page(conn, select, clauses, params, present=present, **kwargs)


def capped_select(
    conn: sqlite3.Connection,
    select: str,
    clauses: list[str],
    params: list[object],
    **kwargs: Unpack[CappedKwargs],
) -> list[sqlite3.Row]:
    """Run a filtered list SELECT capped at the standard ceiling."""
    return conn.execute(
        f"{select} {where_clause(clauses)} ORDER BY {sql_order_by(kwargs['order_by'])} LIMIT ?",
        [*params, capped_limit(kwargs["limit"])],
    ).fetchall()


def search_page(
    conn: sqlite3.Connection,
    table: str,
    *,
    status: str | None,
    choices: tuple[str, ...],
    field: str,
    search: str | None,
    search_columns: tuple[str, ...],
    limit: int,
    offset: int,
    order_by: str = "code",
) -> list[sqlite3.Row]:
    """One page of a status/search-filtered registry table."""
    clauses, params = status_search_clauses(
        status=status,
        choices=choices,
        field=field,
        search=search,
        search_columns=search_columns,
    )
    return paged_select(
        conn,
        f"SELECT * FROM {sql_identifier(table, field='table')}",  # noqa: S608
        clauses,
        params,
        order_by=order_by,
        limit=limit,
        offset=offset,
    )


class ListKwargs(TypedDict, total=False):
    """Paging/filter arguments every registry list accepts."""

    status: str | None
    search: str | None
    limit: int
    offset: int


def registry_page(
    conn: sqlite3.Connection,
    table: str,
    *,
    choices: tuple[str, ...],
    field: str,
    search_columns: tuple[str, ...],
    present: Callable[[sqlite3.Row], dict[str, Any]],
    default_limit: int,
    **kwargs: Unpack[ListKwargs],
) -> list[dict[str, Any]]:
    """One presented page of a status/search-filtered registry."""
    rows = search_page(
        conn,
        table,
        status=kwargs.get("status"),
        choices=choices,
        field=field,
        search=kwargs.get("search"),
        search_columns=search_columns,
        limit=kwargs.get("limit", default_limit),
        offset=kwargs.get("offset", 0),
    )
    return [present(row) for row in rows]


# Filter-clause construction lives in ``validation_filters`` (split for
# size); re-exported here so existing ``validation_query`` imports work.
from frostline.validation_filters import add_filter as add_filter  # noqa: E402, PLC0414
from frostline.validation_filters import choice_clause as choice_clause  # noqa: E402, PLC0414
from frostline.validation_filters import code_clause as code_clause  # noqa: E402, PLC0414
from frostline.validation_filters import like_term as like_term  # noqa: E402, PLC0414
from frostline.validation_filters import require_choice as require_choice  # noqa: E402, PLC0414
from frostline.validation_filters import status_filter as status_filter  # noqa: E402, PLC0414
from frostline.validation_filters import status_search_clauses as status_search_clauses  # noqa: E402, PLC0414
from frostline.validation_filters import where_clause as where_clause  # noqa: E402, PLC0414
from frostline.validation_filters import where_suffix as where_suffix  # noqa: E402, PLC0414
