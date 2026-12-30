"""Count policy handlers for snapshot import (format version 8).

Policies are keyed by code, schedule items by policy, location,
and due date. A retired policy is terminal: an identical re-import
converges, any rewrite is refused, and schedule items cannot be
added or changed under a pre-existing retired policy (restoring
finished history into a fresh database still works, because the
policy arrives in the same document).

Validation mirrors the count-policy service: term ranges and the
ABC ordering, at most one active policy, status and lifecycle
stamps agreeing, an item's class matching its velocity against
the policy thresholds, and item status agreeing with its labour
task and count links. Counts are not snapshot entities, so a
completed item links only when its count already exists at the
same location with the same start; the labour task is named by
number and must resolve, since labour tasks are snapshot
entities imported earlier in the document.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.count_policies import (
    MAX_COUNT_MINUTES,
    MAX_FREQUENCY_DAYS,
    MAX_VELOCITY_UNITS,
    MAX_WINDOW_DAYS,
    POLICY_STATUSES,
)
from frostline.errors import ConflictError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _int,
    _opt_timestamp,
    _terminal_stamped_upsert,
    _text,
)
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

# Term field -> (minimum, maximum), mirroring the service ranges.
_TERMS: dict[str, tuple[int, int]] = {
    "window_days": (1, MAX_WINDOW_DAYS),
    "a_min_velocity_units": (1, MAX_VELOCITY_UNITS),
    "b_min_velocity_units": (0, MAX_VELOCITY_UNITS),
    "a_frequency_days": (1, MAX_FREQUENCY_DAYS),
    "b_frequency_days": (1, MAX_FREQUENCY_DAYS),
    "c_frequency_days": (1, MAX_FREQUENCY_DAYS),
    "tolerance_bps": (0, 10000),
    "count_minutes": (1, MAX_COUNT_MINUTES),
}


def import_count_policies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "status",
        *_TERMS,
        "note",
        "created_by",
        "activated_at",
        "retired_at",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="count policy code")
        status = require_choice(
            _text(row, "status", default="draft"), POLICY_STATUSES, field="status"
        )
        terms = {
            field: require_int_range(
                _int(row, field), field=field.replace("_", " "), minimum=low, maximum=high
            )
            for field, (low, high) in _TERMS.items()
        }
        if terms["a_min_velocity_units"] <= terms["b_min_velocity_units"]:
            raise ValidationError(f"count policy {code} A threshold must exceed its B threshold")
        if not (
            terms["a_frequency_days"] <= terms["b_frequency_days"] <= terms["c_frequency_days"]
        ):
            raise ValidationError(f"count policy {code} frequencies must satisfy a <= b <= c days")
        activated_at = _opt_timestamp(row, "activated_at")
        retired_at = _opt_timestamp(row, "retired_at")
        if status == "draft" and (activated_at or retired_at):
            raise ValidationError(f"count policy {code} is draft but carries lifecycle stamps")
        if status == "active" and (not activated_at or retired_at):
            raise ValidationError(f"count policy {code} is active but its stamps do not agree")
        if status == "retired" and not retired_at:
            raise ValidationError(f"count policy {code} is retired but has no retired_at")
        values = (
            require_text(_text(row, "name"), field="name"),
            status,
            *terms.values(),
            optional_text(_text(row, "note"), field="note"),
            actor_name(_text(row, "created_by", default="operator")),
            activated_at,
            retired_at,
        )
        existing_row = _existing_row(imp.conn, "count_policies", "code", code)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if status == "active" and (
            existing_row is None or str(existing_row["status"]) != "retired"
        ):
            clash = imp.conn.execute(
                "SELECT code FROM count_policies WHERE status = 'active' AND id <> ?",
                (existing if existing is not None else -1,),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"count policy {clash['code']} is already active; {code} cannot also be active"
                )
        _terminal_stamped_upsert(
            imp,
            "count_policies",
            code,
            existing_row,
            row=row,
            table="count_policies",
            fields=fields,
            values=values,
            insert_prefix=("code",),
            prefix_values=(code,),
            label=f"count policy {code}",
            terminal_statuses=("retired",),
        )

    imp._each("count_policies", rows, handle)


from frostline.interchange_import_counts_policy_schedule import (  # noqa: E402
    _existing_task,  # noqa: F401
    _resolve_count,  # noqa: F401
    import_count_schedule_items,  # noqa: F401
)
