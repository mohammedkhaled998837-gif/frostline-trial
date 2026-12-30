"""Deep boundary tests for message templates and scheduled jobs."""

from __future__ import annotations

import math
import random
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest

from frostline import jobs, templates
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.jobs_schema import apply_jobs_schema
from frostline.templates_schema import apply_templates_schema

UTC = timezone.utc

T0 = "2026-12-26T00:00:00Z"


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_templates_schema(conn)
    apply_jobs_schema(conn)
    yield conn


def _sms(conn: sqlite3.Connection, body: str = "Warm {chamber}", key: str = "alert") -> dict:
    return templates.create_template(conn, key, "sms", body=body)


def _job(conn: sqlite3.Connection, **overrides: object) -> dict:
    kwargs: dict[str, object] = {
        "command_label": "check --all",
        "interval_minutes": 60,
        "start_at": "2026-12-26T01:00:00Z",
        "at": T0,
    }
    kwargs.update(overrides)
    return jobs.create_job(conn, "hourly check", **kwargs)  # type: ignore[arg-type]


# --- template grammar and content boundaries ---


def test_key_exact_bounds(dconn: sqlite3.Connection) -> None:
    assert _sms(dconn, key="a")["key"] == "a"
    assert _sms(dconn, key="a" * 80)["key"] == "a" * 80
    for bad in ("a" * 81, "a b", "a/b", ".a", "_a", "éclair", None, 7):
        with pytest.raises(ValidationError, match="template key"):
            templates.create_template(dconn, bad, "sms", body="Warm")  # type: ignore[arg-type]


def test_key_trimmed_and_lowered(dconn: sqlite3.Connection) -> None:
    assert _sms(dconn, key="  Warm.Alert_1 ")["key"] == "warm.alert_1"
    assert templates.get_template(dconn, " WARM.ALERT_1 ", " SMS ")["key"] == "warm.alert_1"


@pytest.mark.parametrize(
    "bad",
    [
        "{Name}",
        "{}",
        "{name:>9}",
        "{name!r}",
        "{name.attr}",
        "{name[0]}",
        "{9x}",
        "{_x}",
        "{name }",
        "{ name}",
        "{name",
        "name}",
        "{{name}",
        "{name}}",
        "{",
        "}",
    ],
)
def test_grammar_refusals(bad: str) -> None:
    with pytest.raises(ValidationError):
        templates.extract_placeholders(f"Hi {bad}")


def test_grammar_literal_braces_and_order() -> None:
    assert templates.extract_placeholders("{{x}} {b} {a} {b} {{{a}}}") == ["b", "a"]
    assert templates.extract_placeholders("no braces at all") == []
    assert templates.extract_placeholders("{a1_b2}") == ["a1_b2"]


def test_placeholder_name_length_bound() -> None:
    assert templates.extract_placeholders("{" + "a" * 64 + "}") == ["a" * 64]
    with pytest.raises(ValidationError, match="not a valid name"):
        templates.extract_placeholders("{" + "a" * 65 + "}")


def test_placeholder_trailing_newline_refused(dconn: sqlite3.Connection) -> None:
    # A newline inside the braces is not part of a valid name, even
    # though newlines are allowed elsewhere in a body.
    with pytest.raises(ValidationError, match="not a valid name"):
        templates.extract_placeholders("Warm {chamber\n}")
    with pytest.raises(ValidationError):
        _sms(dconn, body="Warm {chamber\n}")


def test_subject_and_body_exact_bounds(dconn: sqlite3.Connection) -> None:
    made = templates.create_template(dconn, "mail", "email", subject="s" * 200, body="b" * 10_000)
    assert len(made["subject"]) == 200 and len(made["body"]) == 10_000
    with pytest.raises(ValidationError):
        templates.create_template(dconn, "m2", "email", subject="s" * 201, body="b")
    with pytest.raises(ValidationError, match="at most 10000"):
        templates.create_template(dconn, "m3", "email", subject="s", body="b" * 10_001)
    assert len(_sms(dconn, body="x" * 1600)["body"]) == 1600
    with pytest.raises(ValidationError, match="at most 1600"):
        _sms(dconn, body="x" * 1601, key="alert2")


