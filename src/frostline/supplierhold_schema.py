"""Schema for the supplier quality-hold register.

Wired into the numbered migrations as migration 67, after
location quarantine holds (66). :func:`apply_supplierhold_schema`
creates the table
directly (that is how the tests build their databases) and
service entry points call :func:`require_supplierhold_schema` so
an older database fails with a typed error instead of a raw
sqlite message. The purchasing-side refusal alone tolerates the
missing table, so a pre-migration database keeps ordering as
before.

One new table is created; nothing existing is altered. A quality
hold records that one supplier is fenced off from new orders --
a contamination finding, a broken cold chain, missing
certificates, a failed audit -- with the category, the severity,
the reason, and an optional review date kept on the record. The
supplier is keyed by code text with no foreign key, the same
shape quarantine holds use, so a hold can be recorded before the
supplier register exists; when the register is present the
service checks the supplier is real.

At most one hold per supplier is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the supplier for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

SUPPLIERHOLD_DDL = hold_register_ddl(
    table="supplier_quality_holds",
    code_field="supplier_code",
    categories=(
        "quality",
        "contamination",
        "temperature",
        "documentation",
        "audit",
        "other",
    ),
)

SUPPLIERHOLD_TABLES: tuple[str, ...] = ("supplier_quality_holds",)


apply_supplierhold_schema, supplierhold_present, require_supplierhold_schema = schema_functions(
    name="supplierhold",
    label="supplier quality holds",
    table_label="supplier quality-hold",
    tables=SUPPLIERHOLD_TABLES,
    ddl=SUPPLIERHOLD_DDL,
    missing=(
        "supplier quality hold table is missing from this database; "
        "upgrade Frostline so the supplier-hold migration runs"
    ),
)
