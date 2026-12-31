"""The duplication gate and shared seed helpers behave as documented."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType

import pytest

from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_duplication", REPO_ROOT / "scripts" / "check_duplication.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = load_checker()


def load_size_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_file_sizes", REPO_ROOT / "scripts" / "check_file_sizes.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


size_checker = load_size_checker()

BLOCK = """\
def alpha(value):
    total = value + 1
    total = total * 2
    total = total - 3
    total = total + 4
    return total
"""


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_identical_blocks_are_counted(tmp_path: Path) -> None:
    write(tmp_path / "a.py", BLOCK)
    write(tmp_path / "b.py", BLOCK.replace("alpha", "beta"))
    report = checker.analyze([tmp_path], window=5)
    # Only the function header differs; the 5 body lines are duplicated.
    assert report.duplicated_lines == 10
    assert report.significant_lines == 12
    assert report.percent == pytest.approx(100.0 * 10 / 12)
    assert report.blocks[0].lines == 5


def test_unique_code_reports_zero(tmp_path: Path) -> None:
    write(tmp_path / "a.py", BLOCK)
    write(tmp_path / "b.py", "VALUE = 1\nOTHER = 2\n")
    report = checker.analyze([tmp_path], window=5)
    assert report.duplicated_lines == 0
    assert report.percent == 0.0
    assert report.blocks == []


def test_imports_comments_and_docstrings_are_ignored(tmp_path: Path) -> None:
    header = '"""Module docs.\n\nLong explanation.\n"""\nimport os\nimport sys\n# a note\n\n'
    write(tmp_path / "a.py", header + "VALUE = 1\n")
    write(tmp_path / "b.py", header + "VALUE = 2\n")
    report = checker.analyze([tmp_path], window=3)
    assert report.significant_lines == 2
    assert report.duplicated_lines == 0


def test_whitespace_is_normalized_but_identifiers_are_not(tmp_path: Path) -> None:
    write(tmp_path / "a.py", "x = compute(1)\ny = compute(2)\nz = compute(3)\n")
    write(tmp_path / "b.py", "x  =   compute(1)\n    y = compute(2)\nz = compute(3)\n")
    write(tmp_path / "c.py", "p = compute(1)\nq = compute(2)\nr = compute(3)\n")
    report = checker.analyze([tmp_path], window=3)
    assert report.duplicated_lines == 6  # a.py and b.py only


def test_window_below_two_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="window"):
        checker.analyze([tmp_path], window=1)


def test_main_exit_codes_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path / "a.py", BLOCK)
    write(tmp_path / "b.py", BLOCK)
    assert checker.main([str(tmp_path), "--max-percent", "100"]) == 0
    capsys.readouterr()
    assert checker.main([str(tmp_path), "--max-percent", "1", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["percent"] == 100.0
    assert payload["blocks"][0]["lines"] == 6


def test_analysis_is_deterministic(tmp_path: Path) -> None:
    write(tmp_path / "b.py", BLOCK)
    write(tmp_path / "a.py", BLOCK)
    first = checker.analyze([tmp_path], window=4).to_dict()
    second = checker.analyze([tmp_path], window=4).to_dict()
    assert first == second


def test_repo_source_is_under_the_ceiling() -> None:
    report = checker.analyze([REPO_ROOT / "src"])
    assert report.percent <= checker.DEFAULT_MAX_PERCENT


def write_lines(root: Path, relative: str, lines: int) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("VALUE = 1\n" * lines, encoding="utf-8")


def recorded_tree(root: Path) -> None:
    """A tree holding only the exempt and recorded files, at size."""
    for relative in size_checker.EXEMPTIONS:
        write_lines(root, relative, size_checker.LIMIT + 70)
    for relative, size in size_checker.KNOWN_OVER_LIMIT.items():
        write_lines(root, relative, size)


def test_file_size_gate_accepts_limit_exception_and_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        size_checker, "KNOWN_OVER_LIMIT", {"src/frostline/recorded.py": size_checker.LIMIT + 20}
    )
    recorded_tree(tmp_path)
    write_lines(tmp_path, "src/frostline/at_limit.py", size_checker.LIMIT)
    assert size_checker.check(tmp_path) == []
    assert size_checker.main([str(tmp_path)]) == 0


def test_file_size_gate_rejects_new_over_limit_and_growth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        size_checker, "KNOWN_OVER_LIMIT", {"src/frostline/recorded.py": size_checker.LIMIT + 20}
    )
    recorded_tree(tmp_path)
    write_lines(tmp_path, "src/frostline/big.py", size_checker.LIMIT + 1)
    grown = "src/frostline/recorded.py"
    write_lines(tmp_path, grown, size_checker.KNOWN_OVER_LIMIT[grown] + 1)
    problems = size_checker.check(tmp_path)
    assert any("big.py" in problem and "over the" in problem for problem in problems)
    assert any("recorded.py" in problem and "grown past" in problem for problem in problems)
    assert size_checker.main([str(tmp_path)]) == 1


def test_file_size_gate_ratchets_down_and_drops_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        size_checker,
        "KNOWN_OVER_LIMIT",
        {
            "src/frostline/recorded.py": size_checker.LIMIT + 20,
            "src/frostline/finished.py": size_checker.LIMIT + 1,
        },
    )
    recorded_tree(tmp_path)
    shrunk = "src/frostline/recorded.py"
    write_lines(tmp_path, shrunk, size_checker.KNOWN_OVER_LIMIT[shrunk] - 1)
    finished = "src/frostline/finished.py"
    write_lines(tmp_path, finished, size_checker.LIMIT)
    problems = size_checker.check(tmp_path)
    assert any("recorded.py" in problem and "lower the recorded" in problem for problem in problems)
    assert any("finished.py" in problem and "remove its" in problem for problem in problems)


def test_repo_source_obeys_file_size_gate_and_docs_name_it() -> None:
    assert list(size_checker.EXEMPTIONS) == ["src/frostline/db_migrations.py"]
    assert size_checker.check(REPO_ROOT) == []
    for relative in size_checker.KNOWN_OVER_LIMIT:
        assert (
            size_checker.line_count(REPO_ROOT / relative)
            == (size_checker.KNOWN_OVER_LIMIT[relative])
        )
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    architecture = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    for text in (contributing, architecture):
        assert "db_migrations" in text
        assert "check_file_sizes.py" in text
        for relative in size_checker.KNOWN_OVER_LIMIT:
            assert Path(relative).stem in text


def test_seed_helpers_insert_expected_rows(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn, status="maintenance")
    location_id = seed_location(conn, chamber_id, capacity_units=10)
    customer_id = seed_customer(conn, "BETA", terms=14)
    product_id = seed_product(conn, customer_id, "MILK")
    lot_id = seed_lot(conn, product_id, "L9", expiry_date="2027-01-01")
    chamber = conn.execute("SELECT * FROM chambers WHERE id = ?", (chamber_id,)).fetchone()
    assert chamber["name"] == "Chamber FZ-01"
    assert chamber["status"] == "maintenance"
    assert chamber["temp_min_milli"] == -25_000
    location = conn.execute("SELECT * FROM locations WHERE id = ?", (location_id,)).fetchone()
    assert location["code"] == "A-01-1"
    assert location["capacity_units"] == 10
    customer = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
    assert customer["name"] == "BETA Foods"
    assert customer["billing_terms_days"] == 14
    lot = conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
    assert lot["lot_code"] == "L9"
    assert lot["expiry_date"] == "2027-01-01"
