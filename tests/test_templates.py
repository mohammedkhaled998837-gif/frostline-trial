"""Service tests for notification message templates."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import templates
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.templates_schema import apply_templates_schema


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_templates_schema(conn)
    yield conn


def _alert(conn: sqlite3.Connection) -> dict:
    return templates.create_template(
        conn,
        "Excursion-Alert",
        "email",
        subject="Chamber {chamber} is warm",
        body="Chamber {chamber} is at {temperature} C, above its {limit} C limit.",
        description="Sent when a chamber leaves its band",
        actor="ops",
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("message_template_versions", "message_templates"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="message template tables are missing"):
        templates.create_template(conn, "alert", "sms", body="Warm")
    apply_templates_schema(conn)
    apply_templates_schema(conn)  # second apply is a no-op
    assert templates.create_template(conn, "alert", "sms", body="Warm")["version"] == 1


def test_create_canonicalises_and_audits(tconn: sqlite3.Connection) -> None:
    created = _alert(tconn)
    assert created["key"] == "excursion-alert"
    assert created["channel"] == "email"
    assert created["status"] == "active"
    assert created["version"] == 1 and created["current_version"] == 1
    assert created["placeholders"] == ["chamber", "temperature", "limit"]
    assert created["created_by"] == "ops"
    shown = templates.get_template(tconn, "EXCURSION-ALERT", "EMAIL")
    assert shown["versions"] == [
        {
            "version": 1,
            "note": "",
            "is_current": True,
            "created_at": created["created_at"],
            "created_by": "ops",
        }
    ]
    audit = tconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'message_template'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("template.created", "excursion-alert/email")
    ]


def test_create_validation(tconn: sqlite3.Connection) -> None:
    for bad_key in ("", "1st-alert", "has space", "-leading", "x" * 81):
        with pytest.raises(ValidationError, match="template key must"):
            templates.create_template(tconn, bad_key, "sms", body="Warm")
    with pytest.raises(ValidationError, match="channel must be one of"):
        templates.create_template(tconn, "alert", "fax", body="Warm")
    with pytest.raises(ValidationError, match="email templates need a subject"):
        templates.create_template(tconn, "alert", "email", body="Warm")
    with pytest.raises(ValidationError, match="sms templates have no subject"):
        templates.create_template(tconn, "alert", "sms", subject="Warm", body="Warm")
    with pytest.raises(ValidationError, match="body must not be empty"):
        templates.create_template(tconn, "alert", "sms", body="  ")
    with pytest.raises(ValidationError, match="at most 1600 characters"):
        templates.create_template(tconn, "alert", "sms", body="x" * 1601)
    _alert(tconn)
    with pytest.raises(ConflictError, match="already exists"):
        templates.create_template(tconn, "excursion-alert", "email", subject="Warm", body="Warm")
    # The same key on another channel is a different template.
    sms = templates.create_template(tconn, "excursion-alert", "sms", body="Warm {chamber}")
    assert sms["channel"] == "sms"


def test_placeholder_grammar_is_strict(tconn: sqlite3.Connection) -> None:
    assert templates.extract_placeholders("Hi {name}, {{literal}} {name} {order_id}") == [
        "name",
        "order_id",
    ]
    for bad in ("Hi {Name}", "Hi {}", "Hi {name:>10}", "Hi {name", "Hi name}", "Hi {9lives}"):
        with pytest.raises(ValidationError, match=r"placeholder|stray|unclosed"):
            templates.extract_placeholders(bad)
    with pytest.raises(ValidationError, match="not a valid name"):
        templates.create_template(tconn, "alert", "sms", body="Hi {customer.name}")


def test_render_is_strict_both_ways(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    rendered = templates.render_template(
        tconn,
        "excursion-alert",
        "email",
        {"chamber": "FZ-01", "temperature": -8.5, "limit": -18},
    )
    assert rendered["subject"] == "Chamber FZ-01 is warm"
    assert rendered["body"] == "Chamber FZ-01 is at -8.5 C, above its -18 C limit."
    assert rendered["version"] == 1
    with pytest.raises(ValidationError, match="missing variables: temperature, limit"):
        templates.render_template(tconn, "excursion-alert", "email", {"chamber": "FZ-01"})
    with pytest.raises(ValidationError, match="no placeholder for: warehouse"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01", "temperature": -8.5, "limit": -18, "warehouse": "North"},
        )
    with pytest.raises(ValidationError, match="must be text or a number"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": None, "temperature": -8.5, "limit": -18},  # type: ignore[dict-item]
        )
    with pytest.raises(NotFoundError, match="message template"):
        templates.render_template(tconn, "missing", "email", {})


def test_preview_marks_missing_and_counts_sms(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    preview = templates.preview_template(tconn, "excursion-alert", "email", {"chamber": "FZ-01"})
    assert preview["missing"] == ["temperature", "limit"]
    assert preview["body"] == "Chamber FZ-01 is at <temperature> C, above its <limit> C limit."
    with pytest.raises(ValidationError, match="no placeholder for"):
        templates.preview_template(tconn, "excursion-alert", "email", {"nope": "x"})
    templates.create_template(tconn, "excursion-alert", "sms", body="Warm {chamber} " + "x" * 200)
    sms = templates.preview_template(tconn, "excursion-alert", "sms", {"chamber": "FZ-01"})
    assert sms["characters"] == len(sms["body"]) > 160
    assert sms["segments"] == 2


def test_revise_versions_and_rollback(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    revised = templates.revise_template(
        tconn,
        "excursion-alert",
        "email",
        body="Chamber {chamber} is at {temperature} C. Call {on_call}.",
        note="Add the on-call name",
        actor="ops",
    )
    assert revised["version"] == 2 and revised["current_version"] == 2
    assert revised["changed"] == ["wording"]
    assert revised["placeholders"] == ["chamber", "temperature", "on_call"]
    # The old wording is still there, exactly as it was.
    old = templates.get_template(tconn, "excursion-alert", "email", version=1)
    assert old["is_current"] is False
    assert "above its {limit}" in old["body"]
    # Revising to the same wording saves nothing.
    again = templates.revise_template(
        tconn, "excursion-alert", "email", body=revised["body"], subject=revised["subject"]
    )
    assert again["changed"] == [] and again["version"] == 2
    # A description-only change needs no new version.
    described = templates.revise_template(
        tconn, "excursion-alert", "email", description="Escalation alert"
    )
    assert described["changed"] == ["description"] and described["version"] == 2
    # Rollback points at version 1; rendering follows the pointer.
    rolled = templates.rollback_template(tconn, "excursion-alert", "email", version=1)
    assert rolled["rolled_back"] is True and rolled["current_version"] == 1
    rendered = templates.render_template(
        tconn,
        "excursion-alert",
        "email",
        {"chamber": "FZ-01", "temperature": -8.5, "limit": -18},
    )
    assert rendered["version"] == 1
    assert (
        templates.rollback_template(tconn, "excursion-alert", "email", version=1)["rolled_back"]
        is False
    )
    # The next revision numbers past every version ever saved.
    third = templates.revise_template(
        tconn, "excursion-alert", "email", body="Chamber {chamber} is warm again."
    )
    assert third["version"] == 3
    versions = templates.list_versions(tconn, "excursion-alert", "email")
    assert [(entry["version"], entry["is_current"]) for entry in versions] == [
        (1, False),
        (2, False),
        (3, True),
    ]
    with pytest.raises(NotFoundError, match="message template version"):
        templates.rollback_template(tconn, "excursion-alert", "email", version=99)
    actions = [
        entry["action"]
        for entry in tconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'message_template' ORDER BY id"
        ).fetchall()
    ]
    assert actions == [
        "template.created",
        "template.revised",
        "template.updated",
        "template.rolled_back",
        "template.revised",
    ]


def test_archive_refuses_render_but_allows_preview(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    archived = templates.archive_template(tconn, "excursion-alert", "email", actor="ops")
    assert archived["status"] == "archived" and archived["changed"] is True
    assert templates.archive_template(tconn, "excursion-alert", "email")["changed"] is False
    with pytest.raises(StateError, match="archived and does not render"):
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01", "temperature": -8.5, "limit": -18},
        )
    preview = templates.preview_template(tconn, "excursion-alert", "email")
    assert preview["status"] == "archived"
    with pytest.raises(StateError, match="reactivate it first"):
        templates.revise_template(tconn, "excursion-alert", "email", body="New wording")
    back = templates.reactivate_template(tconn, "excursion-alert", "email")
    assert back["status"] == "active" and back["changed"] is True
    assert (
        templates.render_template(
            tconn,
            "excursion-alert",
            "email",
            {"chamber": "FZ-01", "temperature": -8.5, "limit": -18},
        )["subject"]
        == "Chamber FZ-01 is warm"
    )


def test_list_filters(tconn: sqlite3.Connection) -> None:
    _alert(tconn)
    templates.create_template(tconn, "excursion-alert", "sms", body="Warm {chamber}")
    templates.create_template(
        tconn,
        "delivery-note",
        "webhook",
        subject="delivery.ready",
        body='{{"order": "{order}"}}',
    )
    rendered = templates.render_template(tconn, "delivery-note", "webhook", {"order": "ORD-1"})
    assert rendered["body"] == '{"order": "ORD-1"}'
    templates.archive_template(tconn, "delivery-note", "webhook")
    listed = templates.list_templates(tconn)
    assert [(entry["key"], entry["channel"]) for entry in listed] == [
        ("delivery-note", "webhook"),
        ("excursion-alert", "email"),
        ("excursion-alert", "sms"),
    ]
    assert [entry["channel"] for entry in templates.list_templates(tconn, channel="sms")] == ["sms"]
    archived = templates.list_templates(tconn, status="archived")
    assert [entry["key"] for entry in archived] == ["delivery-note"]
    with pytest.raises(ValidationError, match="status must be one of"):
        templates.list_templates(tconn, status="deleted")
