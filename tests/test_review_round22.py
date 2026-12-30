"""Adversarial review round 22: templates and scheduled jobs.

Defects proven failing-first, then fixed in the owning modules:
placeholder/key canonicalisation evasions, header injection through
render variables, corrupt stored placeholders failing raw, job
chronology bypasses (backdated enable/update, future finish), raw
calendar overflows, and corrupt job rows failing open.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import jobs, templates
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.jobs_schema import apply_jobs_schema
from frostline.templates_schema import apply_templates_schema

CREATED = "2026-12-26T00:00:00Z"


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_templates_schema(conn)
    yield conn


@pytest.fixture()
def jconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_jobs_schema(conn)
    yield conn


def _alert(conn: sqlite3.Connection) -> dict:
    return templates.create_template(
        conn,
        "excursion-alert",
        "email",
        subject="Chamber {chamber} is warm",
        body="Chamber {chamber} is at {temperature} C.",
    )


def _job(conn: sqlite3.Connection, **overrides: object) -> dict:
    kwargs: dict[str, object] = {
        "command_label": "backup --full",
        "interval_minutes": 60,
        "at": CREATED,
    }
    kwargs.update(overrides)
    return jobs.create_job(conn, "nightly backup", **kwargs)  # type: ignore[arg-type]


# -- templates ---------------------------------------------------------


def test_template_key_unicode_folding_evasion_refused(tconn: sqlite3.Connection) -> None:
    # U+212A KELVIN SIGN lowercases to ASCII "k": the key must be
    # ASCII as typed, not as folded (sessions/flags precedent).
    with pytest.raises(ValidationError, match="template key"):
        templates.create_template(tconn, "\u212aey-alert", "sms", body="Warm")
    assert templates.list_templates(tconn) == []


def test_placeholder_name_trailing_newline_refused(tconn: sqlite3.Connection) -> None:
    # "$" in a regex matches before a trailing newline, so "{x\n}"
    # must not slip a newline into the stored placeholder contract.
    with pytest.raises(ValidationError, match="placeholder"):
        templates.create_template(tconn, "alert", "sms", body="Warm {x\n}")
    assert templates.list_templates(tconn) == []


def test_render_variable_header_injection_refused(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    with pytest.raises(ValidationError, match=r"control|subject"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01\r\nBcc: evil@example.com", "temperature": "-8"},
        )
    # A bare newline is legitimate in a body value, so the subject
    # layer itself must refuse it there.
    with pytest.raises(ValidationError, match="subject"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01\nBcc: evil@example.com", "temperature": "-8"},
        )
    with pytest.raises(ValidationError, match="control"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01", "temperature": "-8\x07"},
        )


def test_render_variable_non_finite_and_surrogate_refused(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError, match="finite"):
            templates.render_template(
                tconn, "excursion-alert", "email", {"chamber": "FZ-01", "temperature": bad}
            )
    with pytest.raises(ValidationError, match=r"surrogate|encodable|control"):
        templates.render_template(
            tconn, "excursion-alert", "email", {"chamber": "bad\ud800", "temperature": "-8"}
        )


def test_template_surrogate_and_control_text_refused(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        templates.create_template(tconn, "surr", "sms", body="bad\ud800")
    with pytest.raises(ValidationError, match="control"):
        templates.create_template(tconn, "ctrl", "sms", body="Warm", description="a\x07b")
    with pytest.raises(ValidationError, match="control"):
        templates.create_template(tconn, "bidi", "sms", body="Warm\u202egnp")
    templates.create_template(tconn, "ok", "sms", body="Warm")
    with pytest.raises(ValidationError, match="control"):
        templates.revise_template(tconn, "ok", "sms", body="Warmer", note="why\x07")
    assert [entry["key"] for entry in templates.list_templates(tconn)] == ["ok"]


def test_corrupt_stored_placeholders_fail_closed(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    for corrupt in ("not json", "[]", '["chamber", "chamber"]', '"chamber"', "[1, 2]"):
        tconn.execute("UPDATE message_template_versions SET placeholders = ?", (corrupt,))
        tconn.commit()
        with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
            templates.render_template(
                tconn, "excursion-alert", "email", {"chamber": "FZ-01", "temperature": "-8"}
            )
        with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
            templates.get_template(tconn, "excursion-alert", "email")


def test_corrupt_stored_wording_fails_closed(tconn: sqlite3.Connection) -> None:
    templates.create_template(tconn, "alert", "sms", body="Warm {x}")
    tconn.execute("UPDATE message_template_versions SET body = 'Warm {x'")
    tconn.commit()
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        templates.render_template(tconn, "alert", "sms", {"x": "1"})


def test_render_value_is_not_reexpanded(tconn: sqlite3.Connection) -> None:
    # Guard: placeholder-shaped values stay literal (single pass).
    _alert(tconn)
    rendered = templates.render_template(
        tconn, "excursion-alert", "email", {"chamber": "{temperature}", "temperature": "-8"}
    )
    assert rendered["subject"] == "Chamber {temperature} is warm"
    assert rendered["body"] == "Chamber {temperature} is at -8 C."


# -- jobs --------------------------------------------------------------


def test_backdated_enable_cannot_bypass_skip(jconn: sqlite3.Connection) -> None:
    _job(jconn)
    jobs.disable_job(jconn, "nightly backup", at="2026-12-28T00:00:00Z")
    with pytest.raises(ValidationError, match="before"):
        jobs.enable_job(jconn, "nightly backup", at="2026-12-26T00:30:00Z")
    assert jobs.get_job(jconn, "nightly backup")["enabled"] is False
    assert jobs.due_jobs(jconn, at="2026-12-28T00:00:00Z") == []


def test_enable_before_creation_refused(jconn: sqlite3.Connection) -> None:
    _job(jconn, enabled=False)
    with pytest.raises(ValidationError, match="before"):
        jobs.enable_job(jconn, "nightly backup", at="2020-01-01T00:00:00Z")
    assert jobs.get_job(jconn, "nightly backup")["enabled"] is False


def test_backdated_update_before_creation_refused(jconn: sqlite3.Connection) -> None:
    _job(jconn)
    with pytest.raises(ValidationError, match="before"):
        jobs.update_job(jconn, "nightly backup", interval_minutes=30, at="2020-01-01T00:00:00Z")
    job = jobs.get_job(jconn, "nightly backup")
    assert job["interval_minutes"] == 60
    assert job["next_run_at"] == "2026-12-26T01:00:00Z"


def test_mark_run_finished_after_judgement_moment_refused(jconn: sqlite3.Connection) -> None:
    _job(jconn)
    with pytest.raises(ValidationError, match=r"after|future"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            finished_at="2027-01-01T00:00:00Z",
            at="2026-12-26T01:00:00Z",
        )
    assert jobs.list_runs(jconn) == []
    assert jobs.get_job(jconn, "nightly backup")["total_runs"] == 0


def test_mark_run_calendar_overflow_is_typed(jconn: sqlite3.Connection) -> None:
    _job(jconn)
    with pytest.raises(ValidationError, match="calendar"):
        jobs.mark_run(
            jconn,
            "nightly backup",
            started_at="9999-12-31T23:59:00Z",
            duration_seconds=3600,
            manual=True,
        )
    assert jobs.list_runs(jconn) == []


def test_manual_run_next_moment_overflow_is_typed(jconn: sqlite3.Connection) -> None:
    jobs.create_job(
        jconn,
        "last job",
        command_label="check",
        interval_minutes=60,
        start_at="9999-12-31T23:30:00Z",
        at=CREATED,
    )
    with pytest.raises(ValidationError, match="calendar"):
        jobs.mark_run(jconn, "last job", finished_at="9999-12-31T23:00:00Z", manual=True)
    assert jobs.list_runs(jconn) == []


def test_corrupt_job_row_fails_closed(jconn: sqlite3.Connection) -> None:
    _job(jconn)
    jconn.execute("UPDATE scheduled_jobs SET interval_minutes = 1.5, next_run_at = 'garbage'")
    jconn.commit()
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        jobs.get_job(jconn, "nightly backup")
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        jobs.list_jobs(jconn)
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        jobs.due_jobs(jconn, at="2026-12-27T00:00:00Z")
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-27T00:00:00Z")


def test_job_surrogate_bidi_and_control_text_refused(jconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        jobs.create_job(jconn, "bad\ud800", command_label="backup", interval_minutes=60)
    with pytest.raises(ValidationError, match="direction-override"):
        jobs.create_job(jconn, "nightly\u202egnp", command_label="backup", interval_minutes=60)
    with pytest.raises(ValidationError, match="control"):
        jobs.create_job(
            jconn, "ok", command_label="backup", interval_minutes=60, description="a\x07b"
        )
    _job(jconn)
    with pytest.raises(ValidationError, match="control"):
        jobs.mark_run(jconn, "nightly backup", finished_at="2026-12-26T01:00:00Z", note="a\x07b")
    assert jobs.list_runs(jconn) == []


def test_double_mark_same_moment_second_refused(tmp_path: Path) -> None:
    # Guard: two connections racing the same due moment ledger once.
    path = tmp_path / "jobs.db"
    first = db_module.connect(path)
    second = db_module.connect(path)
    try:
        apply_jobs_schema(first)
        _job(first)
        jobs.mark_run(first, "nightly backup", finished_at="2026-12-26T01:05:00Z")
        with pytest.raises(StateError, match="not due until"):
            jobs.mark_run(second, "nightly backup", finished_at="2026-12-26T01:05:00Z")
        assert len(jobs.list_runs(second)) == 1
    finally:
        first.close()
        second.close()
