"""Review round 52: site holds in snapshot, CSV, doctor, health.

Site holds (schema v77) ride snapshot v44: an export carries the
register, so a restore keeps the operations fence instead of
silently losing it. Doctor and health judge the register like
every other hold register.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, sitehold, sites, transfer

UTC = timezone.utc

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


def _seed(conn: sqlite3.Connection) -> None:
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    sitehold.place_hold(
        conn,
        "NORTH",
        "Roof leak over chamber row",
        category="maintenance",
        severity="critical",
        actor="ops",
    )
    first = sitehold.place_hold(conn, "SOUTH", "Gate motor fault", actor="ops")
    sitehold.release_hold(conn, first["id"], note="Motor replaced", actor="ops")


def test_snapshot_and_csv_carry_site_holds(conn: sqlite3.Connection) -> None:
    _seed(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["site_holds"] == 2
    assert [row["site_code"] for row in snapshot["site_holds"]] == ["NORTH", "SOUTH"]
    csv_text = transfer.export_csv(conn, "site_holds")
    assert "NORTH" in csv_text
    assert "Roof leak over chamber row" in csv_text

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        # The fence restores with the site: NORTH stays held and
        # SOUTH's released history is kept, not resurrected.
        assert sitehold.check_site_hold(fresh, "NORTH")["on_hold"] is True
        assert sitehold.check_site_hold(fresh, "SOUTH")["on_hold"] is False
        assert len(sitehold.list_holds(fresh)) == 2
        # An older document without the section still imports.
        older = interchange.export_snapshot(conn)
        older["schema_version"] = 43
        del older["site_holds"]
        del older["counts"]["site_holds"]
        summary = interchange.import_snapshot(fresh, older, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert sitehold.check_site_hold(fresh, "NORTH")["on_hold"] is True
    finally:
        fresh.close()


def test_doctor_and_health_judge_site_holds(conn: sqlite3.Connection) -> None:
    _seed(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hold_incoherent" not in names
    assert "site_hold_closed_site" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["site_holds_alerts"]["status"] == "ok"

    # An active hold left on a closed site needs attention: the
    # fence should have been released, not left standing.
    sites.set_site_status(conn, "NORTH", "closed")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hold_closed_site" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["site_holds_alerts"]["status"] == "degraded"
    assert checks["site_holds_alerts"]["closed_site_holds"] == 1

    # Corrupt the data the way hand edits could: a padded reason,
    # a second active hold, and one for a site that is gone.
    sitehold.place_hold(conn, "SOUTH", "Yard gate locked", actor="ops")
    conn.executescript(
        """
        UPDATE site_holds
        SET reason = ' Roof leak over chamber row '
        WHERE reason = 'Roof leak over chamber row';
        DROP INDEX idx_site_holds_active_identity;
        INSERT INTO site_holds (site_code, category, severity,
            reason, note, review_by, status, created_at, created_by,
            updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('SOUTH', 'safety', 'major', 'Second active hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        INSERT INTO site_holds (site_code, category, severity,
            reason, note, review_by, status, created_at, created_by,
            updated_at, updated_by, released_at, released_by,
            release_note)
        VALUES ('GHOST', 'safety', 'major', 'Ghost site hold', '',
            '', 'active', '2026-12-26T00:00:00Z', 'ops',
            '2026-12-26T00:00:00Z', 'ops', '', '', '');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hold_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded reason, the two-active pair, and the ghost site.
    assert checks["site_holds_alerts"]["incoherent_holds"] == 3


def test_doctor_and_health_skip_absent_site_holds(
    conn: sqlite3.Connection,
) -> None:
    _seed(conn)
    conn.execute("DROP TABLE site_holds")
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "site_hold_incoherent" not in names
    assert "site_hold_closed_site" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "site_holds_alerts" not in checks
