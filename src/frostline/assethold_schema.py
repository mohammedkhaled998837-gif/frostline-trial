"""Schema for the asset hold register.

Wired into the numbered migrations as migration 73 (after
location holds 72).
:func:`apply_assethold_schema` creates the table directly
(that is how the tests build their databases) and service entry
points call :func:`require_assethold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps using assets as
before.

One new table is created; nothing existing is altered. An
asset hold records that one fixed asset must not be operated,
moved, or relied on -- a cracked forklift mast, a compressor
tripping its breaker, a vehicle awaiting inspection -- with
the category, the severity, the reason, and an optional review
date kept on the record. It is the service fence; disposal is
the separate end-of-life state, and a hold never disposes of
anything by itself. The asset is keyed by code text with no
foreign key, the same shape location holds use, so a hold can
be recorded before the asset register exists; when the
register is present the service checks the asset is real.

At most one hold per asset is active at a time (the partial
unique index below); releasing it keeps the row for history and
frees the asset for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

ASSETHOLD_DDL = hold_register_ddl(
    table="asset_holds",
    code_field="asset_code",
    categories=("safety", "maintenance", "damage", "security", "inspection", "other"),
)

ASSETHOLD_TABLES: tuple[str, ...] = ("asset_holds",)


apply_assethold_schema, assethold_present, require_assethold_schema = schema_functions(
    name="assethold",
    label="asset holds",
    table_label="asset hold",
    tables=ASSETHOLD_TABLES,
    ddl=ASSETHOLD_DDL,
    missing=(
        "asset hold table is missing from this database; "
        "upgrade Frostline so the asset-hold migration runs"
    ),
)
