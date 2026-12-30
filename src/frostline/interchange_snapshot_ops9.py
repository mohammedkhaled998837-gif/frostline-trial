"""Snapshot version 14, 15, 16, and 17 export queries.

Permits to work (permits with their hazards, controls, isolation
points, and event timeline), the document register (retention
policies, documents, version ledger, acknowledgements), and the
risk register (risks with controls, treatment actions, and the
review history) are version 14. Customer portal access tokens
with their access log and daily usage counters, and credit-note
currency snapshots, are version 15. Webhook subscriptions with
their delivery outbox and attempt log are version 16. Split out
of :mod:`frostline.interchange_snapshot_ops7` at the version seam
so no module crosses the size cap; rows are keyed by operator
codes and document numbers, never internal ids.

Sites, chambers, and workers are earlier snapshot entities, so
permit, document, and risk rows name them by code, empty when
unlinked. Permit children carry no code of their own and are
consumed one-for-one identical under their permit; document
versions name document and version number, acknowledgements add
the worker code; risk controls and actions are consumed under
their risk, reviews name risk, review date, and kind.

Portal tokens are bearer credentials, so their rows carry
metadata only: the token hash is never selected here and never
leaves the database in a snapshot or CSV export. A token is
named by its customer, identifying prefix, and creation stamp;
the access log and usage counters name their token the same
way, empty when an attempt matched no token. Restoring a token
therefore restores its record, scopes, and revoked state, but
not a usable credential (see ``interchange_import_portal``).
Credit notes are not snapshot entities, so a currency snapshot
names its note by number and links only when the note already
exists, exactly as invoice currency records do.

Webhook signing secrets are credential material, so subscription
rows carry metadata only: the secret hash is never selected here
and never leaves the database in a snapshot or CSV export; the
exported ``secret_prefix`` is the non-secret fingerprint listings
already show. A subscription is named by its unique name, a
delivery by its subscription and exact payload, and an attempt
by its delivery and attempt number. Restoring a subscription
therefore restores its record, endpoint, and event prefixes,
paused and with an unusable secret marker, but not a working
signing secret (see ``interchange_import_webhooks``).

Scheduled report subscriptions with their run ledger are
version 17. A subscription is named by its unique name; a run
names its subscription and the period it covered, the ledger's
own unique key. Recipients travel as the comma-joined set stored
on the row, exactly as portal token scopes do.

Integration API keys and data-retention policies with their
sweep ledger are version 18. API keys are bearer credentials, so
their rows carry metadata only: the key hash is never selected
here and never leaves the database in a snapshot or CSV export;
the exported ``key_prefix`` is the non-secret identifier listings
already show. A key is named by its unique name. Restoring a key
therefore restores its record, scopes, usage evidence, and
revoked state, but not a usable credential (see
``interchange_import_api_keys``). A retention policy is named by
its allowlisted target; sweeps are ledger rows consumed
one-for-one identical under their target.

Operator accounts with their sessions and login audit, and
feature flags with their overrides and change history, are
version 19. Password hashes and session token hashes are
credential material, so operator and session rows carry metadata
only: neither hash is ever selected here and neither leaves the
database in a snapshot or CSV export; the exported session
``token_prefix`` is the non-secret identifier listings already
show. An operator is named by its unique username, a session by
its operator, prefix, and creation stamp, and a login attempt
names its operator when one matched, empty for attempts against
unknown usernames. Restoring an operator therefore restores its
record disabled with an unusable password marker, and a session
restores dead, but no usable credential travels (see
``interchange_import_operators``). A flag is named by its unique
key, an override by its flag and subject, and history rows are
ledger rows consumed one-for-one identical under their flag.

Notification message templates with their immutable version
history, and the scheduled jobs registry with its run ledger,
are version 20. A template is named by its key and channel, a
version by its template and version number; restoring a version
can never rewrite wording already saved under that number. A
job is named by its unique name and its runs are ledger rows
consumed one-for-one identical under their job, with the job
row's counters re-judged against the ledger after import (see
``interchange_import_templates``).
"""

from __future__ import annotations

