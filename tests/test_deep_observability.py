"""Deep edge-case tests for observability.

Split from test_deep_interchange_observability.py at the observability
seam; label and feed edges stay there.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from frostline import (
    observability,
    observability_metrics,
)
from frostline.errors import ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)
from test_billing_extras import seed_invoice
from test_deep_interchange_observability import NOW

UTC = timezone.utc

# -- observability ------------------------------------------------------------

MOMENT = datetime(2026, 1, 1, tzinfo=UTC)


def check_named(health: dict, name: str) -> dict:
    return next(check for check in health["checks"] if check["name"] == name)


def metric_values(conn: sqlite3.Connection, name: str) -> dict[str, float]:
    metric = next(
        item
        for item in observability_metrics.collect_metrics(conn, now=MOMENT)
        if item.name == name
    )
    return {
        next(iter(sample.labels.values())) if sample.labels else "": sample.value
        for sample in metric.samples
    }


def test_health_exit_code_mapping() -> None:
    assert observability.health_exit_code("ok") == 0
    assert observability.health_exit_code("degraded") == 1
    assert observability.health_exit_code("down") == 2
    assert observability.health_exit_code("mystery") == 2


def test_health_empty_database_is_ok_with_all_checks(conn: sqlite3.Connection) -> None:
    health = observability.health_check(conn, now=MOMENT)
    assert health["status"] == "ok"
    assert health["generated_at"] == NOW
    names = [check["name"] for check in health["checks"]]
    assert names == [
        "database",
        "schema_version",
        "integrity",
        "disk_space",
        "critical_excursions",
        "overdue_invoices",
        "stuck_orders",
        "quality_alerts",
        "maintenance_alerts",
        "transfers_in_transit",
        "energy_alerts",
        "sla_alerts",
        "returns_alerts",
        "pallets_alerts",
        "tempering_alerts",
        "labour_alerts",
        "dock_alerts",
        "tempering_billing_alerts",
        "claims_alerts",
        "waves_alerts",
        "recall_alerts",
        "contracts_alerts",
        "detention_alerts",
        "tax_alerts",
        "count_policies_alerts",
        "portal_alerts",
        "edi_alerts",
        "yard_alerts",
        "currency_alerts",
        "shortfall_alerts",
        "mapping_alerts",
        "purchasing_alerts",
        "crossdock_alerts",
        "incidents_alerts",
        "onboarding_alerts",
        "transport_alerts",
        "scheduling_alerts",
        "assets_alerts",
        "servicedesk_alerts",
        "budgets_alerts",
        "training_alerts",
        "visitors_alerts",
        "permits_alerts",
        "documents_alerts",
        "risks_alerts",
        "portal_tokens_alerts",
        "webhooks_alerts",
        "report_subscriptions_alerts",
        "api_keys_alerts",
        "retention_alerts",
        "operators_alerts",
        "feature_flags_alerts",
        "message_templates_alerts",
        "scheduled_jobs_alerts",
        "contacts_alerts",
        "saved_views_alerts",
        "units_alerts",
        "holidays_alerts",
        "fx_reference_rates_alerts",
        "site_hours_alerts",
        "holiday_packs_alerts",
        "dock_door_blackouts_alerts",
        "chamber_defrost_schedules_alerts",
        "calibration_reminders_alerts",
        "chamber_energy_budgets_alerts",
        "dock_door_maintenance_windows_alerts",
        "customer_credit_holds_alerts",
        "location_quarantine_holds_alerts",
        "supplier_quality_holds_alerts",
        "chamber_access_holds_alerts",
        "dock_door_holds_alerts",
        "sensor_holds_alerts",
        "customer_holds_alerts",
        "location_holds_alerts",
        "asset_holds_alerts",
        "vehicle_holds_alerts",
        "pallet_holds_alerts",
        "container_holds_alerts",
        "site_holds_alerts",
        "doctor",
    ]
    assert check_named(health, "disk_space")["detail"].startswith("in-memory")


def test_health_schema_behind_degraded_ahead_down(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM schema_migrations WHERE version > 1")
    conn.commit()
    health = observability.health_check(conn, now=MOMENT)
    schema = check_named(health, "schema_version")
    assert schema["status"] == "degraded"
    assert "behind" in schema["detail"]
    assert schema["schema_version"] == 1
    assert health["status"] == "degraded"
    conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (999, ?)", (NOW,))
    conn.commit()
    health = observability.health_check(conn, now=MOMENT)
    assert check_named(health, "schema_version")["status"] == "down"
    assert health["status"] == "down"


def test_health_acknowledged_critical_is_degraded_not_down(
    conn: sqlite3.Connection,
) -> None:
    chamber_id = seed_chamber(conn)
    cursor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, created_at) VALUES (?, 'S1', ?)",
        (chamber_id, NOW),
    )
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, direction, "
        "severity, status, acknowledged_at) VALUES (?, ?, '2025-12-31T23:00:00Z', -5000, "
        "'above', 'critical', 'acknowledged', '2025-12-31T23:30:00Z')",
        (chamber_id, int(cursor.lastrowid or 0)),
    )
    conn.commit()
    health = observability.health_check(conn, now=MOMENT)
    critical = check_named(health, "critical_excursions")
    assert critical["status"] == "degraded"
    assert critical["count"] == 1
    assert health["status"] == "degraded"


def test_health_overdue_invoice_due_today_ok_yesterday_degraded(
    conn: sqlite3.Connection,
) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        due_at="2026-01-01",
        total_cents=5000,
        lines=[("Storage", 5000)],
    )
    health = observability.health_check(conn, now=MOMENT)
    assert check_named(health, "overdue_invoices")["status"] == "ok"
    conn.execute("UPDATE invoices SET due_at = '2025-12-31'")
    conn.commit()
    health = observability.health_check(conn, now=MOMENT)
    overdue = check_named(health, "overdue_invoices")
    assert overdue["status"] == "degraded"
    assert overdue["count"] == 1


def test_health_stuck_picking_48h_boundary(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) "
        "VALUES (?, 'ORD-OLD', 'picking', '2025-12-30T00:00:00Z')",
        (customer_id,),
    )
    conn.commit()
    # Exactly 48 hours old: not yet stuck (strictly older counts).
    health = observability.health_check(conn, now=MOMENT)
    assert check_named(health, "stuck_orders")["status"] == "ok"
    later = datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)
    health = observability.health_check(conn, now=later)
    stuck = check_named(health, "stuck_orders")
    assert stuck["status"] == "degraded"
    assert stuck["count"] == 1


def test_health_disk_missing_directory_is_degraded(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    health = observability.health_check(
        conn, now=MOMENT, db_path=str(tmp_path / "gone" / "db.sqlite")
    )
    disk = check_named(health, "disk_space")
    assert disk["status"] == "degraded"
    assert "cannot stat" in disk["detail"]
    assert health["status"] == "degraded"


def test_metrics_empty_database_emits_zero_families(conn: sqlite3.Connection) -> None:
    assert metric_values(conn, "frostline_occupancy_percent") == {"": 0.0}
    assert metric_values(conn, "frostline_orders") == {
        "draft": 0.0,
        "confirmed": 0.0,
        "picking": 0.0,
        "packed": 0.0,
        "shipped": 0.0,
        "delivered": 0.0,
        "cancelled": 0.0,
    }
    assert metric_values(conn, "frostline_open_excursions") == {
        "minor": 0.0,
        "major": 0.0,
        "critical": 0.0,
    }
    assert metric_values(conn, "frostline_movements_last_24h")["ship"] == 0.0
    text = observability_metrics.render_prometheus(
        observability_metrics.collect_metrics(conn, now=MOMENT)
    )
    assert 'frostline_orders{status="shipped"} 0' in text
    assert "# TYPE frostline_orders gauge" in text
    assert text.endswith("\n")


def test_metrics_expiring_windows_and_status_filters(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    location_id = seed_location(conn, chamber_id, "A-01")
    for code, expiry, status, qty in (
        ("IN7", "2026-01-08", "available", 10),  # exactly 7 days out
        ("IN8", "2026-01-09", "available", 20),
        ("QUAR", "2026-01-03", "quarantine", 30),
        ("GONE", "2026-01-03", "depleted", 40),
        ("EMPTY", "2026-01-03", "available", 0),
        ("PAST", "2025-12-31", "available", 50),
    ):
        lot_id = seed_lot(conn, product_id, code, expiry_date=expiry, status=status)
        seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty)
    assert metric_values(conn, "frostline_lots_expiring") == {"7d": 2.0, "30d": 3.0}


def test_metrics_movements_24h_boundary(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    for at, qty in (("2025-12-31T00:00:00Z", 5), ("2025-12-30T23:59:59Z", 7)):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
            "VALUES ('receive', ?, ?, ?)",
            (lot_id, qty, at),
        )
    conn.commit()
    # Exactly 24h old counts; one second older does not.
    assert metric_values(conn, "frostline_movements_last_24h")["receive"] == 1.0


def test_metrics_unpaid_and_overdue_exclusions(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, now=NOW)
    seed_invoice(
        conn,
        customer_id,
        "INV-OVER",
        due_at="2025-12-01",
        total_cents=10000,
        paid_cents=2500,
        lines=[("Storage", 10000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-PAID",
        status="paid",
        due_at="2025-12-01",
        total_cents=9000,
        paid_cents=9000,
        lines=[("Storage", 9000)],
    )
    seed_invoice(
        conn,
        customer_id,
        "INV-DRAFT",
        status="draft",
        due_at="2025-12-01",
        total_cents=7000,
        lines=[("Storage", 7000)],
    )
    assert metric_values(conn, "frostline_unpaid_invoice_cents") == {"": 7500.0}
    assert metric_values(conn, "frostline_overdue_invoice_cents") == {"": 7500.0}
    assert metric_values(conn, "frostline_overdue_invoices") == {"": 1.0}


def test_metrics_occupancy_excludes_uncapacitated_and_inactive(
    conn: sqlite3.Connection,
) -> None:
    chamber_id = seed_chamber(conn)
    customer_id = seed_customer(conn, now=NOW)
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    rated = seed_location(conn, chamber_id, "A-01", capacity_units=200)
    bulk = seed_location(conn, chamber_id, "BULK", capacity_units=0)
    seed_stock_row(conn, lot_id=lot_id, location_id=rated, qty=50, reserved=10)
    seed_stock_row(conn, lot_id=lot_id, location_id=bulk, qty=900)
    assert metric_values(conn, "frostline_location_capacity_units") == {"": 200.0}
    assert metric_values(conn, "frostline_occupancy_percent") == {"": 25.0}
    assert metric_values(conn, "frostline_stock_units_on_hand") == {"": 950.0}
    assert metric_values(conn, "frostline_stock_units_available") == {"": 940.0}


def test_prometheus_escaping_and_number_formatting() -> None:
    assert observability_metrics._escape_label_value('a"b\\c\nd') == 'a\\"b\\\\c\\nd'
    assert observability_metrics._escape_help("a\\b\nc") == "a\\\\b\\nc"
    assert observability_metrics._format_value(12.0) == "12"
    assert observability_metrics._format_value(12.5) == "12.5"
    assert observability_metrics._clean_number(3.0) == 3
    assert isinstance(observability_metrics._clean_number(3.0), int)
    assert observability_metrics._clean_number(3.25) == 3.25


def test_metrics_payload_shape_and_clean_numbers(conn: sqlite3.Connection) -> None:
    payload = observability_metrics.metrics_payload(conn, now=MOMENT)
    assert payload["generated_at"] == NOW
    by_name = {metric["name"]: metric for metric in payload["metrics"]}
    assert by_name["frostline_stock_units_on_hand"]["samples"] == [{"labels": {}, "value": 0}]
    json.dumps(payload)  # must be JSON-serializable as-is


def test_log_config_env_and_flag_precedence() -> None:
    empty = observability.resolve_log_config(environ={})
    assert empty.as_dict() == {
        "level": "WARNING",
        "format": "human",
        "file": "",
        "enabled": False,
        "logger": "frostline",
    }
    env = {"FROSTLINE_LOG_LEVEL": "debug", "FROSTLINE_LOG_FORMAT": "JSON"}
    config = observability.resolve_log_config(environ=env)
    assert (config.level, config.format, config.enabled) == ("DEBUG", "json", True)
    # Explicit flags beat the environment.
    config = observability.resolve_log_config(level="warning", file="/tmp/x.log", environ=env)
    assert (config.level, config.file) == ("WARNING", "/tmp/x.log")
    # Empty env values do not enable logging.
    config = observability.resolve_log_config(environ={"FROSTLINE_LOG_LEVEL": ""})
    assert config.enabled is False
    with pytest.raises(ValidationError, match="log level"):
        observability.resolve_log_config(environ={"FROSTLINE_LOG_LEVEL": "chatty"})
    with pytest.raises(ValidationError, match="log format"):
        observability.resolve_log_config(format="yaml", environ={})


def test_redact_nested_containers_and_auth_keys() -> None:
    payload = {
        "items": [{"password": "p1"}, ("visible", {"api_key": "k"})],
        "authorization": "Bearer xyz",
        "nested": {"deep": {"refresh_token": "r"}},
        "plain": "visible",
    }
    redacted = observability._redact(payload)
    assert redacted["items"][0]["password"] == "***"
    assert redacted["items"][1] == ["visible", {"api_key": "***"}]
    assert redacted["authorization"] == "***"
    assert redacted["nested"]["deep"]["refresh_token"] == "***"
    assert redacted["plain"] == "visible"
    assert payload["items"][0]["password"] == "p1"  # input untouched


def test_get_logger_namespacing() -> None:
    assert observability.get_logger("billing").name == "frostline.billing"
    assert observability.get_logger("frostline.cli").name == "frostline.cli"
    assert observability.get_logger().name == "frostline"
    assert observability.get_logger("frostline").name == "frostline"


def test_bind_context_merges_and_restores_after_exception() -> None:
    with observability.bind_context(actor="sam"):
        assert observability.current_context() == {"actor": "sam"}
        with (
            pytest.raises(RuntimeError),
            observability.bind_context(actor="lee", password="secret"),
        ):
            context = observability.current_context()
            assert context["actor"] == "lee"  # inner wins
            assert context["password"] == "***"  # redacted on bind
            raise RuntimeError("boom")
        assert observability.current_context() == {"actor": "sam"}
    assert observability.current_context() == {}


def test_log_formatters_render_context_and_escape() -> None:
    record = logging.LogRecord(
        "frostline.cli", logging.INFO, __file__, 1, "hello %s", ("world",), None
    )
    record.frostline_context = {"actor": "sam"}  # type: ignore[attr-defined]
    payload = json.loads(observability.JsonFormatter().format(record))
    assert payload["level"] == "INFO"
    assert payload["message"] == "hello world"
    assert payload["context"] == {"actor": "sam"}
    human = observability.HumanFormatter().format(record)
    assert "INFO" in human
    assert "[actor=sam]" in human