def test_placeholder_count_bound(dconn: sqlite3.Connection) -> None:
    body = " ".join(f"{{v{i}}}" for i in range(50))
    assert len(_sms(dconn, body=body)["placeholders"]) == 50
    with pytest.raises(ValidationError, match="at most 50 placeholders"):
        _sms(dconn, body=body + " {v50}", key="alert2")
    # Repeats do not count twice.
    assert _sms(dconn, body="{v0} " * 60, key="alert3")["placeholders"] == ["v0"]


def test_subject_placeholders_come_first(dconn: sqlite3.Connection) -> None:
    made = templates.create_template(dconn, "mail", "email", subject="{b} and {a}", body="{c} {a}")
    assert made["placeholders"] == ["b", "a", "c"]


def test_control_characters_refused(dconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="control"):
        templates.create_template(dconn, "m", "email", subject="bad\nsubject", body="b")
    with pytest.raises(ValidationError, match="control"):
        _sms(dconn, body="bad\x07body")
    ok = _sms(dconn, body="line one\n\tline two {chamber}", key="alert2")
    assert "\n\t" in ok["body"]


def test_description_and_note_bounds(dconn: sqlite3.Connection) -> None:
    made = templates.create_template(dconn, "alert", "sms", body="Warm", description="d" * 500)
    assert len(made["description"]) == 500
    with pytest.raises(ValidationError):
        templates.create_template(dconn, "a2", "sms", body="Warm", description="d" * 501)
    with pytest.raises(ValidationError):
        templates.revise_template(dconn, "alert", "sms", body="Hot", note="n" * 501)


def test_webhook_subject_optional(dconn: sqlite3.Connection) -> None:
    bare = templates.create_template(dconn, "hook", "webhook", body='{{"a": 1}}')
    assert bare["subject"] == ""
    named = templates.create_template(dconn, "hook2", "webhook", subject="order.ready", body="{{}}")
    assert named["subject"] == "order.ready"


# --- rendering boundaries ---


def test_variable_value_bounds(dconn: sqlite3.Connection) -> None:
    _sms(dconn)
    ok = templates.render_template(dconn, "alert", "sms", {"chamber": "x" * 2000})
    assert ok["characters"] == 2005
    with pytest.raises(ValidationError, match="at most 2000"):
        templates.render_template(dconn, "alert", "sms", {"chamber": "x" * 2001})


@pytest.mark.parametrize("bad", [True, None, ["x"], {"x": 1}, b"x"])
def test_variable_value_types_refused(dconn: sqlite3.Connection, bad: object) -> None:
    _sms(dconn)
    with pytest.raises(ValidationError, match="text or a number"):
        templates.render_template(dconn, "alert", "sms", {"chamber": bad})


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_variable_nonfinite_refused(dconn: sqlite3.Connection, bad: float) -> None:
    _sms(dconn)
    with pytest.raises(ValidationError, match="finite"):
        templates.render_template(dconn, "alert", "sms", {"chamber": bad})


def test_variable_numbers_render_plainly(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="{a}|{b}|{c}|{d}")
    out = templates.render_template(dconn, "alert", "sms", {"a": 0, "b": -3, "c": 2.5, "d": ""})
    assert out["body"] == "0|-3|2.5|"


def test_variable_names_validated(dconn: sqlite3.Connection) -> None:
    _sms(dconn)
    for bad in ("Chamber", "chamber ", "", 3):
        with pytest.raises(ValidationError, match="variable name"):
            templates.render_template(dconn, "alert", "sms", {bad: "x"})  # type: ignore[dict-item]
    with pytest.raises(ValidationError, match="mapping"):
        templates.render_template(dconn, "alert", "sms", [("chamber", "x")])  # type: ignore[arg-type]


