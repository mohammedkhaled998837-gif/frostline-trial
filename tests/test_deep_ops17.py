"""Deep boundary tests for saved views: filter JSON, defaults, sharing."""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import views
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.views_schema import apply_views_schema


@pytest.fixture()
def vconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_views_schema(conn)
    yield conn


def _make(
    conn: sqlite3.Connection,
    name: str = "Mine",
    entity: str = "lots",
    **kwargs: object,
) -> dict:
    kwargs.setdefault("owner", "sam.reed")
    return views.create_view(conn, name, entity, **kwargs)  # type: ignore[arg-type]


def _audit_count(conn: sqlite3.Connection) -> int:
    return int(
        conn.execute("SELECT COUNT(*) AS n FROM audit_log WHERE entity = 'saved_view'").fetchone()[
            "n"
        ]
    )


# ---------------------------------------------------------------- names/owners


def test_name_bounds_count_after_collapse(vconn: sqlite3.Connection) -> None:
    exact = _make(vconn, "x" * 120)
    assert len(exact["name"]) == 120
    spaced = _make(vconn, "  alpha     beta  gamma  ", "orders")
    assert spaced["name"] == "alpha beta gamma"
    with pytest.raises(ValidationError, match="view name"):
        _make(vconn, "y" * 121, "claims")
    # 121 raw characters that collapse to a short name are fine.
    assert _make(vconn, "a" + " " * 120 + "b", "claims")["name"] == "a b"
    for bad in ("bad\x00name", "bad\x7fname", 42, None):
        with pytest.raises(ValidationError, match="view name"):
            _make(vconn, bad, "invoices")  # type: ignore[arg-type]


def test_owner_bounds_and_collapse(vconn: sqlite3.Connection) -> None:
    assert _make(vconn, owner="o" * 80)["owner"] == "o" * 80
    assert _make(vconn, "Two", owner="  sam   reed ")["owner"] == "sam reed"
    for bad in ("o" * 81, "bad\nowner", 7):
        with pytest.raises(ValidationError, match="view owner"):
            _make(vconn, "Three", owner=bad)  # type: ignore[arg-type]
    # Lookup collapses and ignores case the same way creation does.
    assert views.get_view(vconn, "two", "lots", owner="SAM REED")["name"] == "Two"


@pytest.mark.parametrize("entity", views.ENTITIES)
def test_every_entity_accepted_case_and_space_normalised(
    vconn: sqlite3.Connection, entity: str
) -> None:
    created = _make(vconn, entity=f" {entity.upper()} ")
    assert created["entity"] == entity


@pytest.mark.parametrize("entity", ["", "lot", "lots2", "saved_views", None, 3])
def test_unknown_entities_refused_creating_nothing(
    vconn: sqlite3.Connection, entity: object
) -> None:
    with pytest.raises(ValidationError, match="entity"):
        _make(vconn, entity=entity)  # type: ignore[arg-type]
    assert views.list_views(vconn) == []


# ---------------------------------------------------------------- filter keys


@pytest.mark.parametrize(
    "key",
    ["a", "z9", "customer_code", "a" * 64, "x1_y2_z3"],
)
def test_filter_key_shapes_accepted(vconn: sqlite3.Connection, key: str) -> None:
    created = _make(vconn, filter_value={key: 1})
    assert created["filter"] == {key: 1}


@pytest.mark.parametrize(
    "key",
    ["", "9lives", "_private", "has-hyphen", "has space", "Upper", "a" * 65, "café", "a.b"],
)
def test_filter_key_shapes_refused(vconn: sqlite3.Connection, key: str) -> None:
    with pytest.raises(ValidationError, match="filter keys"):
        _make(vconn, filter_value={key: 1})
    assert views.list_views(vconn) == []


def test_filter_key_count_bound(vconn: sqlite3.Connection) -> None:
    full = {f"key_{index}": index for index in range(32)}
    assert _make(vconn, filter_value=full)["filter"] == full
    with pytest.raises(ValidationError, match="at most 32 keys"):
        _make(vconn, "Too many", filter_value={**full, "one_more": 1})


