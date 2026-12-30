"""Command line entry point.

Command groups live in ``commands_*.py`` modules beside this file.
Each exposes ``register(subparsers)`` to add its subcommands; the entry
point discovers and loads them, so adding a group never means editing
a central dispatch table. Global options (``--db``, ``--actor``,
``--json``) are accepted before or after the subcommand.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import pkgutil
import sqlite3
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import frostline
from frostline import authz, error_tracking, observability
from frostline import db as db_module
from frostline.errors import FrostlineError, ValidationError

DEFAULT_DB = os.environ.get("FROSTLINE_DB", "frostline.db")


def _command_modules() -> list[Any]:
    return [
        importlib.import_module(f"frostline.{info.name}")
        for info in sorted(pkgutil.iter_modules(frostline.__path__), key=lambda i: i.name)
        if info.name.startswith("commands_")
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="frostline",
        description=(
            "Cold-storage warehouse operations: chambers, temperature "
            "monitoring, FEFO inventory, receiving, orders, and billing."
        ),
    )
    parser.add_argument("--version", action="version", version=f"frostline {frostline.__version__}")
    parser.add_argument(
        "--db",
        default=DEFAULT_DB,
        help="SQLite database file (default: %(default)s, or $FROSTLINE_DB)",
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("FROSTLINE_ACTOR", "operator"),
        help="operator name recorded in the audit log",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument(
        "--log-level",
        choices=observability.LOG_LEVELS,
        default=None,
        help="enable structured logging at this level "
        "(default: off unless $FROSTLINE_LOG_LEVEL is set)",
    )
    parser.add_argument(
        "--log-format",
        choices=observability.LOG_FORMATS,
        default=None,
        help="log format: json lines or human (default: human, or $FROSTLINE_LOG_FORMAT)",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="write logs to this file instead of stderr (or $FROSTLINE_LOG_FILE)",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    for module in _command_modules():
        module.register(subparsers)
    return parser


def open_db(args: argparse.Namespace) -> sqlite3.Connection:
    return db_module.connect(args.db)


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] == ["web"]:
        # Fast path: the screen must open without importing every
        # command group in the package first.
        web_parser = argparse.ArgumentParser(prog="frostline web")
        web_parser.add_argument("--db", default=DEFAULT_DB)
        web_parser.add_argument("--actor", default=os.environ.get("FROSTLINE_ACTOR", "operator"))
        web_parser.add_argument("--port", type=int, default=8765)
        web_args = web_parser.parse_args(raw[1:])
        from frostline import webui  # noqa: PLC0415 - deferred so the screen opens fast

        return webui.serve(web_args.db, port=web_args.port, actor=web_args.actor, announce=print)
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        observability.configure_logging(
            level=getattr(args, "log_level", None),
            format=getattr(args, "log_format", None),
            file=getattr(args, "log_file", None),
        )
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    logger = observability.get_logger("cli")
    command = getattr(args, "command", "") or ""
    started = time.monotonic()
    conn: sqlite3.Connection | None = None
    with observability.bind_context(
        actor=getattr(args, "actor", "operator"),
        command=command,
        db=Path(args.db).name if getattr(args, "db", "") else "",
    ):
        observability.log_event(logger, logging.DEBUG, "command started")
        try:
            if getattr(args, "needs_db", True):
                conn = open_db(args)
                args.conn = conn
            # Opt-in authorization (FROSTLINE_REQUIRE_AUTH); a
            # no-op by default so local use is unchanged.
            authz.enforce(conn, args)
            result = handler(args)
            exit_code = int(result or 0)
        except FrostlineError as exc:
            observability.log_event(
                logger,
                logging.ERROR,
                "command failed",
                error_type=type(exc).__name__,
                exit_code=exc.exit_code,
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            # Opt-in webhook reporting; a no-op unless configured,
            # and it never raises into the error path.
            error_tracking.report_error(exc)
            print(f"error: {exc}", file=sys.stderr)
            return exc.exit_code
        except BrokenPipeError:
            return 0
        except Exception as exc:
            # Unexpected failure: report it, then let the traceback
            # propagate exactly as it did before reporting existed.
            error_tracking.report_error(exc)
            raise
        finally:
            if conn is not None:
                conn.close()
        observability.log_event(
            logger,
            logging.INFO,
            "command finished",
            exit_code=exit_code,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
