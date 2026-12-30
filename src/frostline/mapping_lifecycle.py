"""Mapping study lifecycle transitions: start, cancel, complete.

Split from :mod:`frostline.mapping` at the lifecycle seam; the
public names are re-exported there so callers have one import point.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import StateError
from frostline.mapping import get_study, study_row
from frostline.mapping_schema import require_mapping_schema
from frostline.timeutil import now_ts

_audit = audit.entity_recorder("mapping_study", "mapping.study")


def _transition(
    conn: sqlite3.Connection,
    number: str,
    *,
    action: str,
    actor: str | None,
) -> Record:
    with db_module.transaction(conn):
        study = study_row(conn, number)
        status = str(study["status"])
        stamp = now_ts()
        if action == "start":
            if status != "draft":
                raise StateError(f"study {study['number']} is {status}; only a draft can start")
            placements = conn.execute(
                "SELECT COUNT(*) AS n FROM mapping_placements WHERE study_id = ?",
                (study["id"],),
            ).fetchone()
            if placements is None or int(placements["n"]) == 0:
                raise StateError(
                    f"study {study['number']} has no placements; place loggers before starting"
                )
            conn.execute(
                "UPDATE mapping_studies SET status = 'running', started_at = ? WHERE id = ?",
                (stamp, study["id"]),
            )
        elif action == "cancel":
            if status not in ("draft", "running"):
                raise StateError(f"study {study['number']} is {status}; it cannot be cancelled")
            conn.execute(
                "UPDATE mapping_studies SET status = 'cancelled', cancelled_at = ? WHERE id = ?",
                (stamp, study["id"]),
            )
        _audit(conn, actor, action, str(study["number"]), {"from": status})
    return get_study(conn, str(study["number"]))


def start_study(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    require_mapping_schema(conn)
    return _transition(conn, number, action="start", actor=actor)


def cancel_study(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    require_mapping_schema(conn)
    return _transition(conn, number, action="cancel", actor=actor)


def complete_study(conn: sqlite3.Connection, number: str, *, actor: str | None = None) -> Record:
    """Complete a running study and stamp its verdict.

    The verdict comes from the analysis: coverage, band, and spread
    must all hold for a pass. Completing with insufficient coverage
    is refused rather than failed, because missing evidence is not
    evidence of a bad chamber.
    """
    require_mapping_schema(conn)
    # Local import: mapping_reports builds on this module's row
    # helpers, so importing it at module level would be a cycle.
    from frostline import mapping_reports  # noqa: PLC0415

    with db_module.transaction(conn):
        study = study_row(conn, number)
        if study["status"] != "running":
            raise StateError(
                f"study {study['number']} is {study['status']}; only a running study completes"
            )
        # Analyse under the write lock: analysing first would let a
        # concurrent import land between verdict and stamp.
        analysis = mapping_reports.analyse_study(conn, number)
        if not analysis["coverage_met"]:
            raise StateError(
                f"study {analysis['number']} lacks reading coverage: "
                + "; ".join(str(reason) for reason in analysis["reasons"])
            )
        verdict = str(analysis["verdict"])
        conn.execute(
            "UPDATE mapping_studies SET status = 'completed', verdict = ?, "
            "completed_at = ? WHERE id = ?",
            (verdict, now_ts(), study["id"]),
        )
        _audit(
            conn,
            actor,
            "complete",
            str(study["number"]),
            {
                "verdict": verdict,
                "spread_milli": analysis["spread_milli"],
                "readings": analysis["reading_count"],
            },
        )
    return get_study(conn, number) | {"analysis": analysis}
