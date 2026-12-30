"""CLI group: public-holiday import packs.

Examples:
    frostline holiday-packs create EG-2027 "Egypt public holidays 2027" \
        --source "Official gazette"
    frostline holiday-packs add-entry EG-2027 2027-01-07 "Coptic Christmas" --recurring
    frostline holiday-packs add-entry EG-2027 2027-04-25 "Sinai Liberation Day"
    frostline holiday-packs show EG-2027
    frostline holiday-packs apply EG-2027 --dry-run
    frostline holiday-packs apply EG-2027
    frostline holiday-packs apply EG-2027 --site NORTH

A pack is only a recorded list until it is applied: applying copies
its entries into the holiday calendar (globally, or for one site),
skipping entries already there and reporting clashes instead of
overwriting them, so re-applying is safe.
"""

from __future__ import annotations

from typing import Any

from frostline import holidaypack
from frostline.command_common import document_handler, list_handler, result_handler
from frostline.command_scaffold import group, leaf

_PACK_COLUMNS = ["code", "name", "source", "entry_count"]
_ENTRY_COLUMNS = ["date", "name", "recurring", "note"]
_OUTCOME_COLUMNS = ["date", "name", "recurring"]

_create = result_handler(
    holidaypack.create_pack,
    fields=(("description", "description"), ("source", "source")),
    positional=("code", "name"),
    empty_defaults=("description", "source"),
)
_list = list_handler(
    holidaypack.list_packs,
    _PACK_COLUMNS,
    filters=(("limit", "limit"), ("offset", "offset")),
)
_show = document_handler(
    holidaypack.get_pack,
    positional=("code",),
    exclude=("entries",),
    sections=(("Entries", "entries", _ENTRY_COLUMNS),),
)
_update = result_handler(
    holidaypack.update_pack,
    fields=(("name", "name"), ("description", "description"), ("source", "source")),
    positional=("code",),
)
_delete = result_handler(holidaypack.delete_pack, positional=("code",))
_add_entry = result_handler(
    holidaypack.add_entry,
    fields=(("recurring", "recurring"), ("note", "note")),
    positional=("code", "date", "name"),
    empty_defaults=("note",),
)
_remove_entry = result_handler(holidaypack.remove_entry, positional=("code", "date", "name"))
_entries = list_handler(
    holidaypack.list_entries,
    _ENTRY_COLUMNS,
    filters=(("limit", "limit"), ("offset", "offset")),
    positional=("code",),
)
_apply = document_handler(
    holidaypack.apply_pack,
    fields=(("site_code", "site"), ("dry_run", "dry_run")),
    positional=("code",),
    actor=True,
    exclude=("created", "skipped", "conflicts"),
    sections=(
        ("Created", "created", _OUTCOME_COLUMNS),
        ("Skipped (already in the calendar)", "skipped", _OUTCOME_COLUMNS),
        ("Conflicts (left unchanged)", "conflicts", _OUTCOME_COLUMNS),
    ),
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "holiday-packs", "public-holiday import packs")
    create = leaf(leaves, "create", "define an empty holiday pack", _create)
    create.add_argument("code", help="pack code, e.g. EG-2027")
    create.add_argument("name", help='pack name, e.g. "Egypt public holidays 2027"')
    create.add_argument("--description", help="what the pack covers")
    create.add_argument("--source", help="where the dates were published")
    list_leaf = leaf(leaves, "list", "list holiday packs", _list)
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show a pack and its entries", _show)
    show.add_argument("code", help="pack code")
    update = leaf(leaves, "update", "edit pack wording (only given fields change)", _update)
    update.add_argument("code", help="pack code")
    update.add_argument("--name", help="rename the pack")
    update.add_argument("--description", help="replace the description")
    update.add_argument("--source", help="replace the source")
    delete = leaf(leaves, "delete", "delete a pack (applied holidays stay)", _delete)
    delete.add_argument("code", help="pack code")
    add_entry = leaf(leaves, "add-entry", "add a dated entry to a pack", _add_entry)
    add_entry.add_argument("code", help="pack code")
    add_entry.add_argument("date", help="holiday date YYYY-MM-DD")
    add_entry.add_argument("name", help='holiday name, e.g. "Coptic Christmas"')
    add_entry.add_argument("--recurring", action="store_true", help="repeat every year")
    add_entry.add_argument("--note", help="free-text note carried into the calendar")
    remove_entry = leaf(leaves, "remove-entry", "remove an entry from a pack", _remove_entry)
    remove_entry.add_argument("code", help="pack code")
    remove_entry.add_argument("date", help="stored entry date YYYY-MM-DD")
    remove_entry.add_argument("name", help="entry name")
    entries = leaf(leaves, "entries", "list a pack's entries", _entries)
    entries.add_argument("code", help="pack code")
    entries.add_argument("--limit", type=int, default=500)
    entries.add_argument("--offset", type=int, default=0)
    apply_leaf = leaf(leaves, "apply", "copy a pack into the holiday calendar", _apply)
    apply_leaf.add_argument("code", help="pack code")
    apply_leaf.add_argument("--site", help="site calendar (default: global, every site)")
    apply_leaf.add_argument(
        "--dry-run", action="store_true", help="report the outcome without writing"
    )
