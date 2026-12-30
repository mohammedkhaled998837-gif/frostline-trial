"""Metric family types and gauge builders for KPI collection.

Split from ``observability_metrics_collect`` for size; that module
re-exports these names so callers see one collection module.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Sample:
    """One labelled value within a metric family."""

    labels: dict[str, str]
    value: float


@dataclass(frozen=True)
class Metric:
    """A named gauge family with its samples."""

    name: str
    help: str
    samples: list[Sample] = field(default_factory=list)
    type: str = "gauge"


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> float:
    row = conn.execute(sql, params).fetchone()
    return float(row[0]) if row is not None and row[0] is not None else 0.0


def _by_label(
    conn: sqlite3.Connection,
    sql: str,
    label: str,
    values: tuple[str, ...],
    params: tuple[object, ...] = (),
) -> list[Sample]:
    found = {str(row[0]): float(row[1]) for row in conn.execute(sql, params)}
    return [Sample({label: value}, found.get(value, 0.0)) for value in values]


def _gauge(name: str, help_text: str, value: float) -> Metric:
    """One unlabelled gauge family."""
    return Metric(name, help_text, [Sample({}, value)])


def _scalar_metric(
    conn: sqlite3.Connection,
    name: str,
    help_text: str,
    sql: str,
    params: tuple[object, ...] = (),
) -> Metric:
    """One unlabelled gauge whose value is a single SQL scalar."""
    return _gauge(name, help_text, _scalar(conn, sql, params))


def _label_metric(  # noqa: PLR0917 - mirrors _by_label's shape
    conn: sqlite3.Connection,
    name: str,
    help_text: str,
    sql: str,
    label: str,
    values: tuple[str, ...],
    params: tuple[object, ...] = (),
) -> Metric:
    """One labelled gauge family, every label value emitted."""
    return Metric(name, help_text, _by_label(conn, sql, label, values, params))
