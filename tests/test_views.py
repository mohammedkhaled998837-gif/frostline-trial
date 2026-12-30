"""Service tests for saved searches/views."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import views
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.views_schema import apply_views_schema


@pytest.fixture()
def vconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_views_schema(conn)
    yield conn


def _expiring(conn: sqlite3.Connection) -> dict:
    return views.create_view(
        conn,
        "Expiring  soon",
        "LOTS",
        filter_value={"status": "available", "days": 7, "chambers": ["FZ-01", "FZ-02"]},
        owner="sam.reed",
        make_default=True,
        actor="ops",
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS saved_views")
    conn.commit()
    with pytest.raises(DatabaseError, match="saved view tables are missing"):
        views.create_view(conn, "Mine", "lots")
    apply_views_schema(conn)
    apply_views_schema(conn)  # second apply is a no-op
    assert views.create_view(conn, "Mine", "lots")["name"] == "Mine"


def test_create_canonicalises_and_audits(vconn: sqlite3.Connection) -> None:
    created = _expiring(vconn)
    assert created["name"] == "Expiring soon"
    assert created["entity"] == "lots"
    assert created["owner"] == "sam.reed"
    assert created["shared"] is False
    assert created["is_default"] is True
    assert created["filter"] == {"chambers": ["FZ-01", "FZ-02"], "days": 7, "status": "available"}
    assert created["filter_json"] == (
        '{"chambers":["FZ-01","FZ-02"],"days":7,"status":"available"}'
    )
    assert created["created_by"] == "ops"
    shown = views.get_view(vconn, "expiring soon", "lots", owner="SAM.REED")
    assert shown["id"] == created["id"]
    audit = vconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'saved_view'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("view.created", "sam.reed/lots/Expiring soon")
    ]


def test_owner_defaults_to_actor(vconn: sqlite3.Connection) -> None:
    created = views.create_view(vconn, "Mine", "orders", actor="mona")
    assert created["owner"] == "mona"
    assert created["filter"] == {}
    assert views.get_view(vconn, "Mine", "orders", actor="mona")["id"] == created["id"]
    with pytest.raises(NotFoundError, match="orders view not found"):
        views.get_view(vconn, "Mine", "orders", actor="someone-else")


def test_name_unique_per_owner_and_entity(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    with pytest.raises(ConflictError, match="already has a lots view"):
        views.create_view(vconn, "EXPIRING SOON", "lots", owner="sam.reed")
    other_owner = views.create_view(vconn, "Expiring soon", "lots", owner="mona")
    assert other_owner["owner"] == "mona"
    other_entity = views.create_view(vconn, "Expiring soon", "orders", owner="sam.reed")
    assert other_entity["entity"] == "orders"


def test_filter_validation(vconn: sqlite3.Connection) -> None:
    bad_filters: list[object] = [
        "not json",
        '["status"]',
        '"open"',
        '{"Status": "open"}',
        '{"status": {"nested": true}}',
        '{"days": NaN}',
        '{"days": Infinity}',
        '{"days": 1, "days": 2}',
        {"days": float("inf")},
        {"status": "x" * 501},
        {"status": ["open"] * 51},
        {f"key_{index}": index for index in range(33)},
        42,
    ]
    for bad in bad_filters:
        with pytest.raises(ValidationError, match="filter"):
            views.create_view(vconn, "Bad", "lots", filter_value=bad)  # type: ignore[arg-type]
    assert views.list_views(vconn) == []
    from_text = views.create_view(
        vconn, "From text", "lots", filter_value='{"days": 3, "urgent": true, "note": null}'
    )
    assert from_text["filter"] == {"days": 3, "note": None, "urgent": True}


def test_create_validation(vconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="entity must be one of"):
        views.create_view(vconn, "Mine", "widgets")
    for bad_name in ("", "   ", "Bad\nname", "x" * 121):
        with pytest.raises(ValidationError, match="view name"):
            views.create_view(vconn, bad_name, "lots")
    with pytest.raises(ValidationError, match="shared must be true or false"):
        views.create_view(vconn, "Mine", "lots", shared=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="view owner"):
        views.create_view(vconn, "Mine", "lots", owner="  ")
    assert views.list_views(vconn) == []


def test_default_moves_and_clears(vconn: sqlite3.Connection) -> None:
    first = _expiring(vconn)
    second = views.create_view(vconn, "All lots", "lots", owner="sam.reed")
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["id"] == first["id"]  # type: ignore[index]
    moved = views.set_default_view(vconn, "All lots", "lots", owner="sam.reed")
    assert moved["changed"] == ["is_default"]
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["name"] == "All lots"  # type: ignore[index]
    assert views.get_view(vconn, "Expiring soon", "lots", owner="sam.reed")["is_default"] is False
    again = views.set_default_view(vconn, "All lots", "lots", owner="sam.reed")
    assert again["changed"] == []
    third = views.create_view(vconn, "Fresh", "lots", owner="sam.reed", make_default=True)
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["id"] == third["id"]  # type: ignore[index]
    cleared = views.update_view(vconn, "Fresh", "lots", owner="sam.reed", make_default=False)
    assert cleared["changed"] == ["is_default"]
    assert views.get_default_view(vconn, "lots", owner="sam.reed") is None
    assert second["is_default"] is False


def test_list_visibility_and_filters(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    views.create_view(vconn, "Open claims", "claims", owner="mona", shared=True)
    views.create_view(vconn, "Mona private", "lots", owner="mona")
    sam_sees = views.list_views(vconn, owner="sam.reed")
    assert [entry["name"] for entry in sam_sees] == ["Open claims", "Expiring soon"]
    mona_lots = views.list_views(vconn, entity="lots", owner="mona")
    assert [entry["name"] for entry in mona_lots] == ["Mona private"]
    shared = views.list_views(vconn, shared_only=True)
    assert [entry["name"] for entry in shared] == ["Open claims"]
    everything = views.list_views(vconn, limit=2, offset=2)
    assert len(everything) == 1
    with pytest.raises(ValidationError, match="limit"):
        views.list_views(vconn, limit=0)


def test_update_rename_filter_and_noop(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    views.create_view(vconn, "All lots", "lots", owner="sam.reed")
    noop = views.update_view(
        vconn,
        "Expiring soon",
        "lots",
        owner="sam.reed",
        filter_value='{"days":7,"status":"available","chambers":["FZ-01","FZ-02"]}',
    )
    assert noop["changed"] == []
    updated = views.update_view(
        vconn,
        "Expiring soon",
        "lots",
        owner="sam.reed",
        new_name="Expiring in 3 days",
        filter_value={"days": 3},
        shared=True,
    )
    assert updated["changed"] == ["name", "filter", "shared"]
    assert updated["filter"] == {"days": 3}
    assert updated["is_default"] is True
    with pytest.raises(ConflictError, match="already has a lots view"):
        views.update_view(
            vconn, "Expiring in 3 days", "lots", owner="sam.reed", new_name="all lots"
        )
    actions = [
        entry["action"]
        for entry in vconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'saved_view' ORDER BY id"
        ).fetchall()
    ]
    assert actions == ["view.created", "view.created", "view.updated"]


def test_delete_view(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    deleted = views.delete_view(vconn, "Expiring soon", "lots", owner="sam.reed", actor="ops")
    assert deleted["deleted"] is True
    assert views.get_default_view(vconn, "lots", owner="sam.reed") is None
    with pytest.raises(NotFoundError, match="lots view not found"):
        views.get_view(vconn, "Expiring soon", "lots", owner="sam.reed")
    recreated = views.create_view(vconn, "Expiring soon", "lots", owner="sam.reed")
    assert recreated["is_default"] is False


def test_corrupt_stored_filter_fails_closed(vconn: sqlite3.Connection) -> None:
    _expiring(vconn)
    vconn.execute("UPDATE saved_views SET filter_json = '{\"Bad Key\": 1}'")
    vconn.commit()
    with pytest.raises(DatabaseError, match="corrupt stored filter"):
        views.get_view(vconn, "Expiring soon", "lots", owner="sam.reed")