def test_non_string_mapping_keys_refused(vconn: sqlite3.Connection) -> None:
    for bad in ({1: "x"}, {None: "x"}, {(1, 2): "x"}):
        with pytest.raises(ValidationError, match="filter keys"):
            _make(vconn, filter_value=bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------- filter values


@pytest.mark.parametrize(
    "value",
    [None, True, False, 0, -17, 10**30, 0.0, -0.5, 1e308, 5e-324, "", "open", "café ☃"],
)
def test_scalar_values_round_trip(vconn: sqlite3.Connection, value: object) -> None:
    created = _make(vconn, filter_value={"field": value})
    assert created["filter"] == {"field": value}
    assert views.get_view(vconn, "Mine", "lots", owner="sam.reed")["filter"] == {"field": value}


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        {"nested": 1},
        (1, 2),
        {1, 2},
        b"bytes",
        object(),
        "x" * 501,
        "bad\x01text",
        "bad\x7ftext",
    ],
)
def test_hostile_scalar_values_refused(vconn: sqlite3.Connection, value: object) -> None:
    with pytest.raises(ValidationError, match="filter"):
        _make(vconn, filter_value={"field": value})
    assert views.list_views(vconn) == []


def test_filter_text_bound_exact(vconn: sqlite3.Connection) -> None:
    assert _make(vconn, filter_value={"note": "x" * 500})["filter"]["note"] == "x" * 500


def test_filter_list_bound_and_mixed_scalars(vconn: sqlite3.Connection) -> None:
    full = list(range(50))
    assert _make(vconn, filter_value={"ids": full})["filter"]["ids"] == full
    mixed = [1, "two", 3.5, True, None]
    assert _make(vconn, "Mixed", filter_value={"vals": mixed})["filter"]["vals"] == mixed
    assert _make(vconn, "Empty list", filter_value={"vals": []})["filter"] == {"vals": []}
    for bad in (list(range(51)), [[1]], [{"a": 1}], [(1,)], [float("nan")], ["x" * 501]):
        with pytest.raises(ValidationError, match="filter"):
            _make(vconn, "Bad list", filter_value={"vals": bad})


def test_filter_canonical_size_bound(vconn: sqlite3.Connection) -> None:
    # Seven 500-char texts fit under 4000 canonical characters; nine do not.
    fits = {f"note_{index}": "x" * 500 for index in range(7)}
    created = _make(vconn, filter_value=fits)
    assert len(created["filter_json"]) <= 4000
    too_big = {f"note_{index}": "x" * 500 for index in range(9)}
    with pytest.raises(ValidationError, match="4000 characters"):
        _make(vconn, "Too big", filter_value=too_big)
    assert [entry["name"] for entry in views.list_views(vconn)] == ["Mine"]


# ---------------------------------------------------------------- filter JSON text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "{",
        '{"days": 7,}',
        "{'days': 7}",
        '{"days": 07}',
        '{"days": 7} trailing',
        "[]",
        "null",
        "7",
        '"open"',
        '{"days": NaN}',
        '{"days": Infinity}',
        '{"days": -Infinity}',
        '{"vals": [NaN]}',
        '{"days": 1, "days": 2}',
        '{"days": 1e999}',
        '{"note": "bad\\u0001text"}',
        '{"Bad": 1}',
    ],
)
def test_hostile_filter_json_text_refused(vconn: sqlite3.Connection, text: str) -> None:
    with pytest.raises(ValidationError, match="filter"):
        _make(vconn, filter_value=text)
    assert views.list_views(vconn) == []


def test_filter_json_text_canonicalised(vconn: sqlite3.Connection) -> None:
    created = _make(vconn, filter_value='  { "b" : 2 , "a" : [ 1 , "x" ] }  ')
    assert created["filter"] == {"a": [1, "x"], "b": 2}
    assert created["filter_json"] == '{"a":[1,"x"],"b":2}'
    # Unicode keys via escape still judge as the decoded key.
    with pytest.raises(ValidationError, match="filter keys"):
        _make(vconn, "Escaped", filter_value='{"\\u0042ad": 1}')
    # Non-ASCII values are stored unescaped in the canonical form.
    snow = _make(vconn, "Snow", filter_value='{"note": "caf\\u00e9"}')
    assert snow["filter_json"] == '{"note":"café"}'


def test_int_and_float_filters_are_distinct(vconn: sqlite3.Connection) -> None:
    as_int = _make(vconn, filter_value={"days": 7})
    as_float = _make(vconn, "Float", filter_value={"days": 7.0})
    assert as_int["filter_json"] == '{"days":7}'
    assert as_float["filter_json"] == '{"days":7.0}'


def test_empty_filter_spellings_converge(vconn: sqlite3.Connection) -> None:
    for index, spelling in enumerate((None, {}, "{}")):
        created = _make(vconn, f"Empty {index}", filter_value=spelling)
        assert created["filter"] == {}
        assert created["filter_json"] == "{}"


# ---------------------------------------------------------------- defaults


