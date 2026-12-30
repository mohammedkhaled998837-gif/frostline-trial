"""CLI group: saved searches/views.

Examples:
    frostline views create "Expiring soon" lots \\
        --filter '{"status": "available", "days": 7}' --default
    frostline views create "Open claims" claims \\
        --filter '{"status": "open"}' --shared
    frostline views list --entity lots
    frostline views show "Expiring soon" lots
    frostline views update "Expiring soon" lots \\
        --filter '{"status": "available", "days": 3}'
    frostline views set-default "Open claims" claims
    frostline views default lots
    frostline views delete "Expiring soon" lots

A view belongs to an owner (the ``--actor`` unless ``--owner`` is
given) and is addressed by name within its entity, so the leaves
that touch one take the name and the entity. ``list --owner NAME``
shows what that owner can see -- their own views plus shared ones;
plain ``list`` shows every view. The filter is one JSON object of
scalar or scalar-list values.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import views
from frostline.command_common import emit_result, emit_rows, group, leaf

_VIEW_COLUMNS = ["name", "entity", "owner", "shared", "is_default", "updated_at"]


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        views.create_view(
            args.conn,
            args.name,
            args.entity,
            filter_value=args.filter,
            owner=args.owner,
            shared=args.shared,
            make_default=args.default,
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        views.list_views(
            args.conn,
            entity=args.entity,
            owner=args.owner,
            shared_only=args.shared_only,
            limit=args.limit,
            offset=args.offset,
        ),
        _VIEW_COLUMNS,
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(
        args, views.get_view(args.conn, args.name, args.entity, owner=args.owner, actor=args.actor)
    )


def _update(args: argparse.Namespace) -> int:
    shared = True if args.shared else False if args.private else None
    make_default = True if args.default else False if args.no_default else None
    return emit_result(
        args,
        views.update_view(
            args.conn,
            args.name,
            args.entity,
            owner=args.owner,
            new_name=args.new_name,
            filter_value=args.filter,
            shared=shared,
            make_default=make_default,
            actor=args.actor,
        ),
    )


def _set_default(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        views.set_default_view(
            args.conn, args.name, args.entity, owner=args.owner, actor=args.actor
        ),
    )


def _default(args: argparse.Namespace) -> int:
    found = views.get_default_view(args.conn, args.entity, owner=args.owner, actor=args.actor)
    return emit_result(args, found if found is not None else {})


def _delete(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        views.delete_view(args.conn, args.name, args.entity, owner=args.owner, actor=args.actor),
    )


def _add_identity(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", help='view name, e.g. "Expiring soon"')
    parser.add_argument("entity", choices=list(views.ENTITIES))
    parser.add_argument("--owner", help="view owner (default: the actor)")


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "views", "saved searches/views")
    create = leaf(leaves, "create", "save a named filter for an entity", _create)
    _add_identity(create)
    create.add_argument(
        "--filter", metavar="JSON", help='filter object, e.g. \'{"status": "open"}\''
    )
    create.add_argument("--shared", action="store_true", help="visible to everyone")
    create.add_argument(
        "--default", action="store_true", help="make it the owner's default for the entity"
    )
    list_leaf = leaf(leaves, "list", "list views (default first)", _list)
    list_leaf.add_argument("--entity", choices=list(views.ENTITIES))
    list_leaf.add_argument("--owner", help="only views this owner can see (own plus shared)")
    list_leaf.add_argument("--shared-only", action="store_true", help="only shared views")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one view with its filter", _show)
    _add_identity(show)
    update = leaf(leaves, "update", "edit a view (only given fields change)", _update)
    _add_identity(update)
    update.add_argument("--new-name", help="rename the view")
    update.add_argument("--filter", metavar="JSON", help="replace the filter object")
    sharing = update.add_mutually_exclusive_group()
    sharing.add_argument("--shared", action="store_true", help="share with everyone")
    sharing.add_argument("--private", action="store_true", help="stop sharing")
    defaulting = update.add_mutually_exclusive_group()
    defaulting.add_argument("--default", action="store_true", help="make it the owner's default")
    defaulting.add_argument("--no-default", action="store_true", help="clear the default flag")
    set_default = leaf(leaves, "set-default", "make a view the owner's default", _set_default)
    _add_identity(set_default)
    default = leaf(leaves, "default", "show the owner's default view for an entity", _default)
    default.add_argument("entity", choices=list(views.ENTITIES))
    default.add_argument("--owner", help="view owner (default: the actor)")
    delete = leaf(leaves, "delete", "delete a view outright", _delete)
    _add_identity(delete)
