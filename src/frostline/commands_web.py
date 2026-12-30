"""The ``frostline web`` command: the local operator screen."""

from __future__ import annotations

import argparse
from typing import Any

from frostline import webui
from frostline.command_common import leaf


def _web(args: argparse.Namespace) -> int:
    return webui.serve(args.db, port=args.port, actor=args.actor, announce=print)


def register(subparsers: Any) -> None:
    """Register ``web``: serve the operator screen on this machine."""
    parser = leaf(
        subparsers,
        "web",
        "open the local operator screen in a browser (127.0.0.1 only)",
        _web,
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="port on this machine (default: %(default)s)",
    )
    # The screen opens its own connection per request, like one CLI
    # run per click, so the entry point must not hold one open.
    parser.set_defaults(needs_db=False)
