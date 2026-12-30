"""Review round 63: adversarial review of opt-in authorization.

Round 84 classified a leaf as read-only by its verb alone. Several
leaves share a read verb but mutate: every ``status`` setter,
``feed orders`` (bulk order import), the record-* leaves
(``incidents containment``, ``transport costs``, ...), and more.
A viewer session or ``read`` key could run all of them. Viewer
commands with ``--out`` could also overwrite arbitrary files, the
free-text ``--actor`` let an authenticated caller forge the audit
actor, and ``audit chain ...`` truncated in ``command_path``
because its dest is ``audit_chain_command``, not ``chain_command``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from cli_helpers import run_captured
from frostline import authz, sessions
from frostline import db as db_module

PASSWORD = "correct horse battery"

# Leaves whose verb reads but whose handler mutates.
MUTATING_READ_VERB_PATHS = [
    ("count-policies", "tasks"),
    ("crossdock", "exception"),
    ("crossdock", "lane", "status"),
    ("customer", "status"),
    ("dock", "appointment", "loading"),
    ("dock", "carrier", "status"),
    ("dock", "door", "status"),
    ("feed", "orders"),
    ("incidents", "containment"),
    ("incidents", "effectiveness"),
    ("incidents", "root-cause"),
    ("incidents", "verify"),
    ("labour", "worker", "status"),
    ("lot", "status"),
    ("maintenance", "equipment", "status"),
    ("maintenance", "plan", "status"),
    ("onboarding", "case", "verify"),
    ("onboarding", "template", "status"),
    ("product", "status"),
    ("purchasing", "supplier", "status"),
    ("quality", "action", "verify"),
    ("returns", "credit-note"),
    ("scheduling", "leave", "policy"),
    ("sensor", "status"),
    ("servicedesk", "csat"),
    ("servicedesk", "wait"),
    ("site", "status"),
    ("training", "course", "roles"),
    ("transport", "costs"),
    ("transport", "temp-check"),
    ("yard", "spot", "status"),
    ("yard", "temp-check"),
    ("yard", "vehicle", "status"),
]


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def _token(db_path: str, username: str, role: str) -> str:
    conn = db_module.connect(db_path)
    try:
        sessions.create_operator(conn, username, PASSWORD, role=role, actor="setup")
        granted = sessions.login(conn, username, PASSWORD, valid_hours=8)
    finally:
        conn.close()
    assert granted["ok"] is True
    return str(granted["session_token"])


def _enable(monkeypatch: pytest.MonkeyPatch, token: str) -> None:
    monkeypatch.setenv("FROSTLINE_REQUIRE_AUTH", "1")
    monkeypatch.setenv("FROSTLINE_SESSION", token)
    monkeypatch.delenv("FROSTLINE_API_KEY", raising=False)


@pytest.mark.parametrize("path", MUTATING_READ_VERB_PATHS)
def test_mutating_read_verb_leaves_need_operator(path: tuple[str, ...]) -> None:
    assert authz.required_role(path) == "operator"


def test_genuine_reads_stay_viewer() -> None:
    assert authz.required_role(("claims", "report", "status")) == "viewer"
    assert authz.required_role(("chamber", "list")) == "viewer"
    assert authz.required_role(("movement", "verify")) == "viewer"
    assert authz.required_role(("plan", "tasks")) == "viewer"


def test_command_path_walks_joined_dest() -> None:
    args = argparse.Namespace(command="audit", audit_command="chain", audit_chain_command="verify")
    assert authz.command_path(args) == ("audit", "chain", "verify")


def test_viewer_refused_feed_orders_import_and_status_setter(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch, _token(db_path, "vera.viewer", "viewer"))
    code, _out, err = run_captured(db_path, capsys, "feed", "orders", "orders.csv")
    assert code == 9
    assert "operator" in err
    code, _out, err = run_captured(db_path, capsys, "customer", "status", "ACME", "suspended")
    assert code == 9
    assert "operator" in err


def test_viewer_out_file_write_escalates_to_operator(
    db_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch, _token(db_path, "vera.viewer", "viewer"))
    target = tmp_path / "victim.txt"
    target.write_text("keep me", encoding="utf-8")
    code, _out, err = run_captured(db_path, capsys, "feed", "audit", "--out", str(target))
    assert code == 9
    assert "operator" in err
    assert target.read_text(encoding="utf-8") == "keep me"
    code, _out, err = run_captured(db_path, capsys, "feed", "audit")
    assert code == 0, err


def test_actor_bound_to_credential_not_flag(
    db_path: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch, _token(db_path, "oliver.operator", "operator"))
    code, _out, err = run_captured(
        db_path,
        capsys,
        "--actor",
        "mallory.forged",
        "chamber",
        "add",
        "FZ-01",
        "--name",
        "Freezer 1",
        "--kind",
        "freezer",
        "--min-temp",
        "-25",
        "--max-temp",
        "-18",
        "--target-temp",
        "-21",
        "--severity-minor-limit",
        "2",
        "--severity-major-limit",
        "5",
        "--severity-sustained-minutes",
        "240",
    )
    assert code == 0, err
    conn = db_module.connect(db_path)
    try:
        actors = {
            str(row[0])
            for row in conn.execute("SELECT DISTINCT actor FROM audit_log WHERE entity = 'chamber'")
        }
    finally:
        conn.close()
    assert actors == {"oliver.operator"}
