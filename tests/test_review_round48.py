"""Adversarial review of the bound hold operations factories (round 48).

The place/list/check wrappers are bound functions carrying a
rebuilt signature; callers must not be able to tell them from
the explicit wrappers they replaced -- same names, defaults,
keyword code parameter, and the same TypeError wording when a
call is malformed.
"""

from __future__ import annotations

import inspect
import sqlite3
import typing
from collections.abc import Iterator

import pytest

from frostline import customerhold, dock, doorhold, sitehold, sites
from frostline.doorhold_schema import apply_doorhold_schema
from frostline.errors import ValidationError
from frostline.sitehold_schema import apply_sitehold_schema
from frostline.sites_schema import apply_migration_3


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_doorhold_schema(conn)
    dock.create_door(conn, code="DOCK-1", kind="inbound")
    apply_migration_3(conn)
    apply_sitehold_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    yield conn


def _message(fn: object, *args: object, **kwargs: object) -> str:
    with pytest.raises(TypeError) as caught:
        fn(*args, **kwargs)  # type: ignore[operator]
    return str(caught.value)


def test_malformed_calls_read_like_explicit_wrappers(
    hconn: sqlite3.Connection,
) -> None:
    place = doorhold.place_hold
    assert _message(place) == (
        "place_hold() missing 3 required positional arguments: 'conn', 'door_code', and 'reason'"
    )
    assert _message(place, hconn) == (
        "place_hold() missing 2 required positional arguments: 'door_code' and 'reason'"
    )
    assert _message(place, hconn, "DOCK-1") == (
        "place_hold() missing 1 required positional argument: 'reason'"
    )
    assert _message(place, hconn, "DOCK-1", "Cracked", "extra") == (
        "place_hold() takes 3 positional arguments but 4 were given"
    )
    assert _message(place, hconn, "DOCK-1", "Cracked", door_code="DOCK-2") == (
        "place_hold() got multiple values for argument 'door_code'"
    )
    assert _message(place, hconn, bogus=1) == (
        "place_hold() got an unexpected keyword argument 'bogus'"
    )
    # Keyword-only parameters refuse positional passing by count,
    # and an unexpected keyword outranks a missing argument,
    # exactly as on an explicit def.
    assert _message(doorhold.list_holds, hconn, "DOCK-1") == (
        "list_holds() takes 1 positional argument but 2 were given"
    )
    assert _message(doorhold.list_holds, hconn, bogus=1) == (
        "list_holds() got an unexpected keyword argument 'bogus'"
    )
    assert _message(doorhold.check_door_hold, hconn) == (
        "check_door_hold() missing 1 required positional argument: 'door_code'"
    )
    assert _message(sitehold.check_site_hold) == (
        "check_site_hold() missing 2 required positional arguments: 'conn' and 'site_code'"
    )


def test_bound_surface_names_defaults_and_annotations() -> None:
    place = doorhold.place_hold
    assert place.__name__ == "place_hold"
    assert place.__qualname__ == "place_hold"
    assert "access hold" in (place.__doc__ or "")
    assert doorhold.check_door_hold.__name__ == "check_door_hold"
    assert sitehold.check_site_hold.__qualname__ == "check_site_hold"
    # Category defaults are per register, severity major everywhere.
    assert inspect.signature(place).parameters["category"].default == "safety"
    assert inspect.signature(customerhold.place_hold).parameters["category"].default == "compliance"
    assert inspect.signature(place).parameters["severity"].default == "major"
    # Annotations and keyword defaults match the signature, so
    # typing.get_type_hints sees the wrapper surface, not the
    # *args/**kwargs binder underneath.
    hints = typing.get_type_hints(place)
    assert hints["door_code"] is str
    assert hints["category"] is str
    assert "args" not in hints and "kwargs" not in hints
    assert place.__kwdefaults__ == {
        "category": "safety",
        "severity": "major",
        "note": None,
        "review_by": None,
        "actor": None,
    }
    assert doorhold.list_holds.__kwdefaults__ == {
        "door_code": None,
        "status": None,
        "category": None,
        "severity": None,
        "limit": 200,
        "offset": 0,
    }


def test_keyword_and_mixed_calls_reach_the_core(
    hconn: sqlite3.Connection,
) -> None:
    created = doorhold.place_hold(
        conn=hconn, door_code="dock-1", reason="Leveller plate cracked", actor="safety"
    )
    assert created["door_code"] == "DOCK-1"
    assert created["category"] == "safety"
    listed = doorhold.list_holds(hconn, door_code="DOCK-1", status="active")
    assert [hold["id"] for hold in listed] == [created["id"]]
    checked = doorhold.check_door_hold(hconn, door_code="DOCK-1")
    assert checked["on_hold"] is True
    # Hostile values pass through unchanged to the core judges:
    # a lookalike code and a hostile actor are validation
    # errors, never binder TypeErrors or silent rewrites.
    with pytest.raises(ValidationError):
        doorhold.place_hold(hconn, "DOCK-\u212a1", "Cracked plate")
    with pytest.raises(ValidationError):
        sitehold.place_hold(hconn, "NORTH", "Roof leak", actor="ops\u202e")


def test_registers_do_not_share_bound_state(
    hconn: sqlite3.Connection,
) -> None:
    doorhold.place_hold(hconn, "DOCK-1", "Leveller plate cracked")
    sitehold.place_hold(hconn, "NORTH", "Roof leak over chamber row")
    assert doorhold.check_door_hold(hconn, "DOCK-1")["on_hold"] is True
    assert sitehold.check_site_hold(hconn, "NORTH")["on_hold"] is True
    assert doorhold.place_hold is not sitehold.place_hold
    assert (
        inspect.signature(doorhold.place_hold).parameters["door_code"]
        is not inspect.signature(sitehold.place_hold).parameters["site_code"]
    )


def test_get_update_release_names_are_pinned() -> None:
    # Bound in holds_operations: public name and qualname both
    # spell the operation, so malformed calls read like the
    # explicit wrappers they replaced.
    assert doorhold.get_hold.__name__ == "get_hold"
    assert doorhold.update_hold.__name__ == "update_hold"
    assert doorhold.release_hold.__name__ == "release_hold"
    assert doorhold.get_hold.__qualname__ == "get_hold"
    assert doorhold.update_hold.__qualname__ == "update_hold"
    assert doorhold.release_hold.__qualname__ == "release_hold"
