"""Schema for the customer hold register.

Wired into the numbered migrations as migration 71 (after
sensor holds 70).
:func:`apply_customerhold_schema` creates the table directly
(that is how the tests build their databases) and service entry
points call :func:`require_customerhold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps serving customers as
before.

One new table is created; nothing existing is altered. A
customer hold records that one customer must not be served --
a compliance review, missing paperwork, an open dispute, a
quality investigation -- with the category, the severity, the
reason, and an optional review date kept on the record. It is
the operational fence, distinct from the credit hold, which
fences on money owed. The customer is keyed by code text with
no foreign key, the same shape sensor holds use, so a hold can
be recorded before the customer register exists; when the
register is present the service checks the customer is real.

At most one hold per customer is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the customer for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

CUSTOMERHOLD_DDL = hold_register_ddl(
    table="customer_holds",
    code_field="customer_code",
    categories=(
        "compliance",
        "documentation",
        "dispute",
        "quality",
        "safety",
        "other",
    ),
)

CUSTOMERHOLD_TABLES: tuple[str, ...] = ("customer_holds",)


apply_customerhold_schema, customerhold_present, require_customerhold_schema = schema_functions(
    name="customerhold",
    label="customer holds",
    table_label="customer hold",
    tables=CUSTOMERHOLD_TABLES,
    ddl=CUSTOMERHOLD_DDL,
    missing=(
        "customer hold table is missing from this database; "
        "upgrade Frostline so the customer-hold migration runs"
    ),
)
