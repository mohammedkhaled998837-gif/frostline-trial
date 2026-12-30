"""Warehouse KPI metrics with Prometheus text exposition.

Metrics are computed on demand from the database — Frostline is a CLI,
not a daemon, so there is no background registry to keep in sync. A
scraper (or cron) runs ``frostline metrics --format prometheus`` and
gets a snapshot whose series are stable: labelled families always
emit every label value, including zeros, so dashboards do not flap
when the last open excursion resolves.

Money series stay in integer cents, matching the ledger. Occupancy
only counts locations with a rated capacity; uncapacitated bulk space
(capacity 0) would otherwise make the percentage meaningless.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.timeutil import format_ts, utcnow


def metrics_payload(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    """JSON-friendly metrics snapshot for ``--json`` and tables."""
    moment = now or utcnow()
    return {
        "generated_at": format_ts(moment),
        "metrics": [
            {
                "name": metric.name,
                "help": metric.help,
                "type": metric.type,
                "samples": [
                    {"labels": sample.labels, "value": _clean_number(sample.value)}
                    for sample in metric.samples
                ],
            }
            for metric in collect_metrics(conn, now=moment)
        ],
    }


def _clean_number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def _escape_help(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _escape_label_value(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_value(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return repr(value)


def render_prometheus(metrics: list[Metric]) -> str:
    """Render metric families in Prometheus text exposition format."""
    lines: list[str] = []
    for metric in metrics:
        lines.append(f"# HELP {metric.name} {_escape_help(metric.help)}")
        lines.append(f"# TYPE {metric.name} {metric.type}")
        for sample in metric.samples:
            if sample.labels:
                rendered = ",".join(
                    f'{key}="{_escape_label_value(value)}"'
                    for key, value in sorted(sample.labels.items())
                )
                lines.append(f"{metric.name}{{{rendered}}} {_format_value(sample.value)}")
            else:
                lines.append(f"{metric.name} {_format_value(sample.value)}")
    return "\n".join(lines) + "\n"


from frostline.observability_metrics_collect import Metric as Metric  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import Sample as Sample  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import _by_label as _by_label  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import _gauge as _gauge  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import _label_metric as _label_metric  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import _scalar as _scalar  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import _scalar_metric as _scalar_metric  # noqa: E402, PLC0414
from frostline.observability_metrics_collect import collect_metrics as collect_metrics  # noqa: E402, PLC0414