OPS9_SNAPSHOT_QUERIES: dict[str, str] = {
    "permits": (
        "SELECT p.number, p.permit_type, "
        "COALESCE(s.code, '') AS site_code, "
        "COALESCE(ch.code, '') AS chamber_code, "
        "p.location_detail, p.work_description, p.issuer, "
        "p.acceptor, p.status, p.valid_from, p.valid_until, "
        "p.issued_at, p.accepted_at, p.suspended_at, "
        "p.suspension_reason, p.closed_at, p.closed_by, "
        "p.handback_note, p.cancel_reason, p.created_at, "
        "p.updated_at FROM permits p "
        "LEFT JOIN sites s ON s.id = p.site_id "
        "LEFT JOIN chambers ch ON ch.id = p.chamber_id "
        "ORDER BY p.number"
    ),
    "permit_hazards": (
        "SELECT p.number AS permit_number, h.description, "
        "h.risk_level, h.created_at FROM permit_hazards h "
        "JOIN permits p ON p.id = h.permit_id "
        "ORDER BY p.number, h.description, h.risk_level, "
        "h.created_at, h.id"
    ),
    "permit_controls": (
        "SELECT p.number AS permit_number, c.description, "
        "c.confirmed_at, c.confirmed_by, c.created_at "
        "FROM permit_controls c "
        "JOIN permits p ON p.id = c.permit_id "
        "ORDER BY p.number, c.description, c.confirmed_at, "
        "c.confirmed_by, c.created_at, c.id"
    ),
    "permit_isolations": (
        "SELECT p.number AS permit_number, i.point, i.method, "
        "i.lock_reference, i.isolated_at, i.isolated_by, "
        "i.restored_at, i.restored_by, i.created_at "
        "FROM permit_isolations i "
        "JOIN permits p ON p.id = i.permit_id "
        "ORDER BY p.number, i.point, i.method, "
        "i.lock_reference, i.isolated_at, i.restored_at, "
        "i.created_at, i.id"
    ),
    "permit_events": (
        "SELECT p.number AS permit_number, e.kind, e.at, "
        "e.actor_name, e.note FROM permit_events e "
        "JOIN permits p ON p.id = e.permit_id "
        "ORDER BY p.number, e.at, e.kind, e.actor_name, "
        "e.note, e.id"
    ),
    "document_retention_policies": (
        "SELECT category, retention_years, disposition_action, "
        "description, created_at, updated_at "
        "FROM document_retention_policies ORDER BY category"
    ),
    "documents": (
        "SELECT d.number, d.title, d.category, d.owner, "
        "COALESCE(s.code, '') AS site_code, d.status, "
        "d.current_version, d.review_interval_months, "
        "d.effective_date, d.review_due_date, d.approved_at, "
        "d.approved_by, d.obsolete_date, d.obsolete_reason, "
        "d.legal_hold, d.legal_hold_reason, d.legal_hold_at, "
        "d.disposed_date, d.disposition_method, d.disposed_by, "
        "d.created_at, d.updated_at FROM documents d "
        "LEFT JOIN sites s ON s.id = d.site_id "
        "ORDER BY d.number"
    ),
    "document_versions": (
        "SELECT d.number AS document_number, v.version_no, "
        "v.change_summary, v.author, v.created_at, "
        "v.superseded_at FROM document_versions v "
        "JOIN documents d ON d.id = v.document_id "
        "ORDER BY d.number, v.version_no"
    ),
    "document_acknowledgements": (
        "SELECT d.number AS document_number, a.version_no, "
        "w.code AS worker_code, a.required_at, "
        "a.acknowledged_at FROM document_acknowledgements a "
        "JOIN documents d ON d.id = a.document_id "
        "JOIN labour_workers w ON w.id = a.worker_id "
        "ORDER BY d.number, a.version_no, w.code"
    ),
    "risks": (
        "SELECT r.number, r.category, r.status, r.title, "
        "r.description, r.cause, r.consequence, "
        "COALESCE(s.code, '') AS site_code, "
        "COALESCE(ch.code, '') AS chamber_code, r.owner, "
        "r.identified_by, r.identified_on, "
        "r.inherent_likelihood, r.inherent_impact, "
        "r.inherent_score, r.residual_likelihood, "
        "r.residual_impact, r.residual_score, "
        "r.review_interval_days, r.last_reviewed_on, "
        "r.next_review_date, r.accepted_by, r.accepted_at, "
        "r.acceptance_note, r.closed_at, r.closure_note, "
        "r.created_at, r.updated_at FROM risks r "
        "LEFT JOIN sites s ON s.id = r.site_id "
        "LEFT JOIN chambers ch ON ch.id = r.chamber_id "
        "ORDER BY r.number"
    ),
    "risk_controls": (
        "SELECT r.number AS risk_number, c.description, "
        "c.kind, c.effectiveness, c.status, c.owner, "
        "c.created_at, c.updated_at FROM risk_controls c "
        "JOIN risks r ON r.id = c.risk_id "
        "ORDER BY r.number, c.description, c.kind, "
        "c.effectiveness, c.status, c.owner, c.created_at, "
        "c.id"
    ),
    "risk_actions": (
        "SELECT r.number AS risk_number, a.description, "
        "a.owner, a.due_date, a.target_likelihood, "
        "a.target_impact, a.status, a.completed_at, "
        "a.completion_note, a.cancel_reason, a.created_at, "
        "a.updated_at FROM risk_actions a "
        "JOIN risks r ON r.id = a.risk_id "
        "ORDER BY r.number, a.description, a.owner, "
        "a.due_date, a.status, a.created_at, a.id"
    ),
    "risk_reviews": (
        "SELECT r.number AS risk_number, v.kind, "
        "v.likelihood, v.impact, v.score, v.reviewer, "
        "v.note, v.reviewed_on, v.next_review_date, "
        "v.created_at FROM risk_reviews v "
        "JOIN risks r ON r.id = v.risk_id "
        "ORDER BY r.number, v.reviewed_on, v.kind, "
        "v.likelihood, v.impact, v.reviewer, v.note, "
        "v.created_at, v.id"
    ),
}