def test_default_is_scoped_per_owner_and_entity(vconn: sqlite3.Connection) -> None:
    _make(vconn, "Sam lots", make_default=True)
    _make(vconn, "Sam orders", "orders", make_default=True)
    _make(vconn, "Mona lots", owner="mona", make_default=True)
    # A new default for sam/lots leaves the other scopes untouched.
    _make(vconn, "Sam lots two", make_default=True)
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["name"] == "Sam lots two"  # type: ignore[index]
    assert views.get_default_view(vconn, "orders", owner="sam.reed")["name"] == "Sam orders"  # type: ignore[index]
    assert views.get_default_view(vconn, "lots", owner="mona")["name"] == "Mona lots"  # type: ignore[index]
    assert views.get_default_view(vconn, "claims", owner="sam.reed") is None


def test_update_make_default_moves_and_clears(vconn: sqlite3.Connection) -> None:
    _make(vconn, "First", make_default=True)
    _make(vconn, "Second")
    moved = views.update_view(vconn, "Second", "lots", owner="sam.reed", make_default=True)
    assert moved["changed"] == ["is_default"]
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["name"] == "Second"  # type: ignore[index]
    assert views.get_view(vconn, "First", "lots", owner="sam.reed")["is_default"] is False
    # Clearing a non-default is a no-op with no audit entry.
    before = _audit_count(vconn)
    noop = views.update_view(vconn, "First", "lots", owner="sam.reed", make_default=False)
    assert noop["changed"] == []
    assert _audit_count(vconn) == before
    # Re-setting the sitting default through update is also a no-op.
    again = views.update_view(vconn, "Second", "lots", owner="sam.reed", make_default=True)
    assert again["changed"] == []


def test_delete_non_default_keeps_default(vconn: sqlite3.Connection) -> None:
    _make(vconn, "First", make_default=True)
    _make(vconn, "Second")
    views.delete_view(vconn, "Second", "lots", owner="sam.reed")
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["name"] == "First"  # type: ignore[index]


def test_rename_default_keeps_flag(vconn: sqlite3.Connection) -> None:
    _make(vconn, "First", make_default=True)
    renamed = views.update_view(vconn, "First", "lots", owner="sam.reed", new_name="Renamed")
    assert renamed["changed"] == ["name"]
    assert renamed["is_default"] is True
    assert views.get_default_view(vconn, "lots", owner="sam.reed")["name"] == "Renamed"  # type: ignore[index]


def test_set_default_unknown_view_refused(vconn: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError, match="lots view not found"):
        views.set_default_view(vconn, "Ghost", "lots", owner="sam.reed")
    _make(vconn, "Mona only", owner="mona")
    with pytest.raises(NotFoundError, match="lots view not found"):
        views.set_default_view(vconn, "Mona only", "lots", owner="sam.reed")


# ---------------------------------------------------------------- sharing/visibility


def test_sharing_visibility_matrix(vconn: sqlite3.Connection) -> None:
    _make(vconn, "Sam private")
    _make(vconn, "Sam shared", shared=True)
    _make(vconn, "Mona private", owner="mona")
    _make(vconn, "Mona shared", owner="mona", shared=True)
    sam = {entry["name"] for entry in views.list_views(vconn, owner="sam.reed")}
    assert sam == {"Sam private", "Sam shared", "Mona shared"}
    mona = {entry["name"] for entry in views.list_views(vconn, owner="MONA")}
    assert mona == {"Mona private", "Mona shared", "Sam shared"}
    stranger = {entry["name"] for entry in views.list_views(vconn, owner="nobody")}
    assert stranger == {"Sam shared", "Mona shared"}
    shared_only = {entry["name"] for entry in views.list_views(vconn, shared_only=True)}
    assert shared_only == {"Sam shared", "Mona shared"}
    sam_shared = {
        entry["name"] for entry in views.list_views(vconn, owner="sam.reed", shared_only=True)
    }
    assert sam_shared == {"Sam shared", "Mona shared"}


def test_share_and_unshare_via_update(vconn: sqlite3.Connection) -> None:
    _make(vconn, "Mine")
    assert views.list_views(vconn, owner="mona") == []
    shared = views.update_view(vconn, "Mine", "lots", owner="sam.reed", shared=True)
    assert shared["changed"] == ["shared"]
    assert [entry["name"] for entry in views.list_views(vconn, owner="mona")] == ["Mine"]
    unshared = views.update_view(vconn, "Mine", "lots", owner="sam.reed", shared=False)
    assert unshared["changed"] == ["shared"]
    assert views.list_views(vconn, owner="mona") == []
    before = _audit_count(vconn)
    noop = views.update_view(vconn, "Mine", "lots", owner="sam.reed", shared=False)
    assert noop["changed"] == []
    assert _audit_count(vconn) == before