def test_missing_and_extra_named_together(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="{a} {b}")
    with pytest.raises(ValidationError, match="no placeholder for: z"):
        templates.render_template(dconn, "alert", "sms", {"a": "1", "z": "2"})
    with pytest.raises(ValidationError, match="missing variables: b"):
        templates.render_template(dconn, "alert", "sms", {"a": "1"})


@pytest.mark.parametrize(
    ("length", "segments"), [(1, 1), (160, 1), (161, 2), (306, 2), (307, 3), (459, 3), (460, 4)]
)
def test_sms_segment_boundaries(dconn: sqlite3.Connection, length: int, segments: int) -> None:
    _sms(dconn, body="x" * length)
    out = templates.render_template(dconn, "alert", "sms", {})
    assert out["characters"] == length and out["segments"] == segments


def test_literal_braces_render(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body='{{"chamber": "{chamber}"}}')
    out = templates.render_template(dconn, "alert", "sms", {"chamber": "FZ-1"})
    assert out["body"] == '{"chamber": "FZ-1"}'


def test_render_named_version(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="v1 {chamber}")
    templates.revise_template(dconn, "alert", "sms", body="v2 {chamber}")
    old = templates.render_template(dconn, "alert", "sms", {"chamber": "A"}, version=1)
    assert old["body"] == "v1 A" and old["version"] == 1
    for bad in (0, -1, True, 1.5, "1"):
        with pytest.raises(ValidationError, match="version"):
            templates.render_template(
                dconn,
                "alert",
                "sms",
                {"chamber": "A"},
                version=bad,  # type: ignore[arg-type]
            )
    with pytest.raises(NotFoundError, match="version"):
        templates.render_template(dconn, "alert", "sms", {"chamber": "A"}, version=99)


def test_preview_missing_order(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="{b} {a} {c}")
    out = templates.preview_template(dconn, "alert", "sms", {"a": "1"})
    assert out["missing"] == ["b", "c"]
    assert out["body"] == "<b> 1 <c>"


# --- versioning / rollback boundaries ---


def test_revise_subject_only_and_body_only(dconn: sqlite3.Connection) -> None:
    templates.create_template(dconn, "mail", "email", subject="One {a}", body="Body {a}")
    r = templates.revise_template(dconn, "mail", "email", subject="Two {a}")
    assert r["version"] == 2 and r["body"] == "Body {a}"
    r = templates.revise_template(dconn, "mail", "email", body="Other {a}")
    assert r["version"] == 3 and r["subject"] == "Two {a}"


def test_revise_noop_writes_no_audit(dconn: sqlite3.Connection) -> None:
    _sms(dconn)
    before = dconn.execute("SELECT COUNT(*) c FROM audit_log").fetchone()["c"]
    out = templates.revise_template(dconn, "alert", "sms", body="Warm {chamber}")
    assert out["changed"] == [] and out["version"] == 1
    assert dconn.execute("SELECT COUNT(*) c FROM audit_log").fetchone()["c"] == before


def test_rollback_chain_and_renumbering(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="one")
    for word in ("two", "three", "four"):
        templates.revise_template(dconn, "alert", "sms", body=word)
    assert templates.rollback_template(dconn, "alert", "sms", version=2)["current_version"] == 2
    assert templates.rollback_template(dconn, "alert", "sms", version=4)["current_version"] == 4
    assert templates.revise_template(dconn, "alert", "sms", body="five")["version"] == 5
    versions = templates.list_versions(dconn, "alert", "sms")
    assert [v["body"] for v in versions] == ["one", "two", "three", "four", "five"]


def test_rollback_archived_refused(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="one")
    templates.revise_template(dconn, "alert", "sms", body="two")
    templates.archive_template(dconn, "alert", "sms")
    with pytest.raises(StateError, match="archived"):
        templates.rollback_template(dconn, "alert", "sms", version=1)
    templates.reactivate_template(dconn, "alert", "sms")
    assert templates.rollback_template(dconn, "alert", "sms", version=1)["rolled_back"] is True


