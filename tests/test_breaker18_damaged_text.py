"""Breaker-18 stops: damaged names accepted outside file imports.

A cp1256-misread double-encoded customer name pasted into the
screen /setup form was stored garbled with no warning -- the
double-encoding detector guarded imports but not direct entry --
and an imported name carrying U+202E RIGHT-TO-LEFT OVERRIDE was
stored with the override intact, able to reorder how the name
displays against what is on file. Both are now refused by field
at the shared text boundary every entry path funnels through,
while genuine Urdu-style text stores character-exact.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import transfer, webui_setup
from frostline.catalog import create_customer
from frostline.errors import ValidationError

CP1256_MOJIBAKE_NAME = "شركة النيل للتبريد".encode().decode("cp1256")
BIDI_NAME = "شركة \u202eالنيل\u202c للتبريد 18"  # noqa: RUF001 - the override itself
URDU_NAME = "طپش اور شرط، حظ؟ مخزن الشمال"


def _customer_form(code: str, name: str) -> dict[str, str]:
    return {
        "action": "customer",
        "code": code,
        "name": name,
        "email": "",
        "phone": "",
        "billing_terms_days": "17",
        "credit_limit": "",
    }


def _stored_name(conn: sqlite3.Connection, code: str) -> str | None:
    row = conn.execute("SELECT name FROM customers WHERE code = ?", (code,)).fetchone()
    return None if row is None else str(row["name"])


def test_screen_setup_refuses_mojibake_customer_name_by_field(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.handle_setup_post(
        conn, _customer_form("SCREEN18", CP1256_MOJIBAKE_NAME), actor="sam"
    )
    assert "customer name looks like Arabic text damaged by double encoding" in body
    assert "Nothing was saved" in body
    assert _stored_name(conn, "SCREEN18") is None


def test_screen_setup_refuses_bidi_override_in_customer_name(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.handle_setup_post(conn, _customer_form("BIDI18", BIDI_NAME), actor="sam")
    assert "customer name must not contain direction-override characters (U+202E)" in body
    assert _stored_name(conn, "BIDI18") is None


def test_imported_bidi_override_name_is_refused_not_stored(
    conn: sqlite3.Connection,
) -> None:
    text = f"code,name,billing_terms_days\nBIDI18,{BIDI_NAME},17\n"
    summary = transfer.import_csv(conn, "customers", text)
    assert summary["applied"] is False
    assert "direction-override" in summary["errors"][0]["error"]
    assert _stored_name(conn, "BIDI18") is None


def test_replacement_character_name_is_refused_by_field(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.handle_setup_post(conn, _customer_form("LOST18", "شركة �النيل"), actor="sam")
    assert "customer name contains the replacement character" in body
    assert _stored_name(conn, "LOST18") is None


def test_genuine_urdu_style_name_stores_character_exact(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.handle_setup_post(conn, _customer_form("URDU18", URDU_NAME), actor="sam")
    assert "Customer URDU18 added" in body
    assert _stored_name(conn, "URDU18") == URDU_NAME


def test_mojibake_refusal_names_the_field_for_direct_callers(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError, match="customer name looks like"):
        create_customer(conn, code="MOJI18", name=CP1256_MOJIBAKE_NAME, billing_terms_days=17)
    assert _stored_name(conn, "MOJI18") is None
