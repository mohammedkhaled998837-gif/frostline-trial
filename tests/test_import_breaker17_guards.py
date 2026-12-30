"""Breaker-17 stops: cp1256 mojibake, one-letter garble, blank kind.

A customers file whose Arabic name had been through the
Arabic-locale spreadsheet path -- UTF-8 bytes misread as
Windows-1256 and re-saved, ``ط§ظ„ظ†ظٹظ„`` for ``النيل`` -- imported
with zero problems and the garbled name on file, because the
double-encoding detector only knew the Windows-1252 family. A
single garbled letter at the end of a sound name also slipped
through its two-pair threshold. Both are now refused by line and
field with nothing written, while genuine Arabic (including
zero-width joiners and Arabic punctuation after ``ط``/``ظ``) and
Latin names carrying ``Ø`` store character-exact.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import transfer
from frostline.errors import ValidationError
from helpers import seed_chamber, seed_location

CUSTOMERS_HEADER = "code,name,billing_terms_days\n"
CP1256_MOJIBAKE_NAME = "شركة النيل للتبريد".encode().decode("cp1256")


def customer_codes(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT code FROM customers")]


def test_cp1256_double_encoded_arabic_name_is_refused_by_line_and_field(
    conn: sqlite3.Connection,
) -> None:
    text = CUSTOMERS_HEADER + f"MOJI17,{CP1256_MOJIBAKE_NAME},17\n"
    with pytest.raises(ValidationError) as caught:
        transfer.import_csv(conn, "customers", text)
    message = str(caught.value)
    assert "line 2" in message
    assert "'name'" in message
    assert "double encoding" in message
    assert "Nothing was imported" in message
    assert "MOJI17" not in customer_codes(conn)


def test_cp1256_mojibake_anywhere_refuses_the_whole_file(
    conn: sqlite3.Connection,
) -> None:
    text = (
        CUSTOMERS_HEADER
        + "GOOD17,شركة التبريد الحديثة,17\n"
        + f"MOJI17,{CP1256_MOJIBAKE_NAME},17\n"
    )
    with pytest.raises(ValidationError, match="line 3"):
        transfer.import_csv(conn, "customers", text, skip_errors=True)
    assert "GOOD17" not in customer_codes(conn)
    assert "MOJI17" not in customer_codes(conn)


def test_single_garbled_letter_tail_is_refused(
    conn: sqlite3.Connection,
) -> None:
    # One Windows-1252 pair at the end of a sound Arabic name, and
    # one Windows-1256 pair: each is a single damaged letter, and
    # neither may be stored garbled in silence.
    cases = (("TAIL17", "مخزن Ù†"), ("TAIL18", "مخزن ط´"))  # noqa: RUF001 - the garble itself
    for code, name in cases:
        text = CUSTOMERS_HEADER + f"{code},{name},17\n"
        with pytest.raises(ValidationError, match="double encoding"):
            transfer.import_csv(conn, "customers", text)
        assert code not in customer_codes(conn)


def test_legit_names_are_stored_character_exact(
    conn: sqlite3.Connection,
) -> None:
    # Arabic with a zero-width non-joiner and a genuine Latin Ø,
    # and Arabic punctuation straight after ط/ظ, are not garble.
    text = (
        CUSTOMERS_HEADER + "CTL17,مخازن‌الشمال Østergaard,17\n" + "PUNC17,مخزن الشرط، فرع الحظ؟,30\n"
    )
    summary = transfer.import_csv(conn, "customers", text)
    assert summary["applied"] is True
    names = {row["code"]: row["name"] for row in conn.execute("SELECT code, name FROM customers")}
    assert names["CTL17"] == "مخازن‌الشمال Østergaard"
    assert names["PUNC17"] == "مخزن الشرط، فرع الحظ؟"


def test_blank_kind_for_new_location_is_a_row_error_not_pallet(
    conn: sqlite3.Connection,
) -> None:
    # A shelf or bulk slot whose kind cell was left blank must not
    # silently become a pallet slot: the row is refused by name.

    seed_chamber(conn, "FZ-01", now="2026-01-01T00:00:00Z")
    text = "code,chamber_code,kind\nB17-01-1,FZ-01,\n"
    summary = transfer.import_csv(conn, "locations", text)
    assert summary["applied"] is False
    assert summary["created"] == 0
    assert len(summary["errors"]) == 1
    assert summary["errors"][0]["row"] == 2
    assert "kind is required for a new location" in summary["errors"][0]["error"]
    assert "blank cells are not guessed" in summary["errors"][0]["error"]
    row = conn.execute("SELECT kind FROM locations WHERE code = 'B17-01-1'").fetchone()
    assert row is None


def test_blank_kind_on_update_keeps_the_stated_kind(
    conn: sqlite3.Connection,
) -> None:

    chamber_id = seed_chamber(conn, "FZ-01", now="2026-01-01T00:00:00Z")
    seed_location(conn, chamber_id, "B17-02-1", kind="shelf", now="2026-01-01T00:00:00Z")
    text = "code,chamber_code,kind,capacity_units\nB17-02-1,FZ-01,,40\n"
    summary = transfer.import_csv(conn, "locations", text)
    assert summary["applied"] is True
    assert summary["updated"] == 1
    row = conn.execute(
        "SELECT kind, capacity_units FROM locations WHERE code = 'B17-02-1'"
    ).fetchone()
    assert (row["kind"], row["capacity_units"]) == ("shelf", 40)


def test_stated_kind_for_new_location_still_imports(
    conn: sqlite3.Connection,
) -> None:

    seed_chamber(conn, "FZ-01", now="2026-01-01T00:00:00Z")
    text = "code,chamber_code,kind\nB17-03-1,FZ-01,bulk\n"
    summary = transfer.import_csv(conn, "locations", text)
    assert summary["applied"] is True
    assert summary["created"] == 1
    row = conn.execute("SELECT kind FROM locations WHERE code = 'B17-03-1'").fetchone()
    assert row["kind"] == "bulk"