OPS9_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "permits": ("permits", "sites", "chambers"),
    "permit_hazards": ("permit_hazards", "permits"),
    "permit_controls": ("permit_controls", "permits"),
    "permit_isolations": ("permit_isolations", "permits"),
    "permit_events": ("permit_events", "permits"),
    "document_retention_policies": ("document_retention_policies",),
    "documents": ("documents", "sites"),
    "document_versions": ("document_versions", "documents"),
    "document_acknowledgements": (
        "document_acknowledgements",
        "documents",
        "labour_workers",
    ),
    "risks": ("risks", "sites", "chambers"),
    "risk_controls": ("risk_controls", "risks"),
    "risk_actions": ("risk_actions", "risks"),
    "risk_reviews": ("risk_reviews", "risks"),
}

OPS10_SNAPSHOT_QUERIES: dict[str, str] = {
    # Metadata only: token_hash is deliberately absent, so no
    # snapshot or CSV export can carry credential material.
    "portal_tokens": (
        "SELECT c.code AS customer_code, t.label, t.token_prefix, "
        "t.scopes, t.status, t.daily_limit, t.expires_at, "
        "t.last_used_at, t.created_at, t.created_by, "
        "t.revoked_at, t.revoked_by, t.revoke_reason "
        "FROM portal_tokens t "
        "JOIN customers c ON c.id = t.customer_id "
        "ORDER BY c.code, t.created_at, t.token_prefix, t.label, "
        "t.scopes, t.status, t.id"
    ),
    "portal_access_log": (
        "SELECT COALESCE(c.code, '') AS customer_code, "
        "COALESCE(tc.code, '') AS token_customer_code, "
        "COALESCE(t.token_prefix, '') AS token_prefix, "
        "COALESCE(t.created_at, '') AS token_created_at, "
        "l.scope, l.resource, l.outcome, l.reason, l.accessed_at "
        "FROM portal_access_log l "
        "LEFT JOIN customers c ON c.id = l.customer_id "
        "LEFT JOIN portal_tokens t ON t.id = l.token_id "
        "LEFT JOIN customers tc ON tc.id = t.customer_id "
        "ORDER BY l.accessed_at, COALESCE(c.code, ''), "
        "COALESCE(t.token_prefix, ''), l.scope, l.resource, "
        "l.outcome, l.reason, l.id"
    ),
    "portal_token_usage": (
        "SELECT c.code AS token_customer_code, t.token_prefix, "
        "t.created_at AS token_created_at, u.usage_date, "
        "u.request_count FROM portal_token_usage u "
        "JOIN portal_tokens t ON t.id = u.token_id "
        "JOIN customers c ON c.id = t.customer_id "
        "ORDER BY c.code, t.created_at, t.token_prefix, "
        "u.usage_date"
    ),
    "credit_note_currencies": (
        "SELECT n.number AS credit_note_number, "
        "cc.currency_code, cc.base_currency_code, "
        "cc.fx_rate_numerator, cc.fx_rate_denominator, "
        "cc.amount_base_cents, cc.snapshotted_at "
        "FROM credit_note_currencies cc "
        "JOIN credit_notes n ON n.id = cc.credit_note_id "
        "ORDER BY n.number"
    ),
}

