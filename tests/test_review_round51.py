"""Adversarial review of the round-73 module splits (round 51).

``holds_spec`` split out of ``holds_operations`` and
``interchange_import_upserts`` split out of
``interchange_import_guards``. A split must not strand callers:
every name importable from the old module still resolves there,
re-exported objects are the identical objects (``is``), signatures
are unchanged, and each new module imports cleanly direct-first in
a fresh interpreter (no circular import through the facade).
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys

from frostline import (
    holds_common,
    holds_operations,
    holds_service,
    holds_spec,
    interchange_import_common,
    interchange_import_guards,
    interchange_import_upserts,
)

SPEC_NAMES = (
    "AuditRecorder",
    "Cleaner",
    "Connection",
    "HoldRegister",
    "HoldRegisterHead",
    "NoteCleaner",
    "Present",
    "hold_register",
)

UPSERT_NAMES = (
    "_FieldWriteKwargs",
    "_child_upsert",
    "_field_upsert",
    "_history_field_upsert",
    "_stamped_upsert",
    "_terminal_field_upsert",
    "_terminal_stamped_upsert",
)

GUARD_NAMES = (
    "_check_retired",
    "_consume_sibling",
    "_consumed_existing",
    "_existing_id",
    "_guard_child",
    "_guard_closed_customer",
    "_guard_numbered_parent",
    "_guard_terminal",
    "_history_guard",
    "_pick_candidate",
    "_refuse_door_window_overlap",
    "_siblings",
    "_terminal_guard",
    "_text",
    "_timestamp",
)


def test_spec_names_resolve_identically_from_operations() -> None:
    for name in SPEC_NAMES:
        assert getattr(holds_operations, name) is getattr(holds_spec, name), name
        assert getattr(holds_service, name) is getattr(holds_spec, name), name


def test_hold_cleaners_still_resolves_from_operations() -> None:
    assert holds_operations.HoldCleaners is holds_common.HoldCleaners


def test_upsert_names_resolve_identically_from_guards() -> None:
    for name in UPSERT_NAMES:
        assert getattr(interchange_import_guards, name) is getattr(
            interchange_import_upserts, name
        ), name
        if name != "_FieldWriteKwargs":  # never re-exported by common
            assert getattr(interchange_import_common, name) is getattr(
                interchange_import_upserts, name
            ), name


def test_guard_names_still_resolve_from_guards_and_common() -> None:
    for name in GUARD_NAMES:
        assert getattr(interchange_import_common, name) is getattr(
            interchange_import_guards, name
        ), name


def test_split_signatures_unchanged() -> None:
    assert list(inspect.signature(holds_spec.hold_register).parameters) == [
        "table",
        "code_field",
        "code_label",
        "label",
        "key_noun",
        "register_noun",
        "hold_kind",
        "refuse_tail",
        "status_label",
        "register_table",
        "register_key",
        "register_statuses",
        "blocked_status",
        "judge_all_rows",
        "require_schema",
        "schema_present",
        "cleaners",
        "audit",
    ]
    assert list(inspect.signature(interchange_import_upserts._child_upsert).parameters) == [
        "imp",
        "entity",
        "key",
        "existing_row",
        "parent",
        "write",
    ]
    assert list(inspect.signature(interchange_import_guards._guard_child).parameters) == [
        "imp",
        "parent_entity",
        "parent_key",
        "parent_status",
        "terminal_statuses",
        "label",
        "existing_row",
        "fields",
        "incoming",
    ]


def test_split_modules_import_direct_first() -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for module in (
        "frostline.holds_spec",
        "frostline.holds_operations",
        "frostline.interchange_import_guards",
        "frostline.interchange_import_upserts",
    ):
        result = subprocess.run(
            [sys.executable, "-c", f"import {module}"],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, f"{module}: {result.stderr}"
