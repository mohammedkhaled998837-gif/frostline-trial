"""Schema for the pallet hold register.

Wired into the numbered migrations as migration 75 (after
vehicle holds 74). :func:`apply_pallethold_schema` creates the
table directly
(that is how the tests build their databases) and service entry
points call :func:`require_pallethold_schema` so an older
database fails with a typed error instead of a raw sqlite
message. The service-side refusal alone tolerates the missing
table, so a pre-migration database keeps issuing pallets as
before.

One new table is created; nothing existing is altered. A pallet
hold records that one pallet type's pool must not be issued,
exchanged, or loaded -- a batch of EUR pallets with cracked
deck boards, a plastic pool awaiting a hygiene inspection, a
customer pool under a documentation dispute -- with the
category, the severity, the reason, and an optional review
date kept on the record. It is the pool fence; retiring the
pallet type is the separate end-of-life state that freezes its
terms, and a hold never retires a type, writes pallets off, or
forgives a customer balance by itself. The pallet type is
keyed by code text with no foreign key, the same shape asset
holds use, so a hold can be recorded before the pallet register
exists; when the register is present the service checks the
type is real.

At most one hold per pallet type is active at a time (the
partial unique index below); releasing it keeps the row for
history and frees the pool for a later hold. Timestamps are
stored as UTC ISO strings and the review date as an ISO
calendar date.
"""

from __future__ import annotations

from frostline.schema_common import hold_register_ddl, schema_functions

PALLETHOLD_DDL = hold_register_ddl(
    table="pallet_holds",
    code_field="pallet_code",
    categories=(
        "safety",
        "damage",
        "contamination",
        "inspection",
        "documentation",
        "other",
    ),
)

PALLETHOLD_TABLES: tuple[str, ...] = ("pallet_holds",)


apply_pallethold_schema, pallethold_present, require_pallethold_schema = schema_functions(
    name="pallethold",
    label="pallet holds",
    table_label="pallet hold",
    tables=PALLETHOLD_TABLES,
    ddl=PALLETHOLD_DDL,
    missing=(
        "pallet hold table is missing from this database; "
        "upgrade Frostline so the pallet-hold migration runs"
    ),
)
