"""Customer holds: which customers must not be served, and why.

A customer hold is the register entry behind a simple operator
question -- may we receive for, pick for, or ship to this
customer today? Placing a hold records the category
(compliance, documentation, dispute, quality, safety, other),
how severe the finding is (minor, major, critical), why the
customer was fenced off, an optional note, and an optional
review date. It is the operational fence; the credit hold is
the separate money fence, and either can be in force without
the other. At most one hold per customer is ``active``; placing
a second is a conflict naming the hold already in force.
Releasing keeps the row for history, with who released it and
why, and frees the customer for a later hold. A released hold
cannot change.

The customer is keyed by code text. When the customer register
exists the customer must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a closed customer takes no new hold, while rewording or
releasing an existing one stays open as history-keeping. A
customer already ``suspended`` may still be held -- that is
exactly when the fence matters. Releasing an orphan hold --
one whose customer the register does not hold -- also stays
open, as the repair path. Serving services enforce the register
through :func:`refuse_if_customer_held`; a database from before
the customer-hold migration has no table and serves customers
as before, while corrupt stored holds fail closed rather than
vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical customer code, category, severity, reason,
note, review date, actors, and stamps, with the release stamps
agreeing with the last update (releasing stamps both in one
write, and a released hold cannot change afterwards). Two
active holds for one customer are likewise incoherent, because
placing refuses that shape and only a hand-restored row can
make it.

The mechanics live in the shared hold-service core. The
vocabulary, cleaners, field order, presentation, and register
specification live in :mod:`frostline.customerhold_register`
and are re-exported here, so the snapshot importer can spell
the same judgements once; the public operations remain below.
"""

from __future__ import annotations

import sqlite3

from frostline import holds_service
from frostline.holds_common import MAX_ID, MAX_NOTE, MAX_REASON, STATUSES

Connection = sqlite3.Connection

__all__ = [
    "CATEGORIES",
    "FIELDS",
    "MAX_ID",
    "MAX_NOTE",
    "MAX_REASON",
    "SEVERITIES",
    "STATUSES",
    "check_customer_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_customer_held",
    "release_hold",
    "update_hold",
]


def refuse_if_customer_held(conn: Connection, customer_code: str) -> None:
    """Refuse serving a customer under a hold.

    For receiving, order, and shipping services to call inside
    their transaction. A database from before the customer-hold
    migration has no table and serves customers as before; when
    the table exists its rows are judged fail-closed, so a
    corrupt stored hold blocks rather than vanishing. The
    customer code is judged and canonicalised here, so a
    lookalike spelling cannot slip past the register.
    """
    holds_service.refuse_if_held(_SPEC, conn, customer_code)


# The register definition (customerhold_register) is re-exported here so
# callers, including the snapshot importer, see one customer-hold module;
# the operations above read _SPEC at call time.
from frostline.customerhold_register import (  # noqa: E402, F401
    _CLEANERS,
    _SPEC,
    CATEGORIES,
    FIELDS,
    SEVERITIES,
)

# Get, update, and release name no register code, so they bind
# from the shared operations; place, list, and check bind from
# the shared code operations, which rebuild the signature
# around customer_code and the compliance category default.
get_hold, update_hold, release_hold, place_hold, list_holds, check_customer_hold = (
    holds_service.bind_hold_operations(
        _SPEC,
        code_param="customer_code",
        check_name="check_customer_hold",
        default_category="compliance",
    )
)
