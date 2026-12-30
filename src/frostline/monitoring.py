"""Temperature analytics: sensor health and mean kinetic temperature.

Round one records readings and excursions; the monitoring modules
read that evidence back and answer the questions an operator actually
asks on a Monday morning: which sensors are lying, which chambers
stayed in band, and how bad was the exposure in the ones that did
not. This module holds the shared window/severity helpers and MKT;
the sensor-health detectors live in
:mod:`frostline.monitoring_health` (re-exported here), chamber
compliance in :mod:`frostline.monitoring_compliance`, excursion
analytics and escalations in :mod:`frostline.monitoring_excursions`,
and alert rules in :mod:`frostline.monitoring_alerts`.

**Mean kinetic temperature (MKT)** is the standard Arrhenius form
used in pharmaceutical storage:
``T_mkt = -(dH/R) / ln(mean(exp(-dH / (R * T_i))))`` with absolute
temperatures in kelvin, ``R`` the gas constant, and ``dH`` the
activation energy (83.144 kJ/mol by default, the conventional value
for stored goods). MKT weights warm readings far more than a plain
average, which is the point: a short warm spike ages product more
than the same degrees spread evenly. It is computed over readings, so
it assumes readings are roughly periodic; a sensor that only reports
during incidents will skew it, and the reading count is always
reported alongside.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.chambers import SEVERITIES
from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import format_ts, parse_ts, utcnow
from frostline.validation import require_code, require_positive_int

Record = dict[str, Any]

GAS_CONSTANT_J_PER_MOL_K = 8.314462618
DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL = 83.144
KELVIN_OFFSET_MILLI = 273_150

_SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}


def severity_rank(severity: str) -> int:
    """Rank of a severity name (ungraded < minor < major < critical)."""
    if severity == "ungraded":
        return -1
    try:
        return _SEVERITY_RANK[severity]
    except KeyError:
        raise ValidationError(
            f"severity must be one of: {', '.join(SEVERITIES)}, ungraded; got {severity!r}"
        ) from None


def deviation_severity(
    deviation_milli: int, *, minor_limit_milli: int, major_limit_milli: int
) -> str:
    """Severity grade for a deviation under stated operator limits.

    Deviation up to the minor limit is minor, up to the major limit
    major, beyond that critical. The limits are the site's policy
    for the chamber, stated by the operator; no built-in limits are
    applied. Duration escalation is an excursion property and is not
    applied here.
    """
    if deviation_milli <= minor_limit_milli:
        return "minor"
    if deviation_milli <= major_limit_milli:
        return "major"
    return "critical"


def resolve_window(
    *,
    since: str | None = None,
    until: str | None = None,
    at: str | None = None,
    default_hours: int = 24,
) -> tuple[datetime, datetime]:
    """Resolve an analysis window to aware UTC datetimes.

    ``until`` defaults to ``at`` (or now); ``since`` defaults to
    ``default_hours`` before ``until``. An empty or reversed window is
    rejected rather than reported as a reassuring zero.
    """
    require_positive_int(default_hours, field="default window hours")
    end = parse_ts(until, field="until") if until else parse_ts(at, field="at") if at else utcnow()
    start = parse_ts(since, field="since") if since else end - timedelta(hours=default_hours)
    if start >= end:
        raise ValidationError(
            f"window start {format_ts(start)} must be before window end {format_ts(end)}"
        )
    return start, end


def chamber_filter(conn: sqlite3.Connection, chamber_code: str | None) -> sqlite3.Row | None:
    """Resolve an optional chamber code to its row, or raise NotFoundError."""
    if chamber_code is None:
        return None
    normalized = require_code(chamber_code, field="chamber code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM chambers WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("chamber", normalized)
    return row


def window_dict(start: datetime, end: datetime) -> Record:
    return {"since": format_ts(start), "until": format_ts(end)}


# ---------------------------------------------------------------------------
# Mean kinetic temperature
# ---------------------------------------------------------------------------


def mean_kinetic_temperature_milli(
    temps_milli: list[int],
    *,
    activation_energy_kj_per_mol: float = DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL,
) -> int:
    """Mean kinetic temperature of a reading series, in milli-degrees.

    Implements ``-(dH/R) / ln(mean(exp(-dH/(R*T_i))))`` in kelvin and
    converts back. The exponentials are shifted by their maximum
    before averaging so very cold series cannot underflow to zero.
    MKT is always at or above the arithmetic mean, with equality only
    for a constant series.
    """
    if not temps_milli:
        raise ValidationError("mean kinetic temperature needs at least one reading")
    if activation_energy_kj_per_mol <= 0:
        raise ValidationError(
            f"activation energy must be positive, got {activation_energy_kj_per_mol} kJ/mol"
        )
    kelvin = [(temp + KELVIN_OFFSET_MILLI) / 1000.0 for temp in temps_milli]
    if min(kelvin) <= 0:
        raise ValidationError("temperatures must be above absolute zero (-273.15C)")
    ratio = activation_energy_kj_per_mol * 1000.0 / GAS_CONSTANT_J_PER_MOL_K
    exponents = [-ratio / temp for temp in kelvin]
    shift = max(exponents)
    mean_exp = sum(math.exp(value - shift) for value in exponents) / len(exponents)
    mkt_kelvin = -ratio / (shift + math.log(mean_exp))
    return round(mkt_kelvin * 1000.0) - KELVIN_OFFSET_MILLI


# Sensor-health detectors live in ``monitoring_health`` (split for
# size); re-exported here so callers see one monitoring module.
from frostline.monitoring_health import readings_by_sensor, sensor_health  # noqa: E402

__all__ = [
    "DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL",
    "Record",
    "chamber_filter",
    "deviation_severity",
    "mean_kinetic_temperature_milli",
    "readings_by_sensor",
    "resolve_window",
    "sensor_health",
    "severity_rank",
    "window_dict",
]
