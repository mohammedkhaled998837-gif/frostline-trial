"""Observability: logging configuration, health verdicts, metrics."""

from __future__ import annotations

import io
import json
import logging
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from frostline import observability
from frostline.errors import ValidationError
from frostline.observability_metrics import (
    Metric,
    Sample,
    collect_metrics,
    metrics_payload,
    render_prometheus,
)
from frostline.timeutil import format_ts

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
TS = format_ts(NOW)


@pytest.fixture(autouse=True)
def quiet_logging() -> Iterator[None]:
    observability.configure_logging(environ={})
    yield
    observability.configure_logging(environ={})


def seed_warehouse(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO locations (id, chamber_id, code, capacity_units, created_at) "
        "VALUES (1, 1, 'A-01-1', 200, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO customers (id, code, name, created_at) VALUES (1, 'ACME', 'Acme', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO products (id, customer_id, sku, name, created_at) "
        "VALUES (1, 1, 'PEAS', 'Frozen peas', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO lots (id, product_id, lot_code, expiry_date, created_at) "
        "VALUES (1, 1, 'LOT-1', '2027-01-02', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (1, 1, 100, 25, ?)",
        (TS,),
    )
    conn.commit()


# -- logging configuration ----------------------------------------------------


def test_config_defaults_are_quiet() -> None:
    config = observability.resolve_log_config(environ={})
    assert config.level == "WARNING"
    assert config.format == "human"
    assert config.enabled is False


def test_config_flags_beat_environment() -> None:
    env = {"FROSTLINE_LOG_LEVEL": "ERROR", "FROSTLINE_LOG_FORMAT": "human"}
    config = observability.resolve_log_config(level="debug", format="json", environ=env)
    assert config.level == "DEBUG"
    assert config.format == "json"
    assert config.enabled is True


def test_config_from_environment_enables_logging() -> None:
    config = observability.resolve_log_config(environ={"FROSTLINE_LOG_FILE": "/tmp/frostline.log"})
    assert config.enabled is True
    assert config.file == "/tmp/frostline.log"


def test_config_rejects_bad_level_and_format() -> None:
    with pytest.raises(ValidationError, match="log level"):
        observability.resolve_log_config(level="chatty", environ={})
    with pytest.raises(ValidationError, match="log format"):
        observability.resolve_log_config(format="xml", environ={})


def test_unconfigured_logging_discards_records() -> None:
    stream = io.StringIO()
    observability.configure_logging(stream=stream, environ={})
    observability.get_logger("cli").error("should not appear")
    assert stream.getvalue() == ""


def test_json_logging_with_context_and_redaction() -> None:
    stream = io.StringIO()
    observability.configure_logging(level="INFO", format="json", stream=stream, environ={})
    logger = observability.get_logger("cli")
    with observability.bind_context(actor="sam", command="health", api_token="s3cret"):
        observability.log_event(logger, logging.INFO, "command finished", exit_code=0)
    payload = json.loads(stream.getvalue())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "frostline.cli"
    assert payload["message"] == "command finished"
    assert payload["timestamp"].endswith("Z")
    assert payload["context"]["actor"] == "sam"
    assert payload["context"]["exit_code"] == 0
    assert payload["context"]["api_token"] == "***"
    assert "s3cret" not in stream.getvalue()


def test_human_logging_format() -> None:
    stream = io.StringIO()
    observability.configure_logging(level="DEBUG", stream=stream, environ={}, force=True)
    with observability.bind_context(actor="sam"):
        observability.get_logger().debug("starting up")
    line = stream.getvalue()
    assert "DEBUG" in line
    assert "frostline: starting up" in line
    assert "actor=sam" in line


def test_nested_context_merges_and_restores() -> None:
    with observability.bind_context(actor="sam", command="health"):
        with observability.bind_context(command="metrics"):
            assert observability.current_context() == {"actor": "sam", "command": "metrics"}
        assert observability.current_context()["command"] == "health"
    assert observability.current_context() == {}


def test_file_logging_creates_parent_directories(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "frostline.log"
    observability.configure_logging(level="INFO", format="json", file=str(log_file), environ={})
    observability.get_logger("cli").info("written to file")
    for handler in logging.getLogger("frostline").handlers:
        handler.flush()
    payload = json.loads(log_file.read_text(encoding="utf-8"))
    assert payload["message"] == "written to file"


def test_reconfigure_replaces_handlers_not_stacks() -> None:
    first, second = io.StringIO(), io.StringIO()
    observability.configure_logging(level="INFO", stream=first, environ={})
    observability.configure_logging(level="INFO", stream=second, environ={})
    observability.get_logger().info("once only")
    assert first.getvalue() == ""
    assert second.getvalue().count("once only") == 1


# -- health -------------------------------------------------------------------


def test_health_ok_on_empty_database(conn: sqlite3.Connection) -> None:
    result = observability.health_check(conn, db_path=":memory:", now=NOW)
    assert result["status"] == "ok"
    assert observability.health_exit_code(result["status"]) == 0
    names = {check["name"] for check in result["checks"]}
    assert {"database", "schema_version", "integrity", "disk_space", "doctor"} <= names


def test_health_degraded_by_critical_excursion_and_overdue_invoice(
    conn: sqlite3.Connection,
) -> None:
    seed_warehouse(conn)
    conn.execute(
        "INSERT INTO sensors (id, chamber_id, code, created_at) VALUES (1, 1, 'S1', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, "
        "direction, severity, status) VALUES (1, 1, ?, -5000, 'above', 'critical', 'open')",
        (TS,),
    )
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, due_at, subtotal_cents, "
        "tax_cents, total_cents, paid_cents, created_at) VALUES "
        "(1, 'INV-1', 'issued', '2026-12-01', 1000, 0, 1000, 0, ?)",
        (TS,),
    )
    conn.commit()
    result = observability.health_check(conn, db_path=":memory:", now=NOW)
    assert result["status"] == "degraded"
    assert observability.health_exit_code(result["status"]) == 1
    by_name = {check["name"]: check for check in result["checks"]}
    assert by_name["critical_excursions"]["count"] == 1
    assert by_name["overdue_invoices"]["count"] == 1


