"""Service tests for the address book."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import contacts
from frostline.contacts_schema import apply_contacts_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_contacts_schema(conn)
    yield conn


def _sam(conn: sqlite3.Connection) -> dict:
    return contacts.create_contact(
        conn,
        "Sam  Reed",
        "carrier",
        organisation="Nile Haulage",
        emails=["Sam@NileHaulage.example", "dispatch@nilehaulage.example"],
        phones=["+20 100-123 4567", "(0100) 987.6543"],
        tags=["Night-Shift", "reefer", "night-shift"],
        notes="Prefers the north gate",
        actor="ops",
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("contact_tags", "contact_methods", "contacts"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="contact tables are missing"):
        contacts.create_contact(conn, "Sam Reed", "carrier", phones=["+201001234567"])
    apply_contacts_schema(conn)
    apply_contacts_schema(conn)  # second apply is a no-op
    assert (
        contacts.create_contact(conn, "Sam Reed", "carrier", phones=["+201001234567"])["status"]
        == "active"
    )


def test_create_canonicalises_and_audits(cconn: sqlite3.Connection) -> None:
    created = _sam(cconn)
    assert created["name"] == "Sam Reed"
    assert created["kind"] == "carrier"
    assert created["emails"] == ["sam@nilehaulage.example", "dispatch@nilehaulage.example"]
    assert created["phones"] == ["+201001234567", "01009876543"]
    assert created["primary_email"] == "sam@nilehaulage.example"
    assert created["primary_phone"] == "+201001234567"
    assert created["tags"] == ["night-shift", "reefer"]
    assert created["created_by"] == "ops"
    shown = contacts.get_contact(cconn, "sam reed", "CARRIER")
    assert shown["id"] == created["id"]
    audit = cconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'contact'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("contact.created", "Sam Reed/carrier")
    ]


def test_create_validation(cconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="kind must be one of"):
        contacts.create_contact(cconn, "Sam Reed", "vendor", phones=["+201001234567"])
    for bad_name in ("", "   ", "Sam\nReed", "x" * 121):
        with pytest.raises(ValidationError, match="contact name"):
            contacts.create_contact(cconn, bad_name, "carrier", phones=["+201001234567"])
    with pytest.raises(ValidationError, match="at least one email or phone"):
        contacts.create_contact(cconn, "Sam Reed", "carrier")
    with pytest.raises(ValidationError, match="one address"):
        contacts.create_contact(cconn, "Sam Reed", "carrier", emails=["a,b@example.com"])
    with pytest.raises(ValidationError, match="email must be an email"):
        contacts.create_contact(cconn, "Sam Reed", "carrier", emails=["not-an-address"])
    for bad_phone in ("123", "+20-100-ABC", "++201001234567", "1" * 16):
        with pytest.raises(ValidationError, match="phone must be"):
            contacts.create_contact(cconn, "Sam Reed", "carrier", phones=[bad_phone])
    with pytest.raises(ValidationError, match="tag must be"):
        contacts.create_contact(
            cconn, "Sam Reed", "carrier", phones=["+201001234567"], tags=["night shift"]
        )
    with pytest.raises(ValidationError, match="emails must be a list"):
        contacts.create_contact(cconn, "Sam Reed", "carrier", emails="sam@example.com")  # type: ignore[arg-type]
    assert contacts.list_contacts(cconn, status=None) == []


def test_name_unique_within_kind_only(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    with pytest.raises(ConflictError, match="already exists"):
        contacts.create_contact(cconn, "SAM REED", "carrier", phones=["+201009999999"])
    other = contacts.create_contact(cconn, "Sam Reed", "customer", emails=["sam@delta.example"])
    assert other["kind"] == "customer"
    with pytest.raises(NotFoundError, match="supplier contact not found"):
        contacts.get_contact(cconn, "Sam Reed", "supplier")


def test_shared_channel_across_contacts(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(cconn, "Dispatch Desk", "carrier", phones=["+20 100 123 4567"])
    found = contacts.search_contacts(cconn, "1234567")
    assert [entry["name"] for entry in found] == ["Dispatch Desk", "Sam Reed"]


def test_list_filters_and_pagination(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(
        cconn, "Mona Adel", "customer", emails=["mona@delta.example"], tags=["goods-in"]
    )
    contacts.create_contact(cconn, "Omar Fathy", "supplier", phones=["+201112223333"])
    assert [entry["name"] for entry in contacts.list_contacts(cconn)] == [
        "Mona Adel",
        "Omar Fathy",
        "Sam Reed",
    ]
    assert [entry["name"] for entry in contacts.list_contacts(cconn, kind="carrier")] == [
        "Sam Reed"
    ]
    assert [entry["name"] for entry in contacts.list_contacts(cconn, tag="REEFER")] == ["Sam Reed"]
    page = contacts.list_contacts(cconn, limit=2, offset=2)
    assert [entry["name"] for entry in page] == ["Sam Reed"]
    with pytest.raises(ValidationError, match="tag must be"):
        contacts.list_contacts(cconn, tag="not a tag")


def test_search_matches_every_field_literally(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(
        cconn, "Mona Adel", "customer", organisation="Delta Foods", emails=["mona@delta.example"]
    )
    for query in ("reed", "Nile", "dispatch@", "4567", "reefer", "north gate"):
        assert [entry["name"] for entry in contacts.search_contacts(cconn, query)] == ["Sam Reed"]
    assert contacts.search_contacts(cconn, "%") == []
    assert contacts.search_contacts(cconn, "_") == []
    assert [
        entry["name"] for entry in contacts.search_contacts(cconn, "delta", kind="customer")
    ] == ["Mona Adel"]
    assert contacts.search_contacts(cconn, "delta", kind="carrier") == []
    with pytest.raises(ValidationError, match="search query must not be empty"):
        contacts.search_contacts(cconn, "  ")


def test_update_replaces_lists_and_reports_changes(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    updated = contacts.update_contact(
        cconn,
        "Sam Reed",
        "carrier",
        phones=["+201009999999"],
        tags=[],
        notes="Now on days",
        actor="ops",
    )
    assert updated["changed"] == ["phones", "tags", "notes"]
    assert updated["phones"] == ["+201009999999"]
    assert updated["emails"] == ["sam@nilehaulage.example", "dispatch@nilehaulage.example"]
    assert updated["tags"] == []
    again = contacts.update_contact(cconn, "Sam Reed", "carrier", notes="Now on days")
    assert again["changed"] == []
    actions = [
        entry["action"]
        for entry in cconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'contact' ORDER BY id"
        )
    ]
    assert actions == ["contact.created", "contact.updated"]


def test_update_refuses_losing_last_channel(cconn: sqlite3.Connection) -> None:
    contacts.create_contact(cconn, "Mona Adel", "customer", emails=["mona@delta.example"])
    with pytest.raises(ValidationError, match="at least one email or phone"):
        contacts.update_contact(cconn, "Mona Adel", "customer", emails=[])
    assert contacts.get_contact(cconn, "Mona Adel", "customer")["emails"] == ["mona@delta.example"]
    swapped = contacts.update_contact(
        cconn, "Mona Adel", "customer", emails=[], phones=["+201112223333"]
    )
    assert swapped["changed"] == ["emails", "phones"]


def test_update_rename_and_kind_move(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(cconn, "Mona Adel", "customer", emails=["mona@delta.example"])
    with pytest.raises(ConflictError, match="already exists"):
        contacts.update_contact(
            cconn, "Sam Reed", "carrier", new_name="Mona Adel", new_kind="customer"
        )
    moved = contacts.update_contact(
        cconn, "Sam Reed", "carrier", new_name="Samuel Reed", new_kind="other"
    )
    assert moved["changed"] == ["name", "kind"]
    assert contacts.get_contact(cconn, "Samuel Reed", "other")["id"] == moved["id"]
    with pytest.raises(NotFoundError, match="carrier contact not found"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")


def test_archive_hides_and_reactivate_restores(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    archived = contacts.archive_contact(cconn, "Sam Reed", "carrier", actor="ops")
    assert archived["status"] == "archived" and archived["changed"] is True
    assert contacts.archive_contact(cconn, "Sam Reed", "carrier")["changed"] is False
    assert contacts.list_contacts(cconn) == []
    assert [entry["name"] for entry in contacts.list_contacts(cconn, status="archived")] == [
        "Sam Reed"
    ]
    assert contacts.search_contacts(cconn, "reed") == []
    assert [
        entry["name"] for entry in contacts.search_contacts(cconn, "reed", include_archived=True)
    ] == ["Sam Reed"]
    with pytest.raises(StateError, match="archived; reactivate"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", notes="Back soon")
    with pytest.raises(ConflictError, match="archived, reactivate"):
        contacts.create_contact(cconn, "Sam Reed", "carrier", phones=["+201001234567"])
    restored = contacts.reactivate_contact(cconn, "Sam Reed", "carrier")
    assert restored["status"] == "active" and restored["changed"] is True
    assert restored["phones"] == ["+201001234567", "01009876543"]
    assert contacts.reactivate_contact(cconn, "Sam Reed", "carrier")["changed"] is False
