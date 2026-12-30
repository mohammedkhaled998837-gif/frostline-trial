"""CLI group: notification message templates.

Examples:
    frostline templates create excursion-alert email \\
        --subject "Chamber {chamber} is warm" \\
        --body "Chamber {chamber} is at {temperature} C."
    frostline templates preview excursion-alert email --var chamber=FZ-01
    frostline templates render excursion-alert email \\
        --var chamber=FZ-01 --var temperature=-8.5
    frostline templates revise excursion-alert email --body "..."
    frostline templates rollback excursion-alert email 1

``render`` is strict: a missing or extra ``--var`` fails, so a
sender script never ships a half-filled message. ``preview``
fills missing variables with ``<name>`` markers instead.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import templates
from frostline.command_common import (
    STATUS_PAGE_FILTERS,
    emit_document,
    emit_result,
    emit_rows,
    group,
    leaf,
    list_handler,
    result_handler,
)
from frostline.errors import ValidationError

_TEMPLATE_COLUMNS = ["key", "channel", "status", "current_version", "description", "updated_at"]
_VERSION_COLUMNS = ["version", "is_current", "note", "created_by", "created_at"]


def _variables(pairs: list[str] | None) -> dict[str, str]:
    """Parse repeated ``--var name=value`` options, refusing repeats."""
    variables: dict[str, str] = {}
    for pair in pairs or []:
        name, separator, value = pair.partition("=")
        if not separator or not name:
            raise ValidationError(f"--var must look like name=value, got {pair!r}")
        if name in variables:
            raise ValidationError(f"--var {name} was given twice")
        variables[name] = value
    return variables


def _show(args: argparse.Namespace) -> int:
    return emit_document(
        args,
        templates.get_template(args.conn, args.key, args.channel, version=args.version),
        exclude=("versions",),
        sections=(("Versions", "versions", _VERSION_COLUMNS),),
    )


def _render(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        templates.render_template(
            args.conn,
            args.key,
            args.channel,
            _variables(args.var),
            version=args.version,
        ),
    )


def _preview(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        templates.preview_template(
            args.conn,
            args.key,
            args.channel,
            _variables(args.var),
            version=args.version,
        ),
    )


def _add_render_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("key")
    parser.add_argument("channel", choices=list(templates.CHANNELS))
    parser.add_argument(
        "--var",
        action="append",
        metavar="NAME=VALUE",
        help="placeholder value; repeat per placeholder",
    )
    parser.add_argument("--version", type=int, help="render this version, not the current one")


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "templates", "notification message templates")
    create = leaf(
        leaves,
        "create",
        "create a template at version 1",
        result_handler(
            templates.create_template,
            (
                ("subject", "subject"),
                ("body", "body"),
                ("description", "description"),
            ),
            positional=("key", "channel"),
            empty_defaults=("subject", "description"),
        ),
    )
    create.add_argument("key", help="template key, e.g. excursion-alert")
    create.add_argument("channel", choices=list(templates.CHANNELS))
    create.add_argument("--subject", help="required for email, forbidden for sms")
    create.add_argument("--body", required=True, help="wording with {placeholder} slots")
    create.add_argument("--description")
    list_leaf = leaf(
        leaves,
        "list",
        "list templates",
        list_handler(
            templates.list_templates,
            _TEMPLATE_COLUMNS,
            filters=(("channel", "channel"), *STATUS_PAGE_FILTERS),
        ),
    )
    list_leaf.add_argument("--channel", choices=list(templates.CHANNELS))
    list_leaf.add_argument("--status", choices=list(templates.STATUSES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one template and its versions", _show)
    show.add_argument("key")
    show.add_argument("channel", choices=list(templates.CHANNELS))
    show.add_argument("--version", type=int, help="show this version's wording")
    revise = leaf(
        leaves,
        "revise",
        "save new wording as the next version",
        result_handler(
            templates.revise_template,
            (
                ("subject", "subject"),
                ("body", "body"),
                ("description", "description"),
                ("note", "note"),
            ),
            positional=("key", "channel"),
            empty_defaults=("note",),
        ),
    )
    revise.add_argument("key")
    revise.add_argument("channel", choices=list(templates.CHANNELS))
    revise.add_argument("--subject")
    revise.add_argument("--body")
    revise.add_argument("--description")
    revise.add_argument("--note", help="why the wording changed")
    versions = leaf(
        leaves,
        "versions",
        "every saved wording, oldest first",
        lambda args: emit_rows(
            args,
            templates.list_versions(
                args.conn, args.key, args.channel, limit=args.limit, offset=args.offset
            ),
            _VERSION_COLUMNS,
        ),
    )
    versions.add_argument("key")
    versions.add_argument("channel", choices=list(templates.CHANNELS))
    versions.add_argument("--limit", type=int, default=200)
    versions.add_argument("--offset", type=int, default=0)
    rollback = leaf(
        leaves,
        "rollback",
        "point the template back at an older version",
        result_handler(
            templates.rollback_template,
            (("version", "version"),),
            positional=("key", "channel"),
        ),
    )
    rollback.add_argument("key")
    rollback.add_argument("channel", choices=list(templates.CHANNELS))
    rollback.add_argument("version", type=int)
    for name, help_text, service in (
        (
            "archive",
            "retire a template (history kept, rendering refused)",
            templates.archive_template,
        ),
        ("reactivate", "bring an archived template back", templates.reactivate_template),
    ):
        status_leaf = leaf(
            leaves,
            name,
            help_text,
            result_handler(service, positional=("key", "channel")),
        )
        status_leaf.add_argument("key")
        status_leaf.add_argument("channel", choices=list(templates.CHANNELS))
    render = leaf(leaves, "render", "render strictly with --var values", _render)
    _add_render_arguments(render)
    preview = leaf(leaves, "preview", "render with <name> markers for missing variables", _preview)
    _add_render_arguments(preview)
