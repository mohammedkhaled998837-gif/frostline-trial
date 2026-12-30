"""CLI tests for the monitor command group.

The warehouse is seeded through the public CLI where practical and
with direct SQL for readings/excursions, mirroring how a probe import
would have produced them.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def seed(db_path: str) -> None:
    assert (
        run(
            db_path,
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
        == 0
    )
    assert run(db_path, "sensor", "add", "FZ-01-S1", "--chamber", "FZ-01") == 0
    assert run(db_path, "sensor", "add", "FZ-01-S2", "--chamber", "FZ-01") == 0
    conn = sqlite3.connect(db_path)
    # S1 stuck at -21C every 15 minutes; S2 warm at -16C sustained.
    for index in range(8):
        stamp = f"2026-12-21T{index // 4:02d}:{(index % 4) * 15:02d}:00Z"
        conn.execute(
            "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) "
            "VALUES (1, ?, -21000, 'probe')",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) "
            "VALUES (2, ?, -16000, 'probe')",
            (stamp,),
        )
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, ended_at, peak_milli, "
        "direction, severity, status) VALUES (1, 2, '2026-12-21T00:00:00Z', '', -16000, "
        "'above', 'minor', 'open')"
    )
    conn.commit()
    conn.close()


# This scenario site's stated sensor-health policy, passed in full on
# every invocation: the flags have no defaults, so the operator (here,
# the test) chooses stuck/drift/silent/noisy thresholds explicitly.
HEALTH_POLICY = [
    "--stuck-readings",
    "6",
    "--stuck-minutes",
    "60",
    "--drift-threshold",
    "1.5",
    "--drift-min-readings",
    "4",
    "--silent-minutes",
    "120",
    "--noisy-min-readings",
    "6",
    "--noisy-stddev",
    "2",
    "--jump-threshold",
    "5",
]


def test_sensor_health_json_and_table(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "monitor",
            "sensor-health",
            *HEALTH_POLICY,
            "--from",
            "2026-12-21T00:00:00Z",
            "--to",
            "2026-12-21T02:00:00Z",
            "--json",
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    checks = {(item["sensor_code"], item["check"]) for item in report["findings"]}
    assert ("FZ-01-S1", "stuck") in checks
    # The stated policy is echoed back with the findings it produced.
    assert report["thresholds"] == {
        "stuck_min_readings": 6,
        "stuck_min_minutes": 60,
        "drift_threshold_milli": 1500,
        "drift_min_readings": 4,
        "silent_minutes": 120,
        "noisy_min_readings": 6,
        "noisy_stddev_milli": 2000,
        "jump_threshold_milli": 5000,
    }
    assert (
        run(
            db_path,
            "monitor",
            "sensor-health",
            *HEALTH_POLICY,
            "--hours",
            "2",
            "--to",
            "2026-12-21T02:00:00Z",
        )
        == 0
    )
    table = capsys.readouterr().out
    assert "stuck" in table
    assert "FZ-01-S1" in table


def test_compliance_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "monitor",
            "compliance",
            "--chamber",
            "FZ-01",
            # Site policy stated explicitly: readings every 15 minutes
            # may be carried forward for up to an hour.
            "--max-gap-minutes",
            "60",
            "--from",
            "2026-12-21T00:00:00Z",
            "--to",
            "2026-12-21T02:00:00Z",
            "--json",
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["max_gap_minutes"] == 60
    row = report["chambers"][0]
    # One sensor fully in band, one fully out: half the sensor-seconds.
    assert row["in_band_percent"] == 50.0
    assert row["excursion_count"] == 1
    assert row["mkt_temp"] is not None
    assert (
        run(
            db_path,
            "monitor",
            "compliance",
            "--max-gap-minutes",
            "60",
            "--days",
            "1",
            "--to",
            "2026-12-21T02:00:00Z",
        )
        == 0
    )
    assert "FZ-01" in capsys.readouterr().out


def test_excursions_and_escalations(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "monitor",
            "excursions",
            "--from",
            "2026-12-21T00:00:00Z",
            "--to",
            "2026-12-22T00:00:00Z",
            "--json",
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["total"] == 1
    assert report["ongoing"] == 1
    assert run(db_path, "monitor", "excursions", "--days", "1", "--to", "2026-12-22T00:00:00Z") == 0
    assert "total" in capsys.readouterr().out
    # Minor excursion opened at midnight; at 05:00 it is past the
    # site policy's stated 240m minor age.
    policy = [
        "--minor-minutes",
        "240",
        "--major-minutes",
        "60",
        "--critical-minutes",
        "15",
    ]
    assert (
        run(
            db_path,
            "monitor",
            "escalations",
            *policy,
            "--at",
            "2026-12-21T05:00:00Z",
            "--json",
        )
        == 0
    )
    escalations = json.loads(capsys.readouterr().out)
    assert escalations["total"] == 1
    assert escalations["thresholds_minutes"] == {"minor": 240, "major": 60, "critical": 15}
    assert escalations["escalations"][0]["notify_role"] == "shift_lead"
    assert run(db_path, "monitor", "escalations", *policy, "--at", "2026-12-21T05:00:00Z") == 0
    assert "shift_lead" in capsys.readouterr().out
    # No stated policy, no page: the ages have no defaults.
    with pytest.raises(SystemExit) as excinfo:
        run(db_path, "monitor", "escalations", "--at", "2026-12-21T05:00:00Z")
    assert excinfo.value.code == 2


def test_alerts_from_rules_file(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db_path)
    capsys.readouterr()
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "name": "warm freezer",
                        "chamber_kind": "freezer",
                        "deviation_milli": 1000,
                        "sustained_minutes": 30,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert (
        run(
            db_path,
            "monitor",
            "alerts",
            "--rules",
            str(rules_path),
            "--at",
            "2026-12-21T02:00:00Z",
            "--json",
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["alerts_fired"] == 1
    assert report["alerts"][0]["sensor_code"] == "FZ-01-S2"
    assert report["alerts"][0]["open_excursion_id"] is not None
    assert (
        run(
            db_path, "monitor", "alerts", "--rules", str(rules_path), "--at", "2026-12-21T02:00:00Z"
        )
        == 0
    )
    assert "warm freezer" in capsys.readouterr().out


def test_alerts_bad_rules_file_exit_code(
    db_path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db_path)
    capsys.readouterr()
    missing = tmp_path / "missing.json"
    assert run(db_path, "monitor", "alerts", "--rules", str(missing)) == 2
    assert "cannot read alert rules" in capsys.readouterr().err
    bad = tmp_path / "bad.json"
    bad.write_text('[{"name": "x", "deviation_milli": 1000, "bogus": 1}]', encoding="utf-8")
    assert run(db_path, "monitor", "alerts", "--rules", str(bad)) == 2
    assert "unknown keys" in capsys.readouterr().err


def test_window_option_conflicts(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path)
    capsys.readouterr()
    # The carry-forward policy is stated so these calls reach the
    # window validation they are about.
    assert (
        run(
            db_path,
            "monitor",
            "compliance",
            "--max-gap-minutes",
            "60",
            "--hours",
            "2",
            "--days",
            "1",
        )
        == 2
    )
    assert "not both" in capsys.readouterr().err
    assert (
        run(
            db_path,
            "monitor",
            "compliance",
            "--max-gap-minutes",
            "60",
            "--hours",
            "2",
            "--from",
            "2026-12-21T00:00:00Z",
        )
        == 2
    )
    assert (
        run(db_path, "monitor", "compliance", "--max-gap-minutes", "60", "--chamber", "NOPE-1") == 3
    )


def test_monitor_policy_flags_have_no_defaults(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db_path)
    capsys.readouterr()
    # Omitting any one sensor-health threshold is a usage error naming
    # the missing flag, not a silently invented site policy.
    for index in range(0, len(HEALTH_POLICY), 2):
        omitted = HEALTH_POLICY[index]
        argv = HEALTH_POLICY[:index] + HEALTH_POLICY[index + 2 :]
        with pytest.raises(SystemExit) as excinfo:
            run(db_path, "monitor", "sensor-health", *argv)
        assert excinfo.value.code == 2
        assert omitted in capsys.readouterr().err
    # Same for the compliance carry-forward cap.
    with pytest.raises(SystemExit) as excinfo:
        run(db_path, "monitor", "compliance")
    assert excinfo.value.code == 2
    assert "--max-gap-minutes" in capsys.readouterr().err
    # The help says whose choice each value is, and that none defaults.
    with pytest.raises(SystemExit) as health_help:
        run(db_path, "monitor", "sensor-health", "--help")
    assert health_help.value.code == 0
    health_text = " ".join(capsys.readouterr().out.split())
    assert health_text.count("site sensor-health policy (no default)") == 8
    with pytest.raises(SystemExit) as compliance_help:
        run(db_path, "monitor", "compliance", "--help")
    assert compliance_help.value.code == 0
    compliance_text = " ".join(capsys.readouterr().out.split())
    assert "site compliance policy (no default)" in compliance_text
