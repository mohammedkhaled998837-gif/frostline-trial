"""Deep boundary tests: yard plug compatibility, dwell, reefer aging.

Round 12 unit 4. Existing suites cover the happy paths; this file
pins the edges: the full spot/vehicle compatibility matrix,
tolerance and staleness equality, and dwell/occupancy flooring.
Currency and shortfall boundaries live in the sibling
test_deep_ops4_commercial / test_deep_ops4_shortfall files.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import yard
from frostline.errors import StateError, ValidationError
from frostline.yard_reports import spot_accepts
from frostline.yard_schema import apply_yard_schema

DAY = "2026-12-20"

# -- yard: plug compatibility ---------------------------------------


@pytest.fixture()
def yconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_yard_schema(conn)
    yield conn


@pytest.mark.parametrize(
    ("spot_kind", "vehicle_kind", "accepted"),
    [
        ("trailer", "trailer", True),
        ("trailer", "reefer_trailer", True),
        ("trailer", "container", False),
        ("trailer", "reefer_container", False),
        ("container", "trailer", False),
        ("container", "reefer_trailer", False),
        ("container", "container", True),
        ("container", "reefer_container", True),
        ("reefer_plug", "trailer", False),
        ("reefer_plug", "reefer_trailer", True),
        ("reefer_plug", "container", False),
        ("reefer_plug", "reefer_container", True),
    ],
)
def test_spot_accepts_full_matrix(spot_kind: str, vehicle_kind: str, accepted: bool) -> None:
    assert spot_accepts(spot_kind, vehicle_kind) is accepted


@pytest.mark.parametrize(
    ("spot_kind", "vehicle_kind", "plugged"),
    [
        ("trailer", "trailer", False),
        ("trailer", "reefer_trailer", False),
        ("container", "container", False),
        ("container", "reefer_container", False),
        ("reefer_plug", "reefer_trailer", True),
        ("reefer_plug", "reefer_container", True),
    ],
)
def test_check_in_compatible_pairs_plugged_flag(
    yconn: sqlite3.Connection, spot_kind: str, vehicle_kind: str, plugged: bool
) -> None:
    yard.create_spot(yconn, code="SPOT-1", kind=spot_kind)
    kwargs: dict = {"plate": "VEH-1", "kind": vehicle_kind}
    if vehicle_kind.startswith("reefer"):
        kwargs["reefer_setpoint_milli"] = -18_000
    yard.create_vehicle(yconn, **kwargs)
    stay = yard.check_in(yconn, "VEH-1", "SPOT-1", at=f"{DAY}T08:00:00Z")
    assert stay["plugged"] is plugged
    assert yard.get_vehicle(yconn, "VEH-1")["plugged"] is plugged


@pytest.mark.parametrize(
    ("spot_kind", "vehicle_kind"),
    [
        ("reefer_plug", "trailer"),
        ("reefer_plug", "container"),
        ("trailer", "reefer_container"),
        ("container", "reefer_trailer"),
    ],
)
def test_check_in_incompatible_pairs_refused(
    yconn: sqlite3.Connection, spot_kind: str, vehicle_kind: str
) -> None:
    yard.create_spot(yconn, code="SPOT-1", kind=spot_kind)
    kwargs: dict = {"plate": "VEH-1", "kind": vehicle_kind}
    if vehicle_kind.startswith("reefer"):
        kwargs["reefer_setpoint_milli"] = -18_000
    yard.create_vehicle(yconn, **kwargs)
    with pytest.raises(StateError, match="does not belong"):
        yard.check_in(yconn, "VEH-1", "SPOT-1", at=f"{DAY}T08:00:00Z")
    assert yard.get_spot(yconn, "SPOT-1")["occupied"] is False


def _reefer(conn: sqlite3.Connection, *, tolerance: int = 2_000) -> None:
    yard.create_spot(conn, code="PLUG-1", kind="reefer_plug")
    yard.create_vehicle(
        conn,
        plate="RFR-1",
        kind="reefer_trailer",
        reefer_setpoint_milli=-18_000,
        tolerance_milli=tolerance,
    )
    yard.check_in(conn, "RFR-1", "PLUG-1", at=f"{DAY}T08:00:00Z")


def test_temp_tolerance_zero_only_exact_setpoint_passes(yconn: sqlite3.Connection) -> None:
    _reefer(yconn, tolerance=0)
    exact = yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T09:00:00Z")
    assert exact["excursion"] is False
    warm = yard.record_temp_check(yconn, "RFR-1", temp_milli=-17_999, at=f"{DAY}T10:00:00Z")
    assert warm["deviation_milli"] == 1
    assert warm["excursion"] is True
    cold = yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_001, at=f"{DAY}T11:00:00Z")
    assert cold["deviation_milli"] == -1
    assert cold["excursion"] is True


def test_temp_tolerance_max_boundary(yconn: sqlite3.Connection) -> None:
    yard.create_vehicle(
        yconn,
        plate="RFR-MAX",
        kind="reefer_container",
        reefer_setpoint_milli=2_000,
        tolerance_milli=20_000,
    )
    with pytest.raises(ValidationError):
        yard.create_vehicle(
            yconn,
            plate="RFR-OVER",
            kind="reefer_container",
            reefer_setpoint_milli=2_000,
            tolerance_milli=20_001,
        )
    with pytest.raises(ValidationError):
        yard.update_setpoint(yconn, "RFR-MAX", reefer_setpoint_milli=2_000, tolerance_milli=-1)


def test_temp_check_at_check_in_moment_and_before_move(yconn: sqlite3.Connection) -> None:
    _reefer(yconn)
    yard.create_spot(yconn, code="PLUG-2", kind="reefer_plug")
    at_gate = yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T08:00:00Z")
    assert at_gate["spot_code"] == "PLUG-1"
    yard.move_vehicle(yconn, "RFR-1", "PLUG-2", at=f"{DAY}T10:00:00Z")
    # A stay's clock only moves forward: a check timestamped before
    # the move would be attributed to a spot the vehicle had left.
    with pytest.raises(ValidationError, match="previous event"):
        yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T09:00:00Z")
    at_move = yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T10:00:00Z")
    assert at_move["spot_code"] == "PLUG-2"


def test_move_and_checkout_at_same_moment_as_last_event(yconn: sqlite3.Connection) -> None:
    yard.create_spot(yconn, code="YARD-1", kind="trailer")
    yard.create_spot(yconn, code="YARD-2", kind="trailer")
    yard.create_vehicle(yconn, plate="TRK-1", kind="trailer")
    yard.check_in(yconn, "TRK-1", "YARD-1", at=f"{DAY}T08:00:00Z")
    moved = yard.move_vehicle(yconn, "TRK-1", "YARD-2", at=f"{DAY}T08:00:00Z")
    assert moved["spot_code"] == "YARD-2"
    departed = yard.check_out(yconn, "TRK-1", at=f"{DAY}T08:00:00Z")
    assert departed["dwell_minutes"] == 0


# -- yard: dwell / occupancy / reefer aging --------------------------


def test_occupancy_no_plugs_bp_is_none_and_floor(yconn: sqlite3.Connection) -> None:
    empty = yard.occupancy_report(yconn)
    assert empty["plug_occupancy_bp"] is None
    assert empty["spots"] == 0
    for index in range(3):
        yard.create_spot(yconn, code=f"PLUG-{index}", kind="reefer_plug")
    yard.create_vehicle(yconn, plate="RFR-1", kind="reefer_trailer", reefer_setpoint_milli=-18_000)
    yard.check_in(yconn, "RFR-1", "PLUG-0", at=f"{DAY}T08:00:00Z")
    report = yard.occupancy_report(yconn)
    assert report["plug_occupancy_bp"] == 3_333  # 1/3 floored, never rounded up
    assert report["plugs_free"] == 2
    # A plug in maintenance leaves the active denominator.
    yard.set_spot_status(yconn, "PLUG-1", status="maintenance")
    report = yard.occupancy_report(yconn)
    assert report["plug_spots"] == 2
    assert report["plug_occupancy_bp"] == 5_000
    assert report["plugs_free"] == 1


def test_dwell_period_boundaries_avg_floor_and_empty(yconn: sqlite3.Connection) -> None:
    yard.create_spot(yconn, code="YARD-1", kind="trailer")
    yard.create_vehicle(yconn, plate="TRK-1", kind="trailer")
    yard.check_in(yconn, "TRK-1", "YARD-1", at=f"{DAY}T08:00:00Z")
    yard.check_out(yconn, "TRK-1", at=f"{DAY}T09:01:00Z")  # 61 minutes
    yard.check_in(yconn, "TRK-1", "YARD-1", at=f"{DAY}T10:00:00Z")
    yard.check_out(yconn, "TRK-1", at=f"{DAY}T11:02:00Z")  # 62 minutes
    report = yard.dwell_report(yconn, since=f"{DAY}T09:01:00Z", until=f"{DAY}T11:02:00Z")
    assert report["departed_count"] == 2  # both boundary check-outs included
    assert report["departed_total_minutes"] == 123
    assert report["departed_avg_minutes"] == 61  # floored
    assert report["departed_max_minutes"] == 62
    assert report["by_carrier"] == [
        {
            "carrier_code": "(own fleet)",
            "stays": 2,
            "total_minutes": 123,
            "max_minutes": 62,
            "avg_minutes": 61,
        }
    ]
    inside = yard.dwell_report(yconn, since=f"{DAY}T09:01:01Z", until=f"{DAY}T11:01:59Z")
    assert inside["departed_count"] == 0
    assert inside["departed_avg_minutes"] is None
    assert inside["departed_max_minutes"] is None
    with pytest.raises(ValidationError, match="before since"):
        yard.dwell_report(yconn, since=f"{DAY}T12:00:00Z", until=f"{DAY}T11:00:00Z")


def test_dwell_parked_ageing_clamps_before_check_in(yconn: sqlite3.Connection) -> None:
    yard.create_spot(yconn, code="YARD-1", kind="trailer")
    yard.create_vehicle(yconn, plate="TRK-1", kind="trailer")
    yard.check_in(yconn, "TRK-1", "YARD-1", at=f"{DAY}T08:00:00Z")
    early = yard.dwell_report(yconn, as_of=f"{DAY}T07:00:00Z")
    assert early["parked"][0]["dwell_minutes"] == 0
    exact = yard.dwell_report(yconn, as_of=f"{DAY}T08:00:00Z")
    assert exact["parked"][0]["dwell_minutes"] == 0
    later = yard.dwell_report(yconn, as_of=f"{DAY}T08:01:30Z")
    assert later["parked"][0]["dwell_minutes"] == 1  # whole minutes


def test_reefer_stale_boundary_and_never_checked(yconn: sqlite3.Connection) -> None:
    _reefer(yconn)
    yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T09:00:00Z")
    at_limit = yard.reefer_report(yconn, as_of=f"{DAY}T13:00:00Z", stale_minutes=240)
    assert at_limit["parked_reefers"][0]["minutes_since_check"] == 240
    assert at_limit["stale_count"] == 0  # exactly at the limit is not stale
    past = yard.reefer_report(yconn, as_of=f"{DAY}T13:01:00Z", stale_minutes=240)
    assert past["stale_count"] == 1
    # A reefer never checked ages from check-in, with no fake age.
    yard.create_spot(yconn, code="PLUG-2", kind="reefer_plug")
    yard.create_vehicle(yconn, plate="RFR-2", kind="reefer_trailer", reefer_setpoint_milli=-18_000)
    yard.check_in(yconn, "RFR-2", "PLUG-2", at=f"{DAY}T08:00:00Z")
    report = yard.reefer_report(yconn, as_of=f"{DAY}T12:01:00Z", stale_minutes=240)
    never = next(e for e in report["parked_reefers"] if e["plate"] == "RFR-2")
    assert never["last_checked_at"] == ""
    assert never["minutes_since_check"] is None
    assert never["stale"] is True
    with pytest.raises(ValidationError):
        yard.reefer_report(yconn, stale_minutes=-1)
    with pytest.raises(ValidationError):
        yard.reefer_report(yconn, stale_minutes=True)  # type: ignore[arg-type]


def test_reefer_excursion_bp_floor_and_period_bounds(yconn: sqlite3.Connection) -> None:
    _reefer(yconn)
    yard.record_temp_check(yconn, "RFR-1", temp_milli=-10_000, at=f"{DAY}T09:00:00Z")
    yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T10:00:00Z")
    yard.record_temp_check(yconn, "RFR-1", temp_milli=-18_000, at=f"{DAY}T11:00:00Z")
    report = yard.reefer_report(yconn, since=f"{DAY}T09:00:00Z", until=f"{DAY}T11:00:00Z")
    assert report["checks"] == 3
    assert report["excursions"] == 1
    assert report["excursion_bp"] == 3_333
    empty = yard.reefer_report(yconn, since=f"{DAY}T12:00:00Z", until=f"{DAY}T13:00:00Z")
    assert empty["checks"] == 0
    assert empty["excursion_bp"] is None


def test_yard_seeded_occupancy_invariant(yconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    spots = [f"YARD-{index}" for index in range(6)]
    plates = [f"TRK-{index}" for index in range(8)]
    for code in spots:
        yard.create_spot(yconn, code=code, kind="trailer")
    for plate in plates:
        yard.create_vehicle(yconn, plate=plate, kind="trailer")
    parked: dict[str, str] = {}
    minute = 0
    for _ in range(120):
        minute += rng.randint(1, 30)
        at = f"{DAY}T{8 + minute // 60:02d}:{minute % 60:02d}:00Z"
        if minute >= 600:
            break
        action = rng.choice(["in", "move", "out"])
        if action == "in":
            free_plates = [p for p in plates if p not in parked]
            free_spots = [s for s in spots if s not in parked.values()]
            if not free_plates or not free_spots:
                continue
            plate, spot = rng.choice(free_plates), rng.choice(free_spots)
            yard.check_in(yconn, plate, spot, at=at)
            parked[plate] = spot
        elif action == "move" and parked:
            plate = rng.choice(sorted(parked))
            free_spots = [s for s in spots if s not in parked.values()]
            if not free_spots:
                continue
            spot = rng.choice(free_spots)
            yard.move_vehicle(yconn, plate, spot, at=at)
            parked[plate] = spot
        elif action == "out" and parked:
            plate = rng.choice(sorted(parked))
            yard.check_out(yconn, plate, at=at)
            del parked[plate]
        report = yard.occupancy_report(yconn)
        assert report["occupied_spots"] == len(parked)
        assert report["free_spots"] == len(spots) - len(parked)
    stays = yard.list_stays(yconn, status="parked", limit=100)
    assert {stay["plate"]: stay["spot_code"] for stay in stays} == parked
