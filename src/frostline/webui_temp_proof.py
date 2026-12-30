"""Temperature proof on the operator screen.

When a customer asks "prove my goods stayed cold", the answer used
to need the command line. This page lets an operator pick a cold
room and a period and see the same evidence the CLI reports: time
in band, honest coverage (time with no usable reading is shown as
unknown, never counted as compliant), every excursion overlapping
the period, and a readings summary. All figures come from
:func:`frostline.monitoring_compliance.chamber_compliance`; this
module only renders them and lists the excursion rows.

Routing (wired by the parent in :mod:`frostline.webui`):

- ``GET /temperature-proof`` -> :func:`temp_proof_page`
  (query: ``chamber`` code optional, ``since``/``until`` ISO
  timestamps optional, ``max_gap_minutes`` required once the form
  is submitted -- it is the site's own policy for how long one
  reading may be carried forward, so the operator states it and
  no default is invented)

Returns page-body HTML for ``webui_pages.page`` to wrap.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import monitoring_compliance, webui_pages
from frostline.errors import ValidationError
from frostline.validation import format_temp

Record = dict[str, Any]


def _percent(value: object) -> str:
    if value is None:
        return "no usable readings"
    return f"{float(str(value)):.2f}%"


def _temp(milli: object) -> str:
    if milli is None:
        return "-"
    return format_temp(int(str(milli)))


def _chamber_options(conn: sqlite3.Connection, selected: str) -> str:
    rows = conn.execute(
        "SELECT code, name FROM chambers WHERE status != 'decommissioned' ORDER BY code"
    ).fetchall()
    options = ["<option value=''>All cold rooms</option>"]
    for row in rows:
        code = str(row["code"])
        mark = " selected" if code == selected else ""
        options.append(
            f"<option value='{webui_pages.esc(code)}'{mark}>"
            f"{webui_pages.esc(code)} ({webui_pages.esc(row['name'])})</option>"
        )
    return "".join(options)


def _excursion_rows(
    conn: sqlite3.Connection, *, chamber_code: str, since: str, until: str
) -> list[list[object]]:
    sql = (
        "SELECT e.id, c.code AS chamber_code, e.severity, e.status, e.started_at, "
        "e.ended_at, e.peak_milli, e.direction FROM excursions e "
        "JOIN chambers c ON c.id = e.chamber_id "
        "WHERE e.started_at <= ? AND (e.ended_at = '' OR e.ended_at >= ?)"
    )
    params: list[str] = [until, since]
    if chamber_code:
        sql += " AND c.code = ?"
        params.append(chamber_code)
    sql += " ORDER BY e.started_at, e.id LIMIT 200"
    return [
        [
            row["id"],
            row["chamber_code"],
            row["severity"],
            row["status"],
            row["started_at"],
            row["ended_at"] or "still out of range",
            f"{_temp(row['peak_milli'])} ({row['direction']})",
        ]
        for row in conn.execute(sql, params).fetchall()
    ]


def _chamber_section(row: Record) -> str:
    summary_rows: list[list[object]] = [
        ["Allowed range", f"{row['band_min']} to {row['band_max']}"],
        ["Time in band", _percent(row.get("in_band_percent"))],
        [
            "Coverage (time with a usable reading)",
            f"{_percent(row.get('coverage_percent'))} - "
            f"{row.get('unknown_minutes', 0)} unknown minute(s) are not "
            "counted as compliant or as a breach",
        ],
        ["Sensors", row.get("sensor_count", 0)],
        ["Readings in period", row.get("reading_count", 0)],
        [
            "Readings lowest / average / highest",
            f"{_temp(row.get('min_milli'))} / {_temp(row.get('mean_milli'))} / "
            f"{_temp(row.get('max_milli'))}",
        ],
        [
            "Mean kinetic temperature (the single temperature that has "
            "the same effect on the goods as the readings taken)",
            row.get("mkt_temp") or "-",
        ],
        [
            "Times outside the allowed range",
            f"{row.get('excursion_count', 0)} "
            f"({row.get('excursion_minutes_in_window', 0)} minute(s) in period, "
            f"worst deviation {row.get('worst_deviation') or 'none'})",
        ],
    ]
    return (
        f"<h2>{webui_pages.esc(row['chamber_code'])} "
        f"({webui_pages.esc(row['kind'])}, {webui_pages.esc(row['status'])})</h2>"
        + webui_pages.table(["Evidence", "Value"], summary_rows)
    )


def _max_gap_minutes(query: dict[str, str]) -> int | None:
    """The operator-stated reading carry-forward limit, in minutes.

    ``None`` only on the first visit, before the form is submitted:
    the page then shows the form and asks for the value. Once the
    form is submitted the field is required -- it is the site's own
    compliance policy, so a blank or invalid entry is a plain error
    and no default is invented.
    """
    if not query:
        return None
    raw = query.get("max_gap_minutes", "").strip()
    if not raw:
        raise ValidationError(
            "enter the longest gap between readings that still counts, "
            "in minutes -- this is your site's policy, so it is not guessed"
        )
    try:
        minutes = int(raw)
    except ValueError:
        raise ValidationError(
            "the longest gap between readings that still counts must be "
            f"a whole number of minutes, got {raw!r}"
        ) from None
    if minutes <= 0:
        raise ValidationError(
            "the longest gap between readings that still counts must be "
            f"greater than zero minutes, got {minutes}"
        )
    return minutes


def temp_proof_page(conn: sqlite3.Connection, query: dict[str, str]) -> str:
    """Chamber + period picker with compliance evidence below it.

    Raises the domain errors unchanged (unknown chamber, reversed or
    unparsable period) so the parent renders its plain-language
    problem page; nothing is silently corrected.
    """
    chamber_code = query.get("chamber", "").strip()
    since = query.get("since", "").strip() or None
    until = query.get("until", "").strip() or None
    max_gap = _max_gap_minutes(query)
    form = (
        "<p>Pick a cold room and a period to show a customer the temperature "
        "evidence: how long the room stayed inside its allowed range, how "
        "much of the period has no usable reading (shown honestly as "
        "coverage, never hidden), and every alert in the period.</p>"
        "<form method='get' action='/temperature-proof'>"
        f"<label>Cold room <select name='chamber'>"
        f"{_chamber_options(conn, chamber_code)}</select></label>"
        "<label>From (leave blank for 7 days before the end) "
        f"<input name='since' value='{webui_pages.esc(since or '')}' "
        "placeholder='2026-12-22T00:00:00Z'></label>"
        "<label>Until (leave blank for now) "
        f"<input name='until' value='{webui_pages.esc(until or '')}' "
        "placeholder='2026-12-29T00:00:00Z'></label>"
        "<label>Longest gap between readings that still counts, minutes "
        "(your site's policy -- required, not guessed) "
        f"<input name='max_gap_minutes' inputmode='numeric' required "
        f"value='{webui_pages.esc(query.get('max_gap_minutes', '').strip())}' "
        "placeholder='e.g. 60'></label>"
        "<button>Show temperature proof</button></form>"
    )
    if max_gap is None:
        return form + (
            "<p>Enter the longest gap between readings that still counts "
            "under your site's policy, then show the proof. A silent sensor "
            "past that gap lowers coverage instead of looking compliant.</p>"
        )
    report = monitoring_compliance.chamber_compliance(
        conn,
        chamber_code=chamber_code or None,
        since=since,
        until=until,
        max_gap_minutes=max_gap,
    )
    window = report["window"]
    form += (
        f"<p>Period shown: {webui_pages.esc(window['since'])} to "
        f"{webui_pages.esc(window['until'])}. A reading counts for at most "
        f"{webui_pages.esc(report['max_gap_minutes'])} minutes, so a silent "
        "sensor lowers coverage instead of looking compliant.</p>"
    )
    sections = "".join(_chamber_section(row) for row in report["chambers"])
    if not report["chambers"]:
        sections = "<p>No cold rooms yet. Add a room before asking for proof.</p>"
    excursions = _excursion_rows(
        conn,
        chamber_code=chamber_code,
        since=str(window["since"]),
        until=str(window["until"]),
    )
    return (
        form
        + sections
        + "<h2>Temperature alerts in this period</h2>"
        + webui_pages.table(
            ["#", "Room", "Severity", "Status", "Started", "Ended", "Peak"],
            excursions,
        )
    )


__all__ = ["temp_proof_page"]