def test_list_ordering_entity_default_name_owner(vconn: sqlite3.Connection) -> None:
    _make(vconn, "beta", "orders", owner="mona")
    _make(vconn, "Alpha", "orders", owner="sam.reed")
    _make(vconn, "alpha", "orders", owner="mona")
    _make(vconn, "zzz default", "claims", owner="sam.reed", make_default=True)
    _make(vconn, "aaa", "claims", owner="sam.reed")
    names = [(entry["entity"], entry["name"], entry["owner"]) for entry in views.list_views(vconn)]
    assert names == [
        ("claims", "zzz default", "sam.reed"),
        ("claims", "aaa", "sam.reed"),
        ("orders", "alpha", "mona"),
        ("orders", "Alpha", "sam.reed"),
        ("orders", "beta", "mona"),
    ]


def test_list_pagination_tiles(vconn: sqlite3.Connection) -> None:
    for index in range(7):
        _make(vconn, f"View {index}")
    whole = [entry["name"] for entry in views.list_views(vconn, limit=50)]
    paged: list[str] = []
    for offset in (0, 3, 6):
        paged.extend(entry["name"] for entry in views.list_views(vconn, limit=3, offset=offset))
    assert paged == whole
    assert views.list_views(vconn, limit=3, offset=7) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": -1},
        {"limit": True},
        {"limit": 1.5},
        {"offset": -1},
        {"offset": "2"},
        {"shared_only": 1},
        {"entity": "widgets"},
        {"owner": "  "},
        {"owner": "bad\nowner"},
    ],
)
def test_list_hostile_arguments_refused(vconn: sqlite3.Connection, kwargs: dict) -> None:
    _make(vconn)
    with pytest.raises(ValidationError):
        views.list_views(vconn, **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------- update semantics


def test_update_without_filter_keeps_stored_filter(vconn: sqlite3.Connection) -> None:
    _make(vconn, filter_value={"status": "open", "days": 7})
    renamed = views.update_view(vconn, "Mine", "lots", owner="sam.reed", new_name="Renamed")
    assert renamed["changed"] == ["name"]
    assert renamed["filter"] == {"days": 7, "status": "open"}
    shared = views.update_view(vconn, "Renamed", "lots", owner="sam.reed", shared=True)
    assert shared["filter"] == {"days": 7, "status": "open"}
    # An explicitly empty filter does clear it.
    cleared = views.update_view(vconn, "Renamed", "lots", owner="sam.reed", filter_value={})
    assert cleared["changed"] == ["filter"]
    assert cleared["filter"] == {}


def test_update_no_fields_is_noop_without_audit(vconn: sqlite3.Connection) -> None:
    _make(vconn, filter_value={"days": 7}, shared=True, make_default=True)
    before = _audit_count(vconn)
    noop = views.update_view(vconn, "Mine", "lots", owner="sam.reed")
    assert noop["changed"] == []
    assert noop["filter"] == {"days": 7}
    assert _audit_count(vconn) == before


def test_update_equivalent_spellings_are_noops(vconn: sqlite3.Connection) -> None:
    _make(vconn, "My View", filter_value={"b": 2, "a": 1})
    before = _audit_count(vconn)
    noop = views.update_view(
        vconn,
        "my view",
        "lots",
        owner="SAM.REED",
        new_name="  My   View ",
        filter_value='{"a":1,"b":2}',
    )
    assert noop["changed"] == []
    assert _audit_count(vconn) == before


def test_update_case_only_rename_is_a_change(vconn: sqlite3.Connection) -> None:
    _make(vconn, "my view")
    renamed = views.update_view(vconn, "my view", "lots", owner="sam.reed", new_name="My View")
    assert renamed["changed"] == ["name"]
    assert renamed["name"] == "My View"


def test_update_rename_onto_sibling_conflicts_but_not_other_scope(
    vconn: sqlite3.Connection,
) -> None:
    _make(vconn, "First")
    _make(vconn, "Second")
    _make(vconn, "Second", "orders")
    with pytest.raises(ConflictError, match="already has a lots view"):
        views.update_view(vconn, "First", "lots", owner="sam.reed", new_name="SECOND")
    # The failed rename changed nothing.
    assert views.get_view(vconn, "First", "lots", owner="sam.reed")["name"] == "First"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"new_name": ""},
        {"new_name": "x" * 121},
        {"filter_value": '{"Bad": 1}'},
        {"shared": "yes"},
        {"make_default": 1},
    ],
)
def test_update_hostile_arguments_refused_unchanged(
    vconn: sqlite3.Connection, kwargs: dict
) -> None:
    _make(vconn, filter_value={"days": 7})
    before = _audit_count(vconn)
    with pytest.raises(ValidationError):
        views.update_view(vconn, "Mine", "lots", owner="sam.reed", **kwargs)  # type: ignore[arg-type]
    shown = views.get_view(vconn, "Mine", "lots", owner="sam.reed")
    assert shown["filter"] == {"days": 7}
    assert _audit_count(vconn) == before


