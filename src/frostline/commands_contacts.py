"""CLI group: address book contacts.

Examples:
    frostline contacts create "Sam Reed" carrier \\
        --phone "+20 100 123 4567" --tag night-shift
    frostline contacts create "Mona Adel" customer \\
        --organisation "Delta Foods" --email mona@delta.example
    frostline contacts search 4567
    frostline contacts list --kind carrier --tag night-shift
    frostline contacts update "Sam Reed" carrier --phone +201001234567
    frostline contacts archive "Sam Reed" carrier

A contact is named within its kind, so every leaf that addresses
one takes the name and the kind. ``--email``, ``--phone`` and
``--tag`` repeat; on update they replace the stored lists, and
``--clear-tags`` empties the tags. Archived contacts are hidden
from ``list`` and ``search`` unless asked for.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import contacts
from frostline.command_common import emit_result, emit_rows, group, leaf

_CONTACT_COLUMNS = ["name", "kind", "organisation", "primary_email", "primary_phone", "status"]


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        contacts.create_contact(
            args.conn,
            args.name,
            args.kind,
            organisation=args.organisation or "",
            emails=args.email,
            phones=args.phone,
            tags=args.tag,
            notes=args.notes or "",
            actor=args.actor,
        ),
    )


def _list(args: argparse.Namespace) -> int:
    status = None if args.all else "archived" if args.archived else "active"
    return emit_rows(
        args,
        contacts.list_contacts(
            args.conn,
            kind=args.kind,
            status=status,
            tag=args.tag,
            limit=args.limit,
            offset=args.offset,
        ),
        _CONTACT_COLUMNS,
    )


def _search(args: argparse.Namespace) -> int:
    return emit_rows(
        args,
        contacts.search_contacts(
            args.conn,
            args.query,
            kind=args.kind,
            include_archived=args.include_archived,
            limit=args.limit,
            offset=args.offset,
        ),
        _CONTACT_COLUMNS,
    )


def _show(args: argparse.Namespace) -> int:
    return emit_result(args, contacts.get_contact(args.conn, args.name, args.kind))


def _update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        contacts.update_contact(
            args.conn,
            args.name,
            args.kind,
            new_name=args.new_name,
            new_kind=args.new_kind,
            organisation=args.organisation,
            emails=args.email,
            phones=args.phone,
            tags=[] if args.clear_tags else args.tag,
            notes=args.notes,
            actor=args.actor,
        ),
    )


def _archive(args: argparse.Namespace) -> int:
    return emit_result(
        args, contacts.archive_contact(args.conn, args.name, args.kind, actor=args.actor)
    )


def _reactivate(args: argparse.Namespace) -> int:
    return emit_result(
        args, contacts.reactivate_contact(args.conn, args.name, args.kind, actor=args.actor)
    )


def _add_identity(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", help='contact name, e.g. "Sam Reed"')
    parser.add_argument("kind", choices=list(contacts.KINDS))


def _add_channels(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--email", action="append", metavar="ADDRESS", help="email address; repeat per address"
    )
    parser.add_argument(
        "--phone", action="append", metavar="NUMBER", help="phone number; repeat per number"
    )
    parser.add_argument("--tag", action="append", metavar="TAG", help="tag label; repeat per tag")


def _add_paging(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--offset", type=int, default=0)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "contacts", "address book contacts")
    create = leaf(leaves, "create", "add a contact with a reachable channel", _create)
    _add_identity(create)
    create.add_argument("--organisation", help="company or site the contact belongs to")
    _add_channels(create)
    create.add_argument("--notes")
    list_leaf = leaf(leaves, "list", "list contacts (active unless asked otherwise)", _list)
    list_leaf.add_argument("--kind", choices=list(contacts.KINDS))
    list_leaf.add_argument("--tag", help="only contacts carrying this tag")
    list_leaf.add_argument("--archived", action="store_true", help="only archived contacts")
    list_leaf.add_argument("--all", action="store_true", help="active and archived contacts")
    _add_paging(list_leaf)
    search = leaf(leaves, "search", "search name, organisation, channels, tags, notes", _search)
    search.add_argument("query", help="literal text, e.g. the last digits of a phone number")
    search.add_argument("--kind", choices=list(contacts.KINDS))
    search.add_argument(
        "--include-archived", action="store_true", help="also search archived contacts"
    )
    _add_paging(search)
    show = leaf(leaves, "show", "show one contact with every channel", _show)
    _add_identity(show)
    update = leaf(leaves, "update", "edit a contact (lists replace wholesale)", _update)
    _add_identity(update)
    update.add_argument("--new-name", help="rename the contact")
    update.add_argument("--new-kind", choices=list(contacts.KINDS), help="move to another kind")
    update.add_argument("--organisation")
    _add_channels(update)
    update.add_argument("--clear-tags", action="store_true", help="remove every tag")
    update.add_argument("--notes")
    archive = leaf(leaves, "archive", "retire a contact (name and history kept)", _archive)
    _add_identity(archive)
    reactivate = leaf(leaves, "reactivate", "bring an archived contact back", _reactivate)
    _add_identity(reactivate)
