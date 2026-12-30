"""Adversarial review round 10: count policies, portal packs, EDI.

Each defect test was written against the behaviour first and failed
before its fix; race tests use the two-connection sync hook from
``review_round4_helpers`` and assert exactly one winner (or an
idempotent single effect) with typed errors for the loser.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from counts_helpers import seed_warehouse
from frostline import (
    count_policies,
    count_policies_reports,
    edi,
    edi_reports,
    portal,
)
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from helpers import seed_customer, seed_product
from review_round4_helpers import assert_one_winner, query, race, sync_at_transaction

ISA = "ISA*00**00**ZZ*{sender}*ZZ*FROSTLINE*261226*0930*U*00401*{control}*0*P*:"
GS = "GS*OW*ACME-ERP*FROSTLINE*20261226*0930*1*X*004010"
JAN = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


def make_policy(conn: sqlite3.Connection, code: str = "STD") -> dict[str, Any]:
    return count_policies.create_policy(
        conn,
        code=code,
        name="Standard programme",
        window_days=90,
        a_min_velocity_units=500,
        b_min_velocity_units=100,
        a_frequency_days=30,
        b_frequency_days=90,
        c_frequency_days=180,
        tolerance_bps=200,
        count_minutes=45,
    )


def active_policy(conn: sqlite3.Connection, code: str = "STD") -> dict[str, Any]:
    make_policy(conn, code)
    return count_policies.activate_policy(conn, code)


def transaction(reference: str, *body: str, control: str = "0001") -> list[str]:
    segments = [f"ST*940*{control}", f"W05*N*{reference}", *body]
    segments.append(f"SE*{len(segments) + 1}*{control}")
    return segments


def order_body(customer: str = "ACME", sku: str = "SKU-1", qty: object = 40) -> list[str]:
    return [f"N1*DE*Acme Foods*92*{customer}", "LX*1", f"W01*{qty}*CA*SK*{sku}"]


def make_940(
    *transactions: list[str],
    control: str = "000000001",
    sender: str = "ACME-ERP",
    trailer: list[str] | None = None,
) -> str:
    segments = [ISA.format(sender=sender, control=control), GS]
    for entry in transactions:
        segments.extend(entry)
    if trailer is None:
        trailer = [f"GE*{len(transactions)}*1", f"IEA*1*{control}"]
    segments.extend(trailer)
    return "".join(f"{segment}~\n" for segment in segments)


def edi_warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    customer_id = seed_customer(conn, "ACME")
    seed_product(conn, customer_id, "SKU-1")
    conn.commit()
    return conn


def shipped_order(conn: sqlite3.Connection, reference: str = "ORD-1001") -> None:
    customer_id = seed_customer(conn, "ACME")
    seed_product(conn, customer_id, "SKU-1")
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at, shipped_at, "
        "carrier, tracking) VALUES (?, ?, 'shipped', '2026-12-20T08:00:00Z', "
        "'2026-12-26T08:00:00Z', 'FASTCOLD', 'TRACK-99')",
        (customer_id, reference),
    )
    conn.commit()


# ------------------------------------------------------------- count policies


def test_count_as_of_hostile_types_are_typed(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    active_policy(conn)
    for bad in (20261226, datetime(2026, 12, 26, 8, 0), True, ["2026-12-26"]):
        with pytest.raises(ValidationError):
            count_policies.classify_locations(conn, as_of=bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            count_policies_reports.compliance_report(conn, as_of=bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        count_policies_reports.variance_analytics(
            conn,
            period_start=20260101,
            period_end="2026-01-31",  # type: ignore[arg-type]
        )


def test_count_date_arithmetic_at_calendar_edges(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    active_policy(conn)
    # Window start before year 1 and horizon past year 9999 must not
    # leak OverflowError; both clamp to the calendar edge.
    early = count_policies.classify_locations(conn, as_of="0001-01-15")
    assert early["window_start"] == "0001-01-01"
    due = count_policies.due_locations(conn, as_of="9999-12-31", horizon_days=3650)
    assert due  # never-counted locations are due
    # A count completed near the calendar end: due date clamps.
    conn.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at, counted_by) "
        "VALUES (1, 'completed', '9999-12-01T08:00:00Z', '9999-12-01T09:00:00Z', 'sam')"
    )
    conn.commit()
    rows = count_policies.classify_locations(conn, as_of="9999-12-31")["locations"]
    counted = next(row for row in rows if row["location_id"] == 1)
    assert counted["due_date"] == "9999-12-31"
    assert counted["is_due"] is False


def test_count_tasks_skip_satisfied_and_inactive_locations(
    conn: sqlite3.Connection,
) -> None:
    seed_warehouse(conn)
    active_policy(conn)
    generated = count_policies.generate_schedule(conn, as_of="2026-12-26")
    assert generated["summary"]["created"] >= 2
    # Location 1 gets counted after scheduling; location 2 is retired.
    conn.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at, counted_by) "
        "VALUES (1, 'completed', '2999-01-01T08:00:00Z', '2999-01-01T09:00:00Z', 'sam')"
    )
    conn.execute("UPDATE locations SET status = 'decommissioned' WHERE id = 2")
    conn.commit()
    result = count_policies.create_count_tasks(conn, as_of="2026-12-27")
    tasked = {task["location_code"] for task in result["tasks"]}
    assert "A-01-1" not in tasked
    assert "A-01-2" not in tasked
    statuses = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT locations.code, items.status FROM count_schedule_items items "
            "JOIN locations ON locations.id = items.location_id"
        )
    }
    assert statuses["A-01-1"] == "completed"
    assert statuses["A-01-2"] == "scheduled"


def test_count_double_activation_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    seed_warehouse(seed)
    make_policy(seed, "AAA")
    make_policy(seed, "BBB")
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: count_policies.activate_policy(c, "AAA"),
            lambda c: count_policies.activate_policy(c, "BBB"),
        ],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM count_policies WHERE status = 'active'") == [(1,)]


def test_count_double_generate_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    seed_warehouse(seed)
    active_policy(seed)
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: count_policies.generate_schedule(c, as_of="2026-12-26"),
            lambda c: count_policies.generate_schedule(c, as_of="2026-12-26"),
        ],
    )
    assert not any(isinstance(item, BaseException) for item in outcomes), outcomes
    created = sum(item["summary"]["created"] for item in outcomes)
    items = query(path, "SELECT COUNT(*) FROM count_schedule_items")[0][0]
    assert created == items > 0


# --------------------------------------------------------------------- portal


def export_pack(conn: sqlite3.Connection, target: Path) -> dict[str, Any]:
    seed_customer(conn, "ACME")
    conn.commit()
    return portal.export_statement_pack(conn, "ACME", target, **JAN)


def test_portal_verify_rejects_stripped_or_duplicated_manifest(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "pack"
    export_pack(conn, target)
    assert portal.verify_statement_pack(target)["ok"] is True
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))

    stripped = dict(manifest, files=[], content_sha256=hashlib.sha256(b"").hexdigest())
    (target / "manifest.json").write_text(json.dumps(stripped), encoding="utf-8")
    result = portal.verify_statement_pack(target)
    assert result["ok"] is False
    assert any("statement.json" in problem for problem in result["problems"])

    duplicated = dict(manifest, files=[*manifest["files"], manifest["files"][0]])
    (target / "manifest.json").write_text(json.dumps(duplicated), encoding="utf-8")
    result = portal.verify_statement_pack(target)
    assert result["ok"] is False
    assert any("duplicate" in problem for problem in result["problems"])

    self_entry = dict(
        manifest,
        files=[*manifest["files"], {"name": "manifest.json", "bytes": 1, "sha256": "0" * 64}],
    )
    (target / "manifest.json").write_text(json.dumps(self_entry), encoding="utf-8")
    assert portal.verify_statement_pack(target)["ok"] is False


def test_portal_verify_rejects_symlinked_member(conn: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "pack"
    export_pack(conn, target)
    outside = tmp_path / "outside.json"
    outside.write_bytes((target / "statement.json").read_bytes())
    (target / "statement.json").unlink()
    (target / "statement.json").symlink_to(outside)
    result = portal.verify_statement_pack(target)
    assert result["ok"] is False
    assert any("symlink" in problem for problem in result["problems"])


def test_portal_export_hostile_paths_and_types(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_customer(conn, "ACME")
    conn.commit()
    target = tmp_path / "pack"
    target.mkdir()
    (target / "statement.json").mkdir()  # a directory where a file belongs
    with pytest.raises((ConflictError, ValidationError)):
        portal.export_statement_pack(conn, "ACME", target, overwrite=True, **JAN)
    with pytest.raises(ValidationError):
        portal.export_statement_pack(conn, "ACME", 42, **JAN)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        portal.export_statement_pack(
            conn,
            "ACME",
            tmp_path / "p2",
            overwrite="yes",
            **JAN,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        portal.verify_statement_pack(42)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        portal.build_statement_pack(conn, "ACME", period_start=20260101, period_end="2026-01-31")  # type: ignore[arg-type]


def test_portal_double_registration_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    seed_customer(seed, "ACME")
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: portal.export_statement_pack(c, "ACME", tmp_path / "a", **JAN),
            lambda c: portal.export_statement_pack(c, "ACME", tmp_path / "b", **JAN),
        ],
    )
    assert not any(isinstance(item, BaseException) for item in outcomes), outcomes
    assert outcomes[0]["number"] == outcomes[1]["number"]
    assert sorted(item["regenerated"] for item in outcomes) == [False, True]
    assert query(path, "SELECT COUNT(*) FROM portal_packs") == [(1,)]


# ------------------------------------------------------------------------ edi


def test_edi_huge_digit_fields_do_not_crash() -> None:
    huge = "9" * 5000
    text = make_940(
        transaction(
            "ORD-1001",
            "N1*DE*Acme Foods*92*ACME",
            f"LX*{huge}",
            f"W01*{huge}*CA*SK*SKU-1",
        )
    )
    parsed = edi.parse_940(text)
    (entry,) = parsed["transactions"]
    assert entry["errors"]
    assert entry["order"]["lines"] == []


def test_edi_unicode_digits_are_not_numbers() -> None:
    with pytest.raises(ValidationError):
        edi.parse_940(make_940(transaction("ORD-1001", *order_body()), control="١٢٣"))
    parsed = edi.parse_940(make_940(transaction("ORD-1001", *order_body(qty="٤٠"))))
    (entry,) = parsed["transactions"]
    assert entry["errors"]
    assert entry["order"]["lines"] == []


def test_edi_transactions_after_trailers_are_rejected(conn: sqlite3.Connection) -> None:
    edi_warehouse(conn)
    segments = [
        ISA.format(sender="ACME-ERP", control="000000001"),
        GS,
        "GE*0*1",
        "IEA*1*000000001",
        *transaction("ORD-1001", *order_body()),
    ]
    text = "".join(f"{segment}~\n" for segment in segments)
    summary = edi.stage_940(conn, text)
    assert summary["status"] == "rejected"
    assert summary["envelope_errors"]
    with pytest.raises(StateError):
        edi.apply_interchange(conn, summary["interchange_id"])


def test_edi_duplicate_transaction_control_and_trailer() -> None:
    text = make_940(
        transaction("ORD-1001", *order_body(), control="0001"),
        transaction("ORD-1002", *order_body(), control="0001"),
        trailer=["GE*2*1", "GE*2*1", "IEA*1*000000001"],
    )
    parsed = edi.parse_940(text)
    assert parsed["envelope_errors"]
    assert parsed["transactions"][1]["errors"]


def test_edi_control_characters_and_sender_shape() -> None:
    with pytest.raises(ValidationError):
        edi.parse_940(
            make_940(
                transaction(
                    "ORD-1001",
                    *order_body(),
                ),
                sender="A" * 16,
            )
        )
    with pytest.raises(ValidationError):
        edi.parse_940(make_940(transaction("ORD-1001", *order_body()), sender="ACME ERP"))
    note = transaction("ORD-1001", *order_body(), "NTE*GEN*bad\x00note")
    with pytest.raises(ValidationError):
        edi.parse_940(make_940(note))


def test_edi_oversized_file_is_typed() -> None:
    filler = "NTE*GEN*" + "x" * 100 + "~\n"
    text = make_940(transaction("ORD-1001", *order_body())) + filler * 30000
    with pytest.raises(ValidationError):
        edi.parse_940(text)


def test_edi_stage_hostile_arguments(conn: sqlite3.Connection, tmp_path: Path) -> None:
    edi_warehouse(conn)
    text = make_940(transaction("ORD-1001", *order_body()))
    with pytest.raises(ValidationError):
        edi.stage_940(conn, text, source_name=42)  # type: ignore[arg-type]
    bad = tmp_path / "bad.edi"
    bad.write_bytes(b"\xff\xfe\x00not utf-8")
    with pytest.raises(ValidationError):
        edi.stage_940_file(conn, bad)
    with pytest.raises(ValidationError):
        edi.stage_940_file(conn, 42)  # type: ignore[arg-type]


def test_edi_ack_identity_fields_not_truncated(conn: sqlite3.Connection) -> None:
    reference = "ORD-" + "1" * 40
    shipped_order(conn, reference)
    advice = edi_reports.generate_945(conn, reference)
    assert f"W06*{reference}*ACME~" in advice["text"]
    with pytest.raises(ValidationError):
        edi_reports.generate_945(conn, reference, sender_id=42)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        edi_reports.generate_945(conn, reference, receiver_id="BAD\x01ID")


def test_edi_double_stage_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    edi_warehouse(seed)
    seed.close()
    text = make_940(transaction("ORD-1001", *order_body()))
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [lambda c: edi.stage_940(c, text), lambda c: edi.stage_940(c, text)],
    )
    assert_one_winner(outcomes, ConflictError)
    assert query(path, "SELECT COUNT(*) FROM edi_interchanges") == [(1,)]


def test_edi_double_apply_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    edi_warehouse(seed)
    staged = edi.stage_940(seed, make_940(transaction("ORD-1001", *order_body())))
    seed.commit()
    seed.close()
    sync_at_transaction(monkeypatch)
    interchange_id = staged["interchange_id"]
    outcomes = race(
        path,
        [
            lambda c: edi.apply_interchange(c, interchange_id),
            lambda c: edi.apply_interchange(c, interchange_id),
        ],
    )
    assert not any(isinstance(item, BaseException) for item in outcomes), outcomes
    assert query(path, "SELECT COUNT(*) FROM orders WHERE reference = 'ORD-1001'") == [(1,)]


def test_edi_double_ack_control_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "race.db"
    seed = db_module.connect(path)
    shipped_order(seed)
    seed.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda c: edi_reports.generate_945(c, "ORD-1001"),
            lambda c: edi_reports.generate_945(c, "ORD-1001"),
        ],
    )
    assert not any(isinstance(item, BaseException) for item in outcomes), outcomes
    controls = {item["control_number"] for item in outcomes}
    assert len(controls) == 2
    assert query(path, "SELECT COUNT(*) FROM edi_acknowledgements") == [(2,)]


def test_count_policy_date_object_still_accepted(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    active_policy(conn)
    result = count_policies.classify_locations(conn, as_of=date(2026, 12, 26))
    assert result["as_of"] == "2026-12-26"
