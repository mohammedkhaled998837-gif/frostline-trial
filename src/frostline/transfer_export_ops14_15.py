"""CSV exports for snapshot v19-v20 entities (ops14-ops15).

Two thin per-version modules consolidated into one spec table:
operators and feature flags, then message templates and scheduled
jobs. Columns reuse the snapshot queries verbatim, so the
credential contract is the same: password hashes and session
token hashes are never selected and never leave the database in
a CSV export. The exported ``OPS14``-``OPS15`` names keep their
original meaning and order for :mod:`frostline.transfer_export`.
"""

from __future__ import annotations

from frostline.interchange_snapshot_ops9 import (
    OPS14_ENTITY_TABLES,
    OPS14_SNAPSHOT_QUERIES,
    OPS15_ENTITY_TABLES,
    OPS15_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_ops16_22 import _bind, _ExportSpec

_OPS14 = _ExportSpec(
    columns={
        "operators": (
            "username display_name role status failed_attempts "
            "locked_until last_login_at password_changed_at created_at "
            "created_by disabled_at disabled_by disable_reason"
        ),
        "operator_sessions": (
            "username token_prefix status created_at expires_at "
            "last_seen_at revoked_at revoked_by revoke_reason"
        ),
        "login_attempts": "operator_username username outcome reason attempted_at",
        "feature_flags": (
            "key description enabled rollout_percent created_at created_by updated_at updated_by"
        ),
        "feature_flag_overrides": (
            "flag_key subject_type subject_code enabled created_at created_by"
        ),
        "feature_flag_history": "flag_key action detail actor created_at",
    },
    snapshot_queries=OPS14_SNAPSHOT_QUERIES,
    entity_tables=OPS14_ENTITY_TABLES,
)

_OPS15 = _ExportSpec(
    columns={
        "message_templates": (
            "key channel description status current_version created_at "
            "created_by updated_at updated_by"
        ),
        "message_template_versions": (
            "template_key template_channel version subject body placeholders "
            "note created_at created_by"
        ),
        "scheduled_jobs": (
            "name command_label description interval_minutes enabled "
            "next_run_at last_run_at last_status consecutive_failures "
            "total_runs total_failures created_at created_by "
            "updated_at updated_by"
        ),
        "scheduled_job_runs": (
            "job_name status started_at finished_at duration_seconds manual note ran_by"
        ),
    },
    snapshot_queries=OPS15_SNAPSHOT_QUERIES,
    entity_tables=OPS15_ENTITY_TABLES,
)

OPS14_EXPORT_QUERIES, OPS14_EXPORT_REQUIRED_TABLES = _bind(_OPS14)
OPS15_EXPORT_QUERIES, OPS15_EXPORT_REQUIRED_TABLES = _bind(_OPS15)