OPS10_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "portal_tokens": ("portal_tokens", "customers"),
    "portal_access_log": ("portal_access_log", "portal_tokens", "customers"),
    "portal_token_usage": ("portal_token_usage", "portal_tokens", "customers"),
    "credit_note_currencies": (
        "credit_note_currencies",
        "credit_notes",
        "currencies",
    ),
}

OPS11_SNAPSHOT_QUERIES: dict[str, str] = {
    # Metadata only: secret_hash is deliberately absent, so no
    # snapshot or CSV export can carry signing key material.
    "webhook_subscriptions": (
        "SELECT name, url, secret_prefix, event_prefixes, status, "
        "created_at, created_by, updated_at, updated_by "
        "FROM webhook_subscriptions ORDER BY name COLLATE NOCASE, name"
    ),
    "webhook_deliveries": (
        "SELECT s.name AS subscription_name, d.event_type, "
        "d.entity, d.entity_id, d.payload, d.status, "
        "d.attempt_count, d.next_attempt_at, d.last_attempt_at, "
        "d.last_status_code, d.last_error, d.created_at, "
        "d.delivered_at FROM webhook_deliveries d "
        "JOIN webhook_subscriptions s ON s.id = d.subscription_id "
        "ORDER BY s.name COLLATE NOCASE, d.created_at, "
        "d.event_type, d.entity, d.entity_id, d.payload, d.id"
    ),
    "webhook_delivery_attempts": (
        "SELECT s.name AS subscription_name, "
        "d.event_type AS delivery_event_type, "
        "d.payload AS delivery_payload, a.attempt_no, "
        "a.outcome, a.status_code, a.error, a.attempted_at "
        "FROM webhook_delivery_attempts a "
        "JOIN webhook_deliveries d ON d.id = a.delivery_id "
        "JOIN webhook_subscriptions s ON s.id = d.subscription_id "
        "ORDER BY s.name COLLATE NOCASE, d.created_at, "
        "d.event_type, d.payload, a.attempt_no, a.id"
    ),
}

OPS11_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "webhook_subscriptions": ("webhook_subscriptions",),
    "webhook_deliveries": ("webhook_deliveries", "webhook_subscriptions"),
    "webhook_delivery_attempts": (
        "webhook_delivery_attempts",
        "webhook_deliveries",
        "webhook_subscriptions",
    ),
}

OPS12_SNAPSHOT_QUERIES: dict[str, str] = {
    "report_subscriptions": (
        "SELECT name, report_kind, cadence, weekday, day_of_month, "
        "send_time, format, recipients, status, next_due_at, "
        "last_run_at, created_at, created_by, updated_at, "
        "updated_by FROM report_subscriptions "
        "ORDER BY name COLLATE NOCASE, name"
    ),
    "report_subscription_runs": (
        "SELECT s.name AS subscription_name, r.period_start, "
        "r.period_end, r.format, r.recipients, r.note, r.ran_at, "
        "r.ran_by FROM report_subscription_runs r "
        "JOIN report_subscriptions s ON s.id = r.subscription_id "
        "ORDER BY s.name COLLATE NOCASE, r.period_start, "
        "r.period_end, r.ran_at, r.id"
    ),
}

OPS12_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "report_subscriptions": ("report_subscriptions",),
    "report_subscription_runs": (
        "report_subscription_runs",
        "report_subscriptions",
    ),
}

OPS13_SNAPSHOT_QUERIES: dict[str, str] = {
    # Metadata only: key_hash is deliberately absent, so no
    # snapshot or CSV export can carry credential material.
    "api_keys": (
        "SELECT name, key_prefix, scopes, status, expires_at, "
        "last_used_at, usage_count, created_at, created_by, "
        "revoked_at, revoked_by, revoke_reason FROM api_keys "
        "ORDER BY name COLLATE NOCASE, name"
    ),
    "retention_policies": (
        "SELECT target, retain_days, status, note, created_at, "
        "created_by, updated_at, updated_by "
        "FROM retention_policies ORDER BY target"
    ),
    "retention_sweeps": (
        "SELECT target, cutoff_at, retain_days, rows_deleted, "
        "batches, note, swept_at, swept_by FROM retention_sweeps "
        "ORDER BY target, swept_at, cutoff_at, retain_days, "
        "rows_deleted, batches, note, swept_by, id"
    ),
}

OPS13_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "api_keys": ("api_keys",),
    "retention_policies": ("retention_policies",),
    "retention_sweeps": ("retention_sweeps", "retention_policies"),
}

