"""Schema for the customer credit-hold register.

Wired into the numbered migrations as migration 65, after door
maintenance (64). :func:`apply_credithold_schema` creates the
table directly (that
is how the tests build their databases) and service entry points
call :func:`require_credithold_schema` so an older database fails
with a typed error instead of a raw sqlite message. The
order-side refusal alone tolerates the missing table, so a
pre-migration database keeps trading as before.

One new table is created; nothing existing is altered. A credit
hold records that one customer must not take new work on credit --
overdue invoices, a bounced payment, a limit review -- with the
reason and the amount at risk kept on the record. The customer is
keyed by code text with no foreign key, the same shape door
maintenance windows use, so a hold can be recorded before the
customer register exists; when the register is present the
service checks the customer is real.

At most one hold per customer is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the customer for a later hold. Amounts are exact integer
cents, zero meaning no amount was recorded. Timestamps are stored
as UTC ISO strings.
"""

from __future__ import annotations

from frostline.schema_common import HOLD_REGISTER_TAIL_DDL, schema_functions

CREDITHOLD_DDL = (
    """
CREATE TABLE customer_credit_holds (
    id INTEGER PRIMARY KEY,
    customer_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    exposure_cents INTEGER NOT NULL DEFAULT 0 CHECK (exposure_cents >= 0),
"""
    + HOLD_REGISTER_TAIL_DDL
    + """    CHECK (customer_code <> ''),
    CHECK (reason <> ''),
    CHECK ((status = 'released') = (released_at <> ''))
);
CREATE UNIQUE INDEX idx_customer_credit_holds_active_identity
    ON customer_credit_holds(customer_code)
    WHERE status = 'active';
CREATE INDEX idx_customer_credit_holds_customer_status
    ON customer_credit_holds(customer_code, status, created_at);
"""
)

CREDITHOLD_TABLES: tuple[str, ...] = ("customer_credit_holds",)


apply_credithold_schema, credithold_present, require_credithold_schema = schema_functions(
    name="credithold",
    label="customer credit holds",
    table_label="credit-hold",
    tables=CREDITHOLD_TABLES,
    ddl=CREDITHOLD_DDL,
    missing=(
        "customer credit hold table is missing from this database; "
        "upgrade Frostline so the credit-holds migration runs"
    ),
)
