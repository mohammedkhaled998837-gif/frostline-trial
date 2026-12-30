"""Deep boundary tests for permits to work (round 17).

Window arithmetic at the second, half-open chamber conflicts from
every side, isolation idempotence, and report edges the service
suite does not pin.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest

from frostline import chambers, permits, permits_reports, sites
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.permits_schema import apply_permits_schema

UTC = timezone.utc

START = "2026-01-05T08:00:00Z"
END = "2026-01-05T16:00:00Z"


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_permits_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    for code in ("FZ-01", "FZ-02"):
        chambers.create_chamber(
            conn,
            code=code,
            name=f"Freezer {code}",
            kind="freezer",
            temp_min_milli=-24_000,
            temp_max_milli=-18_000,
            target_milli=-21_000,
        )
    yield conn


def draft(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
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


def ready(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    permit = draft(conn, **kwargs)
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


def active(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    permit = ready(conn, **kwargs)
    number = str(permit["number"])
    permits.issue_permit(conn, number, at=str(kwargs.get("valid_from", START)))
    permits.apply_isolation(
        conn,
        number,
        int(permit["isolation_id"]),
        isolated_by="sam",
        at=str(kwargs.get("valid_from", START)),
    )
    return permits.accept_permit(conn, number, at=str(kwargs.get("valid_from", START)))


# -- validity window ---------------------------------------------------


@pytest.mark.parametrize(
    ("valid_from", "valid_until"),
    [
        (START, "2026-01-05T08:01:00Z"),  # one minute is a real window
        (START, "2026-01-19T08:00:00Z"),  # exactly fourteen days
        ("2026-01-31T23:00:00Z", "2026-02-14T23:00:00Z"),  # 14 days over month end
        ("2024-02-28T08:00:00Z", "2024-03-13T08:00:00Z"),  # 14 days over leap day
    ],
)
def test_window_edges_accepted(
    pconn: sqlite3.Connection, valid_from: str, valid_until: str
) -> None:
    permit = draft(pconn, valid_from=valid_from, valid_until=valid_until)
    assert permit["valid_from"] == valid_from
    assert permit["valid_until"] == valid_until


@pytest.mark.parametrize(
    ("valid_from", "valid_until"),
    [
        (START, "2026-01-19T08:00:01Z"),  # fourteen days and one second
        (START, "2026-01-05T07:59:59Z"),  # ends one second before it starts
        ("2024-02-28T08:00:00Z", "2024-03-13T08:00:01Z"),  # leap span plus a second
    ],
)
def test_window_edges_refused(pconn: sqlite3.Connection, valid_from: str, valid_until: str) -> None:
    with pytest.raises(ValidationError):
        draft(pconn, valid_from=valid_from, valid_until=valid_until)


def test_extend_to_exactly_fourteen_days(pconn: sqlite3.Connection) -> None:
    permit = active(pconn)
    extended = permits.extend_validity(
        pconn,
        str(permit["number"]),
        valid_until="2026-01-19T08:00:00Z",
        reason="Long repair",
    )
    assert extended["valid_until"] == "2026-01-19T08:00:00Z"
    with pytest.raises(ValidationError, match="longer than 14 days"):
        permits.extend_validity(
            pconn,
            str(permit["number"]),
            valid_until="2026-01-19T08:00:01Z",
            reason="One second too far",
        )
    with pytest.raises(ValidationError, match="must be after current"):
        permits.extend_validity(
            pconn,
            str(permit["number"]),
            valid_until="2026-01-19T07:59:59Z",
            reason="Backwards",
        )


# -- chamber conflict geometry -----------------------------------------


@pytest.mark.parametrize(
    ("valid_from", "valid_until", "conflicts"),
    [
        ("2026-01-05T00:00:00Z", START, False),  # ends exactly as holder starts
        (END, "2026-01-06T00:00:00Z", False),  # starts exactly as holder ends
        ("2026-01-05T07:59:59Z", "2026-01-05T08:00:01Z", True),  # one second inside
        ("2026-01-05T15:59:59Z", "2026-01-05T20:00:00Z", True),  # tail overlap
        ("2026-01-05T09:00:00Z", "2026-01-05T10:00:00Z", True),  # contained
        ("2026-01-05T00:00:00Z", "2026-01-06T00:00:00Z", True),  # containing
        (START, END, True),  # identical window
    ],
)
def test_conflict_geometry(
    pconn: sqlite3.Connection, valid_from: str, valid_until: str, conflicts: bool
) -> None:
    holder = ready(pconn)
    permits.issue_permit(pconn, str(holder["number"]), at=START)
    challenger = ready(pconn, valid_from=valid_from, valid_until=valid_until)
    if conflicts:
        with pytest.raises(ConflictError, match="already covers this chamber"):
            permits.issue_permit(pconn, str(challenger["number"]), at="2026-01-05T00:00:00Z")
        assert permits.get_permit(pconn, str(challenger["number"]))["status"] == "draft"
    else:
        issued = permits.issue_permit(pconn, str(challenger["number"]), at="2026-01-05T00:00:00Z")
        assert issued["status"] == "issued"


def test_conflict_scoped_to_chamber_and_live_status(pconn: sqlite3.Connection) -> None:
    holder = active(pconn)
    # Same window, different chamber: no conflict.
    other_chamber = ready(pconn, chamber_code="FZ-02")
    assert permits.issue_permit(pconn, str(other_chamber["number"]), at=START)["status"] == (
        "issued"
    )
    # A suspended permit still holds its chamber.
    permits.suspend_permit(pconn, str(holder["number"]), reason="Alarm test", at=START)
    challenger = ready(pconn)
    with pytest.raises(ConflictError, match="already covers this chamber"):
        permits.issue_permit(pconn, str(challenger["number"]), at=START)
    # Closing the holder frees the chamber for the same window.
    permits.close_permit(
        pconn,
        str(holder["number"]),
        handback_note="Done",
        restore_isolations=True,
        at="2026-01-05T09:00:00Z",
    )
    assert permits.issue_permit(pconn, str(challenger["number"]), at=START)["status"] == "issued"


def test_cancelled_and_draft_permits_hold_nothing(pconn: sqlite3.Connection) -> None:
    cancelled = ready(pconn)
    permits.issue_permit(pconn, str(cancelled["number"]), at=START)
    permits.cancel_permit(pconn, str(cancelled["number"]), reason="Postponed")
    draft_only = ready(pconn)  # never issued, same window
    winner = ready(pconn)
    assert permits.issue_permit(pconn, str(winner["number"]), at=START)["status"] == "issued"
    assert permits.get_permit(pconn, str(draft_only["number"]))["status"] == "draft"


def test_seeded_issuing_never_double_books_a_chamber(pconn: sqlite3.Connection) -> None:
    """Random windows: whatever issues, no two live permits overlap."""
    rng = random.Random(20260105)
    base = datetime(2026, 1, 5, tzinfo=UTC)
    issued = 0
    for _ in range(40):
        start = base + timedelta(hours=rng.randrange(0, 72))
        end = start + timedelta(hours=rng.randrange(1, 13))
        permit = ready(
            pconn,
            valid_from=start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            valid_until=end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        try:
            permits.issue_permit(pconn, str(permit["number"]), at=START)
            issued += 1
        except ConflictError:
            pass
    assert issued >= 3  # the model actually booked some permits
    live = [
        p
        for p in permits.list_permits(pconn, chamber_code="FZ-01", limit=100)
        if p["status"] in ("issued", "active", "suspended")
    ]
    assert len(live) == issued
    for i, first in enumerate(live):
        for second in live[i + 1 :]:
            assert (
                first["valid_until"] <= second["valid_from"]
                or second["valid_until"]
                <= first[  # type: ignore[operator]
                    "valid_from"
                ]
            )


# -- isolation and control gates ---------------------------------------


def test_isolation_apply_and_restore_are_idempotent(pconn: sqlite3.Connection) -> None:
    permit = ready(pconn)
    number = str(permit["number"])
    isolation_id = int(permit["isolation_id"])
    permits.issue_permit(pconn, number, at=START)
    first = permits.apply_isolation(
        pconn, number, isolation_id, isolated_by="sam", at="2026-01-05T08:05:00Z"
    )
    again = permits.apply_isolation(
        pconn, number, isolation_id, isolated_by="alex", at="2026-01-05T08:10:00Z"
    )
    # The first application stands; re-applying changes nothing.
    assert again["isolations"][0]["isolated_at"] == first["isolations"][0]["isolated_at"]  # type: ignore[index]
    assert again["isolations"][0]["isolated_by"] == "sam"  # type: ignore[index]
    restored = permits.restore_isolation(
        pconn, number, isolation_id, restored_by="sam", at="2026-01-05T09:00:00Z"
    )
    restored_again = permits.restore_isolation(
        pconn, number, isolation_id, restored_by="alex", at="2026-01-05T09:05:00Z"
    )
    assert (
        restored_again["isolations"][0]["restored_at"]
        == restored["isolations"][0][  # type: ignore[index]
            "restored_at"
        ]
    )
    assert restored_again["isolations"][0]["restored_by"] == "sam"  # type: ignore[index]
    # Re-applying after restore is a fresh application, not idempotence.
    reapplied = permits.apply_isolation(
        pconn, number, isolation_id, isolated_by="alex", at="2026-01-05T09:10:00Z"
    )
    assert reapplied["isolations"][0]["isolated_by"] == "alex"  # type: ignore[index]
    assert reapplied["isolations"][0]["restored_at"] == ""  # type: ignore[index]


def test_restore_never_applied_and_backdated_restore(pconn: sqlite3.Connection) -> None:
    permit = ready(pconn)
    number = str(permit["number"])
    isolation_id = int(permit["isolation_id"])
    with pytest.raises(StateError, match="never applied"):
        permits.restore_isolation(pconn, number, isolation_id, restored_by="sam", at=START)
    permits.apply_isolation(pconn, number, isolation_id, isolated_by="sam", at=START)
    with pytest.raises(ValidationError, match="before isolated at"):
        permits.restore_isolation(
            pconn, number, isolation_id, restored_by="sam", at="2026-01-05T07:59:59Z"
        )
    # Restoring at the exact isolation moment is allowed.
    restored = permits.restore_isolation(pconn, number, isolation_id, restored_by="sam", at=START)
    assert restored["isolations"][0]["restored_at"] == START  # type: ignore[index]


def test_accept_gate_names_every_unapplied_point(pconn: sqlite3.Connection) -> None:
    permit = ready(pconn)
    number = str(permit["number"])
    permits.add_isolation(pconn, number, point="Condenser valve", method="valve_closed")
    permits.issue_permit(pconn, number, at=START)
    permits.apply_isolation(pconn, number, int(permit["isolation_id"]), isolated_by="sam", at=START)
    with pytest.raises(StateError, match="Condenser valve"):
        permits.accept_permit(pconn, number, at=START)
    # A point applied then restored before acceptance also blocks.
    second_id = int(permits.get_permit(pconn, number)["isolations"][1]["id"])  # type: ignore[index]
    permits.apply_isolation(pconn, number, second_id, isolated_by="sam", at=START)
    permits.restore_isolation(pconn, number, second_id, restored_by="sam", at=START)
    with pytest.raises(StateError, match="not applied"):
        permits.accept_permit(pconn, number, at=START)
    permits.apply_isolation(pconn, number, second_id, isolated_by="sam", at=START)
    assert permits.accept_permit(pconn, number, at=START)["status"] == "active"


def test_child_rows_are_scoped_to_their_permit(pconn: sqlite3.Connection) -> None:
    first = ready(pconn)
    second = ready(pconn, chamber_code="FZ-02")
    foreign_isolation = int(second["isolation_id"])
    with pytest.raises(NotFoundError):
        permits.apply_isolation(
            pconn, str(first["number"]), foreign_isolation, isolated_by="sam", at=START
        )
    for bad_id in (0, -1, True):
        with pytest.raises(ValidationError):
            permits.apply_isolation(
                pconn,
                str(first["number"]),
                bad_id,  # type: ignore[arg-type]
                isolated_by="sam",
                at=START,
            )


def test_children_freeze_as_the_permit_advances(pconn: sqlite3.Connection) -> None:
    permit = active(pconn)
    number = str(permit["number"])
    with pytest.raises(StateError, match="adding isolation points"):
        permits.add_isolation(pconn, number, point="Late point")
    with pytest.raises(StateError, match="adding controls"):
        permits.add_control(pconn, number, description="Late control")
    control_id = int(permit["controls"][0]["id"])  # type: ignore[index]
    with pytest.raises(StateError, match="confirming controls"):
        permits.confirm_control(pconn, number, control_id, confirmed_by="jo", at=START)
    permits.suspend_permit(pconn, number, reason="Pause", at="2026-01-05T10:00:00Z")
    with pytest.raises(StateError, match="adding isolation points"):
        permits.add_isolation(pconn, number, point="Still late")


def test_confirm_control_first_confirmation_stands(pconn: sqlite3.Connection) -> None:
    permit = draft(pconn)
    number = str(permit["number"])
    with_control = permits.add_control(pconn, number, description="Fire watch")
    control_id = int(with_control["controls"][0]["id"])  # type: ignore[index]
    first = permits.confirm_control(
        pconn, number, control_id, confirmed_by="jo", at="2026-01-05T07:00:00Z"
    )
    again = permits.confirm_control(
        pconn, number, control_id, confirmed_by="alex", at="2026-01-05T07:30:00Z"
    )
    assert again["controls"][0]["confirmed_at"] == first["controls"][0]["confirmed_at"]  # type: ignore[index]
    assert again["controls"][0]["confirmed_by"] == "jo"  # type: ignore[index]


def test_issue_at_window_end_refused_but_start_allowed(pconn: sqlite3.Connection) -> None:
    permit = ready(pconn)
    with pytest.raises(StateError, match="can no longer be issued"):
        permits.issue_permit(pconn, str(permit["number"]), at=END)
    # Issuing before the window opens is fine; acceptance waits.
    issued = permits.issue_permit(pconn, str(permit["number"]), at="2026-01-05T07:00:00Z")
    assert issued["status"] == "issued"
    permits.apply_isolation(
        pconn, str(permit["number"]), int(permit["isolation_id"]), isolated_by="sam", at=START
    )
    accepted = permits.accept_permit(pconn, str(permit["number"]), at=START)
    assert accepted["status"] == "active"


def test_resume_exactly_at_expiry_refused(pconn: sqlite3.Connection) -> None:
    permit = active(pconn)
    number = str(permit["number"])
    permits.suspend_permit(pconn, number, reason="Pause", at="2026-01-05T10:00:00Z")
    with pytest.raises(StateError, match=r"expired .* while suspended"):
        permits.resume_permit(pconn, number, at=END)
    resumed = permits.resume_permit(pconn, number, at="2026-01-05T15:59:59Z")
    assert resumed["status"] == "active"


def test_suspend_before_acceptance_refused(pconn: sqlite3.Connection) -> None:
    permit = active(pconn)
    with pytest.raises(ValidationError, match="before accepted at"):
        permits.suspend_permit(
            pconn, str(permit["number"]), reason="Backdated", at="2026-01-05T07:59:59Z"
        )
    suspended = permits.suspend_permit(pconn, str(permit["number"]), reason="Now", at=START)
    assert suspended["status"] == "suspended"


# -- board, alerts, history --------------------------------------------


def test_board_window_state_at_exact_boundaries(pconn: sqlite3.Connection) -> None:
    active(pconn)
    at_start = permits_reports.active_board(pconn, as_of=START)
    assert at_start["live_count"] == 1
    assert at_start["permits"][0]["minutes_remaining"] == 480  # type: ignore[index]
    at_end = permits_reports.active_board(pconn, as_of=END)
    assert at_end["expired_count"] == 1
    assert at_end["permits"][0]["minutes_remaining"] == 0  # type: ignore[index]
    before = permits_reports.active_board(pconn, as_of="2026-01-05T07:59:59Z")
    assert before["not_yet_valid_count"] == 1
    # Seconds truncate toward zero in both directions.
    assert before["permits"][0]["minutes_remaining"] == 480  # type: ignore[index]
    after = permits_reports.active_board(pconn, as_of="2026-01-05T16:00:59Z")
    assert after["permits"][0]["minutes_remaining"] == 0  # type: ignore[index]
    later = permits_reports.active_board(pconn, as_of="2026-01-05T16:01:01Z")
    assert later["permits"][0]["minutes_remaining"] == -1  # type: ignore[index]


def test_expiry_alerts_horizon_is_inclusive(pconn: sqlite3.Connection) -> None:
    active(pconn)
    # Expiry exactly at the horizon is included; one hour less is not.
    included = permits_reports.expiry_alerts(pconn, within_hours=4, as_of="2026-01-05T12:00:00Z")
    assert included["expiring_count"] == 1
    excluded = permits_reports.expiry_alerts(pconn, within_hours=3, as_of="2026-01-05T12:00:00Z")
    assert excluded["alerts"] == []
    # Zero horizon still surfaces already-expired permits.
    expired = permits_reports.expiry_alerts(pconn, within_hours=0, as_of=END)
    assert expired["expired_count"] == 1
    assert expired["expiring_count"] == 0
    for bad in (-1, 24 * 14 + 1, True):
        with pytest.raises(ValidationError, match="within hours"):
            permits_reports.expiry_alerts(pconn, within_hours=bad)  # type: ignore[arg-type]
    assert permits_reports.expiry_alerts(pconn, within_hours=24 * 14)["within_hours"] == 336


def test_board_scopes_by_site_and_chamber(pconn: sqlite3.Connection) -> None:
    active(pconn)
    active(pconn, chamber_code="FZ-02")
    site_only = ready(pconn, chamber_code=None, site_code="NORTH")
    permits.issue_permit(pconn, str(site_only["number"]), at=START)
    board = permits_reports.active_board(pconn, as_of=START)
    assert board["live_count"] == 3
    chamber_board = permits_reports.active_board(pconn, chamber_code="FZ-01", as_of=START)
    assert [e["chamber_code"] for e in chamber_board["permits"]] == ["FZ-01"]  # type: ignore[union-attr]
    site_board = permits_reports.active_board(pconn, site_code="NORTH", as_of=START)
    assert site_board["live_count"] == 1  # only the site-only permit names the site
    suspended = permits_reports.active_board(pconn, chamber_code="FZ-02", as_of=START)
    assert suspended["suspended_count"] == 0


def test_history_period_edges_and_average_floor(pconn: sqlite3.Connection) -> None:
    first = active(pconn)
    permits.close_permit(
        pconn,
        str(first["number"]),
        handback_note="Done",
        restore_isolations=True,
        at="2026-01-05T08:01:30Z",  # 90 seconds of accepted work
    )
    second = active(
        pconn,
        chamber_code="FZ-02",
        valid_from="2026-01-06T08:00:00Z",
        valid_until="2026-01-06T16:00:00Z",
    )
    permits.close_permit(
        pconn,
        str(second["number"]),
        handback_note="Done",
        restore_isolations=True,
        at="2026-01-06T08:02:30Z",  # 150 seconds
    )
    history = permits_reports.permit_history(
        pconn, period_start="2026-01-05", period_end="2026-01-06"
    )
    # Durations floor to whole minutes (1 and 2), average floors again.
    assert history["avg_closed_minutes"] == 1
    assert history["by_status"] == {"closed": 2}
    one_day = permits_reports.permit_history(
        pconn, period_start="2026-01-06", period_end="2026-01-06"
    )
    assert [p["number"] for p in one_day["permits"]] == [second["number"]]  # type: ignore[union-attr]
    empty = permits_reports.permit_history(
        pconn, period_start="2026-02-01", period_end="2026-02-28"
    )
    assert empty["permits"] == []
    assert empty["avg_closed_minutes"] is None
    with pytest.raises(ValidationError):
        permits_reports.permit_history(
            pconn,
            period_start="2026-01-01",
            period_end="2027-01-02",  # 367 days
        )
    leap = permits_reports.permit_history(
        pconn,
        period_start="2024-01-01",
        period_end="2024-12-31",  # 366 days, allowed
    )
    assert leap["period_end"] == "2024-12-31"