def test_create_hostile_bools_refused(vconn: sqlite3.Connection) -> None:
    for kwargs in ({"shared": 0}, {"shared": "true"}, {"make_default": None}):
        with pytest.raises(ValidationError, match="true or false"):
            _make(vconn, **kwargs)  # type: ignore[arg-type]
    assert views.list_views(vconn) == []


# ---------------------------------------------------------------- seeded invariants


def test_seeded_default_uniqueness_model(vconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    owners = ["sam.reed", "mona", "ops"]
    entities = ["lots", "orders", "claims"]
    names: dict[tuple[str, str], list[str]] = {}
    defaults: dict[tuple[str, str], str | None] = {}
    for step in range(60):
        owner, entity = rng.choice(owners), rng.choice(entities)
        scope = (owner, entity)
        pool = names.setdefault(scope, [])
        action = rng.choice(["create", "create_default", "set_default", "clear", "delete"])
        if action.startswith("create") or not pool:
            name = f"view-{step}"
            _make(vconn, name, entity, owner=owner, make_default=action == "create_default")
            pool.append(name)
            if action == "create_default":
                defaults[scope] = name
        elif action == "set_default":
            name = rng.choice(pool)
            views.set_default_view(vconn, name, entity, owner=owner)
            defaults[scope] = name
        elif action == "clear":
            current = defaults.get(scope)
            if current is not None:
                views.update_view(vconn, current, entity, owner=owner, make_default=False)
                defaults[scope] = None
        else:
            name = rng.choice(pool)
            views.delete_view(vconn, name, entity, owner=owner)
            pool.remove(name)
            if defaults.get(scope) == name:
                defaults[scope] = None
        for check_scope, expected in defaults.items():
            found = views.get_default_view(vconn, check_scope[1], owner=check_scope[0])
            assert (found["name"] if found else None) == expected
    rows = vconn.execute(
        "SELECT owner, entity, COUNT(*) AS n FROM saved_views "
        "WHERE is_default = 1 GROUP BY owner, entity"
    ).fetchall()
    assert all(int(row["n"]) == 1 for row in rows)


def test_seeded_filter_round_trip_canonical_idempotent(vconn: sqlite3.Connection) -> None:
    rng = random.Random(17)
    scalars: list[object] = [1, -3, 2.5, True, False, None, "open", "FZ-01", ""]
    for index in range(25):
        filter_value = {f"field_{slot}": rng.choice(scalars) for slot in range(rng.randint(0, 6))}
        if rng.random() < 0.5:
            filter_value["vals"] = [rng.choice(scalars) for _ in range(rng.randint(0, 5))]
        created = _make(vconn, f"Seeded {index}", filter_value=filter_value)
        assert created["filter"] == filter_value
        assert json.loads(created["filter_json"]) == filter_value
        # Re-saving the canonical text is a no-op: canonical form is a fixed point.
        noop = views.update_view(
            vconn,
            f"Seeded {index}",
            "lots",
            owner="sam.reed",
            filter_value=created["filter_json"],
        )
        assert noop["changed"] == []


def test_seeded_sharing_visibility_model(vconn: sqlite3.Connection) -> None:
    rng = random.Random(99)
    owners = ["sam.reed", "mona", "ops", "nobody"]
    model: list[tuple[str, str, bool]] = []
    for index in range(30):
        owner = rng.choice(owners[:3])
        entity = rng.choice(["lots", "orders"])
        shared = rng.random() < 0.5
        _make(vconn, f"view-{index}", entity, owner=owner, shared=shared)
        model.append((f"view-{index}", owner, shared))
    for viewer in owners:
        visible = {entry["name"] for entry in views.list_views(vconn, owner=viewer, limit=100)}
        expected = {name for name, owner, shared in model if owner == viewer or shared}
        assert visible == expected
