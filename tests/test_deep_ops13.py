"""Deep boundary tests for API keys and data retention.

Edges the service suites do not pin: the scope hierarchy at every
rank pair, expiry/creation moments to the second, denial precedence
when reasons stack, exact argument bounds, sweep cutoffs across
leap days, batch arithmetic including the exact-cap finish, preview
overrides, and seeded models reconciling usage and deletions.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import api_keys, retention
from frostline.api_keys_schema import apply_api_keys_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.retention_schema import apply_retention_schema
from frostline.timeutil import format_ts, parse_ts

NOW = "2026-12-26T00:00:00Z"
OLD = "2026-09-26T23:59:59Z"  # one second past a 90-day horizon at NOW


@pytest.fixture()
def kconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_api_keys_schema(conn)
    yield conn


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_retention_schema(conn)
    yield conn


def issue(conn: sqlite3.Connection, name: str = "wms-sync", **kw: object) -> dict[str, object]:
    kw.setdefault("actor", "ops")
    return api_keys.create_key(conn, name, **kw)  # type: ignore[arg-type]


def shift(stamp: object, **delta: float) -> str:
    return format_ts(parse_ts(str(stamp)) + timedelta(**delta))


def seed_portal(conn: sqlite3.Connection, accessed_at: str) -> None:
    conn.execute(
        "INSERT INTO portal_access_log (scope, resource, outcome, reason, accessed_at) "
        "VALUES ('invoices', 'INV-1', 'granted', '', ?)",
        (accessed_at,),
    )
    conn.commit()


def seed_attempts(conn: sqlite3.Connection, status: str, stamps: list[str], name: str) -> None:
    cursor = conn.execute(
        "INSERT INTO webhook_subscriptions (name, url, secret_prefix, secret_hash, "
        "event_prefixes, created_at, updated_at) VALUES (?, 'https://example.com/hook', "
        "'abc123', ?, 'invoice', ?, ?)",
        (name, "a" * 64, NOW, NOW),
    )
    sub_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO webhook_deliveries (subscription_id, event_type, payload, status, "
        "attempt_count, created_at, delivered_at) VALUES (?, 'invoice.issued', '{}', ?, ?, ?, ?)",
        (sub_id, status, len(stamps), NOW, NOW if status == "delivered" else ""),
    )
    delivery_id = int(cursor.lastrowid or 0)
    for number, stamp in enumerate(stamps, start=1):
        conn.execute(
            "INSERT INTO webhook_delivery_attempts (delivery_id, attempt_no, outcome, "
            "status_code, attempted_at) VALUES (?, ?, 'failed', 500, ?)",
            (delivery_id, number, stamp),
        )
    conn.commit()


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# --- scope hierarchy and canonicalisation -----------------------------


@pytest.mark.parametrize(
    ("granted", "allowed"),
    [
        (("read",), {"read"}),
        (("write",), {"read", "write"}),
        (("admin",), {"read", "write", "admin"}),
        (("read", "admin"), {"read", "write", "admin"}),
        (("read", "write"), {"read", "write"}),
    ],
)
def test_every_grant_against_every_requirement(
    kconn: sqlite3.Connection, granted: tuple[str, ...], allowed: set[str]
) -> None:
    created = issue(kconn, scopes=granted)
    for scope in api_keys.SCOPES:
        result = api_keys.verify_key(kconn, str(created["api_key"]), scope=scope)
        assert result["ok"] is (scope in allowed), (granted, scope)
    fetched = api_keys.get_key(kconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["usage_count"] == len(allowed)  # only grants counted


def test_scopes_are_normalised_deduped_and_ordered(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, scopes=[" ADMIN ", "read", "admin", "Write", "read"])
    assert created["scopes"] == ["read", "write", "admin"]
    assert kconn.execute("SELECT scopes FROM api_keys").fetchone()[0] == "read,write,admin"
    result = api_keys.verify_key(kconn, str(created["api_key"]), scope=" WRITE ")
    assert result["ok"] is True and result["scope"] == "write"


@pytest.mark.parametrize(
    "scopes", [{"read"}, {"read": True}, "read", 123, None, [""], ["read", "root"], [123], [None]]
)
def test_hostile_scope_shapes_are_refused(kconn: sqlite3.Connection, scopes: object) -> None:
    with pytest.raises(ValidationError):
        issue(kconn, scopes=scopes)
    assert api_keys.list_keys(kconn) == []


# --- expiry and creation moments, to the second -----------------------


def test_valid_days_bounds_and_exact_expiry(kconn: sqlite3.Connection) -> None:
    for name, days in (("one-day", 1), ("longest", 3650)):
        created = issue(kconn, name, valid_days=days)
        span = parse_ts(str(created["expires_at"])) - parse_ts(str(created["created_at"]))
        assert span == timedelta(days=days)
    for bad in (0, -1, 3651, 1.0, "30"):
        with pytest.raises(ValidationError):
            issue(kconn, f"bad-{bad!r}", valid_days=bad)
    assert len(api_keys.list_keys(kconn)) == 2


def test_explicit_expiry_is_normalised_to_utc(kconn: sqlite3.Connection) -> None:
    assert issue(kconn, expires_at="2999-01-01T02:00:00+02:00")["expires_at"] == (
        "2999-01-01T00:00:00Z"
    )
    assert issue(kconn, "bare", expires_at="2999-06-15")["expires_at"] == "2999-06-15T00:00:00Z"
    for bad in ("", "2999-01-01T00:00:00", "not-a-date", 0, False):
        with pytest.raises(ValidationError):
            issue(kconn, f"bad-{bad!r}", expires_at=bad)


def test_creation_and_expiry_moments_are_judged_exactly(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, valid_days=2)
    key = str(created["api_key"])
    assert api_keys.verify_key(kconn, key, at=str(created["created_at"]))["ok"] is True
    before = shift(created["created_at"], seconds=-1)
    assert api_keys.verify_key(kconn, key, at=before)["reason"] == "not_yet_valid"
    last = shift(created["expires_at"], seconds=-1)
    assert api_keys.verify_key(kconn, key, at=last)["ok"] is True
    assert api_keys.verify_key(kconn, key, at=str(created["expires_at"]))["reason"] == "expired"
    offset = parse_ts(last).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    assert api_keys.verify_key(kconn, key, at=offset)["ok"] is True


def test_denial_precedence_when_reasons_stack(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, scopes=("read",), valid_days=1)
    key = str(created["api_key"])
    after_expiry = shift(created["expires_at"], days=1)
    result = api_keys.verify_key(kconn, key, scope="admin", at=after_expiry)
    assert result["reason"] == "expired"  # expired beats under-scoped
    api_keys.revoke_key(kconn, int(created["id"]))  # type: ignore[arg-type]
    result = api_keys.verify_key(kconn, key, scope="admin", at=after_expiry)
    assert result["reason"] == "revoked"  # revoked beats expired
    before = shift(created["created_at"], seconds=-1)
    assert api_keys.verify_key(kconn, key, at=before)["reason"] == "not_yet_valid"
    unknown = api_keys.verify_key(kconn, "flk_nope", scope="admin")
    assert unknown == {"ok": False, "reason": "unknown_key", "scope": "admin"}


def test_last_used_never_rewinds_but_usage_still_counts(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, valid_days=30)
    key = str(created["api_key"])
    later, earlier = shift(created["created_at"], days=10), shift(created["created_at"], days=1)
    assert api_keys.verify_key(kconn, key, at=later)["usage_count"] == 1
    assert api_keys.verify_key(kconn, key, at=earlier)["usage_count"] == 2
    fetched = api_keys.get_key(kconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["last_used_at"] == later and fetched["usage_count"] == 2


def test_presentation_length_bound_is_after_trimming(kconn: sqlite3.Connection) -> None:
    created = issue(kconn)
    key = str(created["api_key"])
    assert api_keys.verify_key(kconn, "x" * 256)["reason"] == "unknown_key"
    with pytest.raises(ValidationError, match="at most 256"):
        api_keys.verify_key(kconn, "x" * 257)
    assert api_keys.verify_key(kconn, " " * 300 + key + "\n")["ok"] is True
    for presented in (key.upper(), key[:8] + " " + key[8:], str(created["key_prefix"]), "flk_"):
        assert api_keys.verify_key(kconn, presented)["reason"] == "unknown_key"


# --- names, actors, and listing bounds --------------------------------


def test_name_and_actor_bounds(kconn: sqlite3.Connection) -> None:
    assert issue(kconn, "n" * 80)["name"] == "n" * 80
    with pytest.raises(ValidationError, match="at most 80"):
        issue(kconn, "n" * 81)
    assert issue(kconn, "  padded-name  ")["name"] == "padded-name"
    with pytest.raises(ConflictError):
        issue(kconn, "PADDED-NAME")
    issue(kconn, "sync flk_aaaaaaaa11111111")  # scrubbed names can clash
    with pytest.raises(ConflictError):
        issue(kconn, "sync flk_bbbbbbbb22222222")
    with pytest.raises(ValidationError):
        issue(kconn, 123)  # type: ignore[arg-type]
    assert issue(kconn, "a", actor=None)["created_by"] == "operator"
    assert issue(kconn, "b", actor="   ")["created_by"] == "operator"
    assert issue(kconn, "c", actor="  ops-lead ")["created_by"] == "ops-lead"
    with pytest.raises(ValidationError, match="at most 80"):
        issue(kconn, "d", actor="x" * 81)


def test_revoke_reason_bounds_and_none(kconn: sqlite3.Connection) -> None:
    first = issue(kconn, "first")
    revoked = api_keys.revoke_key(kconn, int(first["id"]), reason="r" * 500)  # type: ignore[arg-type]
    assert revoked["revoke_reason"] == "r" * 500
    second = issue(kconn, "second")
    with pytest.raises(ValidationError, match="at most 500"):
        api_keys.revoke_key(kconn, int(second["id"]), reason="r" * 501)  # type: ignore[arg-type]
    assert api_keys.get_key(kconn, int(second["id"]))["status"] == "active"  # type: ignore[arg-type]
    third = issue(kconn, "third")
    assert api_keys.revoke_key(kconn, int(third["id"]), reason=None)["revoke_reason"] == ""  # type: ignore[arg-type]


def test_list_pagination_tiles_and_validates(kconn: sqlite3.Connection) -> None:
    for index in range(7):
        issue(kconn, f"key-{index}")
    pages = [
        [entry["name"] for entry in api_keys.list_keys(kconn, limit=3, offset=offset)]
        for offset in (0, 3, 6, 9)
    ]
    assert pages == [["key-6", "key-5", "key-4"], ["key-3", "key-2", "key-1"], ["key-0"], []]
    assert api_keys.list_keys(kconn, status=" ACTIVE ", limit=2)[0]["name"] == "key-6"
    for kwargs in ({"limit": 0}, {"limit": -1}, {"limit": True}, {"offset": -1}):
        with pytest.raises(ValidationError):
            api_keys.list_keys(kconn, **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="status must be one of"):
        api_keys.list_keys(kconn, status="expired")
    for bad_id in (0, -1, True, "1", 1.0):
        with pytest.raises(ValidationError, match="positive whole number"):
            api_keys.get_key(kconn, bad_id)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError):
        api_keys.get_key(kconn, 999)


def test_expiring_horizon_is_inclusive_and_ordered(kconn: sqlite3.Connection) -> None:
    at = "2027-01-01T00:00:00Z"
    issue(kconn, "at-horizon", expires_at="2027-01-31T00:00:00Z")
    issue(kconn, "past-horizon", expires_at="2027-01-31T00:00:01Z")
    issue(kconn, "same-moment", expires_at="2027-01-31T00:00:00Z")
    issue(kconn, "already-out", expires_at="2026-12-31T23:59:59Z")
    issue(kconn, "no-expiry")
    report = api_keys.expiring_keys(kconn, within_days=30, at=at)
    names = [entry["name"] for entry in report["keys"]]  # type: ignore[index]
    assert names == ["already-out", "at-horizon", "same-moment"]
    assert report["expired_count"] == 1 and report["expiring_count"] == 3
    zero = api_keys.expiring_keys(kconn, within_days=0, at=at)
    assert [entry["name"] for entry in zero["keys"]] == ["already-out"]  # type: ignore[index]
    for bad in (-1, 3651, True, 1.5):
        with pytest.raises(ValidationError):
            api_keys.expiring_keys(kconn, within_days=bad)  # type: ignore[arg-type]
    assert api_keys.expiring_keys(kconn, within_days=3650, at=at)["expiring_count"] == 4


def test_plaintext_and_hash_never_reach_audit_or_listings(kconn: sqlite3.Connection) -> None:
    created = issue(kconn, scopes=("admin",))
    key = str(created["api_key"])
    api_keys.verify_key(kconn, key, scope="admin")
    api_keys.revoke_key(kconn, int(created["id"]), reason="done")  # type: ignore[arg-type]
    audit_text = str([dict(row) for row in kconn.execute("SELECT * FROM audit_log").fetchall()])
    stored_hash = str(kconn.execute("SELECT key_hash FROM api_keys").fetchone()[0])
    assert key not in audit_text and stored_hash not in audit_text
    assert stored_hash not in str(api_keys.list_keys(kconn))
    assert len(str(created["key_prefix"])) == 12


def test_seeded_keys_reconcile_usage_against_model(kconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    rank = {scope: index + 1 for index, scope in enumerate(api_keys.SCOPES)}
    keys = []
    for index in range(14):
        granted = rng.sample(api_keys.SCOPES, rng.randint(1, 3))
        valid_days = rng.choice([None, 1, 30])
        created = issue(kconn, f"seeded-{index}", scopes=granted, valid_days=valid_days)
        keys.append((created, max(rank[scope] for scope in granted), valid_days))
    assert len({str(created["api_key"]) for created, _, _ in keys}) == 14
    expected = {int(created["id"]): 0 for created, _, _ in keys}  # type: ignore[arg-type]
    for created, granted_rank, valid_days in keys:
        for days_after in (0, 2):
            scope = rng.choice(api_keys.SCOPES)
            moment = shift(created["created_at"], days=days_after)
            result = api_keys.verify_key(kconn, str(created["api_key"]), scope=scope, at=moment)
            expired = valid_days is not None and days_after >= valid_days
            expected_ok = not expired and granted_rank >= rank[scope]
            assert result["ok"] is expected_ok, (created["name"], scope, days_after)
            if expected_ok:
                expected[int(created["id"])] += 1  # type: ignore[arg-type]
            assert result["usage_count"] == expected[int(created["id"])]  # type: ignore[arg-type]
    for created, _, _ in keys:
        fetched = api_keys.get_key(kconn, int(created["id"]))  # type: ignore[arg-type]
        assert fetched["usage_count"] == expected[int(created["id"])]  # type: ignore[arg-type]


# --- retention policy bounds ------------------------------------------


@pytest.mark.parametrize("days", [1, 36500])
def test_retain_days_exact_bounds(rconn: sqlite3.Connection, days: int) -> None:
    policy = retention.set_policy(rconn, target=" Portal_Access_Log ", retain_days=days, at=NOW)
    assert policy["retain_days"] == days and policy["target"] == "portal_access_log"
    assert retention.get_policy(rconn, "PORTAL_ACCESS_LOG")["configured"] is True


@pytest.mark.parametrize("days", [0, -1, 36501, True, 1.0, "90", None])
def test_retain_days_hostile_values_refused(rconn: sqlite3.Connection, days: object) -> None:
    with pytest.raises(ValidationError):
        retention.set_policy(rconn, target="portal_access_log", retain_days=days, at=NOW)  # type: ignore[arg-type]
    assert retention.get_policy(rconn, "portal_access_log")["configured"] is False
    with pytest.raises(ValidationError, match="target must be one of"):
        retention.get_policy(rconn, "portal-access-log")


def test_policy_update_preserves_creation_and_clears_note(rconn: sqlite3.Connection) -> None:
    retention.set_policy(
        rconn,
        target="readings",
        retain_days=365,
        note="archive yearly",
        at="2026-01-01T00:00:00Z",
        actor="first",
    )
    updated = retention.set_policy(
        rconn, target="readings", retain_days=730, at=NOW, actor="second"
    )
    assert (updated["created_at"], updated["created_by"]) == ("2026-01-01T00:00:00Z", "first")
    assert (updated["updated_at"], updated["updated_by"]) == (NOW, "second")
    assert updated["note"] == ""  # an omitted note replaces, not merges
    detail = rconn.execute(
        "SELECT detail FROM audit_log WHERE action = 'retention.policy_set' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert '"previous_retain_days":365' in str(detail)


def test_policy_note_bounds(rconn: sqlite3.Connection) -> None:
    policy = retention.set_policy(rconn, target="readings", retain_days=90, note="n" * 500, at=NOW)
    assert policy["note"] == "n" * 500
    with pytest.raises(ValidationError, match="at most 500"):
        retention.set_policy(rconn, target="readings", retain_days=90, note="n" * 501, at=NOW)
    assert retention.get_policy(rconn, "readings")["note"] == "n" * 500


def test_pause_resume_idempotent_without_extra_audit(rconn: sqlite3.Connection) -> None:
    retention.set_policy(rconn, target="readings", retain_days=90, at=NOW)
    for action in (
        retention.pause_policy,
        retention.pause_policy,
        retention.resume_policy,
        retention.resume_policy,
    ):
        action(rconn, "readings", at=NOW)
    actions = [
        row[0]
        for row in rconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'retention_policy' ORDER BY id"
        )
    ]
    assert actions == ["retention.policy_set", "retention.policy_paused", "retention.policy_active"]
    with pytest.raises(NotFoundError):
        retention.resume_policy(rconn, "portal_access_log")


# --- preview: cutoffs, overrides, actions ----------------------------


@pytest.mark.parametrize(
    ("at", "days", "cutoff"),
    [
        ("2028-03-01T00:00:00Z", 1, "2028-02-29T00:00:00Z"),
        ("2027-03-01T00:00:00Z", 1, "2027-02-28T00:00:00Z"),
        ("2027-01-01T00:00:00Z", 1, "2026-12-31T00:00:00Z"),
        ("2027-03-01T12:00:00Z", 365, "2026-03-01T12:00:00Z"),
        ("2028-02-29T00:00:00Z", 366, "2027-02-28T00:00:00Z"),
    ],
)
def test_cutoff_arithmetic_across_calendar_edges(
    rconn: sqlite3.Connection, at: str, days: int, cutoff: str
) -> None:
    preview = retention.preview(rconn, target="portal_access_log", retain_days=days, at=at)
    assert preview["targets"][0]["cutoff_at"] == cutoff


def test_preview_override_future_and_empty(rconn: sqlite3.Connection) -> None:
    seed_portal(rconn, OLD)
    seed_portal(rconn, "2026-12-20T00:00:00Z")
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    assert (
        retention.preview(rconn, target="portal_access_log", at=NOW)["targets"][0]["eligible_rows"]
        == 1
    )
    tighter = retention.preview(rconn, target="portal_access_log", retain_days=1, at=NOW)
    assert tighter["targets"][0]["eligible_rows"] == 2
    assert tighter["total_eligible_deletable"] == 2
    assert retention.get_policy(rconn, "portal_access_log")["retain_days"] == 90
    retention.pause_policy(rconn, "portal_access_log", at=NOW)
    paused = retention.preview(rconn, target="portal_access_log", retain_days=1, at=NOW)
    assert paused["targets"][0]["action"] == "paused"
    assert paused["total_eligible_deletable"] == 0
    future = retention.preview(rconn, at="2027-12-26T00:00:00Z")  # future is allowed
    assert future["targets"][0]["cutoff_at"] == "2027-09-27T00:00:00Z"
    for bad in ("", 0, False, "2026-12-26T00:00:00"):
        with pytest.raises(ValidationError):
            retention.preview(rconn, at=bad)  # type: ignore[arg-type]
    empty = retention.preview(rconn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    entry = empty["targets"][0]
    assert (entry["total_rows"], entry["eligible_rows"], entry["oldest_at"]) == (0, 0, None)


def test_preview_all_and_list_counts(rconn: sqlite3.Connection) -> None:
    seed_portal(rconn, OLD)
    seed_portal(rconn, NOW)
    retention.set_policy(rconn, target="readings", retain_days=90, at=NOW)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    preview = retention.preview(rconn, at=NOW)
    assert [entry["target"] for entry in preview["targets"]] == ["portal_access_log", "readings"]
    assert preview["targets"][1]["action"] == "archive_only"
    listed = {entry["target"]: entry for entry in retention.list_policies(rconn, at=NOW)}
    portal = listed["portal_access_log"]
    assert portal["cutoff_at"] == "2026-09-27T00:00:00Z"
    assert (portal["total_rows"], portal["eligible_rows"], portal["oldest_at"]) == (2, 1, OLD)
    attempts = listed["webhook_delivery_attempts"]
    assert attempts["configured"] is False and attempts["cutoff_at"] is None
    assert attempts["eligible_rows"] is None and attempts["total_rows"] == 0


def test_missing_table_beats_archive_only(rconn: sqlite3.Connection) -> None:
    retention.set_policy(rconn, target="readings", retain_days=90, at=NOW)
    rconn.execute("DROP TABLE readings")
    rconn.commit()
    assert retention.preview(rconn, at=NOW)["targets"][0]["action"] == "table_missing"
    assert retention.sweep(rconn, target="readings", at=NOW)["targets"][0]["reason"] == (
        "table_missing"
    )
    readings = retention.list_policies(rconn, at=NOW)[-1]
    assert readings["present"] is False and readings["total_rows"] is None
    with pytest.raises(StateError, match="no retention policy"):
        retention.preview(rconn, target="portal_access_log", at=NOW)


# --- sweep: batches, truncation, guards -------------------------------


@pytest.mark.parametrize(("rows", "batch", "cap"), [(4, 2, 100), (4, 2, 2), (1, 10000, 100000)])
def test_sweep_exact_finishes_are_not_truncated(
    rconn: sqlite3.Connection, rows: int, batch: int, cap: int
) -> None:
    for _ in range(rows):
        seed_portal(rconn, OLD)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    entry = retention.sweep(rconn, batch_size=batch, max_batches=cap, at=NOW)["targets"][0]
    assert entry["rows_deleted"] == rows
    assert entry["batches"] == -(-rows // batch)
    assert entry["truncated"] is False
    assert count(rconn, "portal_access_log") == 0


def test_sweep_cap_with_remainder_truncates_and_resumes(rconn: sqlite3.Connection) -> None:
    for _ in range(5):
        seed_portal(rconn, OLD)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    first = retention.sweep(rconn, batch_size=2, max_batches=2, at=NOW)
    assert first["targets"][0]["rows_deleted"] == 4
    assert first["targets"][0]["truncated"] is True
    second = retention.sweep(rconn, batch_size=2, max_batches=2, at=NOW)
    assert second["targets"][0]["rows_deleted"] == 1
    assert second["targets"][0]["truncated"] is False
    assert [entry["rows_deleted"] for entry in retention.list_sweeps(rconn)] == [1, 4]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"batch_size": 0},
        {"batch_size": 10001},
        {"batch_size": True},
        {"batch_size": 1.5},
        {"max_batches": 0},
        {"max_batches": 100001},
        {"max_batches": "3"},
    ],
)
def test_sweep_batch_arguments_are_bounded(
    rconn: sqlite3.Connection, kwargs: dict[str, object]
) -> None:
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    with pytest.raises(ValidationError):
        retention.sweep(rconn, at=NOW, **kwargs)  # type: ignore[arg-type]
    assert retention.list_sweeps(rconn) == []


def test_sweep_all_covers_active_targets_and_sums(rconn: sqlite3.Connection) -> None:
    seed_portal(rconn, OLD)
    seed_portal(rconn, OLD)
    seed_attempts(rconn, "delivered", [OLD], "sub-a")
    for target in retention.TARGETS:
        retention.set_policy(rconn, target=target, retain_days=90, at=NOW)
    result = retention.sweep(rconn, at=NOW)
    assert [entry["target"] for entry in result["targets"]] == list(retention.TARGETS)
    assert result["total_deleted"] == 3
    readings = result["targets"][-1]
    assert readings["status"] == "skipped" and readings["reason"] == "archive_only"
    assert len(retention.list_sweeps(rconn)) == 2  # archive-only never ledgers


def test_attempts_of_one_delivery_age_individually(rconn: sqlite3.Connection) -> None:
    seed_attempts(rconn, "delivered", [OLD, OLD, NOW], "sub-multi")
    seed_attempts(rconn, "pending", [OLD, OLD], "sub-pending")
    retention.set_policy(rconn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    entry = retention.preview(rconn, at=NOW)["targets"][0]
    assert (entry["total_rows"], entry["eligible_rows"]) == (5, 2)
    result = retention.sweep(rconn, batch_size=1, at=NOW)
    assert result["targets"][0]["batches"] == 2
    remaining = [
        row[0]
        for row in rconn.execute("SELECT attempted_at FROM webhook_delivery_attempts ORDER BY id")
    ]
    assert remaining == [NOW, OLD, OLD]  # recent terminal + pending evidence


def test_sweep_cutoff_second_boundary(rconn: sqlite3.Connection) -> None:
    for stamp in ("2026-09-26T23:59:59Z", "2026-09-27T00:00:00Z", "2026-09-27T00:00:01Z"):
        seed_portal(rconn, stamp)
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    assert retention.sweep(rconn, at=NOW)["total_deleted"] == 1
    remaining = [
        row[0] for row in rconn.execute("SELECT accessed_at FROM portal_access_log ORDER BY id")
    ]
    assert remaining == ["2026-09-27T00:00:00Z", "2026-09-27T00:00:01Z"]


def test_list_sweeps_filter_pagination_and_validation(rconn: sqlite3.Connection) -> None:
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    retention.set_policy(rconn, target="webhook_delivery_attempts", retain_days=90, at=NOW)
    for _ in range(3):
        retention.sweep(rconn, target="portal_access_log", at=NOW)
    retention.sweep(rconn, target="webhook_delivery_attempts", at=NOW)
    assert len(retention.list_sweeps(rconn)) == 4
    assert len(retention.list_sweeps(rconn, target=" PORTAL_ACCESS_LOG ")) == 3
    assert [entry["id"] for entry in retention.list_sweeps(rconn, limit=2, offset=2)] == [2, 1]
    assert retention.list_sweeps(rconn, limit=2, offset=99) == []
    for kwargs in ({"limit": 0}, {"offset": -1}, {"target": "audit_log"}):
        with pytest.raises(ValidationError):
            retention.list_sweeps(rconn, **kwargs)  # type: ignore[arg-type]


def test_seeded_sweep_reconciles_against_model(rconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    ages = [rng.randint(0, 200) for _ in range(90)]
    for age in ages:
        seed_portal(rconn, shift(NOW, days=-age, hours=-1))
    retention.set_policy(rconn, target="portal_access_log", retain_days=90, at=NOW)
    expected = sum(1 for age in ages if age >= 90)  # extra hour tips age 90 past cutoff
    preview = retention.preview(rconn, at=NOW)
    assert preview["targets"][0]["eligible_rows"] == expected
    assert preview["targets"][0]["total_rows"] == 90
    entry = retention.sweep(rconn, batch_size=7, at=NOW)["targets"][0]
    assert entry["rows_deleted"] == expected
    assert entry["batches"] == -(-expected // 7)
    assert entry["truncated"] is False
    assert count(rconn, "portal_access_log") == 90 - expected
    assert retention.list_sweeps(rconn)[0]["rows_deleted"] == expected
    assert retention.sweep(rconn, at=NOW)["total_deleted"] == 0
