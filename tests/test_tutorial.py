"""The tutorial, executed.

``docs/tutorial.md`` promises that every ``frostline`` command it
shows runs verbatim, in order, against a fresh database. This test
keeps that promise: it extracts the command lines from the
tutorial's bash blocks and runs them through ``cli.main`` against a
temporary database, asserting every exit code and the end state the
prose describes (FEFO shipment, count variance applied, excursion
resolved, credit applied). The only substitution is the database
path; the ``export`` lines are shell setup and are skipped.

The tutorial day is 2026-12-20 and its billing period ends that
day, so the commands before the "Next morning" heading run at the
2026-12-20 clock (preview only: the period is still open) and the
rest run with the clock advanced one day to 2026-12-21, when the
period has finished and the invoice can be generated. Every
command in the page runs, in order; none is skipped.
"""

from __future__ import annotations

import json
import shlex
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from frostline import billing_invoice_store, billing_rates, cli, timeutil

TUTORIAL = Path(__file__).resolve().parent.parent / "docs" / "tutorial.md"


def tutorial_command_groups() -> tuple[list[list[str]], list[list[str]]]:
    """Tutorial commands split at the "Next morning" heading.

    Returns ``(today, next_morning)``: every frostline command in
    the tutorial's bash blocks before that heading, and every one
    from that heading on, each in page order.
    """
    today: list[list[str]] = []
    next_morning: list[list[str]] = []
    commands = today
    in_bash_block = False
    for line in TUTORIAL.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_bash_block = stripped == "```bash" and not in_bash_block
            continue
        if not in_bash_block and stripped.startswith("## ") and "next morning" in stripped.lower():
            commands = next_morning
            continue
        if in_bash_block and stripped.startswith("frostline "):
            commands.append(shlex.split(stripped)[1:])
    return today, next_morning


def tutorial_commands() -> list[list[str]]:
    """Every frostline command in the tutorial's bash blocks, in order."""
    today, next_morning = tutorial_command_groups()
    return today + next_morning


def run_tutorial(
    db_path: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """Run every tutorial command in order across the two clocks.

    The first group runs on the tutorial day, 2026-12-20; the clock
    then advances one day and the "Next morning" group runs on
    2026-12-21, when the billing period has finished. The clock is
    pinned at ``timeutil.utcnow`` (which ``now_ts`` and
    ``today_utc`` read) and at the two billing stamps the shared
    conftest pins for the rest of the suite.
    """
    clock = {"now": datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)}

    def utcnow() -> datetime:
        return clock["now"]

    def today_utc() -> date:
        return clock["now"].date()

    def now_ts() -> str:
        return clock["now"].strftime("%Y-%m-%dT%H:%M:%SZ")

    monkeypatch.setattr(timeutil, "utcnow", utcnow)
    monkeypatch.setattr(billing_rates, "today_utc", today_utc)
    monkeypatch.setattr(billing_invoice_store, "now_ts", now_ts)
    today, next_morning = tutorial_command_groups()
    outputs: list[str] = []
    for group in (today, next_morning):
        for argv in group:
            exit_code = cli.main(["--db", db_path, *argv])
            captured = capsys.readouterr()
            assert exit_code == 0, f"{argv} exited {exit_code}: {captured.err}"
            outputs.append(captured.out)
        clock["now"] += timedelta(days=1)
    return outputs


def test_tutorial_runs_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands = tutorial_commands()
    today, next_morning = tutorial_command_groups()
    # Guard the extraction itself: a restructured tutorial must fail
    # here, not pass vacuously. The invoice is previewed on the day
    # and only generated the next morning, once the period ending
    # 2026-12-20 has finished.
    assert len(commands) >= 40, f"only found {len(commands)} tutorial commands"
    assert commands[0][:2] == ["chamber", "add"]
    assert commands[-1] == ["doctor"]
    assert ["invoice", "preview"] in [argv[:2] for argv in today]
    assert ["invoice", "generate"] not in [argv[:2] for argv in today]
    assert next_morning[0][:2] == ["invoice", "generate"]

    outputs = run_tutorial(str(tmp_path / "warehouse.db"), capsys, monkeypatch)
    assert len(outputs) == len(commands)
    joined = "\n".join(outputs)
    # The receipt completed with damage quarantined, the order
    # shipped, the excursion was resolved, and the credit landed.
    assert "completed" in joined
    assert "shipped" in joined
    assert "CH-5520" in joined
    assert "resolved" in joined
    assert "CN-2026-0001" in joined
    # Hand-checked money: storage 98 unit-days x 0.10 = 9.80,
    # receiving 196 x 0.50 = 98.00, picking 100 x 0.30 = 30.00,
    # shipping 5.00; subtotal 142.80, tax 14.28, total 157.08,
    # previewed as an estimate through 2026-12-20 and invoiced the
    # next morning; the 20.00 credit leaves 137.08 open.
    assert "estimate_through            : 2026-12-20" in joined
    assert "INV-2026-0001" in joined
    assert "USD 157.08" in joined
    assert "USD 137.08" in joined


def test_tutorial_end_state_is_queryable_as_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = str(tmp_path / "warehouse.db")
    run_tutorial(db_path, capsys, monkeypatch)

    # FEFO drew the March lot dry and 20 cases from the June lot;
    # the count then removed 2 more. 94 good cases remain, plus the
    # 4 damaged cases sitting in quarantine.
    assert cli.main(["--db", db_path, "stock", "list", "--customer", "HARBOUR", "--json"]) == 0
    stock = json.loads(capsys.readouterr().out)
    by_lot = {row["lot_code"]: row for row in stock if row["qty_units"] > 0}
    assert by_lot["LOT-2606"]["qty_units"] == 94
    assert by_lot["LOT-2606"]["reserved_units"] == 0
    assert "LOT-2603" not in by_lot
    damaged = [row for row in stock if row["lot_code"].endswith("-DMG")]
    assert sum(row["qty_units"] for row in damaged) == 4

    assert cli.main(["--db", db_path, "order", "show", "ORD-4001", "--json"]) == 0
    order = json.loads(capsys.readouterr().out)
    assert order["status"] == "shipped"
    assert order["tracking"] == "CH-5520"

    assert cli.main(["--db", db_path, "excursion", "list", "--status", "open", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    # The credit note was fully applied, so no unapplied credit is
    # left and the invoice balance dropped by exactly the credit.
    assert cli.main(["--db", db_path, "credit", "show", "CN-2026-0001", "--json"]) == 0
    note = json.loads(capsys.readouterr().out)
    assert note["status"] == "applied"
    assert note["amount_cents"] == 2000

    # The invoice was generated the morning after its period
    # finished, issued the same morning, and is due 30 days later;
    # its balance is the hand-checked total less the credit.
    assert cli.main(["--db", db_path, "invoice", "show", "INV-2026-0001", "--json"]) == 0
    invoice = json.loads(capsys.readouterr().out)
    assert invoice["status"] == "issued"
    assert invoice["period_start"] == "2026-12-01"
    assert invoice["period_end"] == "2026-12-20"
    assert invoice["subtotal_cents"] == 14280
    assert invoice["tax_cents"] == 1428
    assert invoice["total_cents"] == 15708
    assert invoice["balance_cents"] == 13708
    assert invoice["due_at"] == "2027-01-20"

    assert cli.main(["--db", db_path, "movement", "verify", "--json"]) == 0
    verify = json.loads(capsys.readouterr().out)
    assert verify["ok"] is True