def test_versions_pagination(dconn: sqlite3.Connection) -> None:
    _sms(dconn, body="w0")
    for i in range(1, 7):
        templates.revise_template(dconn, "alert", "sms", body=f"w{i}")
    page = templates.list_versions(dconn, "alert", "sms", limit=3, offset=3)
    assert [v["version"] for v in page] == [4, 5, 6]
    assert templates.list_versions(dconn, "alert", "sms", limit=3, offset=7) == []
    for limit, offset in ((0, 0), (-1, 0), (1, -1), (True, 0)):
        with pytest.raises(ValidationError):
            templates.list_versions(dconn, "alert", "sms", limit=limit, offset=offset)


def test_list_templates_pagination_and_filters(dconn: sqlite3.Connection) -> None:
    for i in range(5):
        _sms(dconn, key=f"t{i}")
    assert [t["key"] for t in templates.list_templates(dconn, limit=2, offset=4)] == ["t4"]
    assert templates.list_templates(dconn, channel=" EMAIL ") == []
    with pytest.raises(ValidationError, match="channel"):
        templates.list_templates(dconn, channel="fax")


def test_seeded_revise_rollback_model(dconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    _sms(dconn, body="w0")
    bodies, current = ["w0"], 1
    for step in range(40):
        if rng.random() < 0.6:
            word = f"w{len(bodies)}-{step}"
            out = templates.revise_template(dconn, "alert", "sms", body=word)
            bodies.append(word)
            current = len(bodies)
            assert out["version"] == current
        else:
            target = rng.randint(1, len(bodies))
            out = templates.rollback_template(dconn, "alert", "sms", version=target)
            assert out["rolled_back"] is (target != current)
            current = target
        shown = templates.get_template(dconn, "alert", "sms")
        assert shown["current_version"] == current
        assert shown["body"] == bodies[current - 1]
    assert [v["body"] for v in templates.list_versions(dconn, "alert", "sms")] == bodies


# --- job creation boundaries ---


def test_interval_exact_bounds(dconn: sqlite3.Connection) -> None:
    assert _job(dconn, interval_minutes=1, start_at=None)["next_run_at"] == "2026-12-26T00:01:00Z"
    jobs.create_job(dconn, "yearly", command_label="x", interval_minutes=525600, at=T0)
    assert jobs.get_job(dconn, "yearly")["next_run_at"] == "2027-12-26T00:00:00Z"
    for bad in (0, -1, 525601, 1.5, "60", None):
        with pytest.raises(ValidationError, match="interval_minutes"):
            jobs.create_job(
                dconn,
                "bad",
                command_label="x",
                interval_minutes=bad,
                at=T0,  # type: ignore[arg-type]
            )


def test_name_and_label_bounds(dconn: sqlite3.Connection) -> None:
    made = jobs.create_job(dconn, "n" * 120, command_label="l" * 200, interval_minutes=60, at=T0)
    assert len(made["name"]) == 120
    with pytest.raises(ValidationError, match="name"):
        jobs.create_job(dconn, "n" * 121, command_label="x", interval_minutes=60, at=T0)
    with pytest.raises(ValidationError, match="command_label"):
        jobs.create_job(dconn, "ok", command_label="l" * 201, interval_minutes=60, at=T0)
    with pytest.raises(ValidationError, match="description"):
        jobs.create_job(
            dconn, "ok", command_label="x", interval_minutes=60, description="d" * 501, at=T0
        )


def test_start_at_past_and_offset(dconn: sqlite3.Connection) -> None:
    past = _job(dconn, start_at="2026-12-25T00:00:00Z")
    assert past["next_run_at"] == "2026-12-25T00:00:00Z"
    assert [j["name"] for j in jobs.due_jobs(dconn, at=T0)] == ["hourly check"]
    offset = jobs.create_job(
        dconn,
        "offset",
        command_label="x",
        interval_minutes=60,
        start_at="2026-12-26T03:00:00+02:00",
        at=T0,
    )
    assert offset["next_run_at"] == "2026-12-26T01:00:00Z"
    with pytest.raises(ValidationError):
        jobs.create_job(
            dconn,
            "naive",
            command_label="x",
            interval_minutes=60,
            start_at="2026-12-26T01:00:00",
            at=T0,
        )


def test_due_order_tiebreak_and_limit(dconn: sqlite3.Connection) -> None:
    for name in ("bravo", "alpha", "charlie"):
        jobs.create_job(
            dconn,
            name,
            command_label="x",
            interval_minutes=60,
            start_at="2026-12-26T01:00:00Z",
            at=T0,
        )
    due = jobs.due_jobs(dconn, at="2026-12-26T01:00:00Z")
    assert [j["name"] for j in due] == ["alpha", "bravo", "charlie"]
    assert [j["name"] for j in jobs.due_jobs(dconn, at="2026-12-26T01:00:00Z", limit=2)] == [
        "alpha",
        "bravo",
    ]
    with pytest.raises(ValidationError):
        jobs.due_jobs(dconn, at=T0, limit=0)


def test_missed_intervals_exact(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    for at, missed in (
        ("2026-12-26T01:59:59Z", 0),
        ("2026-12-26T02:00:00Z", 1),
        ("2026-12-26T04:00:00Z", 3),
    ):
        assert jobs.due_jobs(dconn, at=at)[0]["missed_intervals"] == missed


# --- mark-run boundaries ---


def test_mark_exactly_at_due_and_one_second_early(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    with pytest.raises(StateError, match="not due"):
        jobs.mark_run(dconn, "hourly check", finished_at="2026-12-26T00:59:59Z")
    run = jobs.mark_run(dconn, "hourly check", finished_at="2026-12-26T01:00:00Z")
    assert run["next_run_at"] == "2026-12-26T02:00:00Z"


def test_mark_finish_exactly_on_next_moment(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    run = jobs.mark_run(dconn, "hourly check", finished_at="2026-12-26T03:00:00Z")
    assert run["next_run_at"] == "2026-12-26T04:00:00Z"  # strictly after finish


def test_duration_exact_bounds(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    run = jobs.mark_run(
        dconn, "hourly check", started_at="2026-12-26T01:00:00Z", duration_seconds=0
    )
    assert run["duration_seconds"] == 0
    week = 7 * 24 * 3600
    run = jobs.mark_run(
        dconn, "hourly check", started_at="2026-12-26T02:00:00Z", duration_seconds=week
    )
    assert run["duration_seconds"] == week
    with pytest.raises(ValidationError, match="duration_seconds"):
        jobs.mark_run(
            dconn,
            "hourly check",
            started_at="2027-01-03T00:00:00Z",
            duration_seconds=week + 1,
        )
    with pytest.raises(ValidationError, match="duration_seconds"):
        jobs.mark_run(dconn, "hourly check", duration_seconds=-1, manual=True)


def test_run_window_derivations(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    run = jobs.mark_run(
        dconn, "hourly check", finished_at="2026-12-26T01:10:00Z", duration_seconds=600
    )
    assert run["started_at"] == "2026-12-26T01:00:00Z"
    run = jobs.mark_run(dconn, "hourly check", at="2026-12-26T02:00:00Z")
    assert run["started_at"] == run["finished_at"] == "2026-12-26T02:00:00Z"
    run = jobs.mark_run(dconn, "hourly check", duration_seconds=300, at="2026-12-26T03:05:00Z")
    assert run["started_at"] == "2026-12-26T03:00:00Z"


def test_manual_run_at_or_after_due_keeps_phase(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    run = jobs.mark_run(dconn, "hourly check", finished_at="2026-12-26T01:20:00Z", manual=True)
    assert run["next_run_at"] == "2026-12-26T02:00:00Z"


def test_note_bound_and_status_case(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    run = jobs.mark_run(
        dconn,
        "hourly check",
        status=" Failure ",
        note="n" * 500,
        finished_at="2026-12-26T01:00:00Z",
    )
    assert run["status"] == "failure"
    with pytest.raises(ValidationError, match="note"):
        jobs.mark_run(dconn, "hourly check", note="n" * 501, finished_at="2026-12-26T02:00:00Z")


def test_counters_across_streaks(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    outcomes = ["failure", "failure", "success", "failure", "success", "success"]
    for i, status in enumerate(outcomes):
        jobs.mark_run(
            dconn,
            "hourly check",
            status=status,
            finished_at=f"2026-12-26T0{1 + i}:00:00Z",
        )
    job = jobs.get_job(dconn, "hourly check")
    assert job["total_runs"] == 6 and job["total_failures"] == 3
    assert job["consecutive_failures"] == 0 and job["last_status"] == "success"
    assert len(jobs.list_runs(dconn, status="failure")) == 3


def test_enable_before_due_keeps_moment(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    jobs.disable_job(dconn, "hourly check", at="2026-12-26T00:30:00Z")
    enabled = jobs.enable_job(dconn, "hourly check", at="2026-12-26T00:45:00Z")
    assert enabled["next_run_at"] == "2026-12-26T01:00:00Z"


def test_enable_exactly_at_due_skips(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    jobs.disable_job(dconn, "hourly check", at="2026-12-26T00:30:00Z")
    enabled = jobs.enable_job(dconn, "hourly check", at="2026-12-26T01:00:00Z")
    assert enabled["next_run_at"] == "2026-12-26T02:00:00Z"


def test_update_interval_never_run_rephases_from_now(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    out = jobs.update_job(dconn, "hourly check", interval_minutes=30, at="2026-12-26T00:10:00Z")
    assert out["next_run_at"] == "2026-12-26T00:40:00Z"
    assert out["changed"] == ["interval_minutes"]


def test_update_noop_and_multi_field(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    assert jobs.update_job(dconn, "hourly check")["changed"] == []
    out = jobs.update_job(dconn, "hourly check", command_label="new", description="d", at=T0)
    assert out["changed"] == ["command_label", "description"]
    assert out["next_run_at"] == "2026-12-26T01:00:00Z"


def test_list_runs_pagination_tiling(dconn: sqlite3.Connection) -> None:
    _job(dconn)
    for i in range(7):
        jobs.mark_run(dconn, "hourly check", finished_at=f"2026-12-26T0{1 + i}:00:00Z")
    seen: list[int] = []
    for offset in (0, 3, 6):
        seen += [r["id"] for r in jobs.list_runs(dconn, limit=3, offset=offset)]
    assert seen == sorted(seen, reverse=True) and len(set(seen)) == 7
    assert jobs.list_runs(dconn, name="ghost") == []


def test_seeded_catchup_model(dconn: sqlite3.Connection) -> None:
    rng = random.Random(987654)
    interval = timedelta(minutes=90)
    _job(dconn, interval_minutes=90)
    scheduled = datetime(2026, 12, 26, 1, tzinfo=UTC)
    failures = total = streak = 0
    for _ in range(30):
        late = timedelta(seconds=rng.randint(0, 5 * 3600))
        finished = scheduled + late
        status = rng.choice(["success", "failure"])
        run = jobs.mark_run(
            dconn,
            "hourly check",
            status=status,
            finished_at=finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        expected = scheduled
        while expected <= finished:
            expected += interval
        assert run["next_run_at"] == expected.strftime("%Y-%m-%dT%H:%M:%SZ")
        total += 1
        failures += status == "failure"
        streak = streak + 1 if status == "failure" else 0
        assert run["consecutive_failures"] == streak
        scheduled = expected
    job = jobs.get_job(dconn, "hourly check")
    assert job["total_runs"] == total and job["total_failures"] == failures
    assert jobs.due_jobs(dconn, at=job["next_run_at"])[0]["overdue_seconds"] == 0
