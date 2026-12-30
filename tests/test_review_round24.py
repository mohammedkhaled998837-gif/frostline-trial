"""Adversarial review round 24: saved searches/views.

Angles: update semantics, identity shadowing, hostile text,
corrupt stored rows, CLI flag conflicts. Defect tests were
written failing-first; guards pin behaviour that was already sound.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import views
from frostline.errors import DatabaseError, ValidationError
from frostline.views_schema import apply_views_schema

KELVIN = "\u212a"  # lowercases to ASCII "k"
BIDI = "\u202e"  # right-to-left override
ZERO_WIDTH = "\u200b"
SURROGATE = "\ud800"


@pytest.fixture()
def vconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_views_schema(conn)
    yield conn


def _expiring(conn: sqlite3.Connection) -> dict:
    return views.create_view(
        conn,
        "Expiring soon",
        "lots",
        filter_value={"status": "available", "days": 7},
        owner="sam.reed",
        make_default=True,
        actor="ops",
    )


def test_update_without_filter_keeps_the_filter(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    renamed = views.update_view(
        vconn, "Expiring soon", "lots", owner="sam.reed", new_name="Expiring in a week"
    )
    assert renamed["changed"] == ["name"]
    assert renamed["filter"] == {"days": 7, "status": "available"}
    shared = views.update_view(vconn, "Expiring in a week", "lots", owner="sam.reed", shared=True)
    assert shared["changed"] == ["shared"]
    assert shared["filter"] == {"days": 7, "status": "available"}
    noop = views.update_view(vconn, "Expiring in a week", "lots", owner="sam.reed")
    assert noop["changed"] == []
    assert noop["filter"] == {"days": 7, "status": "available"}
    # An explicit empty filter still clears it.
    cleared = views.update_view(
        vconn, "Expiring in a week", "lots", owner="sam.reed", filter_value={}
    )
    assert cleared["changed"] == ["filter"]
    assert cleared["filter"] == {}


def test_filter_key_trailing_newline_refused(vconn: sqlite3.Connection) -> None:
    for bad in ({"status\n": "open"}, '{"status\\n": "open"}', {"status\r": "open"}):
        with pytest.raises(ValidationError, match="filter keys"):
            views.create_view(vconn, "Bad", "lots", filter_value=bad)
    assert views.list_views(vconn) == []


def test_folding_lookalike_name_and_owner_refused(vconn: sqlite3.Connection) -> None:
    views.create_view(vconn, "Kevin lots", "lots", owner="kevin")
    with pytest.raises(ValidationError, match="lookalike"):
        views.create_view(vconn, f"{KELVIN}evin lots", "lots", owner="kevin")
    with pytest.raises(ValidationError, match="lookalike"):
        views.create_view(vconn, "Other", "lots", owner=f"{KELVIN}evin")
    with pytest.raises(ValidationError, match="lookalike"):
        views.create_view(vconn, "Other", "lots", actor=f"{KELVIN}evin")
    assert [entry["name"] for entry in views.list_views(vconn)] == ["Kevin lots"]


def test_hostile_text_refused_typed(vconn: sqlite3.Connection) -> None:
    attempts = [
        lambda: views.create_view(vconn, f"Bad{BIDI}name", "lots"),
        lambda: views.create_view(vconn, f"Bad{ZERO_WIDTH}name", "lots"),
        lambda: views.create_view(vconn, f"Bad{SURROGATE}name", "lots"),
        lambda: views.create_view(vconn, "Mine", "lots", owner=f"sam{BIDI}"),
        lambda: views.create_view(vconn, "Mine", "lots", owner=f"sam{SURROGATE}"),
        lambda: views.create_view(vconn, "Mine", "lots", actor=f"sam{SURROGATE}"),
        lambda: views.create_view(vconn, "Mine", "lots", actor="sam\nreed"),
        lambda: views.create_view(vconn, "Mine", "lots", filter_value={"status": f"open{BIDI}"}),
        lambda: views.create_view(
            vconn, "Mine", "lots", filter_value={"status": [f"open{SURROGATE}"]}
        ),
        lambda: views.create_view(vconn, "Mine", "lots", filter_value='{"status": "\\ud800"}'),
        lambda: views.list_views(vconn, owner=f"sam{SURROGATE}"),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError):
            attempt()
    assert views.list_views(vconn) == []


def test_owner_slash_refused_name_slash_allowed(vconn: sqlite3.Connection) -> None:
    # The audit entity id is owner/entity/name; a slash in the owner
    # would let two different views share one audit identity.
    with pytest.raises(ValidationError, match="owner"):
        views.create_view(vconn, "Mine", "lots", owner="sam/reed")
    created = views.create_view(vconn, "Open/closed", "lots", owner="sam.reed")
    assert created["name"] == "Open/closed"


def test_corrupt_stored_rows_fail_closed(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    corruptions = [
        "entity = 'widgets'",
        "entity = 'LOTS'",
        "name = 'Expiring  soon'",
        "owner = ' sam.reed '",
        "owner = 'sam/reed'",
        'filter_json = \'{"status": "available", "days": 7}\'',
        "created_at = 'garbage'",
        "updated_at = '2020-01-01T00:00:00Z'",
        "created_by = ''",
    ]
    original = dict(
        vconn.execute("SELECT * FROM saved_views").fetchone()  # type: ignore[arg-type]
    )
    for corruption in corruptions:
        vconn.execute(f"UPDATE saved_views SET {corruption}")
        vconn.commit()
        with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
            views.list_views(vconn)
        vconn.execute(
            "UPDATE saved_views SET name = ?, entity = ?, filter_json = ?, "
            "owner = ?, created_at = ?, created_by = ?, updated_at = ?",
            (
                original["name"],
                original["entity"],
                original["filter_json"],
                original["owner"],
                original["created_at"],
                original["created_by"],
                original["updated_at"],
            ),
        )
        vconn.commit()
    assert views.list_views(vconn)[0]["name"] == "Expiring soon"


def test_update_and_set_default_refuse_corrupt_row_before_writing(
    vconn: sqlite3.Connection,
) -> None:
    _expiring(vconn)
    views.create_view(vconn, "All lots", "lots", owner="sam.reed")
    vconn.execute("UPDATE saved_views SET created_at = 'garbage' WHERE name = 'All lots'")
    vconn.commit()
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        views.update_view(vconn, "All lots", "lots", owner="sam.reed", shared=True)
    row = vconn.execute("SELECT shared FROM saved_views WHERE name = 'All lots'").fetchone()
    assert row["shared"] == 0
    # A corrupt default candidate must not clear the healthy default.
    with pytest.raises(DatabaseError, match=r"incoherent|corrupt"):
        views.set_default_view(vconn, "All lots", "lots", owner="sam.reed")
    default = views.get_default_view(vconn, "lots", owner="sam.reed")
    assert default is not None and default["name"] == "Expiring soon"


def test_cli_conflicting_flags_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = str(tmp_path / "warehouse.db")
    conn = db_module.connect(db_path)
    apply_views_schema(conn)
    conn.close()
    run_json(
        db_path,
        capsys,
        "views",
        "create",
        "Expiring soon",
        "lots",
        "--filter",
        '{"days": 7}',
        "--owner",
        "sam.reed",
    )
    for flags in (("--shared", "--private"), ("--default", "--no-default")):
        with pytest.raises(SystemExit) as excinfo:
            run_captured(
                db_path,
                capsys,
                "views",
                "update",
                "Expiring soon",
                "lots",
                "--owner",
                "sam.reed",
                *flags,
            )
        assert excinfo.value.code == 2
        assert "not allowed with" in capsys.readouterr().err
    # A rename-only CLI update keeps the stored filter.
    renamed = run_json(
        db_path,
        capsys,
        "views",
        "update",
        "Expiring soon",
        "lots",
        "--owner",
        "sam.reed",
        "--new-name",
        "Expiring in a week",
    )
    assert renamed["changed"] == ["name"]
    assert renamed["filter"] == {"days": 7}


def test_guards_already_sound(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    # Owner case variants share one default slot.
    views.create_view(vconn, "All lots", "lots", owner="SAM.REED", make_default=True)
    assert views.get_view(vconn, "Expiring soon", "lots", owner="sam.reed")["is_default"] is False
    with pytest.raises(ValidationError, match="limit"):
        views.list_views(vconn, limit=10**30)
    with pytest.raises(ValidationError, match="shared_only"):
        views.list_views(vconn, shared_only=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="filter"):
        views.create_view(vconn, "Bad", "lots", filter_value={"days": (1, 2)})  # type: ignore[dict-item]