OPS14_SNAPSHOT_QUERIES: dict[str, str] = {
    # Metadata only: password_hash and token_hash are deliberately
    # absent, so no snapshot or CSV export can carry credentials.
    "operators": (
        "SELECT username, display_name, role, status, "
        "failed_attempts, locked_until, last_login_at, "
        "password_changed_at, created_at, created_by, "
        "disabled_at, disabled_by, disable_reason FROM operators "
        "ORDER BY username"
    ),
    "operator_sessions": (
        "SELECT o.username AS username, s.token_prefix, s.status, "
        "s.created_at, s.expires_at, s.last_seen_at, s.revoked_at, "
        "s.revoked_by, s.revoke_reason FROM operator_sessions s "
        "JOIN operators o ON o.id = s.operator_id "
        "ORDER BY o.username, s.created_at, s.token_prefix, "
        "s.expires_at, s.id"
    ),
    "login_attempts": (
        "SELECT COALESCE(o.username, '') AS operator_username, "
        "l.username, l.outcome, l.reason, l.attempted_at "
        "FROM login_attempts l "
        "LEFT JOIN operators o ON o.id = l.operator_id "
        "ORDER BY l.attempted_at, l.username, l.outcome, "
        "l.reason, COALESCE(o.username, ''), l.id"
    ),
    "feature_flags": (
        "SELECT key, description, enabled, rollout_percent, "
        "created_at, created_by, updated_at, updated_by "
        "FROM feature_flags ORDER BY key"
    ),
    "feature_flag_overrides": (
        "SELECT f.key AS flag_key, v.subject_type, "
        "v.subject_code, v.enabled, v.created_at, v.created_by "
        "FROM feature_flag_overrides v "
        "JOIN feature_flags f ON f.id = v.flag_id "
        "ORDER BY f.key, v.subject_type, v.subject_code"
    ),
    "feature_flag_history": (
        "SELECT f.key AS flag_key, h.action, h.detail, h.actor, "
        "h.created_at FROM feature_flag_history h "
        "JOIN feature_flags f ON f.id = h.flag_id "
        "ORDER BY f.key, h.created_at, h.action, h.detail, "
        "h.actor, h.id"
    ),
}

OPS14_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "operators": ("operators",),
    "operator_sessions": ("operator_sessions", "operators"),
    "login_attempts": ("login_attempts", "operators"),
    "feature_flags": ("feature_flags",),
    "feature_flag_overrides": (
        "feature_flag_overrides",
        "feature_flags",
        "sites",
        "customers",
    ),
    "feature_flag_history": ("feature_flag_history", "feature_flags"),
}

OPS15_SNAPSHOT_QUERIES: dict[str, str] = {
    "message_templates": (
        "SELECT key, channel, description, status, current_version, "
        "created_at, created_by, updated_at, updated_by "
        "FROM message_templates ORDER BY key, channel"
    ),
    "message_template_versions": (
        "SELECT t.key AS template_key, t.channel AS template_channel, "
        "v.version, v.subject, v.body, v.placeholders, v.note, "
        "v.created_at, v.created_by FROM message_template_versions v "
        "JOIN message_templates t ON t.id = v.template_id "
        "ORDER BY t.key, t.channel, v.version"
    ),
    "scheduled_jobs": (
        "SELECT name, command_label, description, interval_minutes, "
        "enabled, next_run_at, last_run_at, last_status, "
        "consecutive_failures, total_runs, total_failures, "
        "created_at, created_by, updated_at, updated_by "
        "FROM scheduled_jobs ORDER BY name COLLATE NOCASE, name"
    ),
    "scheduled_job_runs": (
        "SELECT j.name AS job_name, r.status, r.started_at, "
        "r.finished_at, r.duration_seconds, r.manual, r.note, "
        "r.ran_by FROM scheduled_job_runs r "
        "JOIN scheduled_jobs j ON j.id = r.job_id "
        "ORDER BY j.name COLLATE NOCASE, r.finished_at, "
        "r.started_at, r.status, r.duration_seconds, r.manual, "
        "r.note, r.ran_by, r.id"
    ),
}

OPS15_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "message_templates": ("message_templates",),
    "message_template_versions": (
        "message_template_versions",
        "message_templates",
    ),
    "scheduled_jobs": ("scheduled_jobs",),
    "scheduled_job_runs": ("scheduled_job_runs", "scheduled_jobs"),
}
