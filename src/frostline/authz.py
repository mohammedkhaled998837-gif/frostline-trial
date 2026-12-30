"""Opt-in authorization enforcement for the command line.

Session tokens and API keys could always be *verified*, but no
command consulted either, so the admin/operator/viewer hierarchy
governed nothing. This module is the one place the dispatcher
asks before running a handler -- but only when the operator opts
in with ``FROSTLINE_REQUIRE_AUTH=1``. Unset (the default), local
use is exactly as before: the database file itself is the trust
boundary, as the security policy describes.

When enabled, every command needs a credential from the
environment: a session token in ``FROSTLINE_SESSION`` or an API
key in ``FROSTLINE_API_KEY``. Roles and scopes are one hierarchy
(viewer/read, operator/write, admin/admin):

- read-only commands need viewer (or a ``read`` key);
- mutating commands need operator (or a ``write`` key);
- operator-account and API-key management needs admin.

Classification is fail-closed: a leaf is read-only only when its
verb is in the read set below, so a new command is treated as
mutating until someone deliberately classifies it. Leaves that
share a read verb but mutate (every ``status`` setter, the
``feed orders`` bulk import, the record-* leaves) are named in
``_MUTATING_PATHS`` and need operator regardless of verb, and a
read command writing to ``--out`` escalates the same way. Login,
session verification, logout, and key verification stay reachable
without a credential -- they are how a credential is obtained or
judged, and each already proves the secret it acts on. When a
credential is accepted, the audit actor is bound to it (the
session username, or ``api-key:<name>``); the free-text
``--actor`` flag cannot forge another identity.
"""

from __future__ import annotations

import argparse
import os
import sqlite3

from frostline import api_keys, sessions
from frostline.errors import AuthorizationError, ValidationError

__all__ = ["command_path", "enforce", "required_role"]

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"", "0", "false", "no", "off"})

# Leaf verbs that only read. Anything not named here mutates as
# far as authorization is concerned, including exports (data
# leaving the warehouse) and previews that write nothing today
# but sit beside billing generation.
_READ_VERBS = frozenset(
    {
        "accuracy",
        "acknowledgements",
        "acks",
        "actuals",
        "aging",
        "alerts",
        "analysis",
        "assignments",
        "audit",
        "backtest",
        "balance",
        "balances",
        "bill-preview",
        "billed",
        "blind",
        "board",
        "breaches",
        "calibration-due",
        "capacity",
        "check",
        "compliance",
        "config",
        "conflicts",
        "consumption",
        "containment",
        "cost",
        "costs",
        "coverage",
        "credit-note",
        "csat",
        "dashboard",
        "default",
        "demand",
        "detention",
        "discrepancies",
        "doctor",
        "downtime",
        "drift",
        "due",
        "dwell",
        "effectiveness",
        "efficiency",
        "entries",
        "escalations",
        "exception",
        "exceptions",
        "excursions",
        "expiring",
        "expiry",
        "exposure",
        "fill-rate",
        "find",
        "forecast",
        "health",
        "heat-map",
        "history",
        "hours",
        "in-transit",
        "integrity",
        "journal",
        "liability",
        "list",
        "loading",
        "location",
        "log",
        "lookup",
        "lot",
        "metrics",
        "movements",
        "near",
        "next",
        "occupancy",
        "on-site",
        "on-time",
        "orders",
        "overdue",
        "overdue-actions",
        "overdue-reviews",
        "overrides",
        "overstays",
        "packs",
        "pairs",
        "pick-list",
        "plan-fefo",
        "policy",
        "progress",
        "prorate-preview",
        "punctuality",
        "reefer",
        "replenishment",
        "report",
        "revenue",
        "review-due",
        "reviews",
        "revisions",
        "roles",
        "root-cause",
        "runs",
        "search",
        "sensor-health",
        "sessions",
        "sheet",
        "shortfall",
        "show",
        "show-pack",
        "slotting",
        "statement",
        "stats",
        "status",
        "stays",
        "stock",
        "stock-changes",
        "stockout",
        "suggest-putaway",
        "summary",
        "sweeps",
        "tasks",
        "temp",
        "temp-check",
        "throughput",
        "top",
        "unbilled",
        "uniformity",
        "usage",
        "utilization",
        "valuation",
        "variance",
        "verify",
        "verify-pack",
        "versions",
        "wait",
        "window",
    }
)

