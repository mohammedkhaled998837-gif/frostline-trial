"""Argument helpers shared by command groups.

Global options are defined on the top-level parser, but operators
naturally type ``frostline chamber list --json`` with the flag after
the subcommand. Each subcommand therefore re-declares ``--json`` and
``--actor`` with ``default=argparse.SUPPRESS`` so the flag works in
either position without the subparser clobbering the global value.
"""

from __future__ import annotations

import argparse


def add_common(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print machine-readable JSON",
    )
    parser.add_argument(
        "--actor",
        default=argparse.SUPPRESS,
        help="operator name recorded in the audit log",
    )
    return parser


def add_pagination(
    parser: argparse.ArgumentParser, *, default_limit: int = 100
) -> argparse.ArgumentParser:
    parser.add_argument(
        "--limit",
        type=int,
        default=default_limit,
        help=f"maximum rows to show (default: {default_limit})",
    )
    parser.add_argument("--offset", type=int, default=0, help="rows to skip")
    return parser
