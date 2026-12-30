"""Workday setup: chamber grading policy values are named for the CLI."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_walkthrough_chamber_command_states_grading_policy() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    setup = _flat(
        walkthrough.split("The command equivalents of the same setup", 1)[1].split(
            "Both imports answer", 1
        )[0]
    )
    assert "--severity-minor-limit 2" in setup
    assert "--severity-major-limit 5" in setup
    assert "--severity-sustained-minutes 240" in setup
    assert "site policy" in setup