# Leaves whose verb is in the read set but whose handler mutates:
# status setters, record-* leaves, and the bulk order import.
# Named by full path so the genuine reads sharing the verb
# (``claims report status``, ``plan tasks``, ``movement verify``)
# stay viewer. A new mutating leaf with a read verb belongs here.
_MUTATING_PATHS = frozenset(
    {
        ("count-policies", "tasks"),
        ("crossdock", "exception"),
        ("crossdock", "lane", "status"),
        ("customer", "status"),
        ("dock", "appointment", "loading"),
        ("dock", "carrier", "status"),
        ("dock", "door", "status"),
        ("feed", "orders"),
        ("incidents", "containment"),
        ("incidents", "effectiveness"),
        ("incidents", "root-cause"),
        ("incidents", "verify"),
        ("labour", "worker", "status"),
        ("lot", "status"),
        ("maintenance", "equipment", "status"),
        ("maintenance", "plan", "status"),
        ("onboarding", "case", "verify"),
        ("onboarding", "template", "status"),
        ("product", "status"),
        ("purchasing", "supplier", "status"),
        ("quality", "action", "verify"),
        ("returns", "credit-note"),
        ("scheduling", "leave", "policy"),
        ("sensor", "status"),
        ("servicedesk", "csat"),
        ("servicedesk", "wait"),
        ("site", "status"),
        ("training", "course", "roles"),
        ("transport", "costs"),
        ("transport", "temp-check"),
        ("yard", "spot", "status"),
        ("yard", "temp-check"),
        ("yard", "vehicle", "status"),
    }
)

# Groups whose mutations manage who may act at all.
_ADMIN_GROUPS = frozenset({"api-keys", "operators"})

# Reachable without a credential while enforcement is on: each
# proves the secret it acts on (password or presented token/key).
_EXEMPT = frozenset(
    {
        ("api-keys", "verify"),
        ("operators", "login"),
        ("operators", "logout"),
        ("operators", "verify-session"),
    }
)

_ROLE_FOR_SCOPE = {"read": "viewer", "write": "operator", "admin": "admin"}


def _enabled() -> bool:
    raw = os.environ.get("FROSTLINE_REQUIRE_AUTH", "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValidationError("FROSTLINE_REQUIRE_AUTH must be 1 or 0; refusing to guess")


def command_path(args: argparse.Namespace) -> tuple[str, ...]:
    """The chosen command as a path, e.g. ``("budgets", "centre", "add")``.

    Each group registers its choice under ``<group>_command``, so
    the path is walked from the top-level command down.
    """
    path = [str(getattr(args, "command", "") or "")]
    while True:
        # Most groups register ``<group>_command``; a nested group
        # may register the joined ``<top>_<group>_command`` instead
        # (``audit chain`` uses ``audit_chain_command``). Try both,
        # or the walk truncates and misclassifies the leaf.
        chosen = getattr(args, f"{path[-1]}_command", None) or getattr(
            args, f"{'_'.join(path)}_command", None
        )
        if not chosen:
            return tuple(part for part in path if part)
        path.append(str(chosen))


def required_role(path: tuple[str, ...]) -> str | None:
    """Minimum role for one command path, or ``None`` when exempt."""
    if path in _EXEMPT or not path:
        return None
    if path in _MUTATING_PATHS:
        return "operator"
    if path[-1] in _READ_VERBS:
        return "viewer"
    if path[0] in _ADMIN_GROUPS:
        return "admin"
    return "operator"


def enforce(conn: sqlite3.Connection | None, args: argparse.Namespace) -> None:
    """Refuse the command when enforcement is on and unmet.

    A no-op unless ``FROSTLINE_REQUIRE_AUTH`` opts in. The session
    token wins when both credentials are present; either way the
    existing verification judges expiry, revocation, and rank, and
    its denial reason is carried into the refusal.
    """
    if not _enabled():
        return
    path = command_path(args)
    role = required_role(path)
    if role is None:
        return
    if role == "viewer" and getattr(args, "out", None):
        # A read that writes a file is an export (and an arbitrary
        # path overwrite); exports need operator.
        role = "operator"
    label = " ".join(path)
    if conn is None:
        raise AuthorizationError(
            f"authorization required for {label!r} but the command has no database"
        )
    token = os.environ.get("FROSTLINE_SESSION", "").strip()
    key = os.environ.get("FROSTLINE_API_KEY", "").strip()
    if token:
        verdict = sessions.verify_session(conn, token, required_role=role)
        if not verdict["ok"]:
            raise AuthorizationError(
                f"authorization refused for {label!r}: session {verdict['reason']} "
                f"(needs role {role})"
            )
        args.actor = str(verdict["username"])
        return
    if key:
        scope = next(name for name, mapped in _ROLE_FOR_SCOPE.items() if mapped == role)
        verdict = api_keys.verify_key(conn, key, scope=scope)
        if not verdict["ok"]:
            raise AuthorizationError(
                f"authorization refused for {label!r}: api key {verdict['reason']} "
                f"(needs scope {scope})"
            )
        args.actor = f"api-key:{verdict['name']}"[:80]
        return
    raise AuthorizationError(
        f"authorization required for {label!r} (needs role {role}): "
        "set FROSTLINE_SESSION or FROSTLINE_API_KEY"
    )
