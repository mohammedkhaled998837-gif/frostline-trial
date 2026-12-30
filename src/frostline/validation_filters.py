"""Filter-clause helpers for Frostline list services.

Split from :mod:`frostline.validation_query` for size: status and
text-search filters become WHERE clauses with bind parameters here,
while that module keeps limit/offset validation and the paging tail
that runs the filtered SELECTs.
"""

from __future__ import annotations

from frostline.errors import ValidationError
from frostline.validation import _require_str, require_code


def like_term(search: str) -> str:
    """Build a contains-match LIKE pattern with wildcards escaped.

    Search text is literal: a user typing ``%`` or ``_`` is looking
    for those characters, not asking for every row. Pair with
    ``ESCAPE '\\'`` in the query.
    """
    escaped = (
        _require_str(search, field="search")
        .strip()
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    return f"%{escaped}%"


def require_choice(value: str, choices: tuple[str, ...], *, field: str) -> str:
    cleaned = _require_str(value, field=field).strip().lower()
    if cleaned not in choices:
        allowed = ", ".join(choices)
        raise ValidationError(f"{field} must be one of: {allowed}; got {value!r}")
    return cleaned


def status_search_clauses(
    *,
    status: str | None,
    choices: tuple[str, ...],
    field: str,
    search: str | None,
    search_columns: tuple[str, ...],
    status_column: str = "status",
) -> tuple[list[str], list[object]]:
    """WHERE clauses/params for the standard status + text-search list filter.

    Search text is literal (wildcards escaped by :func:`like_term`) and
    matches any of ``search_columns``; a blank search adds no clause.
    """
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append(f"{status_column} = ?")
        params.append(require_choice(status, choices, field=field))
    if search is not None and _require_str(search, field="search").strip():
        likes = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in search_columns)
        clauses.append(f"({likes})")
        params.extend([like_term(search)] * len(search_columns))
    return clauses, params


def status_filter(
    status: str | None,
    choices: tuple[str, ...],
    *,
    field: str,
    column: str = "status",
) -> tuple[list[str], list[object]]:
    """Clauses/params for an optional exact-status list filter."""
    if status is None:
        return [], []
    return [f"{column} = ?"], [require_choice(status, choices, field=field)]


def where_suffix(clauses: list[str]) -> str:
    """WHERE fragment with a leading space, for splicing after a SELECT."""
    return f" WHERE {' AND '.join(clauses)}" if clauses else ""


def where_clause(clauses: list[str]) -> str:
    """Render accumulated filter clauses as a WHERE fragment (or empty).

    List services build ``clauses``/``params`` pairs and splice the
    fragment into their SELECT; keeping the rendering here means the
    empty-filter case is spelled one way everywhere.
    """
    return f"WHERE {' AND '.join(clauses)}" if clauses else ""


def choice_clause(
    clauses: list[str],
    params: list[object],
    column: str,
    value: str | None,
    choices: tuple[str, ...],
    *,
    field: str,
) -> None:
    """Append an optional exact-choice filter clause, validated."""
    if value is not None:
        clauses.append(f"{column} = ?")
        params.append(require_choice(value, choices, field=field))


def code_clause(
    clauses: list[str], params: list[object], column: str, code: str | None, *, field: str
) -> None:
    """Append an optional exact-code filter clause, validated."""
    if code is not None:
        clauses.append(f"{column} = ?")
        params.append(require_code(code, field=field))


def add_filter(clauses: list[str], params: list[object], clause: str, value: object) -> None:
    """Append ``clause`` with its bind ``value`` unless the value is absent.

    List services accumulate optional filters one by one; spelling the
    absent-check, clause, and parameter together here keeps each filter
    one line and guarantees clause/parameter pairs cannot drift apart.
    A resolved id or cleaned code is passed as ``value`` (``None`` when
    the operator did not supply the filter).
    """
    if value is not None:
        clauses.append(clause)
        params.append(value)
