"""Structured logging and health checks for Frostline.

Operators run Frostline interactively and expect quiet, readable
output; supervisors, cron jobs, and containers want machine-readable
evidence. This module serves both from the standard library only:

* **Logging** is opt-in and lives in ``observability_logging``,
  re-exported here so callers keep one import.
* **Health** answers "should a supervisor worry?" in one call:
  database reachability, schema version, integrity, free disk space,
  and the operational red flags (critical excursions, overdue
  invoices, stuck orders), folding in the deeper ``doctor`` findings
  instead of duplicating them. The result is ``ok``, ``degraded``, or
  ``down`` with a per-check breakdown. It lives in
  ``observability_verdict``, re-exported here.
"""

from __future__ import annotations

from frostline.observability_logging import (
    DEFAULT_LOG_FORMAT,
    DEFAULT_LOG_LEVEL,
    LOG_FORMATS,
    LOG_LEVELS,
    LOGGER_NAME,
    HumanFormatter,
    JsonFormatter,
    LogConfig,
    _redact,
    bind_context,
    configure_logging,
    current_context,
    get_logger,
    log_event,
    resolve_log_config,
)

__all__ = [
    "DEFAULT_LOG_FORMAT",
    "DEFAULT_LOG_LEVEL",
    "LOGGER_NAME",
    "LOG_FORMATS",
    "LOG_LEVELS",
    "HumanFormatter",
    "JsonFormatter",
    "LogConfig",
    # Used by error_tracking/audit_query through this module.
    "_redact",
    "bind_context",
    "configure_logging",
    "current_context",
    "get_logger",
    "health_check",
    "health_exit_code",
    "log_event",
    "resolve_log_config",
]

from frostline.observability_verdict import (  # noqa: F401
    DISK_DEGRADED_BYTES,
    DISK_DOWN_BYTES,
    HEALTH_STATUSES,
    _check,
    _disk_check,
    _health_result,
    _scalar,
    health_check,
    health_exit_code,
)
