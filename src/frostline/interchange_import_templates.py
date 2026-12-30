"""Template and scheduled-job handlers for snapshot import (v20).

A message template is named by its key and channel and reconciles
normally (archived is reversible); its versions are immutable
wording, so a version number already saved may only be met again
identical -- restoring can never rewrite what an alert said.
After the versions land, each named template is re-judged: the
current-version pointer must name a saved version and the saved
numbers must be the contiguous history the service writes.

A scheduled job is named by its unique name and reconciles
normally; its runs are an append-only ledger consumed one-for-one
identical, so identical runs stay two rows and recorded history
can never be rewritten. After the runs land, each named job's
counters and last-run stamps are re-judged against the ledger:
appending runs without the job row's advanced counters (or the
reverse) is refused, because ``mark_run`` moves both atomically.
"""

from __future__ import annotations

import itertools
import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _flag,
    _int,
    _opt_timestamp,
    _required_timestamp,
    _text,
)
from frostline.interchange_import_operators import _ledger
from frostline.jobs import MAX_DURATION_SECONDS, MAX_INTERVAL_MINUTES, RUN_STATUSES
from frostline.templates_common import CHANNELS, STATUSES, clean_content, clean_key
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_int_range,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _template_key(row: dict[str, Any], field: str = "key") -> str:
    raw = _text(row, field)
    cleaned = clean_key(raw)
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _free(row: dict[str, Any], field: str, *, max_length: int) -> str:
    return optional_text(_text(row, field), field=field, max_length=max_length)


def _template_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    key = _template_key(row, "template_key")
    channel = require_choice(_text(row, "template_channel"), CHANNELS, field="template_channel")
    found = imp.conn.execute(
        "SELECT id, key, channel, status, current_version, created_at "
        "FROM message_templates WHERE key = ? COLLATE NOCASE AND channel = ?",
        (key, channel),
    ).fetchone()
    if found is None:
        raise NotFoundError("message template", f"{key}/{channel}")
    return found


