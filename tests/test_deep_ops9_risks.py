"""Deep boundary tests for the risk register (round 17).

Band cut points, heat-map reconciliation, overdue edges on the due
date itself, and review-cycle rescheduling.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import risks, risks_reports, sites
from frostline.errors import StateError, ValidationError
from frostline.risks_schema import apply_risks_schema
from frostline.timeutil import today_utc
from helpers import seed_chamber

TODAY = today_utc()


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_risks_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    sites.create_site(conn, code="SOUTH", name="South depot")
    chamber_id = seed_chamber(conn, "FZ-01")
    north_id = conn.execute("SELECT id FROM sites WHERE code = 'NORTH'").fetchone()["id"]
    conn.execute("UPDATE chambers SET site_id = ? WHERE id = ?", (north_id, chamber_id))
    conn.commit()
    seed_chamber(conn, "FZ-02")
    yield conn


def register(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "category": "temperature",
        "title": "Compressor failure in FZ-01",
        "likelihood": 3,
        "impact": 5,
        "owner": "maintenance",
        "chamber_code": "FZ-01",
        "identified_by": "sam",
    }
    defaults.update(kwargs)
    return risks.create_risk(conn, **defaults)  # type: ignore[arg-type]


# -- bands and factors ---------------------------------------------------


@pytest.mark.parametrize(
    ("score", "band"),
    [
        (1, "low"),
        (4, "low"),
        (5, "medium"),
        (9, "medium"),
        (10, "high"),
        (14, "high"),
        (15, "extreme"),
        (25, "extreme"),
    ],
)
def test_score_band_cut_points(score: int, band: str) -> None:
    assert risks.score_band(score) == band


@pytest.mark.parametrize("score", [0, 26, -1, True, "15"])
def test_score_band_rejects_out_of_range(score: object) -> None:
    with pytest.raises(ValidationError, match="score"):
        risks.score_band(score)  # type: ignore[arg-type]


def test_every_factor_pair_scores_and_bands(rconn: sqlite3.Connection) -> None:
    for likelihood in range(1, 6):
        for impact in range(1, 6):
            record = register(
                rconn,
                title=f"L{likelihood} I{impact}",
                likelihood=likelihood,
                impact=impact,
                chamber_code=None,
            )
            assert record["inherent_score"] == likelihood * impact
            assert record["effective_score"] == likelihood * impact
            assert record["inherent_band"] == risks.score_band(likelihood * impact)
    report = risks_reports.heat_map(rconn)
    assert report["total"] == 25
    assert report["unassessed_count"] == 25
    # Each matrix cell holds exactly the one risk with those factors.
    for row in report["matrix"]:  # type: ignore[union-attr]
        assert row["total"] == 5
        for impact in range(1, 6):
            assert row[f"impact_{impact}"] == 1
    assert sum(report["by_band"].values()) == 25  # type: ignore[union-attr]
    # Band populations of the full 5x5 grid, counted by hand.
    assert report["by_band"] == {"low": 8, "medium": 7, "high": 4, "extreme": 6}


def test_band_filter_uses_effective_score(rconn: sqlite3.Connection) -> None:
    hot = register(rconn)  # inherent 15, extreme
    register(rconn, title="Mild", likelihood=1, impact=2, chamber_code=None)
    assert [r["number"] for r in risks.list_risks(rconn, band="extreme")] == [hot["number"]]
    # Assessment drops the effective score to 4: the band follows it.
    risks.assess_risk(rconn, str(hot["number"]), likelihood=1, impact=4)
    assert risks.list_risks(rconn, band="extreme") == []
    assert [r["number"] for r in risks.list_risks(rconn, band="low")] == [
        hot["number"],
        risks.list_risks(rconn, band="low")[1]["number"],
    ]
    assert risks.list_risks(rconn, min_score=5) == []
    assert len(risks.list_risks(rconn, min_score=4)) == 1
    with pytest.raises(ValidationError, match="band"):
        risks.list_risks(rconn, band="critical")
    with pytest.raises(ValidationError, match="minimum score"):
        risks.list_risks(rconn, min_score=26)


# -- review cycle --------------------------------------------------------


def test_review_interval_bounds_and_rescheduling(rconn: sqlite3.Connection) -> None:
    for bad in (0, 1826, True):
        with pytest.raises(ValidationError, match="review interval"):
            register(rconn, review_interval_days=bad)
    record = register(
        rconn,
        identified_on=(TODAY - timedelta(days=100)).isoformat(),
        review_interval_days=1825,
    )
    assert record["next_review_date"] == (TODAY + timedelta(days=1725)).isoformat()
    number = str(record["number"])
    # Shortening the interval reschedules from identification, not today.
    shortened = risks.set_review_interval(rconn, number, days=30)
    assert shortened["next_review_date"] == (TODAY - timedelta(days=70)).isoformat()
    # After a review, the anchor moves to the review date.
    risks.assess_risk(rconn, number, likelihood=2, impact=5)
    assert (
        risks.get_risk(rconn, number)["next_review_date"]
        == (TODAY + timedelta(days=30)).isoformat()
    )
    lengthened = risks.set_review_interval(rconn, number, days=1825)
    assert lengthened["next_review_date"] == (TODAY + timedelta(days=1825)).isoformat()


def test_review_dates_must_not_go_backwards(rconn: sqlite3.Connection) -> None:
    record = register(rconn, identified_on=(TODAY - timedelta(days=10)).isoformat())
    number = str(record["number"])
    with pytest.raises(ValidationError, match="precede the identification"):
        risks.assess_risk(
            rconn,
            number,
            likelihood=2,
            impact=5,
            reviewed_on=(TODAY - timedelta(days=11)).isoformat(),
        )
    # Assessing on the identification day itself is allowed.
    assessed = risks.assess_risk(
        rconn,
        number,
        likelihood=2,
        impact=5,
        reviewed_on=(TODAY - timedelta(days=5)).isoformat(),
    )
    assert assessed["last_reviewed_on"] == (TODAY - timedelta(days=5)).isoformat()
    with pytest.raises(ValidationError, match="precede the previous review"):
        risks.review_risk(
            rconn,
            number,
            likelihood=1,
            impact=5,
            reviewed_on=(TODAY - timedelta(days=6)).isoformat(),
        )
    with pytest.raises(ValidationError, match="future"):
        risks.review_risk(
            rconn,
            number,
            likelihood=1,
            impact=5,
            reviewed_on=(TODAY + timedelta(days=1)).isoformat(),
        )
    # A same-day second review is allowed and appends history.
    risks.review_risk(
        rconn,
        number,
        likelihood=1,
        impact=5,
        reviewed_on=(TODAY - timedelta(days=5)).isoformat(),
    )
    assert len(risks.list_reviews(rconn, number)) == 2


def test_overdue_review_due_date_edge(rconn: sqlite3.Connection) -> None:
    record = register(
        rconn,
        identified_on=(TODAY - timedelta(days=90)).isoformat(),
        review_interval_days=90,
    )
    # Due exactly today: not overdue yet.
    report = risks_reports.overdue_reviews(rconn, as_of=TODAY.isoformat())
    assert report["overdue_count"] == 0
    tomorrow = risks_reports.overdue_reviews(rconn, as_of=(TODAY + timedelta(days=1)).isoformat())
    assert tomorrow["overdue_count"] == 1
    assert tomorrow["risks"][0]["number"] == record["number"]  # type: ignore[index]
    assert tomorrow["risks"][0]["days_overdue"] == 1  # type: ignore[index]
    yesterday = risks_reports.overdue_reviews(rconn, as_of=(TODAY - timedelta(days=1)).isoformat())
    assert yesterday["overdue_count"] == 0


def test_overdue_reviews_order_and_owner_scope(rconn: sqlite3.Connection) -> None:
    mild = register(
        rconn,
        title="Mild but ancient",
        likelihood=1,
        impact=2,
        owner="qa",
        chamber_code=None,
        identified_on=(TODAY - timedelta(days=200)).isoformat(),
        review_interval_days=30,
    )
    hot = register(
        rconn,
        title="Hot and recent",
        likelihood=5,
        impact=5,
        owner="maintenance",
        identified_on=(TODAY - timedelta(days=40)).isoformat(),
        review_interval_days=30,
    )
    report = risks_reports.overdue_reviews(rconn)
    # Exposure first, even though the mild risk is far more overdue.
    assert [r["number"] for r in report["risks"]] == [hot["number"], mild["number"]]  # type: ignore[union-attr]
    assert report["risks"][0]["days_overdue"] == 10  # type: ignore[index]
    assert report["risks"][1]["days_overdue"] == 170  # type: ignore[index]
    scoped = risks_reports.overdue_reviews(rconn, owner="qa")
    assert [r["number"] for r in scoped["risks"]] == [mild["number"]]  # type: ignore[union-attr]
    # Accepted risks stay on the overdue list; closed ones leave it.
    risks.assess_risk(rconn, str(hot["number"]), likelihood=5, impact=5)
    risks.accept_risk(rconn, str(hot["number"]), accepted_by="ops", note="Carried knowingly")
    risks.set_review_interval(rconn, str(hot["number"]), days=1)
    rconn.execute(
        "UPDATE risks SET next_review_date = ? WHERE number = ?",
        ((TODAY - timedelta(days=2)).isoformat(), hot["number"]),
    )
    rconn.commit()
    report = risks_reports.overdue_reviews(rconn)
    assert hot["number"] in {r["number"] for r in report["risks"]}  # type: ignore[union-attr]
    risks.close_risk(rconn, str(hot["number"]))
    report = risks_reports.overdue_reviews(rconn)
    assert hot["number"] not in {r["number"] for r in report["risks"]}  # type: ignore[union-attr]


# -- overdue actions and top risks ---------------------------------------


def test_overdue_action_due_date_edge_and_order(rconn: sqlite3.Connection) -> None:
    hot = register(rconn, likelihood=5, impact=5)
    risks.assess_risk(rconn, str(hot["number"]), likelihood=4, impact=5)
    mild = register(rconn, title="Mild", likelihood=1, impact=3, chamber_code=None, owner="qa")
    risks.assess_risk(rconn, str(mild["number"]), likelihood=1, impact=3)
    due_today = risks.add_action(
        rconn,
        str(hot["number"]),
        description="Due today",
        owner="engineering",
        due_date=TODAY.isoformat(),
    )
    risks.add_action(
        rconn,
        str(mild["number"]),
        description="Ancient mild action",
        owner="qa",
        due_date=(TODAY - timedelta(days=60)).isoformat(),
    )
    risks.add_action(
        rconn,
        str(hot["number"]),
        description="Recent hot action",
        owner="engineering",
        due_date=(TODAY - timedelta(days=2)).isoformat(),
    )
    report = risks_reports.overdue_actions(rconn, as_of=TODAY.isoformat())
    # Due today is not overdue; the hot risk's action outranks the mild one.
    assert report["overdue_count"] == 2
    assert [a["description"] for a in report["actions"]] == [  # type: ignore[union-attr]
        "Recent hot action",
        "Ancient mild action",
    ]
    assert due_today["id"] not in {a["id"] for a in report["actions"]}  # type: ignore[union-attr]
    tomorrow = risks_reports.overdue_actions(rconn, as_of=(TODAY + timedelta(days=1)).isoformat())
    assert tomorrow["overdue_count"] == 3
    # Settled actions leave the list whatever their due date.
    risks.complete_action(rconn, int(due_today["id"]))
    settled = risks_reports.overdue_actions(rconn, as_of=(TODAY + timedelta(days=1)).isoformat())
    assert settled["overdue_count"] == 2


def test_top_risks_limit_and_tiebreak(rconn: sqlite3.Connection) -> None:
    numbers = []
    for index, (likelihood, impact) in enumerate([(5, 5), (4, 5), (4, 5), (1, 1)]):
        record = register(
            rconn,
            title=f"Risk {index}",
            likelihood=likelihood,
            impact=impact,
            chamber_code=None,
            identified_on=(TODAY - timedelta(days=index * 10)).isoformat(),
            review_interval_days=90,
        )
        numbers.append(str(record["number"]))
    top = risks_reports.top_risks(rconn, limit=3)
    # Score first; the tied pair orders by next review date (earlier first).
    assert [r["number"] for r in top["risks"]] == [numbers[0], numbers[2], numbers[1]]  # type: ignore[union-attr]
    assert len(risks_reports.top_risks(rconn, limit=100)["risks"]) == 4  # type: ignore[arg-type]
    for bad in (0, 101, True):
        with pytest.raises(ValidationError, match="limit"):
            risks_reports.top_risks(rconn, limit=bad)  # type: ignore[arg-type]


# -- heat map scope --------------------------------------------------------


def test_heat_map_scopes(rconn: sqlite3.Connection) -> None:
    register(rconn)  # FZ-01, NORTH, temperature
    register(
        rconn,
        title="South safety",
        category="safety",
        likelihood=2,
        impact=4,
        owner="safety",
        chamber_code=None,
        site_code="SOUTH",
    )
    register(
        rconn,
        title="Unscoped quality",
        category="quality",
        likelihood=1,
        impact=2,
        owner="qa",
        chamber_code=None,
    )
    assert risks_reports.heat_map(rconn)["total"] == 3
    assert risks_reports.heat_map(rconn, site_code="NORTH")["total"] == 1
    assert risks_reports.heat_map(rconn, site_code="SOUTH")["total"] == 1
    assert risks_reports.heat_map(rconn, chamber_code="FZ-01")["total"] == 1
    assert risks_reports.heat_map(rconn, chamber_code="FZ-02")["total"] == 0
    assert risks_reports.heat_map(rconn, category="safety")["total"] == 1
    empty = risks_reports.heat_map(rconn, chamber_code="FZ-02")
    assert empty["by_band"] == {"low": 0, "medium": 0, "high": 0, "extreme": 0}
    assert all(row["total"] == 0 for row in empty["matrix"])  # type: ignore[union-attr]
    with pytest.raises(ValidationError, match="include closed"):
        risks_reports.heat_map(rconn, include_closed="yes")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="category"):
        risks_reports.heat_map(rconn, category="weather")


def test_heat_map_matrix_uses_residual_after_assessment(
    rconn: sqlite3.Connection,
) -> None:
    record = register(rconn, likelihood=5, impact=5)
    risks.assess_risk(rconn, str(record["number"]), likelihood=1, impact=2)
    report = risks_reports.heat_map(rconn)
    matrix = {row["likelihood"]: row for row in report["matrix"]}  # type: ignore[union-attr]
    inherent = {row["likelihood"]: row for row in report["inherent_matrix"]}  # type: ignore[union-attr]
    assert matrix[1]["impact_2"] == 1
    assert matrix[5]["total"] == 0
    assert inherent[5]["impact_5"] == 1
    assert report["by_band"] == {"low": 1, "medium": 0, "high": 0, "extreme": 0}
    assert report["unassessed_count"] == 0


# -- workflow gates at the edges ------------------------------------------


def test_monitoring_needs_a_completed_action_not_just_settled(
    rconn: sqlite3.Connection,
) -> None:
    record = register(rconn)
    number = str(record["number"])
    risks.assess_risk(rconn, number, likelihood=2, impact=5)
    action = risks.add_action(
        rconn,
        number,
        description="Second standby",
        owner="engineering",
        due_date=(TODAY + timedelta(days=10)).isoformat(),
    )
    risks.start_treatment(rconn, number)
    risks.cancel_action(rconn, int(action["id"]), reason="Superseded")
    # Every action is settled, but none completed: nothing to monitor.
    with pytest.raises(StateError, match="no completed treatment action"):
        risks.start_monitoring(rconn, number)
    second = risks.add_action(
        rconn,
        number,
        description="Alarm upgrade",
        owner="engineering",
        due_date=(TODAY + timedelta(days=10)).isoformat(),
    )
    risks.complete_action(rconn, int(second["id"]))
    assert risks.start_monitoring(rconn, number)["status"] == "monitoring"


def test_reopen_reschedules_review_and_clears_stamps(
    rconn: sqlite3.Connection,
) -> None:
    record = register(
        rconn,
        identified_on=(TODAY - timedelta(days=300)).isoformat(),
        review_interval_days=45,
    )
    number = str(record["number"])
    risks.assess_risk(rconn, number, likelihood=1, impact=3)
    risks.accept_risk(rconn, number, accepted_by="ops", note="Carried")
    reopened = risks.reopen_risk(rconn, number, reason="New evidence")
    assert reopened["status"] == "treating"
    assert reopened["accepted_by"] == ""
    assert reopened["next_review_date"] == (TODAY + timedelta(days=45)).isoformat()
    assert risks_reports.overdue_reviews(rconn)["overdue_count"] == 0


def test_closed_risk_refuses_register_edits(rconn: sqlite3.Connection) -> None:
    record = register(rconn, likelihood=1, impact=2)
    number = str(record["number"])
    risks.assess_risk(rconn, number, likelihood=1, impact=1)
    risks.accept_risk(rconn, number, accepted_by="qa", note="Negligible")
    risks.close_risk(rconn, number)
    with pytest.raises(StateError, match="closed"):
        risks.reassign_owner(rconn, number, owner="engineering")
    with pytest.raises(StateError, match="closed"):
        risks.set_review_interval(rconn, number, days=30)
    with pytest.raises(StateError, match="closed"):
        risks.review_risk(rconn, number, likelihood=1, impact=1)
    # The register itself is unchanged by the refused edits.
    final = risks.get_risk(rconn, number)
    assert final["owner"] == "maintenance"
    assert final["review_interval_days"] == 90


def test_seeded_register_heat_map_reconciles(rconn: sqlite3.Connection) -> None:
    """Random register: every heat-map view counts the same risks."""
    rng = random.Random(20261226)
    categories = ["temperature", "safety", "quality", "equipment", "people"]
    assessed = 0
    for index in range(60):
        record = register(
            rconn,
            title=f"Seeded risk {index}",
            category=rng.choice(categories),
            likelihood=rng.randrange(1, 6),
            impact=rng.randrange(1, 6),
            chamber_code=None,
            identified_on=(TODAY - timedelta(days=rng.randrange(0, 200))).isoformat(),
            review_interval_days=rng.choice([30, 60, 90, 180]),
        )
        if rng.random() < 0.6:
            risks.assess_risk(
                rconn,
                str(record["number"]),
                likelihood=rng.randrange(1, 6),
                impact=rng.randrange(1, 6),
            )
            assessed += 1
    report = risks_reports.heat_map(rconn)
    assert report["total"] == 60
    assert report["unassessed_count"] == 60 - assessed
    assert sum(report["by_band"].values()) == 60  # type: ignore[union-attr]
    assert sum(report["by_category"].values()) == 60  # type: ignore[union-attr]
    assert sum(report["by_status"].values()) == 60  # type: ignore[union-attr]
    assert sum(row["total"] for row in report["matrix"]) == 60  # type: ignore[union-attr]
    assert sum(row["total"] for row in report["inherent_matrix"]) == 60  # type: ignore[union-attr]
    # The list view and the heat map agree on the extreme population.
    extreme = risks.list_risks(rconn, band="extreme", limit=100)
    assert len(extreme) == report["by_band"]["extreme"]  # type: ignore[index]
    overdue = risks_reports.overdue_reviews(rconn)
    manual = sum(
        1
        for risk in risks.list_risks(rconn, limit=100)
        if str(risk["next_review_date"]) < TODAY.isoformat()
    )
    assert overdue["overdue_count"] == manual
