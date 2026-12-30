"""Snapshot v24 completeness: FX reference-rate history."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import fxhistory, interchange, observability, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops19(conn: sqlite3.Connection) -> None:
    fxhistory.record_rate(
        conn, "EUR", "USD", "2026-12-23", "1.0800", source="ECB daily", actor="ops"
    )
    fxhistory.record_rate(
        conn,
        "EUR",
        "USD",
        "2026-12-24",
        "1.0850",
        source="ECB daily",
        note="Christmas eve fixing",
        actor="ops",
    )
    # The inverse pair is a separate series, not a reciprocal.
    fxhistory.record_rate(conn, "USD", "EUR", "2026-12-24", "0.921659", actor="ops")
    fxhistory.record_rate(conn, "GBP", "USD", "2026-12-24", "1.27", source="BoE", actor="ops")


def test_snapshot_v24_round_trip_ops19(conn: sqlite3.Connection) -> None:
    seed_ops19(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["fx_reference_rates"] == 4
    assert snapshot["fx_reference_rates"][0]["rate_text"] == "1.08"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["fx_reference_rates"]["created"] == 4

        restored = interchange.export_snapshot(fresh)
        assert restored["fx_reference_rates"] == snapshot["fx_reference_rates"]
        # Nearest-prior lookup answers from the restored history.
        weekend = fxhistory.lookup_rate(fresh, "EUR", "USD", "2026-12-27")
        assert weekend["rate"] == "1.085"
        assert weekend["date"] == "2026-12-24"
        assert weekend["age_days"] == 3
        assert (
            fxhistory.convert_amount(fresh, "100", "EUR", "USD", "2026-12-24")["result"] == "108.50"
        )

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["fx_reference_rates"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["fx_reference_rates"]["skipped"] == 4

        # A corrected rate in the document overwrites under update.
        corrected = copy.deepcopy(snapshot)
        row = next(
            r
            for r in corrected["fx_reference_rates"]
            if r["base_currency"] == "EUR" and r["rate_date"] == "2026-12-24"
        )
        row["rate_text"] = "1.086"
        row["source"] = "ECB corrected"
        summary = interchange.import_snapshot(fresh, corrected, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        assert fxhistory.get_rate(fresh, "EUR", "USD", "2026-12-24")["rate"] == "1.086"
    finally:
        fresh.close()


def test_snapshot_v23_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 23,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["fx_reference_rates"]["created"] == 0


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops19_guards(conn: sqlite3.Connection) -> None:
    seed_ops19(conn)
    snapshot = interchange.export_snapshot(conn)

    def trailing_zero_rate(document: dict) -> None:
        document["fx_reference_rates"][0]["rate_text"] = "1.0800"

    assert "not canonical" in _rejected_fresh(snapshot, trailing_zero_rate)

    def float_rate(document: dict) -> None:
        document["fx_reference_rates"][0]["rate_text"] = 1.08

    assert _rejected_fresh(snapshot, float_rate)

    def exponent_rate(document: dict) -> None:
        document["fx_reference_rates"][0]["rate_text"] = "1.08e0"

    assert "exact decimal" in _rejected_fresh(snapshot, exponent_rate)

    def zero_rate(document: dict) -> None:
        document["fx_reference_rates"][0]["rate_text"] = "0"

    assert "greater than zero" in _rejected_fresh(snapshot, zero_rate)

    def same_currency_pair(document: dict) -> None:
        document["fx_reference_rates"][0]["quote_currency"] = "EUR"

    assert "two different currencies" in _rejected_fresh(snapshot, same_currency_pair)

    def lowercase_code(document: dict) -> None:
        document["fx_reference_rates"][0]["base_currency"] = "eur"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_code)

    def non_canonical_date(document: dict) -> None:
        document["fx_reference_rates"][0]["rate_date"] = "2026-12-23T00:00:00Z"

    assert _rejected_fresh(snapshot, non_canonical_date)

    def non_canonical_source(document: dict) -> None:
        document["fx_reference_rates"][0]["source"] = "ECB  daily"

    assert "not canonical" in _rejected_fresh(snapshot, non_canonical_source)

    def updated_before_created(document: dict) -> None:
        document["fx_reference_rates"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops19_missing_table(conn: sqlite3.Connection) -> None:
    seed_ops19(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE fx_reference_rates")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["fx_reference_rates"] == []
    with pytest.raises(ValidationError, match="fx_reference_rates"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="fx_reference_rates"):
        transfer.export_csv(conn, "fx_reference_rates")
    # Doctor and health skip the absent table instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "fx_reference_rate_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "fx_reference_rates_alerts" not in checks


def test_ops19_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops19(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "fx_reference_rate_incoherent" not in names
    assert "fx_reference_rate_stale" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["fx_reference_rates_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "fx_reference_rates")
    assert text.splitlines()[0].startswith("base_currency,quote_currency,rate_date")
    assert "EUR,USD,2026-12-24,1.085,ECB daily" in text
    assert len(text.splitlines()) == 5

    # A pair with no publication in over a year needs attention.
    conn.execute(
        "UPDATE fx_reference_rates SET rate_date = '2024-06-01' WHERE base_currency = 'GBP'"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "fx_reference_rate_stale" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["fx_reference_rates_alerts"]["status"] == "degraded"
    assert checks["fx_reference_rates_alerts"]["stale_pairs"] == 1

    # Corrupt the data the way hand edits could: a non-canonical
    # rate and a lowercase currency code.
    conn.executescript(
        """
        UPDATE fx_reference_rates SET rate_text = '1.0850'
        WHERE base_currency = 'EUR' AND rate_date = '2026-12-24';
        UPDATE fx_reference_rates SET base_currency = 'usd'
        WHERE base_currency = 'USD';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "fx_reference_rate_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["fx_reference_rates_alerts"]["incoherent_rates"] == 2
