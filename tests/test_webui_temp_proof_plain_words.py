"""Temperature proof must speak the operator's language.

Step 7 of the working day shows the proof to the customer. The
evidence table named "Excursions overlapping period" and "Mean
kinetic temperature" with no plain words beside them, so the
operator had to decode warehouse jargon before they could say
whether the room stayed inside its allowed range.
"""

from __future__ import annotations

from pathlib import Path

from frostline import db as db_module
from frostline import webui_temp_proof
from helpers import seed_chamber, seed_sensor


def test_temp_proof_names_out_of_range_times_plainly(tmp_path: Path) -> None:
    conn = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(conn)
    seed_sensor(conn, chamber, code="FZ-01-S1")
    conn.close()
    conn = db_module.connect(tmp_path / "frostline.db")
    try:
        html = webui_temp_proof.temp_proof_page(
            conn,
            {
                "chamber": "FZ-01",
                "since": "2026-12-28",
                "until": "2026-12-29",
                "max_gap_minutes": "60",
            },
        )
    finally:
        conn.close()
    assert "Times outside the allowed range" in html
    assert "Excursions overlapping period" not in html
    assert "single temperature that has the same effect" in html