def import_message_templates(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        key = _template_key(row)
        channel = require_choice(_text(row, "channel"), CHANNELS, field="channel")
        created = _required_timestamp(row, "created_at")
        updated = _required_timestamp(row, "updated_at")
        if updated < created:
            raise ValidationError(f"template {key}/{channel} was updated before it was created")
        values = (
            key,
            channel,
            _free(row, "description", max_length=500),
            require_choice(_text(row, "status", default="active"), STATUSES, field="status"),
            require_int_range(
                _int(row, "current_version", default=1),
                field="current_version",
                minimum=1,
                maximum=100000,
            ),
            created,
            _free(row, "created_by", max_length=80),
            updated,
            _free(row, "updated_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT id FROM message_templates WHERE key = ? COLLATE NOCASE AND channel = ?",
            (key, channel),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "message_templates",
            f"{key}/{channel}",
            existing,
            insert_sql=(
                "INSERT INTO message_templates (key, channel, description, "
                "status, current_version, created_at, created_by, "
                "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE message_templates SET key = ?, channel = ?, "
                "description = ?, status = ?, current_version = ?, "
                "created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("message_templates", rows, handle)


def _placeholders(row: dict[str, Any], channel: str, label: str) -> tuple[str, str, str]:
    subject, body, names = clean_content(channel, _text(row, "subject"), _text(row, "body"))
    if subject != _text(row, "subject") or body != _text(row, "body"):
        raise ValidationError(f"{label} wording is not canonical")
    raw = _text(row, "placeholders", default="[]")
    try:
        stored = json.loads(raw)
    except json.JSONDecodeError:
        raise ValidationError(f"{label} placeholders are not JSON") from None
    if stored != names or json.dumps(names) != raw:
        raise ValidationError(f"{label} placeholders {raw!r} do not match its wording {names!r}")
    return subject, body, raw


def import_message_template_versions(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        parent = _template_parent(imp, row)
        label = f"template {parent['key']}/{parent['channel']}"
        version = require_int_range(
            _int(row, "version"), field="version", minimum=1, maximum=100000
        )
        subject, body, placeholders = _placeholders(
            row, str(parent["channel"]), f"{label} version {version}"
        )
        created = _required_timestamp(row, "created_at")
        if created < str(parent["created_at"]):
            raise ValidationError(f"{label} version {version} predates the template")
        values = (
            subject,
            body,
            placeholders,
            _free(row, "note", max_length=500),
            created,
            _free(row, "created_by", max_length=80),
        )
        existing = imp.conn.execute(
            "SELECT subject, body, placeholders, note, created_at, "
            "created_by FROM message_template_versions "
            "WHERE template_id = ? AND version = ?",
            (int(parent["id"]), version),
        ).fetchone()
        if existing is not None:
            if tuple(existing) != values:
                raise ValidationError(
                    f"{label} version {version} is immutable wording and "
                    "already saved differently; refusing to rewrite it"
                )
            if imp.conflict("message_template_versions", f"{label}/v{version}") == "update":
                imp.counts["message_template_versions"]["updated"] += 1
            return
        imp.conn.execute(
            "INSERT INTO message_template_versions (template_id, version, "
            "subject, body, placeholders, note, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (int(parent["id"]), version, *values),
        )
        imp.counts["message_template_versions"]["created"] += 1

    imp._each("message_template_versions", rows, handle)


def validate_template_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge named templates once their versions have landed."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            key = _template_key(row)
            channel = require_choice(_text(row, "channel"), CHANNELS, field="channel")
        except ValidationError:
            continue  # the row handler already recorded the error
        parent = imp.conn.execute(
            "SELECT id, current_version FROM message_templates "
            "WHERE key = ? COLLATE NOCASE AND channel = ?",
            (key, channel),
        ).fetchone()
        if parent is None:
            continue
        versions = [
            int(entry[0])
            for entry in imp.conn.execute(
                "SELECT version FROM message_template_versions "
                "WHERE template_id = ? ORDER BY version",
                (int(parent["id"]),),
            )
        ]
        label = f"template {key}/{channel}"
        if not versions:
            imp.errors.append(
                {"entity": "message_templates", "key": label, "error": "has no saved versions"}
            )
        elif versions != list(range(1, versions[-1] + 1)):
            imp.errors.append(
                {
                    "entity": "message_template_versions",
                    "key": label,
                    "error": f"version history {versions} is not contiguous from 1",
                }
            )
        elif int(parent["current_version"]) not in versions:
            imp.errors.append(
                {
                    "entity": "message_templates",
                    "key": label,
                    "error": f"current_version {parent['current_version']} names no saved version",
                }
            )


def _job_name(row: dict[str, Any], field: str = "name") -> str:
    raw = _text(row, field)
    cleaned = require_text(raw, field=field, max_length=120)
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise ValidationError(f"{field} must not contain control characters")
    cleaned = " ".join(cleaned.split())
    if raw != cleaned:
        raise ValidationError(f"{field} {raw!r} is not canonical")
    return cleaned


def _job_parent(imp: _Importer, name: str) -> Any:
    found = imp.conn.execute(
        "SELECT id, name, created_at FROM scheduled_jobs WHERE name = ? COLLATE NOCASE",
        (name,),
    ).fetchone()
    if found is None:
        raise NotFoundError("scheduled job", name)
    return found


def import_scheduled_jobs(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        name = _job_name(row)
        label = f"scheduled job {name}"
        command_label = require_text(
            _text(row, "command_label"), field="command_label", max_length=200
        )
        if any(ord(char) < 32 or ord(char) == 127 for char in command_label):
            raise ValidationError("command_label must not contain control characters")
        created = _required_timestamp(row, "created_at")
        updated = _required_timestamp(row, "updated_at")
        if updated < created:
            raise ValidationError(f"{label} was updated before it was created")
        total_runs = require_non_negative_int(_int(row, "total_runs"), field="total_runs")
        total_failures = require_non_negative_int(
            _int(row, "total_failures"), field="total_failures"
        )
        consecutive = require_non_negative_int(
            _int(row, "consecutive_failures"), field="consecutive_failures"
        )
        last_run = _opt_timestamp(row, "last_run_at")
        last_status = _text(row, "last_status").strip()
        if last_status not in ("", *RUN_STATUSES):
            raise ValidationError(f"{label} last_status {last_status!r} is unknown")
        if bool(total_runs) != bool(last_run) or bool(total_runs) != bool(last_status):
            raise ValidationError(f"{label} last-run evidence disagrees with its run count")
        if total_failures > total_runs or consecutive > total_failures:
            raise ValidationError(f"{label} failure counters disagree")
        if (last_status == "success") != (total_runs > 0 and consecutive == 0):
            raise ValidationError(f"{label} failure streak disagrees with its last status")
        if last_run and last_run < created:
            raise ValidationError(f"{label} last ran before it was created")
        values = (
            name,
            command_label,
            _free(row, "description", max_length=500),
            require_int_range(
                _int(row, "interval_minutes"),
                field="interval_minutes",
                minimum=1,
                maximum=MAX_INTERVAL_MINUTES,
            ),
            _flag(row, "enabled"),
            _required_timestamp(row, "next_run_at"),
            last_run,
            last_status,
            consecutive,
            total_runs,
            total_failures,
            created,
            _free(row, "created_by", max_length=80),
            updated,
            _free(row, "updated_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT id FROM scheduled_jobs WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "scheduled_jobs",
            name,
            existing,
            insert_sql=(
                "INSERT INTO scheduled_jobs (name, command_label, "
                "description, interval_minutes, enabled, next_run_at, "
                "last_run_at, last_status, consecutive_failures, "
                "total_runs, total_failures, created_at, created_by, "
                "updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE scheduled_jobs SET name = ?, command_label = ?, "
                "description = ?, interval_minutes = ?, enabled = ?, "
                "next_run_at = ?, last_run_at = ?, last_status = ?, "
                "consecutive_failures = ?, total_runs = ?, "
                "total_failures = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("scheduled_jobs", rows, handle)


def import_scheduled_job_runs(imp: _Importer, rows: list[Any]) -> None:
    existing_rows = [
        tuple(entry)
        for entry in imp.conn.execute(
            "SELECT j.name, r.status, r.started_at, r.finished_at, "
            "r.duration_seconds, r.manual, r.note, r.ran_by "
            "FROM scheduled_job_runs r "
            "JOIN scheduled_jobs j ON j.id = r.job_id"
        )
    ]

    def handle(row: dict[str, Any]) -> tuple[Any, ...]:
        name = _job_name(row, "job_name")
        job = _job_parent(imp, name)
        status = require_choice(_text(row, "status"), RUN_STATUSES, field="status")
        started = _required_timestamp(row, "started_at")
        finished = _required_timestamp(row, "finished_at")
        duration = require_int_range(
            _int(row, "duration_seconds"),
            field="duration_seconds",
            minimum=0,
            maximum=MAX_DURATION_SECONDS,
        )
        label = f"run of scheduled job {name}"
        if started < str(job["created_at"]):
            raise ValidationError(f"{label} started before the job was created")
        if format_ts(parse_ts(started) + timedelta(seconds=duration)) != finished:
            raise ValidationError(
                f"{label} duration {duration} disagrees with its started_at/finished_at window"
            )
        values = (
            str(job["name"]),
            status,
            started,
            finished,
            duration,
            _flag(row, "manual", default=0),
            _free(row, "note", max_length=500),
            _free(row, "ran_by", max_length=80),
        )

        def insert() -> None:
            imp.conn.execute(
                "INSERT INTO scheduled_job_runs (job_id, status, "
                "started_at, finished_at, duration_seconds, manual, "
                "note, ran_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (int(job["id"]), *values[1:]),
            )

        return values, f"{name}@{finished}", insert

    _ledger(imp, "scheduled_job_runs", rows, existing_rows, handle)


def validate_job_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge named jobs' counters against the landed ledger."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            name = _job_name(row)
        except ValidationError:
            continue  # the row handler already recorded the error
        job = imp.conn.execute(
            "SELECT id, last_run_at, last_status, consecutive_failures, "
            "total_runs, total_failures FROM scheduled_jobs "
            "WHERE name = ? COLLATE NOCASE",
            (name,),
        ).fetchone()
        if job is None:
            continue
        runs = imp.conn.execute(
            "SELECT status, started_at, finished_at FROM scheduled_job_runs "
            "WHERE job_id = ? ORDER BY finished_at, started_at, id",
            (int(job["id"]),),
        ).fetchall()
        failures = sum(1 for run in runs if run["status"] == "failure")
        streak = 0
        for run in reversed(runs):
            if run["status"] != "failure":
                break
            streak += 1
        last_run = str(runs[-1]["finished_at"]) if runs else ""
        last_status = str(runs[-1]["status"]) if runs else ""
        overlap = any(
            str(later["started_at"]) < str(earlier["finished_at"])
            for earlier, later in itertools.pairwise(runs)
        )
        judged = (
            int(job["total_runs"]),
            int(job["total_failures"]),
            int(job["consecutive_failures"]),
            str(job["last_run_at"]),
            str(job["last_status"]),
        )
        ledger = (len(runs), failures, streak, last_run, last_status)
        if overlap:
            imp.errors.append(
                {
                    "entity": "scheduled_job_runs",
                    "key": name,
                    "error": "run ledger windows overlap; runs are a sequence",
                }
            )
        elif judged != ledger:
            imp.errors.append(
                {
                    "entity": "scheduled_jobs",
                    "key": name,
                    "error": f"counters {judged} disagree with the run ledger {ledger}",
                }
            )
