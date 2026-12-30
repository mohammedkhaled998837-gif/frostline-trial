"""Jurisdiction tax rules, customer tax profiles, and invoice tax.

Rate cards carry one tax rate for everybody, which is wrong the
moment two customers sit in different jurisdictions or one is
exempt. This module layers jurisdiction rules over that: a
**jurisdiction** owns **rules** (a basis-point rate for one charge
kind or ``all``, over an inclusive window; active rules for one
kind may not overlap, and a kind rule beats ``all``), and a
customer **profile** points at a jurisdiction with an optional
exemption certificate and expiry. Rules live in ``tax_rules``,
jurisdictions in ``tax_jurisdictions``, and profiles in
``tax_profiles``; all are re-exported here.

:func:`compute_tax` (in ``tax_billing``, re-exported here) is the
billing hook: no profile (or no tax tables) returns ``None`` and
the caller taxes at the rate-card rate; with a profile, lines
group by kind and tax half-up at the resolved rate, uncovered
kinds fall back to the card rate recorded as such, exempt profiles
tax at zero with the certificate as reason, and an exemption
expired before the tax date (period end) refuses the invoice.
The per-kind breakdown snapshots onto the invoice
(``invoice_tax_lines``) so adjustments and reports keep the rates
that priced it.
"""

from __future__ import annotations

from frostline.tax_billing import (
    CHARGE_KINDS,
    compute_tax,
    invoice_breakdown,
    persist_breakdown,
    recompute_invoice_tax,
)

__all__ = [
    "CHARGE_KINDS",
    "RULE_KINDS",
    "clear_profile",
    "compute_tax",
    "create_jurisdiction",
    "create_rule",
    "get_jurisdiction",
    "get_profile",
    "get_rule",
    "invoice_breakdown",
    "list_jurisdictions",
    "list_rules",
    "persist_breakdown",
    "recompute_invoice_tax",
    "retire_jurisdiction",
    "retire_rule",
    "set_profile",
]

# Jurisdictions, rules, and customer profiles live in sibling
# modules; re-exported here so ``tax`` is the one import surface.
# Jurisdictions are imported before profiles, which read
# ``_jurisdiction_row`` back from this module; rules import it
# directly from ``tax_jurisdictions``, so their place in the order
# is not load-bearing.
from frostline.tax_jurisdictions import (
    _audit_jurisdiction as _audit_jurisdiction,  # noqa: PLC0414
)
from frostline.tax_jurisdictions import (
    _jurisdiction_dict as _jurisdiction_dict,  # noqa: PLC0414
)
from frostline.tax_jurisdictions import (
    _jurisdiction_row as _jurisdiction_row,  # noqa: PLC0414
)
from frostline.tax_jurisdictions import (
    create_jurisdiction,
    get_jurisdiction,
    list_jurisdictions,
    retire_jurisdiction,
)
from frostline.tax_profiles import clear_profile, get_profile, set_profile
from frostline.tax_rules import (
    _OPEN_ENDED as _OPEN_ENDED,  # noqa: PLC0414
)
from frostline.tax_rules import (
    RULE_KINDS,
    create_rule,
    get_rule,
    list_rules,
    retire_rule,
)
from frostline.tax_rules import (
    _audit_rule as _audit_rule,  # noqa: PLC0414
)
from frostline.tax_rules import (
    _rule_dict as _rule_dict,  # noqa: PLC0414
)
