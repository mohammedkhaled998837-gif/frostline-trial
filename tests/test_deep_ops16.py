"""Deep boundary tests for the address book.

Pins the canonicalisation contracts (phone noise, email case, tag
labels), the exact numeric bounds, literal search, archive
semantics across kinds, and seeded invariants over a generated
address book. Hostile shapes must fail typed and create nothing.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import contacts
from frostline.contacts_schema import apply_contacts_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_contacts_schema(conn)
    yield conn


def _make(
    conn: sqlite3.Connection, name: str = "Sam Reed", kind: str = "carrier", **kw: object
) -> dict:
    kw.setdefault("phones", ["+201001234567"])
    return contacts.create_contact(conn, name, kind, **kw)  # type: ignore[arg-type]


def _audit_actions(conn: sqlite3.Connection) -> list[str]:
    return [
        str(row["action"])
        for row in conn.execute("SELECT action FROM audit_log WHERE entity = 'contact' ORDER BY id")
    ]


# --- Phone canonicalisation -------------------------------------------


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("+20 100-123 4567", "+201001234567"),
        ("+20 (100) 123.4567", "+201001234567"),
        ("  +20.100.123.4567  ", "+201001234567"),
        ("+ 20 100 123 4567", "+201001234567"),
        ("(0100) 987-6543", "01009876543"),
        ("0020 100 123 4567", "00201001234567"),
        ("1234567", "1234567"),  # shortest accepted: 7 digits
        ("+1234567", "+1234567"),
        ("123456789012345", "123456789012345"),  # longest: 15 digits
        ("+123456789012345", "+123456789012345"),
        ("0100 123 4567", "01001234567"),  # leading zero kept, no + invented
    ],
)
def test_phone_formatting_variants_canonicalise(
    cconn: sqlite3.Connection, raw: str, canonical: str
) -> None:
    assert _make(cconn, phones=[raw])["phones"] == [canonical]


@pytest.mark.parametrize(
    "raw",
    [
        "123456",  # one digit short
        "1234567890123456",  # one digit over
        "+1234567890123456",
        "+",
        "()- .",  # noise only
        "++201001234567",
        "20+1001234567",  # plus must lead
        "0100 123 4567 x5",  # extensions are not stored
        "+20-100-ABC-4567",
        "١٢٣٤٥٦٧",  # Arabic-Indic digits are not ASCII digits
        "\uff12\uff10\uff11\uff10\uff10\uff11\uff12\uff13\uff14\uff15",  # fullwidth digits
        "",
        "   ",
    ],
)
def test_phone_refused_shapes_create_nothing(cconn: sqlite3.Connection, raw: str) -> None:
    with pytest.raises(ValidationError, match="phone must be"):
        _make(cconn, phones=[raw])
    assert contacts.list_contacts(cconn, status=None) == []


def test_phone_dedupe_is_on_canonical_form_and_plus_matters(
    cconn: sqlite3.Connection,
) -> None:
    created = _make(
        cconn,
        phones=[
            "+20 100 123 4567",
            "+20-100-123-4567",  # same number, other formatting
            "201001234567",  # no plus: a different stored number
            "(0100) 987 6543",
            "01009876543",
        ],
    )
    assert created["phones"] == ["+201001234567", "201001234567", "01009876543"]
    assert created["primary_phone"] == "+201001234567"


def test_channel_bounds_count_after_dedupe(cconn: sqlite3.Connection) -> None:
    ten = [f"+2010000000{index:02d}" for index in range(10)]
    created = _make(cconn, phones=[*ten, "+20 1000 0000 00"])  # 11 entries, 10 numbers
    assert len(created["phones"]) == 10
    with pytest.raises(ValidationError, match="at most 10 phones"):
        _make(cconn, "Other Person", phones=[*ten, "+201999999999"])
    emails = [f"person{index}@example.com" for index in range(10)]
    assert len(_make(cconn, "Mail Person", emails=[*emails, "PERSON0@example.com"])["emails"]) == 10
    with pytest.raises(ValidationError, match="at most 10 emails"):
        _make(cconn, "Mail Other", emails=[*emails, "extra@example.com"])


# --- Email canonicalisation -------------------------------------------


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("Sam@NileHaulage.Example", "sam@nilehaulage.example"),
        ("  sam@example.com  ", "sam@example.com"),
        ("sam+dispatch@example.com", "sam+dispatch@example.com"),
        ("sam.reed@sub.domain.example.co", "sam.reed@sub.domain.example.co"),
        ("a@b.co", "a@b.co"),
    ],
)
def test_email_canonicalisation(cconn: sqlite3.Connection, raw: str, canonical: str) -> None:
    assert _make(cconn, emails=[raw], phones=None)["emails"] == [canonical]


@pytest.mark.parametrize(
    "raw",
    [
        "not-an-address",
        "sam@example",  # no dot in domain
        "sam@@example.com",
        "sam reed@example.com",
        "sam@example .com",
        "@example.com",
        "sam@",
        "a,b@example.com",  # two recipients nobody named
        "sam@example.com\n",
        "sam\t@example.com",
        "",
    ],
)
def test_email_refused_shapes_create_nothing(cconn: sqlite3.Connection, raw: str) -> None:
    with pytest.raises(ValidationError):
        _make(cconn, emails=[raw], phones=None)
    assert contacts.list_contacts(cconn, status=None) == []


def test_email_length_bound_is_exact(cconn: sqlite3.Connection) -> None:
    longest = "a" * 242 + "@example.com"
    assert len(longest) == 254
    assert _make(cconn, emails=[longest], phones=None)["emails"] == [longest]
    with pytest.raises(ValidationError, match="one address"):
        _make(cconn, "Other Person", emails=["a" * 243 + "@example.com"], phones=None)


def test_email_dedupe_keeps_first_position(cconn: sqlite3.Connection) -> None:
    created = _make(
        cconn,
        emails=["Dispatch@Example.com", "sam@example.com", " dispatch@example.COM "],
        phones=None,
    )
    assert created["emails"] == ["dispatch@example.com", "sam@example.com"]
    assert created["primary_email"] == "dispatch@example.com"
    assert created["primary_phone"] == ""


@pytest.mark.parametrize(
    "bad",
    [
        "sam@example.com",  # a bare string is not a channel list
        {"sam@example.com": 1},
        42,
        [42],
        [None],
        [b"sam@example.com"],
    ],
)
def test_channel_list_hostile_shapes(cconn: sqlite3.Connection, bad: object) -> None:
    with pytest.raises(ValidationError):
        _make(cconn, emails=bad, phones=None)
    assert contacts.list_contacts(cconn, status=None) == []


def test_channel_tuple_is_accepted(cconn: sqlite3.Connection) -> None:
    created = contacts.create_contact(
        cconn, "Sam Reed", "carrier", emails=("sam@example.com",), phones=("+201001234567",)
    )
    assert created["emails"] == ["sam@example.com"]
    assert created["phones"] == ["+201001234567"]


# --- Tags --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        (["a"], ["a"]),
        (["a" * 40], ["a" * 40]),  # longest label
        (["9lives"], ["9lives"]),  # may start with a digit
        (["night-shift"], ["night-shift"]),
        (["a-"], ["a-"]),  # trailing hyphen is stored as typed
        (["a--b"], ["a--b"]),
        (["  Reefer ", "REEFER", "goods-in"], ["goods-in", "reefer"]),  # dedupe + sorted
    ],
)
def test_tag_canonicalisation(
    cconn: sqlite3.Connection, raw: list[str], canonical: list[str]
) -> None:
    assert _make(cconn, tags=raw)["tags"] == canonical


@pytest.mark.parametrize(
    "raw",
    [
        ["a" * 41],
        ["-night"],
        ["night shift"],
        ["night_shift"],
        ["café"],
        [""],
        ["  "],
        [42],
        "reefer",
    ],
)
def test_tag_refused_shapes(cconn: sqlite3.Connection, raw: object) -> None:
    with pytest.raises(ValidationError, match="tag"):
        _make(cconn, tags=raw)
    assert contacts.list_contacts(cconn, status=None) == []


def test_tag_bound_counts_after_dedupe(cconn: sqlite3.Connection) -> None:
    twenty = [f"tag-{index:02d}" for index in range(20)]
    assert len(_make(cconn, tags=[*twenty, "TAG-00"])["tags"]) == 20
    with pytest.raises(ValidationError, match="at most 20 tags"):
        _make(cconn, "Other Person", tags=[*twenty, "tag-20"])


def test_list_tag_filter_is_canonicalised(cconn: sqlite3.Connection) -> None:
    _make(cconn, tags=["reefer"])
    _make(cconn, "Mona Adel", "customer", tags=["goods-in"])
    assert [c["name"] for c in contacts.list_contacts(cconn, tag="  REEFER ")] == ["Sam Reed"]
    assert contacts.list_contacts(cconn, tag="missing") == []
    with pytest.raises(ValidationError, match="tag must be"):
        contacts.list_contacts(cconn, tag="")


# --- Name, kind, and text bounds ---------------------------------------


def test_name_bound_counts_after_spacing_collapse(cconn: sqlite3.Connection) -> None:
    name = "a" * 60 + "    " + "b" * 59  # collapses to exactly 120
    assert len(_make(cconn, name)["name"]) == 120
    with pytest.raises(ValidationError, match="1-120"):
        _make(cconn, "a" * 60 + " " + "b" * 60)
    for bad in ("Sam\tReed", "Sam\x7fReed", 42, None):
        with pytest.raises(ValidationError, match="contact name"):
            _make(cconn, bad)  # type: ignore[arg-type]


def test_kind_is_normalised_and_judged(cconn: sqlite3.Connection) -> None:
    assert _make(cconn, kind="  Carrier ")["kind"] == "carrier"
    for bad in ("vendor", "", 42, None):
        with pytest.raises(ValidationError, match="kind"):
            _make(cconn, "Other Person", kind=bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="status"):
        contacts.list_contacts(cconn, status="deleted")


def test_organisation_and_notes_bounds_and_trim(cconn: sqlite3.Connection) -> None:
    created = _make(cconn, organisation="  Nile Haulage  ", notes="  north gate  ")
    assert created["organisation"] == "Nile Haulage"
    assert created["notes"] == "north gate"
    assert _make(cconn, "Org Max", organisation="o" * 200, notes="n" * 2000)["notes"] == "n" * 2000
    with pytest.raises(ValidationError, match="organisation must be at most 200"):
        _make(cconn, "Org Over", organisation="o" * 201)
    with pytest.raises(ValidationError, match="notes must be at most 2000"):
        _make(cconn, "Notes Over", notes="n" * 2001)
    with pytest.raises(ValidationError, match="organisation must be text"):
        _make(cconn, "Org Type", organisation=42)


def test_actor_defaults_and_bound(cconn: sqlite3.Connection) -> None:
    assert _make(cconn)["created_by"] == "operator"
    assert _make(cconn, "Named Actor", actor="  ops lead ")["created_by"] == "ops lead"
    with pytest.raises(ValidationError, match="actor"):
        _make(cconn, "Long Actor", actor="x" * 81)


# --- Identity, archive, and ordering ------------------------------------


def test_same_name_kinds_are_independent_through_archive(cconn: sqlite3.Connection) -> None:
    _make(cconn, "Sam Reed", "carrier")
    _make(cconn, "Sam Reed", "customer", emails=["sam@delta.example"], phones=None)
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    # The archived carrier still holds its name; the customer is untouched.
    with pytest.raises(ConflictError, match="archived, reactivate"):
        _make(cconn, "sam  reed", "carrier")
    assert contacts.get_contact(cconn, "Sam Reed", "customer")["status"] == "active"
    assert [c["kind"] for c in contacts.list_contacts(cconn)] == ["customer"]
    # Ordering ties on name break by kind.
    contacts.reactivate_contact(cconn, "Sam Reed", "carrier")
    assert [c["kind"] for c in contacts.list_contacts(cconn, status=None)] == [
        "carrier",
        "customer",
    ]


def test_archive_reactivate_audit_only_on_real_change(cconn: sqlite3.Connection) -> None:
    _make(cconn)
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    contacts.reactivate_contact(cconn, "Sam Reed", "carrier")
    contacts.reactivate_contact(cconn, "Sam Reed", "carrier")
    assert _audit_actions(cconn) == [
        "contact.created",
        "contact.archived",
        "contact.reactivated",
    ]
    with pytest.raises(NotFoundError, match="carrier contact not found"):
        contacts.archive_contact(cconn, "Ghost", "carrier")


def test_archived_contact_refuses_edit_and_keeps_channels(cconn: sqlite3.Connection) -> None:
    _make(cconn, emails=["sam@example.com"])
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    with pytest.raises(StateError, match="archived; reactivate"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", phones=["+201009999999"])
    restored = contacts.reactivate_contact(cconn, "Sam Reed", "carrier")
    assert restored["phones"] == ["+201001234567"]
    assert restored["emails"] == ["sam@example.com"]


# --- Search --------------------------------------------------------------


def test_search_is_literal_for_wildcards_and_backslash(cconn: sqlite3.Connection) -> None:
    _make(cconn, notes=r"gate \ north, 100% reefer_cover")
    _make(cconn, "Mona Adel", "customer", emails=["mona@delta.example"])
    for query in ("%", "_", "\\", "100%", "reefer_cover", r"gate \ north"):
        assert [c["name"] for c in contacts.search_contacts(cconn, query)] == ["Sam Reed"], query
    assert contacts.search_contacts(cconn, "%%") == []


def test_search_case_trim_and_field_coverage(cconn: sqlite3.Connection) -> None:
    _make(
        cconn,
        organisation="Nile Haulage",
        emails=["dispatch@nilehaulage.example"],
        tags=["night-shift"],
        notes="Prefers the north gate",
    )
    for query in ("  REED ", "nile haulage", "DISPATCH@", "1234567", "night-sh", "NORTH GATE"):
        assert [c["name"] for c in contacts.search_contacts(cconn, query)] == ["Sam Reed"], query
    assert contacts.search_contacts(cconn, "south gate") == []


def test_search_query_bounds_and_hostile_shapes(cconn: sqlite3.Connection) -> None:
    _make(cconn, notes="x" * 200)
    assert len(contacts.search_contacts(cconn, "x" * 200)) == 1
    with pytest.raises(ValidationError, match="at most 200"):
        contacts.search_contacts(cconn, "x" * 201)
    for bad in ("", "   ", 42, None):
        with pytest.raises(ValidationError, match="search query"):
            contacts.search_contacts(cconn, bad)  # type: ignore[arg-type]
    for bad_flag in (1, 0, "yes", None):
        with pytest.raises(ValidationError, match="include_archived"):
            contacts.search_contacts(cconn, "reed", include_archived=bad_flag)  # type: ignore[arg-type]


def test_search_archived_and_kind_filters_compose(cconn: sqlite3.Connection) -> None:
    _make(cconn, "Sam Reed", "carrier")
    _make(cconn, "Sam Reed", "customer", emails=["sam@delta.example"], phones=None)
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    assert [c["kind"] for c in contacts.search_contacts(cconn, "sam reed")] == ["customer"]
    both = contacts.search_contacts(cconn, "sam reed", include_archived=True)
    assert [c["kind"] for c in both] == ["carrier", "customer"]
    only = contacts.search_contacts(cconn, "sam reed", kind="carrier", include_archived=True)
    assert [c["status"] for c in only] == ["archived"]


# --- Update semantics -----------------------------------------------------


def test_update_reorder_changes_primary_and_counts_as_change(
    cconn: sqlite3.Connection,
) -> None:
    _make(cconn, emails=["first@example.com", "second@example.com"], phones=None)
    updated = contacts.update_contact(
        cconn,
        "Sam Reed",
        "carrier",
        emails=["second@example.com", "first@example.com"],
    )
    assert updated["changed"] == ["emails"]
    assert updated["primary_email"] == "second@example.com"


def test_update_canonical_equivalents_are_a_no_op(cconn: sqlite3.Connection) -> None:
    _make(cconn, tags=["reefer", "goods-in"])
    updated = contacts.update_contact(
        cconn,
        "sam  reed",
        "CARRIER",
        new_name="Sam Reed",
        phones=["+20 100-123 4567"],  # same number, other formatting
        tags=["GOODS-IN", "reefer"],  # same set, other order/case
    )
    assert updated["changed"] == []
    assert _audit_actions(cconn) == ["contact.created"]


def test_update_rename_onto_archived_name_conflicts(cconn: sqlite3.Connection) -> None:
    _make(cconn, "Sam Reed", "carrier")
    _make(cconn, "Mona Adel", "carrier", emails=["mona@delta.example"], phones=None)
    contacts.archive_contact(cconn, "Mona Adel", "carrier")
    with pytest.raises(ConflictError, match="already exists"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", new_name="mona adel")
    # Case-only rename of oneself is allowed and reported.
    renamed = contacts.update_contact(cconn, "Sam Reed", "carrier", new_name="SAM REED")
    assert renamed["changed"] == ["name"]
    assert contacts.get_contact(cconn, "sam reed", "carrier")["name"] == "SAM REED"


def test_update_clear_text_fields_and_actor(cconn: sqlite3.Connection) -> None:
    _make(cconn, organisation="Nile Haulage", notes="north gate")
    updated = contacts.update_contact(
        cconn, "Sam Reed", "carrier", organisation="", notes="  ", actor="ops lead"
    )
    assert updated["changed"] == ["organisation", "notes"]
    assert updated["organisation"] == "" and updated["notes"] == ""
    assert updated["updated_by"] == "ops lead"
    assert updated["created_by"] == "operator"


def test_update_refused_channel_loss_leaves_row_untouched(
    cconn: sqlite3.Connection,
) -> None:
    _make(cconn, emails=["sam@example.com"], phones=None, tags=["reefer"])
    with pytest.raises(ValidationError, match="at least one email or phone"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", emails=[], tags=[], notes="changed?")
    shown = contacts.get_contact(cconn, "Sam Reed", "carrier")
    assert shown["emails"] == ["sam@example.com"]
    assert shown["tags"] == ["reefer"] and shown["notes"] == ""
    assert _audit_actions(cconn) == ["contact.created"]


# --- Pagination ------------------------------------------------------------


def test_pagination_tiles_list_and_search(cconn: sqlite3.Connection) -> None:
    for index in range(7):
        _make(cconn, f"Person {index}", "other", notes="shared dock")
    pages = [
        [c["name"] for c in contacts.list_contacts(cconn, limit=3, offset=offset)]
        for offset in (0, 3, 6)
    ]
    assert pages == [
        ["Person 0", "Person 1", "Person 2"],
        ["Person 3", "Person 4", "Person 5"],
        ["Person 6"],
    ]
    assert contacts.list_contacts(cconn, limit=3, offset=7) == []
    found = contacts.search_contacts(cconn, "shared dock", limit=2, offset=6)
    assert [c["name"] for c in found] == ["Person 6"]


@pytest.mark.parametrize(
    ("limit", "offset"),
    [(0, 0), (-1, 0), (True, 0), (2.5, 0), ("5", 0), (5, -1), (5, True), (5, 1.5), (10**30, 0)],
)
def test_pagination_hostile_shapes(
    cconn: sqlite3.Connection, limit: object, offset: object
) -> None:
    with pytest.raises(ValidationError):
        contacts.list_contacts(cconn, limit=limit, offset=offset)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        contacts.search_contacts(cconn, "sam", limit=limit, offset=offset)  # type: ignore[arg-type]


# --- Hostile text: surrogates must fail typed, never raw -------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "Sam\ud800Reed"},
        {"organisation": "Nile\ud800Haulage"},
        {"notes": "gate\ud800north"},
        {"actor": "ops\ud800lead"},
        {"emails": ["sam\ud800@example.com"], "phones": None},
    ],
)
def test_lone_surrogates_are_typed_refusals(cconn: sqlite3.Connection, kwargs: dict) -> None:
    kwargs.setdefault("name", "Sam Reed")
    name = kwargs.pop("name")
    with pytest.raises(ValidationError):
        _make(cconn, name, **kwargs)
    assert contacts.list_contacts(cconn, status=None) == []


def test_search_surrogate_query_is_typed(cconn: sqlite3.Connection) -> None:
    _make(cconn)
    with pytest.raises(ValidationError):
        contacts.search_contacts(cconn, "reed\ud800")


# --- Seeded invariants -------------------------------------------------------


def test_seeded_address_book_invariants(cconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    kinds = ["customer", "supplier", "carrier", "other"]
    tag_pool = ["reefer", "goods-in", "night-shift", "customs", "priority"]
    model: dict[tuple[str, str], dict] = {}
    for index in range(30):
        name = f"Person {index:02d}"
        kind = rng.choice(kinds)
        tags = sorted(rng.sample(tag_pool, rng.randint(0, 3)))
        created = contacts.create_contact(
            cconn,
            name,
            kind,
            emails=[f"person{index}@example.com"],
            phones=[f"+20100000{index:04d}"],
            tags=tags,
        )
        assert created["tags"] == tags
        assert created["primary_email"] == f"person{index}@example.com"
        model[(name, kind)] = {"tags": tags, "archived": False}
    # Archive a seeded subset; lists and tag search must match the model.
    for (name, kind), entry in list(model.items()):
        if rng.random() < 0.4:
            contacts.archive_contact(cconn, name, kind)
            entry["archived"] = True
    active = contacts.list_contacts(cconn, limit=100)
    assert {(c["name"], c["kind"]) for c in active} == {
        key for key, entry in model.items() if not entry["archived"]
    }
    assert [(c["name"], c["kind"]) for c in active] == sorted(
        (c["name"], c["kind"]) for c in active
    )
    for tag in tag_pool:
        found = contacts.list_contacts(cconn, tag=tag, limit=100)
        assert {(c["name"], c["kind"]) for c in found} == {
            key for key, entry in model.items() if tag in entry["tags"] and not entry["archived"]
        }
        searched = contacts.search_contacts(cconn, tag, include_archived=True, limit=100)
        assert {(c["name"], c["kind"]) for c in searched} == {
            key for key, entry in model.items() if tag in entry["tags"]
        }


def test_seeded_phone_noise_never_changes_the_number(cconn: sqlite3.Connection) -> None:
    rng = random.Random(7)
    digits = "201001234567"
    for index in range(12):
        noisy = "+"
        for digit in digits:
            noisy += digit
            if rng.random() < 0.4:
                noisy += rng.choice([" ", "-", ".", "(", ")"])
        created = _make(cconn, f"Noise {index:02d}", "other", phones=[noisy])
        assert created["phones"] == [f"+{digits}"]
