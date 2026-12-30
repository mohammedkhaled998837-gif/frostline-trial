"""No silent business defaults: the operator states the value.

Each command below used to invent a value when the option was
omitted (a hold severity, a retention action, an account role, a
currency's minor units). Omitting it must now refuse by name, and
stating it must store exactly what was stated.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import purchasing
from frostline.currency_schema import apply_currency_schema
from frostline.documents_schema import apply_documents_schema
from frostline.holidays_schema import apply_holidays_schema
from frostline.sessions_schema import apply_sessions_schema
from frostline.supplierhold_schema import apply_supplierhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_supplierhold_schema(conn)
    apply_documents_schema(conn)
    apply_sessions_schema(conn)
    apply_currency_schema(conn)
    apply_holidays_schema(conn)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    conn.close()
    return str(path)


def test_hold_place_without_severity_is_refused_by_name(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        run_captured(db_path, capsys, "supplier-holds", "place", "GLOVE-CO", "Nitrile gloves split")
    assert excinfo.value.code == 2
    assert "--severity" in capsys.readouterr().err
    # Nothing was placed by the refused command.
    code, _out, _err = run_captured(db_path, capsys, "supplier-holds", "check", "GLOVE-CO")
    assert code == 0


def test_hold_place_stores_the_stated_severity(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(
        db_path,
        capsys,
        "supplier-holds",
        "place",
        "GLOVE-CO",
        "Nitrile gloves split",
        "--category",
        "quality",
        "--severity",
        "minor",
    )
    assert created["category"] == "quality"
    assert created["severity"] == "minor"


def test_retention_policy_without_action_is_refused_by_name(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        run_captured(db_path, capsys, "documents", "policy", "set", "PROCEDURE", "--years", "7")
    assert excinfo.value.code == 2
    assert "--action" in capsys.readouterr().err
    assert run_json(db_path, capsys, "documents", "policy", "list") == []


def test_retention_policy_stores_the_stated_action(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    policy = run_json(
        db_path,
        capsys,
        "documents",
        "policy",
        "set",
        "PROCEDURE",
        "--years",
        "7",
        "--action",
        "archive",
    )
    assert policy["disposition_action"] == "archive"


def test_operator_create_without_role_is_refused_by_name(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        run_captured(
            db_path, capsys, "operators", "create", "sam.reed", "--password", "correct-horse-9"
        )
    assert excinfo.value.code == 2
    assert "--role" in capsys.readouterr().err
    assert run_json(db_path, capsys, "operators", "list") == []


def test_operator_create_stores_the_stated_role(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(
        db_path,
        capsys,
        "operators",
        "create",
        "sam.reed",
        "--password",
        "correct-horse-9",
        "--role",
        "viewer",
    )
    assert created["role"] == "viewer"


def test_currency_add_without_minor_units_is_refused_by_name(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        run_captured(db_path, capsys, "currency", "add", "JPY", "Japanese yen")
    assert excinfo.value.code == 2
    assert "--minor-units" in capsys.readouterr().err
    assert run_json(db_path, capsys, "currency", "list") == []


def test_currency_add_stores_the_stated_minor_units(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(
        db_path, capsys, "currency", "add", "JPY", "Japanese yen", "--minor-units", "0"
    )
    assert created["minor_units"] == 0


def test_weekend_pattern_is_named_when_unstated(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    friday = run_json(db_path, capsys, "holidays", "check", "2026-12-25")
    assert friday["weekend_pattern"] == ["Saturday", "Sunday"]
    assert friday["is_business_day"] is True


def test_stated_friday_saturday_weekend_judges_the_day(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # ``check`` exits 1 on a weekend, so read its JSON directly.
    code, out, _err = run_captured(
        db_path, capsys, "holidays", "check", "2026-12-25", "--weekend-days", "fri,sat", "--json"
    )
    assert code == 1
    friday = json.loads(out)
    assert friday["weekend_pattern"] == ["Friday", "Saturday"]
    assert friday["is_weekend"] is True
    assert friday["is_business_day"] is False
    sunday = run_json(
        db_path, capsys, "holidays", "check", "2026-12-27", "--weekend-days", "fri,sat"
    )
    assert sunday["is_business_day"] is True
    following = run_json(
        db_path, capsys, "holidays", "next", "2026-12-24", "--weekend-days", "fri,sat"
    )
    assert following["next_business_day"] == "2026-12-27"


def test_unknown_weekend_day_is_refused_by_name(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = run_captured(
        db_path, capsys, "holidays", "check", "2026-12-25", "--weekend-days", "funday"
    )
    assert code != 0
    assert "weekend_days" in err
    assert "funday" in err
