"""Guards for the identifiers dynamic SQL cannot bind.

Values always travel as bound parameters; the only text ever
interpolated into a statement is an identifier a service owns
(table, column, ordering). Those names are internal literals, but
the shared helpers that receive them refuse anything that is not a
plain lower-case identifier, so a hostile or corrupted name fails
closed with a typed error instead of reaching SQLite. Names read
back from ``sqlite_master`` are quoted instead: a table that
already exists under an odd name is still counted, never executed.
"""

from __future__ import annotations

import re

from frostline.errors import ValidationError

_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_ORDER_TERM_RE = re.compile(
    r"^(?:[a-z_][a-z0-9_]*\.)?[a-z_][a-z0-9_]*"
    r"(?: COLLATE NOCASE)?(?: ASC| DESC)?$"
)


def sql_identifier(name: str, *, field: str = "identifier") -> str:
    """Return ``name`` when it is a plain SQL identifier, else refuse."""
    if not isinstance(name, str) or _IDENTIFIER_RE.fullmatch(name) is None:
        raise ValidationError(f"{field} must be a plain SQL identifier, got {name!r}")
    return name


def sql_order_by(order_by: str) -> str:
    """Return an ORDER BY list of plain identifiers, else refuse.

    Each term is ``[alias.]column`` with an optional ``COLLATE
    NOCASE`` and direction — the only shapes list services spell.
    """
    terms = [term.strip() for term in order_by.split(",")] if isinstance(order_by, str) else []
    if not terms or any(_ORDER_TERM_RE.fullmatch(term) is None for term in terms):
        raise ValidationError(f"order_by must list plain SQL identifiers, got {order_by!r}")
    return ", ".join(terms)


def quoted_identifier(name: str) -> str:
    """Quote an existing identifier read from ``sqlite_master``."""
    return '"' + name.replace('"', '""') + '"'
