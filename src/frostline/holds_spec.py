"""The register spec each hold domain binds.

Split out of :mod:`frostline.holds_operations`, which keeps
the judgement helpers and the get/update/release core and
re-exports the names here, so callers may import them from
either module. This module owns the wording and bindings
every one-active-hold register shares and the factory that
wires a category/severity register's cleaners into its spec.
It imports only from definition homes, so the split stays
acyclic.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from frostline.holds_common import HoldCleaners

Connection = sqlite3.Connection
Present = Callable[[sqlite3.Row], dict[str, Any]]
Cleaner = Callable[[str], str]
NoteCleaner = Callable[..., str]
AuditRecorder = Callable[..., None]


@dataclass(frozen=True, kw_only=True)
class HoldRegisterHead:
    """The wording and bindings every one-active-hold register shares.

    ``label`` names the hold itself ("chamber access hold"),
    ``key_noun`` the keyed thing in set judgements ("chamber",
    "door", "supplier"), and ``register_noun`` the keyed thing
    as its own register names it ("dock door" for doors).
    ``hold_kind`` is the adjective in conflict and refusal
    wording ("access", "quality", "credit", or empty for a
    plain hold). ``judge_all_rows`` selects how the holds
    on one code are gathered: every stored row judged first, so
    a padded or lookalike code cannot evade the fence, or only
    the rows a code match returns. ``register_key`` names the
    key column in the keyed register -- ``code`` unless that
    register keys by another column, as yard vehicles key by
    ``plate`` -- and supplies the noun in the non-canonical
    wording ("register code", "register plate"). Table and
    column names are constants bound in the domain modules,
    never caller input, so splicing them into SQL below is safe.

    The credit and quarantine registers bind only this head:
    their measured fields (exposure; zone kind and review date)
    are not the category/severity shape, so their place, list,
    and update spell those fields themselves over the shared
    mechanics in :mod:`frostline.holds_operations`.
    """

    table: str
    code_field: str
    label: str
    key_noun: str
    register_noun: str
    hold_kind: str
    register_table: str
    register_statuses: tuple[str, ...]
    blocked_status: str
    judge_all_rows: bool
    require_schema: Callable[[Connection], None]
    schema_present: Callable[[Connection], bool]
    present: Present
    clean_note: NoteCleaner
    clean_id: Callable[[int], int]
    audit: AuditRecorder
    register_key: str = "code"
    # What a blocked register entry takes no new one of, in the
    # refusal wording ("hold", or "credit hold" for credit).
    blocked_phrase: str = "hold"

    @property
    def select(self) -> str:
        return f"SELECT * FROM {self.table}"  # noqa: S608

    @property
    def hold_phrase(self) -> str:
        return f"{self.hold_kind} hold" if self.hold_kind else "hold"


@dataclass(frozen=True, kw_only=True)
class HoldRegister(HoldRegisterHead):
    """A category/severity register's full spec (see the head).

    ``refuse_tail`` finishes the refusal sentence; the cleaners
    judge the category, severity, reason, and review date the
    shared place, list, and update operations spell.
    """

    code_label: str
    refuse_tail: str
    status_label: str
    clean_category: Cleaner
    clean_severity: Cleaner
    clean_reason: Cleaner
    clean_review_by: Callable[[str | None], str]


def hold_register(
    *,
    table: str,
    code_field: str,
    code_label: str,
    label: str,
    key_noun: str,
    register_noun: str,
    hold_kind: str,
    refuse_tail: str,
    status_label: str,
    register_table: str,
    register_key: str = "code",
    register_statuses: tuple[str, ...],
    blocked_status: str,
    judge_all_rows: bool,
    require_schema: Callable[[Connection], None],
    schema_present: Callable[[Connection], bool],
    cleaners: HoldCleaners,
    audit: AuditRecorder,
) -> HoldRegister:
    """One register spec, its presenter and cleaners wired from the bundle.

    The category/severity registers bind their cleaners once as a
    :class:`~frostline.holds_common.HoldCleaners` bundle; this
    factory spells the presenter and ``clean_*`` wiring from that
    bundle so each register states only its own wording, tables,
    and audit recorder.
    """
    return HoldRegister(
        table=table,
        code_field=code_field,
        code_label=code_label,
        label=label,
        key_noun=key_noun,
        register_noun=register_noun,
        hold_kind=hold_kind,
        refuse_tail=refuse_tail,
        status_label=status_label,
        register_table=register_table,
        register_key=register_key,
        register_statuses=register_statuses,
        blocked_status=blocked_status,
        judge_all_rows=judge_all_rows,
        require_schema=require_schema,
        schema_present=schema_present,
        present=cleaners.present,
        clean_category=cleaners.category,
        clean_severity=cleaners.severity,
        clean_reason=cleaners.reason,
        clean_note=cleaners.note,
        clean_review_by=cleaners.review_by,
        clean_id=cleaners.id,
        audit=audit,
    )
