"""Workday names the room, sensor, reading, and proof period values.

The setup form requires a room code, type, allowed band, and target,
and the morning reading and temperature-proof period decide the
documented 100% in band on 4.17% coverage. The README day named none
of these, so an operator following it literally had to invent the
band the reading is judged against, or leave the proof period blank
and get last-seven-days coverage instead of the documented figure.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_setup_names_room_and_sensor() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    setup = readme.split("1. **First day only", 1)[1].split("2. **Morning", 1)[0]
    for value in ("FZ-01", "freezer", "-25", "-18", "-21", "FZ-01-S1"):
        assert value in setup, value


def test_readme_morning_names_reading() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    morning = readme.split("2. **Morning check", 1)[1].split("3. **Receive", 1)[0]
    assert "-20.6" in morning
    assert "2026-12-28T07:00:00Z" in morning


def test_readme_proof_names_period() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    proof = readme.split("7. **Prove the temperature", 1)[1].split("8. **Invoice", 1)[0]
    assert "2026-12-28" in proof
    assert "2026-12-29" in proof


def test_workday_proof_names_period_on_screen() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    proof = walkthrough.split("## 4. Prove the temperature", 1)[1].split(
        "The command equivalent", 1
    )[0]
    assert "2026-12-28" in proof
    assert "2026-12-29" in proof
