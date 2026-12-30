"""Adversarial review round 23: address book contacts.

Angles: search wildcard injection, channel corruption, archive
bypass, hostile inputs. Defect tests were written failing-first;
guards pin behaviour that was already sound.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import contacts
from frostline.contacts_schema import apply_contacts_schema
from frostline.errors import ConflictError, DatabaseError, StateError, ValidationError

KELVIN = "\u212a"  # lowercases to ASCII "k"
BIDI = "\u202e"  # right-to-left override
SURROGATE = "\ud800"


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_contacts_schema(conn)
    yield conn


def _sam(conn: sqlite3.Connection) -> dict:
    return contacts.create_contact(
        conn,
        "Sam Reed",
        "carrier",
        organisation="Nile Haulage",
        emails=["sam@nilehaulage.example"],
        phones=["+201001234567"],
        tags=["reefer"],
        actor="ops",
    )


# --- Unicode folding / spoofing -------------------------------------


def test_kelvin_name_cannot_shadow_ascii_name(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    with pytest.raises(ValidationError, match="contact name"):
        contacts.create_contact(cconn, f"{KELVIN}evin Reed", "carrier", phones=["1234567"])
    # A genuine non-ASCII name is still a name, not an identifier slug.
    created = contacts.create_contact(cconn, "ليلى حسن", "customer", phones=["1234567"])
    assert created["name"] == "ليلى حسن"


def test_kelvin_tag_and_email_do_not_fold_to_ascii(cconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="tag must be"):
        contacts.create_contact(
            cconn, "Tag Guy", "other", phones=["1234567"], tags=[f"{KELVIN}ey-shift"]
        )
    with pytest.raises(ValidationError, match="email"):
        contacts.create_contact(cconn, "Mail Guy", "other", emails=[f"{KELVIN}evin@example.com"])
    assert contacts.list_contacts(cconn, status=None) == []


def test_bidi_and_invisible_characters_refused(cconn: sqlite3.Connection) -> None:
    for bad_name in (f"Sam{BIDI} Reed", "Sam\u200bReed", "Sam\u2060Reed", "Sam\ufeffReed"):
        with pytest.raises(ValidationError, match="contact name"):
            contacts.create_contact(cconn, bad_name, "carrier", phones=["1234567"])
    with pytest.raises(ValidationError, match="organisation"):
        contacts.create_contact(
            cconn, "Org Guy", "other", organisation=f"Acme{BIDI}", phones=["1234567"]
        )
    with pytest.raises(ValidationError, match="notes"):
        contacts.create_contact(
            cconn, "Notes Guy", "other", notes="ring \u2066first", phones=["1234567"]
        )
    with pytest.raises(ValidationError, match="actor"):
        contacts.create_contact(cconn, "Actor Guy", "other", phones=["1234567"], actor=f"op{BIDI}")
    with pytest.raises(ValidationError, match="email"):
        contacts.create_contact(cconn, "Mail Guy", "other", emails=[f"a{BIDI}@example.com"])
    assert contacts.list_contacts(cconn, status=None) == []


def test_surrogates_are_typed_everywhere(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    attempts = [
        lambda: contacts.create_contact(cconn, f"Sam{SURROGATE} Reed", "other", phones=["1234567"]),
        lambda: contacts.create_contact(
            cconn, "Org Guy", "other", organisation=f"Acme{SURROGATE}", phones=["1234567"]
        ),
        lambda: contacts.create_contact(
            cconn, "Notes Guy", "other", notes=f"hi{SURROGATE}", phones=["1234567"]
        ),
        lambda: contacts.create_contact(
            cconn, "Mail Guy", "other", emails=[f"a{SURROGATE}@example.com"]
        ),
        lambda: contacts.create_contact(
            cconn, "Actor Guy", "other", phones=["1234567"], actor=f"op{SURROGATE}"
        ),
        lambda: contacts.search_contacts(cconn, f"sam{SURROGATE}"),
        lambda: contacts.update_contact(cconn, "Sam Reed", "carrier", notes=f"x{SURROGATE}"),
        lambda: contacts.archive_contact(cconn, "Sam Reed", "carrier", actor=f"op{SURROGATE}"),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError):
            attempt()
    # Nothing half-written, and the archive attempt did not land.
    shown = contacts.get_contact(cconn, "Sam Reed", "carrier")
    assert shown["status"] == "active"
    assert [entry["name"] for entry in contacts.list_contacts(cconn, status=None)] == ["Sam Reed"]


def test_control_characters_in_free_text_refused(cconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="organisation"):
        contacts.create_contact(
            cconn, "Org Guy", "other", organisation="Acme\x01Corp", phones=["1234567"]
        )
    with pytest.raises(ValidationError, match="notes"):
        contacts.create_contact(
            cconn, "Notes Guy", "other", notes="ring\x07first", phones=["1234567"]
        )
    # Notes may still span lines.
    created = contacts.create_contact(
        cconn, "Notes Guy", "other", notes="line one\nline two", phones=["1234567"]
    )
    assert created["notes"] == "line one\nline two"


# --- Channel shape ---------------------------------------------------


def test_phone_leading_noise_is_not_a_number(cconn: sqlite3.Connection) -> None:
    for bad in ("-201001234567", "+-201001234567", "...1234567", "1234567-"):
        with pytest.raises(ValidationError, match="phone must be"):
            contacts.create_contact(cconn, "Phone Guy", "other", phones=[bad])
    assert contacts.list_contacts(cconn, status=None) == []


def test_email_dot_corruption_refused(cconn: sqlite3.Connection) -> None:
    for bad in (
        "a..b@example.com",
        ".a@example.com",
        "a.@example.com",
        "a@example..com",
        "a@.example.com",
        "a@example.com.",
    ):
        with pytest.raises(ValidationError, match="email"):
            contacts.create_contact(cconn, "Mail Guy", "other", emails=[bad])
    assert contacts.list_contacts(cconn, status=None) == []


# --- Search ----------------------------------------------------------


def test_search_query_is_judged_and_spacing_collapsed(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    assert [entry["name"] for entry in contacts.search_contacts(cconn, "Sam  Reed")] == ["Sam Reed"]
    for bad in ("sam\x01", f"sam{BIDI}", "sam\u200b"):
        with pytest.raises(ValidationError, match="search query"):
            contacts.search_contacts(cconn, bad)


def test_search_wildcards_stay_literal(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(
        cconn, "Under_score", "other", organisation="100% Cold", phones=["1234567"]
    )
    assert [e["name"] for e in contacts.search_contacts(cconn, "%")] == ["Under_score"]
    assert [e["name"] for e in contacts.search_contacts(cconn, "_")] == ["Under_score"]
    assert contacts.search_contacts(cconn, "\\") == []
    assert contacts.search_contacts(cconn, "' OR 1=1 --") == []


# --- Corrupt rows fail closed ---------------------------------------


def test_contact_without_channels_is_incoherent(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    cconn.execute("DELETE FROM contact_methods")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.list_contacts(cconn)


def test_corrupt_channels_and_tags_fail_closed(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    cconn.execute("DELETE FROM contact_methods")
    cconn.execute(
        "INSERT INTO contact_methods (contact_id, method_type, value, position) "
        "VALUES (1, 'email', 'not-an-email', 0), (1, 'phone', 'abc', 0)"
    )
    cconn.execute("INSERT INTO contact_tags VALUES (1, 'Reefer'), (1, 'BAD TAG')")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")
    # A notes-only edit must not bless corrupt channels by keeping them.
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", notes="x")
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.archive_contact(cconn, "Sam Reed", "carrier")
    row = cconn.execute("SELECT status, notes FROM contacts WHERE id = 1").fetchone()
    assert (row["status"], row["notes"]) == ("active", "")


def test_duplicate_channel_positions_are_incoherent(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    cconn.execute(
        "INSERT INTO contact_methods (contact_id, method_type, value, position) "
        "VALUES (1, 'email', 'dispatch@nilehaulage.example', 0)"
    )
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")


def test_oversized_channel_list_is_incoherent(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    for index in range(11):
        cconn.execute(
            "INSERT INTO contact_methods (contact_id, method_type, value, position) "
            "VALUES (1, 'phone', ?, ?)",
            (f"12345{index:02d}", index + 1),
        )
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")


def test_noncanonical_stored_name_and_stamps_are_incoherent(
    cconn: sqlite3.Connection,
) -> None:
    _sam(cconn)
    cconn.execute("UPDATE contacts SET name = 'Sam  Reed' WHERE id = 1")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.list_contacts(cconn)
    cconn.execute("UPDATE contacts SET name = 'Sam Reed', created_at = 'garbage' WHERE id = 1")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        contacts.get_contact(cconn, "Sam Reed", "carrier")


# --- Archive bypass guards (already sound) ---------------------------


def test_archived_contact_cannot_be_edited_or_shadowed(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    contacts.create_contact(cconn, "Mona Adel", "customer", emails=["mona@delta.example"])
    contacts.archive_contact(cconn, "Sam Reed", "carrier")
    with pytest.raises(StateError, match="archived"):
        contacts.update_contact(cconn, "Sam Reed", "carrier", new_name="Samuel Reed")
    with pytest.raises(ConflictError, match="already exists"):
        contacts.update_contact(
            cconn, "Mona Adel", "customer", new_name="Sam Reed", new_kind="carrier"
        )
    with pytest.raises(ConflictError, match="archived, reactivate"):
        contacts.create_contact(cconn, "sam reed", "carrier", phones=["1234567"])
    assert contacts.search_contacts(cconn, "reed") == []


def test_lookup_spelling_does_not_rename(cconn: sqlite3.Connection) -> None:
    _sam(cconn)
    updated = contacts.update_contact(cconn, "sam  reed", "CARRIER", notes="north gate")
    assert updated["name"] == "Sam Reed"
    assert updated["changed"] == ["notes"]
