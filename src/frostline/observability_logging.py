"""Structured logging: opt-in JSON/human records with redaction.

Split from ``observability`` at the logging/health seam;
``observability`` re-exports these so callers keep one import.
Context binding and redaction live in
``observability_logging_context``, re-exported here.
With no configuration the ``frostline`` logger discards records,
so CLI output is byte-for-byte what it was before logging existed.
Setting ``FROSTLINE_LOG_LEVEL``, ``FROSTLINE_LOG_FORMAT``, or
``FROSTLINE_LOG_FILE`` (or passing the matching ``--log-*`` flags)
turns on JSON-lines or human formatting to stderr or a file, with
per-invocation context (actor, command, database) attached to
every record. Context values whose keys look like secrets are
redacted before they can reach a handler.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from frostline.errors import ValidationError

UTC = timezone.utc

LOGGER_NAME = "frostline"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("json", "human")
DEFAULT_LOG_LEVEL = "WARNING"
DEFAULT_LOG_FORMAT = "human"

# Handlers installed by configure_logging, so reconfiguration replaces
# exactly those and never touches a host application's handlers.
_owned_handlers: list[logging.Handler] = []


def _record_timestamp(record: logging.LogRecord) -> str:
    moment = datetime.fromtimestamp(record.created, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(record.msecs):03d}Z"


class JsonFormatter(logging.Formatter):
    """One JSON object per line: timestamp, level, logger, message, context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _record_timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = getattr(record, "frostline_context", None)
        if isinstance(context, Mapping) and context:
            payload["context"] = dict(context)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, sort_keys=True, default=str)


class HumanFormatter(logging.Formatter):
    """Readable single lines for a terminal or a tail -f."""

    def format(self, record: logging.LogRecord) -> str:
        line = (
            f"{_record_timestamp(record)} {record.levelname:<8} "
            f"{record.name}: {record.getMessage()}"
        )
        context = getattr(record, "frostline_context", None)
        if isinstance(context, Mapping) and context:
            pairs = " ".join(f"{key}={value}" for key, value in sorted(context.items()))
            line = f"{line} [{pairs}]"
        if record.exc_info and record.exc_info[0] is not None:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


@dataclass(frozen=True)
class LogConfig:
    """Effective logging configuration after env/flag resolution."""

    level: str
    format: str
    file: str
    enabled: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "format": self.format,
            "file": self.file,
            "enabled": self.enabled,
            "logger": LOGGER_NAME,
        }


def resolve_log_config(
    *,
    level: str | None = None,
    format: str | None = None,  # noqa: A002 - mirrors the --log-format flag name
    file: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> LogConfig:
    """Resolve flags over environment over defaults, validating values.

    ``enabled`` is true only when the operator asked for logging
    somewhere: a flag, or any of the ``FROSTLINE_LOG_*`` variables.
    That is what keeps an unconfigured CLI silent.
    """
    env = os.environ if environ is None else environ
    env_level = env.get("FROSTLINE_LOG_LEVEL", "")
    env_format = env.get("FROSTLINE_LOG_FORMAT", "")
    env_file = env.get("FROSTLINE_LOG_FILE", "")
    resolved_level = (level or env_level or DEFAULT_LOG_LEVEL).strip().upper()
    if resolved_level not in LOG_LEVELS:
        raise ValidationError(
            f"log level must be one of {', '.join(LOG_LEVELS)}, got {resolved_level!r}"
        )
    resolved_format = (format or env_format or DEFAULT_LOG_FORMAT).strip().lower()
    if resolved_format not in LOG_FORMATS:
        raise ValidationError(
            f"log format must be one of {', '.join(LOG_FORMATS)}, got {resolved_format!r}"
        )
    resolved_file = (file if file is not None else env_file).strip()
    enabled = bool(level or format or file or env_level or env_format or env_file)
    return LogConfig(
        level=resolved_level, format=resolved_format, file=resolved_file, enabled=enabled
    )


def configure_logging(
    *,
    level: str | None = None,
    format: str | None = None,  # noqa: A002 - mirrors the --log-format flag name
    file: str | None = None,
    stream: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
    force: bool = False,
) -> LogConfig:
    """Install (or, when unconfigured, suppress) Frostline's log handler.

    Safe to call repeatedly: previous Frostline handlers are replaced,
    never stacked. ``force`` attaches a handler even without explicit
    configuration, for embedders and the ``log emit`` command. Records
    never propagate to the root logger, so Frostline cannot double-log
    inside a host application.
    """
    config = resolve_log_config(level=level, format=format, file=file, environ=environ)
    logger = logging.getLogger(LOGGER_NAME)
    for owned in _owned_handlers:
        logger.removeHandler(owned)
        owned.close()
    _owned_handlers.clear()
    logger.setLevel(config.level)
    logger.propagate = False
    if not (config.enabled or force):
        null_handler = logging.NullHandler()
        _owned_handlers.append(null_handler)
        logger.addHandler(null_handler)
        return config
    handler: logging.Handler
    if config.file:
        path = Path(config.file).expanduser()
        if str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    else:
        handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter() if config.format == "json" else HumanFormatter())
    handler.addFilter(_ContextFilter())
    _owned_handlers.append(handler)
    logger.addHandler(handler)
    return config


def get_logger(name: str | None = None) -> logging.Logger:
    """A logger under the ``frostline`` namespace."""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """Emit one structured event; fields merge over the bound context."""
    logger.log(level, event, extra={"frostline_context": fields})


# Context binding and redaction are implemented in
# observability_logging_context; re-exported here so existing
# imports (including ``_redact``) keep working unchanged.
from frostline.observability_logging_context import _REDACTED as _REDACTED  # noqa: E402, PLC0414
from frostline.observability_logging_context import (  # noqa: E402
    _SECRET_FRAGMENTS as _SECRET_FRAGMENTS,  # noqa: PLC0414
)
from frostline.observability_logging_context import _context as _context  # noqa: E402, PLC0414
from frostline.observability_logging_context import _ContextFilter as _ContextFilter  # noqa: E402, PLC0414
from frostline.observability_logging_context import _redact as _redact  # noqa: E402, PLC0414
from frostline.observability_logging_context import _redact_value as _redact_value  # noqa: E402, PLC0414
from frostline.observability_logging_context import bind_context as bind_context  # noqa: E402, PLC0414
from frostline.observability_logging_context import current_context as current_context  # noqa: E402, PLC0414
