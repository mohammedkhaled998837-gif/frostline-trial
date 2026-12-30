"""CLI leaf handlers for quality inspections.

Split from :mod:`frostline.commands_quality` (which owns the other
quality leaf handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import quality, quality_actions
from frostline.command_common import emit_result
from frostline.quality_render import emit_inspection as _emit_inspection
from frostline.quality_render import parse_milli as _milli


def _inspection_schedule(args: argparse.Namespace) -> int:
    if args.every_days is not None:
        payload: Any = quality.schedule_recurring_inspections(
            args.conn,
            checklist_code=args.checklist,
            first_date=args.date,
            interval_days=args.every_days,
            occurrences=args.occurrences,
            chamber_code=args.chamber,
            area=args.area,
            assigned_to=args.assigned,
            actor=args.actor,
        )
        return emit_result(
            args,
            [
                {k: entry[k] for k in ("id", "checklist_code", "scheduled_for", "status")}
                for entry in payload
            ],
        )
    single = quality.schedule_inspection(
        args.conn,
        checklist_code=args.checklist,
        scheduled_for=args.date,
        chamber_code=args.chamber,
        area=args.area,
        assigned_to=args.assigned,
        actor=args.actor,
    )
    return _emit_inspection(args, single)


def _inspection_list(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        quality.list_inspections(
            args.conn,
            status=args.status,
            checklist_code=args.checklist,
            chamber_code=args.chamber,
            overdue_as_of=args.overdue_as_of,
            limit=args.limit,
        ),
    )


def _inspection_due(args: argparse.Namespace) -> int:
    return emit_result(
        args, quality.due_inspections(args.conn, within_days=args.within_days, as_of=args.as_of)
    )


def _inspection_show(args: argparse.Namespace) -> int:
    return _emit_inspection(args, quality.get_inspection(args.conn, args.inspection_id))


def _inspection_start(args: argparse.Namespace) -> int:
    payload = quality_actions.start_inspection(args.conn, args.inspection_id, actor=args.actor)
    return _emit_inspection(args, payload)


def _inspection_record(args: argparse.Namespace) -> int:
    payload = quality_actions.record_result(
        args.conn,
        args.inspection_id,
        item_position=args.item,
        outcome=args.outcome,
        measured_milli=_milli(args.measured, field="measured value"),
        observed=args.observed,
        lot_reference=args.lot,
        excursion_id=args.excursion,
        note=args.note,
        actor=args.actor,
    )
    return _emit_inspection(args, payload)


def _inspection_complete(args: argparse.Namespace) -> int:
    payload = quality_actions.complete_inspection(
        args.conn, args.inspection_id, note=args.note, actor=args.actor
    )
    return _emit_inspection(args, payload)


def _inspection_cancel(args: argparse.Namespace) -> int:
    payload = quality_actions.cancel_inspection(
        args.conn, args.inspection_id, note=args.note, actor=args.actor
    )
    return _emit_inspection(args, payload)
