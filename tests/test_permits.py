"""Service tests for permits to work."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chambers, permits, permits_reports, sites
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.permits_schema import apply_permits_schema

START = "2026-01-05T08:00:00Z"
END = "2026-01-05T16:00:00Z"


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_permits_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-24_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    yield conn


def draft_permit(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "permit_type": "hot_work",
        "work_description": "Weld evaporator bracket",
        "issuer": "jo",
        "acceptor": "sam",
        "valid_from": START,
        "valid_until": END,
        "chamber_code": "FZ-01",
    }
    defaults.update(kwargs)
    return permits.create_permit(conn, **defaults)  # type: ignore[arg-type]


def ready_permit(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    """A draft with hazard, confirmed control, and isolation point."""
    permit = draft_permit(conn, **kwargs)
    number = str(permit["number"])
    permits.add_hazard(conn, number, description="Sparks near packaging", risk_level="high")
    with_control = permits.add_control(conn, number, description="Fire watch posted")
    control_id = int(with_control["controls"][0]["id"])  # type: ignore[index]
    permits.confirm_control(conn, number, control_id, confirmed_by="jo", at=START)
    with_isolation = permits.add_isolation(
        conn, number, point="Evaporator fan breaker", lock_reference="L-44"
    )
    isolation_id = int(with_isolation["isolations"][0]["id"])  # type: ignore[index]
    return permits.get_permit(conn, number) | {"isolation_id": isolation_id}


def active_permit(
    conn: sqlite3.Connection, *, at: str = START, **kwargs: object
) -> dict[str, object]:
    permit = ready_permit(conn, **kwargs)
    number = str(permit["number"])
    permits.issue_permit(conn, number, at=at)
    permits.apply_isolation(
        conn,
        number,
        int(permit["isolation_id"]),
        isolated_by="sam",
        at=at,  # type: ignore[arg-type]
    )
    return permits.accept_permit(conn, number, at=at)


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    for table in (
        "permit_events",
        "permit_isolations",
        "permit_controls",
        "permit_hazards",
        "permits",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    with pytest.raises(DatabaseError, match="permit tables are missing"):
        draft_permit(conn)
    apply_permits_schema(conn)
    apply_permits_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE permit_events")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_permits_schema(conn)


def test_create_validates_people_window_and_place(pconn: sqlite3.Connection) -> None:
    permit = draft_permit(pconn)
    assert permit["number"] == "PTW-2026-0001" or str(permit["number"]).startswith("PTW-")
    assert permit["status"] == "draft"
    assert permit["chamber_code"] == "FZ-01"
    with pytest.raises(ValidationError, match="different people"):
        draft_permit(pconn, acceptor="JO")
    with pytest.raises(ValidationError, match="permit type"):
        draft_permit(pconn, permit_type="welding")
    with pytest.raises(ValidationError, match="must be after"):
        draft_permit(pconn, valid_until=START)
    with pytest.raises(ValidationError, match="longer than 14 days"):
        draft_permit(pconn, valid_until="2026-01-25T16:00:00Z")
    with pytest.raises(ValidationError, match="needs a site, a chamber"):
        draft_permit(pconn, chamber_code=None)
    with pytest.raises(NotFoundError, match="chamber"):
        draft_permit(pconn, chamber_code="FZ-99")
    with pytest.raises(ValidationError, match="valid from"):
        draft_permit(pconn, valid_from="2026-01-05 08:00")


def test_issue_gates_on_hazards_and_controls(pconn: sqlite3.Connection) -> None:
    permit = draft_permit(pconn)
    number = str(permit["number"])
    with pytest.raises(StateError, match="names no hazards"):
        permits.issue_permit(pconn, number, at=START)
    permits.add_hazard(pconn, number, description="Sparks")
    with pytest.raises(StateError, match="has no controls"):
        permits.issue_permit(pconn, number, at=START)
    with_control = permits.add_control(pconn, number, description="Fire watch")
    with pytest.raises(StateError, match="unconfirmed"):
        permits.issue_permit(pconn, number, at=START)
    control_id = int(with_control["controls"][0]["id"])  # type: ignore[index]
    permits.confirm_control(pconn, number, control_id, confirmed_by="jo", at=START)
    issued = permits.issue_permit(pconn, number, at=START)
    assert issued["status"] == "issued"
    assert issued["issued_at"] == START
    with pytest.raises(StateError, match="adding hazards"):
        permits.add_hazard(pconn, number, description="Late hazard")
    with pytest.raises(StateError, match="issuing"):
        permits.issue_permit(pconn, number, at=START)


def test_chamber_conflict_on_issue_and_adjacency(pconn: sqlite3.Connection) -> None:
    first = ready_permit(pconn)
    permits.issue_permit(pconn, str(first["number"]), at=START)
    overlapping = ready_permit(
        pconn, valid_from="2026-01-05T12:00:00Z", valid_until="2026-01-05T20:00:00Z"
    )
    with pytest.raises(ConflictError, match="already covers this chamber"):
        permits.issue_permit(pconn, str(overlapping["number"]), at=START)
    adjacent = ready_permit(
        pconn, valid_from=END, valid_until="2026-01-06T00:00:00Z", permit_type="electrical"
    )
    issued = permits.issue_permit(pconn, str(adjacent["number"]), at=START)
    assert issued["status"] == "issued"
    # A site-only permit holds no chamber, so it never conflicts.
    site_only = ready_permit(pconn, chamber_code=None, site_code="NORTH")
    assert permits.issue_permit(pconn, str(site_only["number"]), at=START)["status"] == "issued"


def test_accept_needs_isolations_window_and_acceptor(pconn: sqlite3.Connection) -> None:
    permit = ready_permit(pconn)
    number = str(permit["number"])
    permits.issue_permit(pconn, number, at=START)
    with pytest.raises(StateError, match="not applied"):
        permits.accept_permit(pconn, number, at=START)
    permits.apply_isolation(
        pconn,
        number,
        int(permit["isolation_id"]),
        isolated_by="sam",
        at=START,  # type: ignore[arg-type]
    )
    with pytest.raises(ValidationError, match="cannot accept"):
        permits.accept_permit(pconn, number, accepted_by="alex", at=START)
    with pytest.raises(StateError, match="not valid until"):
        permits.accept_permit(pconn, number, at="2026-01-05T07:00:00Z")
    with pytest.raises(StateError, match="expired"):
        permits.accept_permit(pconn, number, at=END)
    accepted = permits.accept_permit(pconn, number, at="2026-01-05T09:00:00Z")
    assert accepted["status"] == "active"
    assert accepted["accepted_at"] == "2026-01-05T09:00:00Z"


def test_suspend_resume_and_restore_rules(pconn: sqlite3.Connection) -> None:
    permit = active_permit(pconn)
    number = str(permit["number"])
    isolation_id = int(permit["isolations"][0]["id"])  # type: ignore[index]
    with pytest.raises(StateError, match="restoring isolations"):
        permits.restore_isolation(pconn, number, isolation_id, restored_by="sam", at=START)
    suspended = permits.suspend_permit(
        pconn, number, reason="Alarm test", at="2026-01-05T10:00:00Z"
    )
    assert suspended["status"] == "suspended"
    permits.restore_isolation(
        pconn, number, isolation_id, restored_by="sam", at="2026-01-05T10:30:00Z"
    )
    with pytest.raises(StateError, match="restored while suspended"):
        permits.resume_permit(pconn, number, at="2026-01-05T11:00:00Z")
    permits.apply_isolation(
        pconn, number, isolation_id, isolated_by="sam", at="2026-01-05T11:00:00Z"
    )
    resumed = permits.resume_permit(pconn, number, at="2026-01-05T11:05:00Z")
    assert resumed["status"] == "active"
    kinds = [event["kind"] for event in resumed["events"]]  # type: ignore[union-attr]
    assert kinds == ["created", "issued", "accepted", "suspended", "resumed"]


def test_close_handback_and_isolation_restoration(pconn: sqlite3.Connection) -> None:
    permit = active_permit(pconn)
    number = str(permit["number"])
    with pytest.raises(StateError, match="still applied"):
        permits.close_permit(pconn, number, handback_note="Area clear", at="2026-01-05T15:00:00Z")
    closed = permits.close_permit(
        pconn,
        number,
        handback_note="Area clear, fan running",
        restore_isolations=True,
        at="2026-01-05T15:00:00Z",
    )
    assert closed["status"] == "closed"
    assert closed["closed_by"] == "sam"
    isolation = closed["isolations"][0]  # type: ignore[index]
    assert isolation["restored_at"] == "2026-01-05T15:00:00Z"
    assert isolation["restored_by"] == "sam"
    with pytest.raises(StateError, match="closing"):
        permits.close_permit(pconn, number, handback_note="Again", at="2026-01-05T15:30:00Z")


def test_extend_rejudges_conflict_and_cap(pconn: sqlite3.Connection) -> None:
    first = active_permit(pconn)
    number = str(first["number"])
    neighbour = ready_permit(pconn, valid_from=END, valid_until="2026-01-05T20:00:00Z")
    permits.issue_permit(pconn, str(neighbour["number"]), at=START)
    with pytest.raises(ConflictError, match="already covers this chamber"):
        permits.extend_validity(pconn, number, valid_until="2026-01-05T18:00:00Z", reason="Overrun")
    with pytest.raises(ValidationError, match="must be after current"):
        permits.extend_validity(pconn, number, valid_until=END, reason="No change")
    permits.cancel_permit(pconn, str(neighbour["number"]), reason="Postponed")
    extended = permits.extend_validity(
        pconn, number, valid_until="2026-01-05T18:00:00Z", reason="Overrun"
    )
    assert extended["valid_until"] == "2026-01-05T18:00:00Z"
    with pytest.raises(ValidationError, match="longer than 14 days"):
        permits.extend_validity(
            pconn, number, valid_until="2026-01-25T18:00:00Z", reason="Too long"
        )


def test_cancel_rules(pconn: sqlite3.Connection) -> None:
    permit = ready_permit(pconn)
    number = str(permit["number"])
    permits.issue_permit(pconn, number, at=START)
    permits.apply_isolation(
        pconn,
        number,
        int(permit["isolation_id"]),
        isolated_by="sam",
        at=START,  # type: ignore[arg-type]
    )
    with pytest.raises(StateError, match="still applied"):
        permits.cancel_permit(pconn, number, reason="Work postponed")
    permits.restore_isolation(
        pconn,
        number,
        int(permit["isolation_id"]),
        restored_by="sam",
        at=START,  # type: ignore[arg-type]
    )
    cancelled = permits.cancel_permit(pconn, number, reason="Work postponed")
    assert cancelled["status"] == "cancelled"
    active = active_permit(
        pconn,
        at="2026-01-06T08:00:00Z",
        valid_from="2026-01-06T08:00:00Z",
        valid_until="2026-01-06T16:00:00Z",
    )
    with pytest.raises(StateError, match="cancelling"):
        permits.cancel_permit(pconn, str(active["number"]), reason="Too late")


def test_board_alerts_and_history(pconn: sqlite3.Connection) -> None:
    live = active_permit(pconn)
    later = ready_permit(
        pconn, valid_from="2026-01-06T08:00:00Z", valid_until="2026-01-06T16:00:00Z"
    )
    permits.issue_permit(pconn, str(later["number"]), at=START)
    board = permits_reports.active_board(pconn, as_of="2026-01-05T12:00:00Z")
    assert board["live_count"] == 1
    assert board["not_yet_valid_count"] == 1
    assert board["expired_count"] == 0
    entry = next(e for e in board["permits"] if e["number"] == live["number"])  # type: ignore[union-attr]
    assert entry["minutes_remaining"] == 240

    alerts = permits_reports.expiry_alerts(pconn, within_hours=4, as_of="2026-01-05T12:00:00Z")
    assert alerts["expiring_count"] == 1
    assert alerts["expired_count"] == 0
    overdue = permits_reports.expiry_alerts(pconn, within_hours=0, as_of="2026-01-05T17:00:00Z")
    assert overdue["expired_count"] == 1
    assert overdue["alerts"][0]["minutes_remaining"] == -60  # type: ignore[index]

    permits.close_permit(
        pconn,
        str(live["number"]),
        handback_note="Done",
        restore_isolations=True,
        at="2026-01-05T15:00:00Z",
    )
    history = permits_reports.permit_history(
        pconn, period_start="2026-01-05", period_end="2026-01-06"
    )
    assert history["by_status"] == {"closed": 1, "issued": 1}
    assert history["avg_closed_minutes"] == 420
    with pytest.raises(ValidationError, match="within hours"):
        permits_reports.expiry_alerts(pconn, within_hours=-1)


def test_list_filters(pconn: sqlite3.Connection) -> None:
    active_permit(pconn)
    draft_permit(pconn, permit_type="electrical", chamber_code=None, site_code="NORTH")
    assert len(permits.list_permits(pconn)) == 2
    assert len(permits.list_permits(pconn, status="active")) == 1
    assert len(permits.list_permits(pconn, permit_type="electrical")) == 1
    assert len(permits.list_permits(pconn, chamber_code="FZ-01")) == 1
    assert len(permits.list_permits(pconn, search="weld")) == 2
    with pytest.raises(ValidationError, match="permit status"):
        permits.list_permits(pconn, status="pending")