def test_health_down_on_future_schema(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (99, ?)", (TS,))
    conn.commit()
    result = observability.health_check(conn, db_path=":memory:", now=NOW)
    assert result["status"] == "down"
    assert observability.health_exit_code(result["status"]) == 2


def test_health_degraded_by_stuck_order(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    old = format_ts(NOW - timedelta(hours=72))
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) "
        "VALUES (1, 'ORD-1', 'picking', ?)",
        (old,),
    )
    conn.commit()
    result = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in result["checks"]}
    assert by_name["stuck_orders"]["count"] == 1
    assert result["status"] == "degraded"


# -- metrics ------------------------------------------------------------------


def metric_map(conn: sqlite3.Connection) -> dict[str, dict[tuple[tuple[str, str], ...], float]]:
    return {
        metric.name: {
            tuple(sorted(sample.labels.items())): sample.value for sample in metric.samples
        }
        for metric in collect_metrics(conn, now=NOW)
    }


def test_metrics_values(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) VALUES "
        "(1, 'ORD-1', 'picking', ?), (1, 'ORD-2', 'shipped', ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, due_at, subtotal_cents, "
        "tax_cents, total_cents, paid_cents, created_at) VALUES "
        "(1, 'INV-1', 'overdue', '2026-12-01', 5000, 500, 5500, 500, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO receipts (customer_id, reference, status, expected_at, arrived_at, "
        "created_at) VALUES (1, 'RCV-1', 'arrived', ?, ?, ?)",
        (TS, TS, TS),
    )
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES "
        "('receive', 1, 100, ?), ('pick', 1, -25, ?)",
        (TS, TS),
    )
    conn.commit()
    values = metric_map(conn)
    assert values["frostline_stock_units_on_hand"][()] == 100
    assert values["frostline_stock_units_reserved"][()] == 25
    assert values["frostline_stock_units_available"][()] == 75
    assert values["frostline_occupancy_percent"][()] == 50.0
    assert values["frostline_orders"][(("status", "picking"),)] == 1
    assert values["frostline_orders"][(("status", "draft"),)] == 0
    assert values["frostline_unpaid_invoice_cents"][()] == 5000
    assert values["frostline_overdue_invoice_cents"][()] == 5000
    assert values["frostline_overdue_invoices"][()] == 1
    assert values["frostline_receipts_expected_today"][()] == 1
    assert values["frostline_receipts_arrived_today"][()] == 1
    # LOT-1 expires 2027-01-02: inside 7 days of 2026-12-26, and 30.
    assert values["frostline_lots_expiring"][(("window", "7d"),)] == 1
    assert values["frostline_lots_expiring"][(("window", "30d"),)] == 1
    assert values["frostline_movements_last_24h"][(("kind", "receive"),)] == 1
    assert values["frostline_movements_last_24h"][(("kind", "ship"),)] == 0
    assert values["frostline_open_excursions"][(("severity", "critical"),)] == 0


def test_metrics_payload_is_json_friendly(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    payload = metrics_payload(conn, now=NOW)
    assert payload["generated_at"] == TS
    names = [metric["name"] for metric in payload["metrics"]]
    assert "frostline_occupancy_percent" in names
    json.dumps(payload)  # must not raise


def test_prometheus_rendering_escapes_labels_and_help() -> None:
    metrics = [
        Metric(
            "frostline_example",
            "Help with a \\ backslash and\nnewline.",
            [Sample({"label": 'va"l\\ue\nnext'}, 3), Sample({}, 2.5)],
        )
    ]
    text = render_prometheus(metrics)
    assert "# HELP frostline_example Help with a \\\\ backslash and\\nnewline." in text
    assert "# TYPE frostline_example gauge" in text
    assert 'frostline_example{label="va\\"l\\\\ue\\nnext"} 3' in text
    assert "frostline_example 2.5" in text
    assert text.endswith("\n")


def test_prometheus_snapshot_shape(conn: sqlite3.Connection) -> None:
    seed_warehouse(conn)
    text = render_prometheus(collect_metrics(conn, now=NOW))
    assert "# TYPE frostline_stock_units_on_hand gauge" in text
    assert "frostline_stock_units_on_hand 100" in text
    assert 'frostline_orders{status="picking"} 0' in text
