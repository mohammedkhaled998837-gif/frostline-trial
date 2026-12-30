"""Round-5 adversarial review: maintenance, error tracking, snapshots.

Concurrency tests use two real connections to one file database and a
sync hook at ``db.transaction`` entry (the round-4 technique): both
writers finish every check they do before opening their transaction,
rendezvous, and only then race for ``BEGIN IMMEDIATE``. State checked
before the transaction is therefore stale in these tests every run;
state re-read inside the transaction serializes correctly.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    chambers,
    error_tracking,
    interchange,
    maintenance,
    maintenance_work,
    sites,
)
from frostline import db as db_module
from frostline.errors import FrostlineError, StateError, ValidationError
from helpers import seed_chamber, seed_sensor


def race(db_path: Path, actions: list[Callable[[sqlite3.Connection], Any]]) -> list[Any]:
    barrier = threading.Barrier(len(actions))
    outcomes: list[Any] = [None] * len(actions)

    def run(index: int, action: Callable[[sqlite3.Connection], Any]) -> None:
        conn = db_module.connect(db_path)
        try:
            barrier.wait(timeout=10)
            outcomes[index] = action(conn)
        except BaseException as exc:  # asserted by the caller
            outcomes[index] = exc
        finally:
            conn.close()

    threads = [
        threading.Thread(target=run, args=(index, action)) for index, action in enumerate(actions)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def sync_at_transaction(monkeypatch: pytest.MonkeyPatch, parties: int = 2) -> None:
    real_transaction = db_module.transaction
    barrier = threading.Barrier(parties)
    lock = threading.Lock()
    entries = 0

    @contextmanager
    def synced(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        nonlocal entries
        with lock:
            entries += 1
            mine = entries
        if mine <= parties:
            barrier.wait(timeout=10)
        with real_transaction(conn) as active:
            yield active

    monkeypatch.setattr(db_module, "transaction", synced)


def assert_one_winner(outcomes: list[Any]) -> None:
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes


def query(path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    conn = db_module.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def maintenance_db(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    seed_chamber(conn, "FZ-01")
    sites.create_site(conn, code="NORTH", name="North cold store")
    maintenance.create_equipment(
        conn,
        code="COMP-1",
        name="Main compressor",
        kind="compressor",
        chamber_code="FZ-01",
        site_code="NORTH",
    )
    conn.close()
    return path


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    seed_chamber(conn, "FZ-01")
    sites.create_site(conn, code="NORTH", name="North cold store")
    maintenance.create_equipment(
        conn,
        code="COMP-1",
        name="Main compressor",
        kind="compressor",
        chamber_code="FZ-01",
        site_code="NORTH",
    )
    yield conn


# -- maintenance races -------------------------------------------------------


def test_retire_races_create_work_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance.set_equipment_status(conn, "COMP-1", status="retired"),
            lambda conn: maintenance_work.create_work_order(
                conn, title="Inspect", equipment_code="COMP-1"
            ),
        ],
    )
    # Exactly one may win: retired equipment must not hold open work.
    assert_one_winner(outcomes)
    assert query(
        path,
        "SELECT e.status, COUNT(w.id) FROM maintenance_equipment e "
        "LEFT JOIN maintenance_work_orders w ON w.equipment_id = e.id "
        "AND w.status IN ('open', 'in_progress') GROUP BY e.status",
    ) in ([("retired", 0)], [("active", 1)])


def test_retire_races_create_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance.set_equipment_status(conn, "COMP-1", status="retired"),
            lambda conn: maintenance.create_plan(
                conn, code="COMP-Q", equipment_code="COMP-1", title="Quarterly", interval_days=90
            ),
        ],
    )
    assert_one_winner(outcomes)
    assert query(
        path,
        "SELECT e.status, COUNT(p.id) FROM maintenance_equipment e "
        "LEFT JOIN maintenance_plans p ON p.equipment_id = e.id AND p.status = 'active' "
        "GROUP BY e.status",
    ) in ([("retired", 0)], [("active", 1)])


def test_double_complete_work_order_applies_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = maintenance_db(tmp_path)
    conn = db_module.connect(path)
    number = maintenance_work.create_work_order(conn, title="Fix", equipment_code="COMP-1")[
        "number"
    ]
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance_work.complete_work_order(conn, number, cost_cents=100),
            lambda conn: maintenance_work.complete_work_order(conn, number, cost_cents=200),
        ],
    )
    assert_one_winner(outcomes)
    assert query(path, "SELECT status, cost_cents FROM maintenance_work_orders") in (
        [("done", 100)],
        [("done", 200)],
    )
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'work.complete'") == [(1,)]


def test_complete_races_cancel_work_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    conn = db_module.connect(path)
    number = maintenance_work.create_work_order(conn, title="Fix", equipment_code="COMP-1")[
        "number"
    ]
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance_work.complete_work_order(conn, number, cost_cents=100),
            lambda conn: maintenance_work.cancel_work_order(
                conn, number, reason="no longer needed"
            ),
        ],
    )
    assert_one_winner(outcomes)
    assert query(path, "SELECT status FROM maintenance_work_orders") in (
        [("done",)],
        [("cancelled",)],
    )


def test_start_races_cancel_work_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    conn = db_module.connect(path)
    number = maintenance_work.create_work_order(conn, title="Fix", equipment_code="COMP-1")[
        "number"
    ]
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance_work.start_work_order(conn, number),
            lambda conn: maintenance_work.cancel_work_order(conn, number),
        ],
    )
    # Start-then-cancel is a valid sequence, so both may succeed; but
    # cancel-then-start must refuse, and the order ends cancelled.
    assert not isinstance(outcomes[1], BaseException), outcomes
    assert not isinstance(outcomes[0], BaseException) or isinstance(outcomes[0], StateError), (
        outcomes
    )
    assert query(path, "SELECT status FROM maintenance_work_orders") == [("cancelled",)]


def test_double_complete_plan_rolls_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    conn = db_module.connect(path)
    maintenance.create_plan(
        conn,
        code="COMP-Q",
        equipment_code="COMP-1",
        title="Quarterly",
        interval_days=90,
        last_done_on="2026-10-01",
    )
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance.complete_plan(conn, "COMP-Q", done_on="2026-12-20"),
            lambda conn: maintenance.complete_plan(conn, "COMP-Q", done_on="2026-12-20"),
        ],
    )
    assert_one_winner(outcomes)
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'plan.complete'") == [(1,)]


def test_double_end_downtime_applies_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = maintenance_db(tmp_path)
    conn = db_module.connect(path)
    downtime_id = maintenance_work.log_downtime(
        conn, reason="Compressor trip", equipment_code="COMP-1", started_at="2026-12-20T00:00:00Z"
    )["id"]
    conn.close()
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance_work.end_downtime(
                conn, downtime_id, ended_at="2026-12-20T01:00:00Z"
            ),
            lambda conn: maintenance_work.end_downtime(
                conn, downtime_id, ended_at="2026-12-20T02:00:00Z"
            ),
        ],
    )
    assert_one_winner(outcomes)
    assert query(path, "SELECT COUNT(*) FROM audit_log WHERE action = 'downtime.end'") == [(1,)]


def test_concurrent_duplicate_equipment_is_typed_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = maintenance_db(tmp_path)
    sync_at_transaction(monkeypatch)
    outcomes = race(
        path,
        [
            lambda conn: maintenance.create_equipment(
                conn, code="DOOR-1", name="Door", kind="door"
            ),
            lambda conn: maintenance.create_equipment(
                conn, code="DOOR-1", name="Door", kind="door"
            ),
        ],
    )
    assert_one_winner(outcomes)


# -- maintenance lifecycle ---------------------------------------------------


def test_downtime_cannot_end_in_the_future(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="future"):
        maintenance_work.log_downtime(
            mconn,
            reason="Trip",
            equipment_code="COMP-1",
            started_at="2026-12-20T00:00:00Z",
            ended_at="2999-01-01T00:00:00Z",
        )
    record = maintenance_work.log_downtime(
        mconn, reason="Trip", equipment_code="COMP-1", started_at="2026-12-20T00:00:00Z"
    )
    with pytest.raises(ValidationError, match="future"):
        maintenance_work.end_downtime(mconn, record["id"], ended_at="2999-01-01T00:00:00Z")
    assert maintenance_work.list_downtime(mconn, open_only=True)[0]["id"] == record["id"]


def test_work_order_cannot_complete_before_it_started(mconn: sqlite3.Connection) -> None:
    number = maintenance_work.create_work_order(mconn, title="Fix", equipment_code="COMP-1")[
        "number"
    ]
    maintenance_work.start_work_order(mconn, number)
    with pytest.raises(ValidationError, match="start"):
        maintenance_work.complete_work_order(
            mconn, number, completed_at="2020-01-01T00:00:00Z", cost_cents=100
        )
    assert maintenance_work.get_work_order(mconn, number)["status"] == "in_progress"


def test_plan_last_done_cannot_be_in_the_future(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="future"):
        maintenance.create_plan(
            mconn,
            code="COMP-Q",
            equipment_code="COMP-1",
            title="Quarterly",
            interval_days=90,
            last_done_on="2999-01-01",
        )


def test_calibration_cannot_be_recorded_in_the_future(mconn: sqlite3.Connection) -> None:
    chamber_id = int(mconn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()[0])
    seed_sensor(mconn, chamber_id, "SENS-1")
    with pytest.raises(ValidationError, match="future"):
        maintenance.record_calibration(
            mconn, "SENS-1", calibrated_at="2999-01-01T00:00:00Z", interval_days=90
        )
    assert mconn.execute("SELECT COUNT(*) FROM maintenance_calibrations").fetchone()[0] == 0


def test_calibration_of_retired_sensor_refused(mconn: sqlite3.Connection) -> None:
    chamber_id = int(mconn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()[0])
    seed_sensor(mconn, chamber_id, "SENS-1", status="retired")
    with pytest.raises(StateError, match="retired"):
        maintenance.record_calibration(mconn, "SENS-1", interval_days=90)
    assert mconn.execute("SELECT COUNT(*) FROM maintenance_calibrations").fetchone()[0] == 0


def test_work_order_cannot_be_raised_on_retired_plan(mconn: sqlite3.Connection) -> None:
    maintenance.create_plan(
        mconn, code="COMP-Q", equipment_code="COMP-1", title="Quarterly", interval_days=90
    )
    maintenance.set_plan_status(mconn, "COMP-Q", status="retired")
    with pytest.raises(StateError, match="retired"):
        maintenance_work.create_work_order(mconn, title="Quarterly", plan_code="COMP-Q")


def test_downtime_inherits_work_order_equipment_and_chamber(mconn: sqlite3.Connection) -> None:
    number = maintenance_work.create_work_order(mconn, title="Fix", equipment_code="COMP-1")[
        "number"
    ]
    record = maintenance_work.log_downtime(
        mconn, reason="Trip", work_order_number=number, started_at="2026-12-20T00:00:00Z"
    )
    assert record["equipment_code"] == "COMP-1"
    assert record["chamber_code"] == "FZ-01"


def test_site_cannot_close_with_active_equipment(mconn: sqlite3.Connection) -> None:
    # Equipment points at the site but no chamber is assigned to it, so
    # the chamber/transfer blockers alone do not strand the asset.
    sites.set_site_status(mconn, "NORTH", "inactive")
    with pytest.raises(StateError, match="equipment"):
        sites.set_site_status(mconn, "NORTH", "closed")
    maintenance.set_equipment_status(mconn, "COMP-1", status="retired")
    assert sites.set_site_status(mconn, "NORTH", "closed")["status"] == "closed"


def test_chamber_cannot_decommission_with_active_equipment(mconn: sqlite3.Connection) -> None:
    with pytest.raises(StateError, match="equipment"):
        chambers.update_chamber(mconn, "FZ-01", status="decommissioned")
    maintenance.set_equipment_status(mconn, "COMP-1", status="retired")
    assert chambers.update_chamber(mconn, "FZ-01", status="decommissioned")["status"] == (
        "decommissioned"
    )
    # Listing by the now-dead chamber/site must still find the asset.
    assert [row["code"] for row in maintenance.list_equipment(mconn, chamber_code="FZ-01")] == [
        "COMP-1"
    ]


# -- error tracking ----------------------------------------------------------


class RecordingTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(self, url: str, body: bytes, headers: Any, timeout: float) -> None:
        self.calls.append((url, body, dict(headers), timeout))


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@errors.example.invalid/hook",
        "https://user@errors.example.invalid/hook",
        "https://errors.example.invalid/hook#fragment",
        "https://errors.example.invalid/hook with space",
        "https://errors.example.invalid:99999/hook",
    ],
)
def test_webhook_url_with_credentials_or_junk_is_ignored(url: str) -> None:
    transport = RecordingTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: url}
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is False
    assert transport.calls == []


def test_webhook_token_with_header_injection_is_not_sent() -> None:
    transport = RecordingTransport()
    env = {
        error_tracking.WEBHOOK_URL_ENV: "https://errors.example.invalid/hook",
        error_tracking.WEBHOOK_TOKEN_ENV: "secret\r\nX-Injected: 1",
    }
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is False
    assert transport.calls == []


@pytest.mark.parametrize("raw", ["nan", "NaN", "inf", "-inf", "1e309"])
def test_webhook_timeout_is_always_finite(raw: str) -> None:
    transport = RecordingTransport()
    env = {
        error_tracking.WEBHOOK_URL_ENV: "https://errors.example.invalid/hook",
        error_tracking.WEBHOOK_TIMEOUT_ENV: raw,
    }
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is True
    timeout = transport.calls[0][3]
    assert math.isfinite(timeout)
    assert 0 < timeout <= 30.0


def test_error_report_payload_is_bounded() -> None:
    transport = RecordingTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: "https://errors.example.invalid/hook"}
    context = {"note": "x" * 200_000, "items": [{"detail": "y" * 1000} for _ in range(500)]}
    assert (
        error_tracking.report_error(
            ValueError("boom"), context=context, environ=env, transport=transport
        )
        is True
    )
    body = transport.calls[0][1]
    assert len(body) <= 16_384
    json.loads(body)  # still valid JSON, not a truncated byte string


def test_token_never_leaks_through_message_or_context_values() -> None:
    transport = RecordingTransport()
    token = "hook-secret-value"
    env = {
        error_tracking.WEBHOOK_URL_ENV: "https://errors.example.invalid/hook",
        error_tracking.WEBHOOK_TOKEN_ENV: token,
    }
    exc = ValueError(f"request failed with Authorization: Bearer {token}")
    assert (
        error_tracking.report_error(
            exc, context={"note": f"token was {token}"}, environ=env, transport=transport
        )
        is True
    )
    assert token.encode() not in transport.calls[0][1]


def test_webhook_redirect_is_not_followed_with_credentials() -> None:
    hits: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            hits.append((self.path, self.headers.get("Authorization")))
            if self.path == "/hook":
                self.send_response(302)
                self.send_header("Location", "/target")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

        def do_GET(self) -> None:
            hits.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        env = {
            error_tracking.WEBHOOK_URL_ENV: f"http://127.0.0.1:{port}/hook",
            error_tracking.WEBHOOK_TOKEN_ENV: "hook-secret-value",
        }
        sent = error_tracking.report_error(ValueError("boom"), environ=env)
    finally:
        server.shutdown()
        server.server_close()
    assert sent is False
    assert [path for path, _auth in hits] == ["/hook"]


# -- snapshot completeness ---------------------------------------------------


def test_snapshot_unknown_entities_are_not_silently_dropped(conn: sqlite3.Connection) -> None:
    snapshot = interchange.export_snapshot(conn)
    snapshot["energy_meters"] = [{"code": "METER-1"}]
    snapshot["mystery_entities"] = [{"code": "X-1"}]
    with pytest.raises(ValidationError, match="unknown"):
        interchange.import_snapshot(conn, snapshot)


def test_snapshot_counts_mismatch_is_rejected(conn: sqlite3.Connection) -> None:
    snapshot = interchange.export_snapshot(conn)
    snapshot["counts"]["chambers"] = 99
    with pytest.raises(ValidationError, match="counts"):
        interchange.import_snapshot(conn, snapshot)


def test_snapshot_round_trip_still_applies(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ-01")
    snapshot = interchange.export_snapshot(conn)
    summary = interchange.import_snapshot(conn, snapshot, on_conflict="skip")
    assert summary["applied"] is True
    assert summary["errors"] == []
