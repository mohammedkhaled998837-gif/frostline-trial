"""Schema for the site hold register.

Wired into the numbered migrations as migration 77 (after
container holds 76).
:func:`apply_sitehold_schema` creates the table directly (that
is how the tests build their databases) and service entry
points call :func:`require_sitehold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps operating its sites
as before.

One new table is created; nothing existing is altered. A site
hold records that one physical cold store must not receive,
dispatch, or transfer stock -- a roof leak over the chamber
row, a contamination finding awaiting clearance, a regulatory
suspension -- with the category, the severity, the reason, and
an optional review date kept on the record. It is the
operations fence; closing the site is the separate end-of-life
state, and a hold never closes a site, cancels a transfer,
moves stock, or changes a chamber assignment by itself. The
site is keyed by code text with no foreign key, the same shape
pallet holds use, so a hold can be recorded before the site
register exists; when the register is present the service
checks the site is real.

At most one hold per site is active at a time (the partial
unique index below); releasing it keeps the row for history
and frees the site for a later hold. Timestamps are stored as
UTC ISO strings and the review date as an ISO calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

SITEHOLD_DDL = hold_register_ddl(
    table="site_holds",
    code_field="site_code",
    categories=(
        "safety",
        "maintenance",
        "contamination",
        "security",
        "regulatory",
        "other",
    ),
)

SITEHOLD_TABLES: tuple[str, ...] = ("site_holds",)


apply_sitehold_schema, sitehold_present, require_sitehold_schema = schema_functions(
    name="sitehold",
    label="site holds",
    table_label="site hold",
    tables=SITEHOLD_TABLES,
    ddl=SITEHOLD_DDL,
    missing=(
        "site hold table is missing from this database; "
        "upgrade Frostline so the site-hold migration runs"
    ),
)
