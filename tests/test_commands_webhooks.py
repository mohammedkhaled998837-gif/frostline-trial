"""CLI tests for the ``webhooks`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.webhooks_schema import apply_webhooks_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_webhooks_schema(conn)
    conn.close()
    return str(path)


def test_webhook_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "webhooks",
        "create",
        "billing sync",
        "http://127.0.0.1:9/hook",
        "--event",
        "invoice",
        "--event",
        "lot",
    )
    assert created["secret"].startswith("whsec_")
    assert created["event_prefixes"] == ["invoice", "lot"]
    sub_id = str(created["id"])

    listed = run_json(db_path, capsys, "webhooks", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    assert "secret" not in listed[0]

    shown = run_json(db_path, capsys, "webhooks", "show", sub_id)
    assert shown["name"] == "billing sync"

    preview = run_json(db_path, capsys, "webhooks", "ping", sub_id, "--dry-run")
    assert preview["payload"]["type"] == "webhook.ping"
    assert preview["signature"].startswith("sha256=")

    # Nothing queued yet, so dispatch is a no-op report.
    report = run_json(db_path, capsys, "webhooks", "dispatch")
    assert report["attempted"] == 0

    # A real ping to a closed local port is recorded as a failed
    # attempt (pending retry) and exits 1 for scripts.
    code, out, _err = run_captured(db_path, capsys, "webhooks", "ping", sub_id, "--json")
    assert code == 1
    assert '"outcome": "failed"' in out

    deliveries = run_json(db_path, capsys, "webhooks", "deliveries", "--status", "pending")
    assert len(deliveries) == 1
    assert deliveries[0]["event_type"] == "webhook.ping"
    assert deliveries[0]["attempt_count"] == 1

    attempts = run_json(db_path, capsys, "webhooks", "attempts", str(deliveries[0]["id"]))
    assert [(a["attempt_no"], a["outcome"]) for a in attempts] == [(1, "failed")]

    stats = run_json(db_path, capsys, "webhooks", "stats")
    assert stats["subscriptions"] == {"active": 1, "paused": 0}
    assert stats["deliveries"]["pending"] == 1

    paused = run_json(db_path, capsys, "webhooks", "pause", sub_id)
    assert paused["status"] == "paused"
    resumed = run_json(db_path, capsys, "webhooks", "resume", sub_id)
    assert resumed["status"] == "active"

    rotated = run_json(db_path, capsys, "webhooks", "rotate-secret", sub_id)
    assert rotated["secret"].startswith("whsec_")
    assert rotated["secret"] != created["secret"]


def test_webhooks_human_output_and_validation(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _err = run_captured(db_path, capsys, "webhooks", "list")
    assert code == 0
    assert "secret_fingerprint" in out
    code, _out, err = run_captured(
        db_path, capsys, "webhooks", "create", "bad", "ftp://example.com/hook"
    )
    assert code == 2
    assert "scheme" in err
