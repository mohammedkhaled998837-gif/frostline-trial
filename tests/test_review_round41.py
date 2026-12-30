"""Adversarial review of the customer hold register (round 41)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import catalog, customerhold
from frostline import db as db_module
from frostline.customerhold_schema import apply_customerhold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_customerhold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="GLOBEX", name="Globex Retail", billing_terms_days=30)
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Export licence under review",
    **kwargs: object,
) -> dict:
    return customerhold.place_hold(
        conn,
        "ACME",
        reason,
        actor="compliance",
        **kwargs,  # type: ignore[arg-type]
    )


def test_nontext_stored_fields_fail_closed_as_incoherent(
    hconn: sqlite3.Connection,
) -> None:
    # Blob or integer stored fields must read as an incoherent
    # row, never as caller-style validation or, worse, as a
    # clean empty value. Category and severity shapes are staged
    # with checks ignored, the way a hand-restored file could
    # carry them; review_by 0 and an empty blob are the falsy
    # shapes an ``or None`` shortcut would wave through.
    hold = _hold(hconn, review_by="2027-01-15")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    for column, value in (
        ("customer_code", b"ACME"),
        ("category", b"compliance"),
        ("severity", 3),
        ("reason", b"Export licence"),
        ("note", b"copy on file"),
        ("review_by", 20270115),
        ("review_by", 0),
        ("review_by", b""),
        ("release_note", b"done"),
    ):
        hconn.execute(
            f"UPDATE customer_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            customerhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            customerhold.refuse_if_customer_held(hconn, "ACME")
        hconn.execute(
            f"UPDATE customer_holds SET {column} = ? WHERE id = ?",
            (
                {
                    "customer_code": "ACME",
                    "category": "compliance",
                    "severity": "major",
                    "reason": "Export licence under review",
                    "note": "",
                    "review_by": "2027-01-15",
                    "release_note": "",
                }[column],
                hold["id"],
            ),
        )
        hconn.commit()
    assert customerhold.get_hold(hconn, hold["id"])["status"] == "active"


def test_noncanonical_stored_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    # A padded, tabbed, lookalike-padded, or lowercase stored
    # code never matches through COLLATE NOCASE, so matching
    # first would let the hold vanish from check, placing, and
    # the serving guard. Every stored row is judged first, so
    # each shape fails closed instead.
    hold = _hold(hconn)
    for stored in (" ACME ", "\tACME", "AC\u200bME", "acme"):
        hconn.execute(
            "UPDATE customer_holds SET customer_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            customerhold.check_customer_hold(hconn, "ACME")
        with pytest.raises(DatabaseError, match="incoherent"):
            customerhold.refuse_if_customer_held(hconn, "ACME")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, "Paperwork missing")
    hconn.execute(
        "UPDATE customer_holds SET customer_code = 'ACME' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    assert customerhold.check_customer_hold(hconn, "ACME")["on_hold"] is True


def test_two_active_holds_incoherent_release_repairs(
    hconn: sqlite3.Connection,
) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can stack a second active hold:
    # the partial unique index refuses it, so staging drops the
    # index the way a restored file could lack it.
    hconn.execute("DROP INDEX idx_customer_holds_active_identity")
    cursor = hconn.execute(
        "INSERT INTO customer_holds (customer_code, category, severity, reason, "
        "note, review_by, status, created_at, created_by, updated_at, "
        "updated_by, released_at, released_by, release_note) "
        "SELECT customer_code, category, severity, 'Second fence', note, "
        "review_by, status, created_at, created_by, updated_at, updated_by, "
        "released_at, released_by, release_note FROM customer_holds WHERE id = ?",
        (first["id"],),
    )
    second_id = int(cursor.lastrowid or 0)
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        customerhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        customerhold.list_holds(hconn)
    with pytest.raises(DatabaseError, match="already has active hold"):
        customerhold.check_customer_hold(hconn, "ACME")
    with pytest.raises(DatabaseError, match="already has active hold"):
        customerhold.refuse_if_customer_held(hconn, "ACME")
    # Releasing judges only the hold being released, so it stays
    # open as the repair path and the set reads clean afterwards.
    released = customerhold.release_hold(hconn, second_id, actor="compliance")
    assert released["status"] == "released"
    assert customerhold.check_customer_hold(hconn, "ACME")["hold"]["id"] == first["id"]


def test_orphan_hold_fences_while_reads_refuse(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    hconn.execute(
        "UPDATE customer_holds SET customer_code = 'INITECH' WHERE id = ?",
        (hold["id"],),
    )
    hconn.commit()
    # The serving guard does not consult the register, so the
    # orphan still fences its customer; reads that name the
    # customer refuse it as unknown, and releasing stays open
    # as the repair path.
    with pytest.raises(StateError, match="under a major compliance service hold"):
        customerhold.refuse_if_customer_held(hconn, "INITECH")
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.get_hold(hconn, hold["id"])
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.check_customer_hold(hconn, "INITECH")
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.list_holds(hconn, customer_code="GLOBEX")
    released = customerhold.release_hold(hconn, hold["id"], actor="compliance")
    assert released["status"] == "released"
    customerhold.refuse_if_customer_held(hconn, "INITECH")
    # The released orphan is history now, but list still judges
    # every grouped customer against the register, so it keeps
    # refusing until the customer exists; per-customer doors
    # for real customers are unaffected. Same shape as the
    # shared hold-service core the other registers use.
    with pytest.raises(NotFoundError, match="customer"):
        customerhold.list_holds(hconn, customer_code="GLOBEX")
    assert customerhold.check_customer_hold(hconn, "GLOBEX")["on_hold"] is False


def test_caller_fields_judged_before_stored_state(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    customerhold.release_hold(hconn, hold["id"], actor="compliance")
    # Bad caller input is a validation error even when the hold
    # is missing or released, and a hostile actor or release
    # note is refused before any lookup or no-op shortcut.
    with pytest.raises(ValidationError, match="customer hold severity"):
        customerhold.update_hold(hconn, 999, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        customerhold.update_hold(hconn, hold["id"], review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        customerhold.release_hold(hconn, 999, note="Bad\u202enote")
    with pytest.raises(ValidationError, match="actor"):
        customerhold.release_hold(hconn, hold["id"], actor="bad\u200bactor")
    active = _hold(hconn, "Paperwork missing")
    with pytest.raises(ValidationError, match="actor"):
        customerhold.update_hold(
            hconn, active["id"], reason="Paperwork missing", actor="bad\u200bactor"
        )
    # Invisible and Kelvin-lookalike reasons are refused, while
    # genuine Arabic wording records as typed.
    with pytest.raises(ValidationError, match="customer hold reason"):
        customerhold.place_hold(hconn, "GLOBEX", "Bad\u200breason")
    with pytest.raises(ValidationError, match="customer hold reason"):
        customerhold.place_hold(hconn, "GLOBEX", "Licence \u212a")
    arabic = customerhold.place_hold(hconn, "GLOBEX", "الترخيص قيد المراجعة")
    assert arabic["reason"] == "الترخيص قيد المراجعة"


def test_closed_customer_history_and_register_corruption(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn)
    catalog.set_customer_status(hconn, "ACME", "closed")
    # A closed customer takes no new hold, but its existing
    # hold is history: readable, rewordable, checkable,
    # releasable.
    with pytest.raises(StateError, match="closed"):
        _hold(hconn, "Paperwork missing")
    assert customerhold.get_hold(hconn, hold["id"])["status"] == "active"
    assert customerhold.check_customer_hold(hconn, "ACME")["on_hold"] is True
    moved = customerhold.update_hold(hconn, hold["id"], severity="minor")
    assert moved["changed"] == ["severity"]
    released = customerhold.release_hold(hconn, hold["id"], actor="compliance")
    assert released["status"] == "released"
    assert customerhold.check_customer_hold(hconn, "ACME")["on_hold"] is False
    # A hand-restored register row is not adopted: a lowercase
    # code matched only through COLLATE NOCASE and an unknown
    # status both fail closed as incoherent, while the serving
    # guard still fences on the hold itself.
    customerhold.place_hold(hconn, "GLOBEX", "Paperwork missing", actor="compliance")
    hconn.execute("UPDATE customers SET code = 'globex' WHERE code = 'GLOBEX'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="not canonical"):
        customerhold.check_customer_hold(hconn, "GLOBEX")
    with pytest.raises(StateError, match="under a major compliance service hold"):
        customerhold.refuse_if_customer_held(hconn, "GLOBEX")
    hconn.execute("UPDATE customers SET code = 'GLOBEX' WHERE code = 'globex'")
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    hconn.execute("UPDATE customers SET status = 'vanished' WHERE code = 'GLOBEX'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="unknown status"):
        customerhold.check_customer_hold(hconn, "GLOBEX")


def test_customer_holds_cli_filters_and_clearing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_customerhold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="GLOBEX", name="Globex Retail", billing_terms_days=30)
    conn.close()
    db_path = str(path)
    created = run_json(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "ACME",
        "Export licence under review",
        "--category",
        "compliance",
        "--severity",
        "major",
        "--note",
        "Copy on file",
        "--review-by",
        "2027-01-15",
    )
    run_json(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "GLOBEX",
        "Dispute open",
        "--category",
        "dispute",
        "--severity",
        "major",
    )
    listed = run_json(db_path, capsys, "customer-holds", "list", "--customer", "acme")
    assert [entry["id"] for entry in listed] == [created["id"]]
    cleared = run_json(
        db_path,
        capsys,
        "customer-holds",
        "update",
        str(created["id"]),
        "--note",
        "",
        "--review-by",
        "",
    )
    assert cleared["changed"] == ["note", "review_by"]
    assert cleared["note"] == ""
    assert cleared["review_by"] == ""
    code, _out, err = run_captured(db_path, capsys, "customer-holds", "show", str(10**30))
    assert code == 2
    assert "customer hold id" in err
