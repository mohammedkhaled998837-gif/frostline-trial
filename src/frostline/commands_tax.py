"""CLI group: tax (jurisdictions, rules, customer profiles, report).

Examples:
    frostline tax jurisdiction add CA-ON "Ontario, Canada"
    frostline tax rule add CA-ON all 1300 --valid-from 2026-01-01
    frostline tax rule add CA-ON storage 0 --valid-from 2026-01-01
    frostline tax profile set ACME CA-ON
    frostline tax profile set BETA CA-ON --exempt \\
        --certificate EX-441 --expires 2027-06-30
    frostline tax report 2026-12-01 2026-12-31

Rates are basis points (1300 = 13%). A kind-specific rule beats the
jurisdiction's ``all`` rule; kinds no rule covers fall back to the
rate-card rate, recorded in the invoice tax breakdown. Customers
without a profile tax at the rate-card rate as before.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import tax, tax_reports
from frostline.command_common import emit_document, emit_result, emit_rows, group, leaf

JURISDICTION_COLUMNS = ["code", "name", "status", "active_rules", "customers"]
RULE_COLUMNS = [
    "id",
    "jurisdiction_code",
    "charge_kind",
    "rate_bps",
    "valid_from",
    "valid_to",
    "status",
]
PROFILE_COLUMNS = [
    "customer_code",
    "jurisdiction_code",
    "exempt",
    "exemption_certificate",
    "exemption_expires_on",
]
REPORT_COLUMNS = [
    "jurisdiction_code",
    "charge_kind",
    "invoices",
    "taxable_display",
    "tax_display",
]


def _jurisdiction_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tax.create_jurisdiction(
            args.conn, code=args.code, name=args.name, note=args.note, actor=args.actor
        ),
    )


def _jurisdiction_list(args: argparse.Namespace) -> int:
    rows = tax.list_jurisdictions(args.conn, status=args.status)
    return emit_rows(args, rows, JURISDICTION_COLUMNS)


def _jurisdiction_show(args: argparse.Namespace) -> int:
    return emit_result(args, tax.get_jurisdiction(args.conn, args.code))


def _jurisdiction_retire(args: argparse.Namespace) -> int:
    return emit_result(args, tax.retire_jurisdiction(args.conn, args.code, actor=args.actor))


def _rule_add(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tax.create_rule(
            args.conn,
            jurisdiction_code=args.jurisdiction,
            charge_kind=args.charge_kind,
            rate_bps=args.rate_bps,
            valid_from=args.valid_from,
            valid_to=args.valid_to or "",
            note=args.note,
            actor=args.actor,
        ),
    )


def _rule_list(args: argparse.Namespace) -> int:
    rows = tax.list_rules(
        args.conn,
        jurisdiction_code=args.jurisdiction,
        charge_kind=args.charge_kind,
        status=args.status,
        on_date=args.on_date,
    )
    return emit_rows(args, rows, RULE_COLUMNS)


def _rule_retire(args: argparse.Namespace) -> int:
    return emit_result(args, tax.retire_rule(args.conn, args.rule_id, actor=args.actor))


def _profile_set(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        tax.set_profile(
            args.conn,
            customer_code=args.customer,
            jurisdiction_code=args.jurisdiction,
            exempt=args.exempt,
            exemption_certificate=args.certificate or "",
            exemption_expires_on=args.expires or "",
            note=args.note,
            actor=args.actor,
        ),
    )


def _profile_show(args: argparse.Namespace) -> int:
    profile = tax.get_profile(args.conn, args.customer)
    if profile is None:
        profile = {"customer_code": args.customer.upper(), "profile": None}
    return emit_result(args, profile)


def _profile_list(args: argparse.Namespace) -> int:
    rows = tax_reports.list_profiles(args.conn, jurisdiction_code=args.jurisdiction)
    return emit_rows(args, rows, PROFILE_COLUMNS)


def _profile_clear(args: argparse.Namespace) -> int:
    return emit_result(args, tax.clear_profile(args.conn, args.customer, actor=args.actor))


def _report(args: argparse.Namespace) -> int:
    report = tax_reports.tax_report(
        args.conn,
        period_start=args.period_start,
        period_end=args.period_end,
        jurisdiction_code=args.jurisdiction,
    )
    return emit_document(
        args,
        report,
        exclude=("rows",),
        sections=(("Tax by jurisdiction and kind", "rows", REPORT_COLUMNS),),
    )


def register(subparsers: Any) -> None:
    """Register the ``tax`` command group."""
    leaves = group(subparsers, "tax", "jurisdiction tax rules and customer profiles")

    jurisdictions = group(leaves, "jurisdiction", "tax jurisdictions")
    add = leaf(jurisdictions, "add", "register a tax jurisdiction", _jurisdiction_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--note", default="")
    listing = leaf(jurisdictions, "list", "list tax jurisdictions", _jurisdiction_list)
    listing.add_argument("--status", choices=("active", "retired"))
    show = leaf(jurisdictions, "show", "show one jurisdiction", _jurisdiction_show)
    show.add_argument("code")
    retire = leaf(
        jurisdictions,
        "retire",
        "retire a jurisdiction for new rules/profiles",
        _jurisdiction_retire,
    )
    retire.add_argument("code")

    rules = group(leaves, "rule", "jurisdiction tax rate rules")
    add = leaf(rules, "add", "add a rate rule for a charge kind", _rule_add)
    add.add_argument("jurisdiction")
    add.add_argument("charge_kind", choices=tax.RULE_KINDS)
    add.add_argument("rate_bps", type=int, help="rate in basis points, 1300 = 13%")
    add.add_argument("--valid-from", required=True, help="first day, YYYY-MM-DD")
    add.add_argument("--valid-to", help="last day, YYYY-MM-DD; omit for open-ended")
    add.add_argument("--note", default="")
    listing = leaf(rules, "list", "list tax rules", _rule_list)
    listing.add_argument("--jurisdiction")
    listing.add_argument("--charge-kind", choices=tax.RULE_KINDS)
    listing.add_argument("--status", choices=("active", "retired"))
    listing.add_argument("--on-date", help="only rules covering YYYY-MM-DD")
    retire = leaf(rules, "retire", "retire a rule", _rule_retire)
    retire.add_argument("rule_id", type=int)

    profiles = group(leaves, "profile", "customer tax profiles")
    set_profile = leaf(profiles, "set", "point a customer at a jurisdiction", _profile_set)
    set_profile.add_argument("customer")
    set_profile.add_argument("jurisdiction")
    set_profile.add_argument("--exempt", action="store_true")
    set_profile.add_argument("--certificate", help="exemption certificate reference")
    set_profile.add_argument("--expires", help="certificate expiry, YYYY-MM-DD")
    set_profile.add_argument("--note", default="")
    show = leaf(profiles, "show", "show a customer's tax profile", _profile_show)
    show.add_argument("customer")
    listing = leaf(profiles, "list", "list customer tax profiles", _profile_list)
    listing.add_argument("--jurisdiction")
    clear = leaf(profiles, "clear", "remove a profile (rate-card tax resumes)", _profile_clear)
    clear.add_argument("customer")

    report = leaf(leaves, "report", "issued-invoice tax by jurisdiction/kind", _report)
    report.add_argument("period_start", help="issue date from, YYYY-MM-DD")
    report.add_argument("period_end", help="issue date to, YYYY-MM-DD")
    report.add_argument("--jurisdiction")
