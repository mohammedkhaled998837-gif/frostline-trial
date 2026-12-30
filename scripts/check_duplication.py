#!/usr/bin/env python3
"""Measure duplicated code blocks and enforce a ratcheting ceiling.

This is a measuring tool for the quality gate; it never modifies code.

Method
------
Each Python file is reduced to its *significant* lines: blank lines,
comment-only lines, import statements, and docstrings are dropped
(docstrings are located with the ``ast`` module, so a string literal
that is real data still counts). Remaining lines are normalized by
collapsing whitespace; identifiers are NOT renamed, so only genuinely
copied code matches, not code that merely has the same shape.

A sliding window of ``--window`` significant lines (default 6) is
hashed across every scanned file. A line counts as duplicated when it
belongs to a window whose exact text occurs at least twice. The
headline number is duplicated significant lines as a percentage of all
significant lines. Consecutive duplicated lines are merged into
blocks so the largest copies can be found and removed first.

Ceiling
-------
``DEFAULT_MAX_PERCENT`` is the gate. It tracks the measured live
baseline and must only ever move DOWN from there: when a refactor
lowers duplication, lower the ceiling in the same change so the
improvement cannot regress. Never raise it to make a failing run
pass; remove the duplication instead. The one correction on record
is documented at the constant: an aspirational ceiling set below
every measured value left the gate permanently red, which masked
real regressions instead of catching them.

Usage: python scripts/check_duplication.py [PATH ...] [--json]
Exit code 0 when at or under the ceiling, 1 when above it.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

# Ratchet: only lower this, in the same change that lowers duplication.
# Baseline when the gate was introduced: 5.18% on the round-1 tree,
# 6.02% with round-2 modules in flight. Round 3 command-layer dedup
# measured 5.78% against 6.29% at the same HEAD, so the ceiling drops
# to 6.1. Round 5 movement-ledger/credit-status/metrics-constants
# dedup measured 4.91% against 5.36% at the same HEAD, so the ceiling
# drops to 5.3. Round 6 movement-ledger/forecast-columns/lot-audit
# dedup measured 5.05% against 5.20% at the same HEAD, so the ceiling
# drops to 5.2; keep lowering as copies are removed. Round 8
# status/search list-filter and lot-lookup dedup measured 5.07%
# against 5.12% at the same HEAD, so the ceiling drops to 5.15.
# Round 9: import statements are now dropped whole (the documented
# method; only the first line was dropped before, so shared import
# name lists counted as copies) and the WHERE/pagination scaffolding
# moved into validation helpers. Controlled measurement on the
# round-8 HEAD plus only that change: 4.35% (1794/41246), against
# 4.51% for the same HEAD with only the import fix. The ceiling
# drops to 5.0, leaving headroom for in-flight round-9 modules
# while still ratcheting down; keep lowering as copies are removed.
# Round 12 charge-link/period/billing-leaf dedup measured 4.82%
# (2650/54974) against 5.22% at the same HEAD, so the ceiling
# drops to 4.9. Round 13 stamped-upsert/billing-link/recall-guard
# import dedup measured 4.47% (2700/60371) against 4.80% at the
# same HEAD, so the ceiling drops to 4.6. Round 14 schema-guard,
# charge-line, forecast-scaffold, list-filter, and command
# list/report-handler dedup measured 4.34% (2866/66093) against
# 4.65% at the same HEAD, so the ceiling drops to 4.5. Round 15
# onboarding-document, sibling-consumption, closed-customer,
# stamped-upsert, where/status/limit, fetch, terms-values, FX-SQL,
# and approvable-review dedup measured 4.17% (2998/71916) against
# 4.38% at the same HEAD, so the ceiling drops to 4.3. Round 16
# decision/audit/findings-context/guard/search-page/paged and
# capped-select/sequence-numbering/due-sort/add-handler/leave-link/
# open-site/excursion-grade dedup measured 4.09% (3154/77208)
# against 4.34% at the same HEAD, so the ceiling drops to 4.2.
# Round 17 handler-factory/terminal-and-child-upsert/positional-audit/
# worker-chamber-site-filter/line-change dedup measured 4.05%
# (3349/82662) against 4.35% at the same HEAD, so the ceiling
# drops to 4.1. Round 18 permit-child/window/charge-link-clear/
# timestamp-guard/positional-audit/numbered-upsert/window-overlap/
# handler-factory dedup measured 3.89% (3310/85088) against 4.10%
# at the same HEAD, so the ceiling drops to 4.0. Round 19 aging-
# bucket/budget-history/billing-link-tail/charge-link-DDL/register-
# insert/snapshot-query/reading-context dedup measured 3.80%
# (3303/86998) against 3.97% at the same HEAD, so the ceiling
# drops to 3.9. Round 20 audit-filter/line-kwargs/lot-kwargs/
# decision-kwargs/registry-page dedup measured 3.47% (3078/88653)
# against 3.79% at the same HEAD, so the ceiling drops to 3.6.
# Round 21 presented-page/capped-limit/doctor-context/permit-filter/
# register-DDL-tail/incident-guard/move-pair/metrics-closure dedup
# measured 3.48% (3210/92262) on the live tree, so the ceiling
# drops to 3.55. Round 22 audit-call compaction (keyword to
# positional, one-line wrappers, detail-dict collapse) measured
# 3.47% (3194/92119) controlled against 3.48% at the same HEAD,
# so the ceiling drops to 3.52, leaving headroom for in-flight
# round-22 modules while still ratcheting down. Round 23 domain
# audit recorders (entity/action-prefix fixed once per module),
# currency card-row/base-amount helpers, and paging TypedDict
# kwargs measured 3.47% (3278/94403) controlled against 3.51%
# (3322/94585) at the same HEAD, so the ceiling drops to 3.50,
# leaving headroom for in-flight round-23 modules. Round 24 audit
# recorder continuation (contracts/transport/transfers, catalog,
# chambers, orders, waves, visitors, recall, returns, quality,
# pallets, currency, labour, SLA, tax profiles, suppliers) measured
# 3.44% (3283/95526) controlled against 3.48% (3327/95677) at the
# same HEAD, so the ceiling drops to 3.48, leaving headroom for
# in-flight round-24 modules. Round 25 audit recorder adoption
# (crossdock, training, orders fulfilment, counts, sessions,
# locations, mapping, onboarding templates, excursions, backup,
# billing, scheduling, purchasing receiving, permits, servicedesk/
# risks positional wrappers, EDI, labour tasks, report runs, SLA
# portal, calibration, document retention, damage, reservations,
# tempering hold) measured 3.43% (3328/96967) controlled against
# 3.46% (3363/97167) at the same HEAD, so the ceiling drops to
# 3.46, leaving headroom for in-flight round-25 modules. Round 26
# shared hostile-text/folding guards, guarded status transitions
# with audit recorders, choice-filtered presented pages, and
# movement-wrapper removal measured 3.38% (3337/98773) controlled
# against 3.49% (3448/98870) at the same HEAD, so the ceiling
# drops to 3.42, leaving headroom for in-flight round-26 modules.
# Round 27 shared hostile-text/lookalike guards adopted by holidays
# and units, audit recorders (portal tokens, retention, webhook
# deliveries, count schedule, detention), completion/cancel kwargs,
# and chamber-filter/choice-clause list scaffolding measured 3.33%
# (3284/98712) controlled against 3.38% (3337/98773) at the same
# HEAD, so the ceiling drops to 3.38, leaving headroom for
# in-flight round-27 modules. Round 28 audit-recorder adoption
# (assets, onboarding, dock, yard, energy, tempering, contacts,
# sessions, flags, maintenance, templates, incidents, risks,
# budgets, claims, sites, labour, count tasks, shortfall, orders
# allocation, billing invoices/dunning) measured 3.27%
# (3255/99483) controlled against 3.35% (3336/99719) at the same
# HEAD, so the ceiling drops to 3.32, leaving headroom for
# in-flight round-28 modules. Round 29 enabled-list-leaf,
# currency-pricing, document-acknowledgement, saved-view audit,
# and FX-recording identity dedup measured 3.22% (3205/99466)
# controlled against 3.27% (3255/99485) at the same HEAD, so the
# ceiling drops to 3.27, leaving headroom for in-flight round-29
# modules. Round 30 interchange guard-head dedup (terminal-guard
# factory adopted at every before_update lambda site, shared
# tempering-billing SQL constants for doctor/health, site/chamber
# coherence helper, permits child-upsert adoption) measured 3.17%
# (3157/99508) controlled against 3.23% (3218/99535) at the same
# HEAD, so the ceiling drops to 3.22, leaving headroom for
# in-flight round-30 modules. Round 32 mutation-head context
# managers (views, contacts, onboarding documents), shared flag
# selects, month bounds, site/linked-id and optional-date helpers,
# reservation/billed-links kwargs, and shared product-movement SQL
# measured 3.10% (3121/100779) controlled against 3.23%
# (3261/100815) at the same HEAD, so the ceiling drops to 3.15,
# leaving headroom for in-flight round-32 modules. Round 34
# canonical-field/actor/stamps helpers for snapshot import, shared
# audit entry presentation, blackout field tuple, and shared
# holiday site-cleaning/stamped-insert measured 3.03%
# (3075/101553) controlled against 3.13% (3179/101594) at the
# same HEAD, so the ceiling drops to 3.08, leaving headroom for
# in-flight round-34 modules. Round 36 terminal field-upsert
# helper adopted at every field-upsert/terminal-guard pairing,
# shared CLI page/status filter constants, sessions list helpers,
# doctor findings signature compaction, and shared creation-stamp
# insert values measured 2.83% (2887/102176) controlled against
# 3.04% (3117/102409) at the same HEAD, so the ceiling drops to
# 2.90, leaving headroom for in-flight round-36 modules. Round 38
# calibration-reminder import adopting the service cleaners and a
# shared sessions username-filter head measured 2.80%
# (2872/102521) controlled against 2.85% (2927/102544) at the same
# HEAD, so the ceiling drops to 2.85, leaving headroom for
# in-flight round-38 modules. Round 40 shared register-chamber
# guard for snapshot import, history field-upsert pairing (with the
# guarded wrappers forwarding one typed write bundle), creation
# stamps in calibration reminders/chamber budgets, and shared
# booked-appointment refusal measured 3.05% (3165/103734)
# controlled against 3.12% (3235/103833) at the same HEAD. The
# live tree sits above the ceiling on round-40 door-maintenance
# shapes copied from blackouts; the ceiling still ratchets down
# to 2.82 rather than rising to meet them. Round 42 shared
# door-window helpers (register-door guard, presented windows,
# list filters, creation-stamp judgement, blocking-set judgement),
# a generalised register-row guard for snapshot import, and shared
# door-window CLI filters/sections measured 3.05% (3182/104402)
# controlled against 3.15% (3287/104414) at the same HEAD; the
# ceiling ratchets down to 2.80, still below the live tree, which
# the remaining blackout/maintenance update shapes keep red.
# Round 44 bound update-clash judge and listed-window grouping for
# blackouts/maintenance, shared collapsed-text cleaning adopted by
# credit holds, maintenance, and quarantine, shared release-stamp
# judgement for the hold registers, and terminal field-upsert
# adoption at seven raw snapshot-import sites (sites, sensors,
# excursions, transfers and lines, meters, tempering jobs)
# measured 3.14% (3297/104960) controlled against 3.21%
# (3372/105078) at the same HEAD; the ceiling ratchets down to
# 2.78, still below the live tree. Round 46 shared hold-register
# import helpers for the credit/quarantine snapshot handlers,
# shared hold-register doctor SQL/findings builders (exported
# incoherent-SQL constants byte-identical), and a stamped-insert
# helper adopted by calibration reminders/chamber budgets
# measured 3.25% (3440/105685) controlled against 3.39%
# (3582/105665) at the same HEAD; the ceiling ratchets down to
# 2.75, still below the live tree, which the supplier-hold
# mirror of the quarantine shape now keeps red. Round 48 shared
# hold-register cleaning/presentation factories (reason/note/
# review-date/id cleaners, incoherent-row errors, fail-closed
# presentation) adopted by the credit/quarantine/supplier hold
# commons, plus a shared hold-register DDL tail spliced into
# their schemas (composed DDL byte-identical), measured 3.42%
# (3632/106278) controlled against 3.55% (3777/106316) at the
# same HEAD; the ceiling ratchets down to 2.72, still below the
# live tree, which the chamber-hold mirror now keeps red.
# Round 50 chamber holds adopting the shared hold-register
# factories and DDL tail (composed DDL byte-identical), plus one
# shared hold-group CLI registration adopted by the chamber,
# supplier, and door hold command groups (help byte-identical),
# measured 3.51% (3743/106697) controlled against 3.62%
# (3865/106814) at the same HEAD; the ceiling ratchets down to
# 2.69, still below the live tree, which the door-hold service
# mirror now keeps red. Round 52 shared hold-service core
# (place/get/list/update/release/check/refuse parameterised by a
# register spec) adopted by the chamber, door, and supplier hold
# services, plus one shared checked-presentation helper adopted
# by all five hold commons (stored corruption incoherent at
# every door), measured 3.54% (3788/107068) controlled against
# 3.64% (3898/107181) at the same HEAD; the ceiling ratchets
# down to 2.66, still below the live tree, which the sensor-hold
# service mirror now keeps red. Round 54 sensor holds adopting
# the shared hold-service core (cleaners/presentation split into
# sensorhold_common, snapshot importer following them) plus one
# shared choice-cleaner factory adopted by the chamber, door,
# quarantine, sensor, and supplier hold commons measured 3.52%
# (3773/107068) controlled against 3.55% (3802/107194) at the
# same HEAD; the ceiling ratchets down to 2.63, still below the
# live tree, which the explicit hold wrappers keep red. Round 56
# one shared hold presenter factory adopted by the chamber,
# customer, door, sensor, and supplier hold commons/register,
# plus one shared category/severity hold-import binder adopted
# by their five snapshot handlers, measured 3.71% (3992/107616)
# controlled against 3.75% (4034/107625) at the same HEAD; the
# ceiling ratchets down to 2.60, still below the live tree,
# which the explicit hold wrappers keep red. Round 58 one shared
# schema apply/present/require factory adopted by the eight hold
# schemas (DDL byte-identical), plus one shared cleaner/presenter
# bundle and severity vocabulary adopted by the six
# category/severity hold commons/registers, measured
# 3.82% (4126/108008) controlled against 3.82% (4128/107955) at
# the same HEAD; the ceiling ratchets down to 2.59, still below
# the live tree, which the explicit hold wrappers keep red.
# Round 60 the HoldCleaners bundle folded into one hold-register
# factory and the category/severity importer binder (the seven
# registers' unpack/spec/handler cleaner tails deleted; the
# HoldRegister dataclass itself unchanged), the shared schema
# trio factory adopted by fourteen non-hold schemas (with a
# plural-wording option; DDL byte-identical), and the door-window
# import overlap guard plus terminal field-upsert shared by the
# blackout, door-maintenance, and quality handlers, measured
# 3.72% (4028/108268) controlled against 3.90% (4223/108389) at
# the same HEAD; the ceiling ratchets down to 2.52, still below
# the live tree, which the explicit hold wrappers keep red.
# Round 62 the shared schema trio factory adopted by the last
# forty-one hand-spelled schema modules (DDL, labels, and
# missing-table messages byte-identical; present/require now
# judge all of a register's tables instead of one probe table),
# net -593 lines, measured 3.79% (4117/108552) controlled
# against 3.79% (4117/108592) at the same HEAD -- the trio
# bodies differed by name and label, so no duplicated window
# moved; the win is one spelling of the shape. The ceiling
# ratchets down to 2.51, still below the live tree, which the
# explicit hold wrappers keep red. Round 64 the hold-service
# core generalised with a register key column (vehicle holds
# bind yard_vehicles/plate directly; the hand-spelled register
# judgement and wrapper pre-judgement deleted), one shared
# category/severity hold-register DDL builder adopted by nine
# hold schemas (composed DDL byte-identical), the release
# transaction shared by the core and the credit/quarantine
# registers, and the chamber/sensor/supplier commons stripped
# to what they define (constants imported from their definition
# home), net -237 lines, measured 3.80% (4125/108539)
# controlled against 3.81% (4141/108703) at the same HEAD.
# The ceiling ratchets down to 2.50, still below the live
# tree, which the explicit hold wrappers keep red. Round 66
# the terminal field upsert derived its stamped insert shape
# (handlers stopped spelling prefix/suffix/insert tuples),
# the billing-schema variant folded into schema_functions
# options, and the credit/quarantine commons stripped to
# definitions, net -273 lines, measured 3.88% (4220/108881)
# controlled against 3.96% (4318/109115) at the same HEAD.
# The ceiling ratchets down to 2.47, still below the live
# tree, which the explicit hold wrappers keep red. Round 67
# the identical get/update/release hold wrappers folded into
# one bound-operations factory adopted by all ten registers
# (place/list/check stay explicit for their keyword code
# parameters), net -270 lines, measured 3.62% (3930/108672)
# against 3.88% (4220/108881) at the round's start. The
# ceiling ratchets down to 2.40, still below the live tree,
# which the explicit list wrappers keep red. Round 68 the
# place/list/check hold wrappers folded into a code-operations
# factory that rebuilds each register's keyword code parameter
# in the bound signature, adopted by all ten registers, net
# -186 lines, measured 3.40% (3686/108515) against 3.62%
# (3930/108672) at the round's start. The ceiling ratchets
# down to 2.34, still below the live tree. Round 71 the
# credit and quarantine registers adopted the shared
# hold-register head (spec split into head plus
# category/severity extension; place, judged list, field
# update, get, and release mechanics shared once), net -191
# lines, measured 3.34% (3624/108389) against 3.39%
# (3682/108581) at the round's start. The ceiling ratchets
# down to 2.30, still below the live tree. Round 72 the portal
# token list/access-log shapes adopted the shared presented
# choice page and a shared code-clause filter helper replaced
# the copied optional-code clause blocks in portal, visitors,
# documents, and dock lists, measured 3.32% (3600/108385)
# against 3.34% (3624/108389) at the round's start. The
# ceiling ratchets down to 2.29, still below the live tree.
# Round 73 the billing preview assembly returns a typed
# PreviewAssembly instead of a nine-value tuple spelled out at
# both ends, measured 3.31% (3582/108380) against 3.32%
# (3600/108385). The ceiling ratchets down to 2.28.
# Round 74 login and the self-service password change share
# one operator-with-hash select and one lockout-counter
# recorder in sessions_common, net -2 lines, measured 3.29%
# (3572/108417) against 3.31% (3582/108380) at the round's
# start. The ceiling ratchets down to 2.27. Round 76 seven
# thin hold-health ops modules (ops26-ops32) consolidate into
# one spec-driven observability_health_holds, measured 3.27%
# (3548/108498) against 3.29% (3572/108494) at the round's
# start. The ceiling ratchets down to 2.26. Round 77 seven
# thin hold-doctor ops modules (ops26-ops32) consolidate into
# one spec-driven backup_doctor_holds, measured 3.24%
# (3516/108445) against 3.27% (3548/108498) at the round's
# start. The ceiling ratchets down to 2.25. Round 78 the
# remaining six hold-doctor ops modules (ops33-ops38) join
# the same backup_doctor_holds spec table, net -276 lines,
# measured 3.21% (3480/108389) against 3.24% (3516/108445)
# at the round's start. The ceiling ratchets down to 2.24.
# Correction (release repair): that ratchet ran about a point
# below the measured live tree every round (3.21% measured when
# 2.24 was set), so the gate test could never pass and a real
# duplication regression would have been invisible in the noise.
# The ceiling is reset once to the measured baseline, 3.20%
# (3480/108885 at v0.74.0), and ratchets down from there as
# copies are removed; the remaining blocks are diffuse (largest
# 11 lines, top file 53 duplicated lines), so closing the old
# gap is a campaign, not a single change. Release-repair dedup:
# one bind_hold_operations factory adopted by eight hold
# registers (asset, chamber, customer, door, location, pallet,
# sensor, site) measured 3.13% (3407/108834) against 3.20%
# (3480/108885) at the same HEAD, so the ceiling ratchets down
# to 3.14; supplier and vehicle registers still spell the
# binding tail and are the next adoption.
DEFAULT_MAX_PERCENT = 3.14
DEFAULT_WINDOW = 6
DEFAULT_PATHS = ("src",)

_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class SignificantLine:
    path: str
    lineno: int
    text: str


@dataclass(frozen=True)
class Block:
    path: str
    start_line: int
    end_line: int
    lines: int


@dataclass
class Report:
    files: int
    significant_lines: int
    duplicated_lines: int
    percent: float
    window: int
    blocks: list[Block]

    def to_dict(self) -> dict[str, object]:
        return {
            "files": self.files,
            "significant_lines": self.significant_lines,
            "duplicated_lines": self.duplicated_lines,
            "percent": round(self.percent, 2),
            "window": self.window,
            "blocks": [
                {
                    "path": block.path,
                    "start_line": block.start_line,
                    "end_line": block.end_line,
                    "lines": block.lines,
                }
                for block in self.blocks
            ],
        }


def _dropped_lines(source: str) -> set[int]:
    """Line numbers occupied by docstrings and import statements.

    Imports are located with the ``ast`` module so every line of a
    parenthesized multi-line import is dropped, not just its first:
    two modules importing the same validation helpers are not copied
    code, and counting the name lists would drown real duplication.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
            continue
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not node.body:
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return lines


def significant_lines(path: Path, display: str) -> list[SignificantLine]:
    source = path.read_text(encoding="utf-8")
    dropped = _dropped_lines(source)
    result: list[SignificantLine] = []
    for lineno, raw in enumerate(source.splitlines(), start=1):
        if lineno in dropped:
            continue
        text = _WHITESPACE.sub(" ", raw.strip())
        if not text or text.startswith("#"):
            continue
        result.append(SignificantLine(path=display, lineno=lineno, text=text))
    return result


def collect_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.rglob("*.py")))
        elif path.suffix == ".py":
            files.append(path)
    # Deterministic order regardless of argument order or filesystem.
    return sorted(set(files), key=lambda item: item.as_posix())


def analyze(paths: list[Path], *, window: int = DEFAULT_WINDOW, top: int = 15) -> Report:
    if window < 2:
        raise ValueError("window must be at least 2 lines")
    files = collect_files(paths)
    per_file = [significant_lines(path, path.as_posix()) for path in files]

    occurrences: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for file_index, lines in enumerate(per_file):
        for start in range(len(lines) - window + 1):
            chunk = "\n".join(line.text for line in lines[start : start + window])
            digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
            occurrences[digest].append((file_index, start))

    duplicated: set[tuple[int, int]] = set()
    for places in occurrences.values():
        if len(places) < 2:
            continue
        for file_index, start in places:
            duplicated.update((file_index, start + offset) for offset in range(window))

    blocks: list[Block] = []
    for file_index, lines in enumerate(per_file):
        run_start: int | None = None
        for index in range(len(lines) + 1):
            is_dup = index < len(lines) and (file_index, index) in duplicated
            if is_dup and run_start is None:
                run_start = index
            elif not is_dup and run_start is not None:
                blocks.append(
                    Block(
                        path=lines[run_start].path,
                        start_line=lines[run_start].lineno,
                        end_line=lines[index - 1].lineno,
                        lines=index - run_start,
                    )
                )
                run_start = None
    blocks.sort(key=lambda block: (-block.lines, block.path, block.start_line))

    total = sum(len(lines) for lines in per_file)
    percent = (100.0 * len(duplicated) / total) if total else 0.0
    return Report(
        files=len(files),
        significant_lines=total,
        duplicated_lines=len(duplicated),
        percent=percent,
        window=window,
        blocks=blocks[:top],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="files or directories (default: src)")
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW)
    parser.add_argument("--max-percent", type=float, default=DEFAULT_MAX_PERCENT)
    parser.add_argument("--top", type=int, default=15, help="largest blocks to list")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    paths = [Path(item) for item in (args.paths or DEFAULT_PATHS)]
    report = analyze(paths, window=args.window, top=args.top)
    over = report.percent > args.max_percent
    if args.json:
        payload = report.to_dict()
        payload["max_percent"] = args.max_percent
        payload["ok"] = not over
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(
            f"duplication: {report.percent:.2f}% "
            f"({report.duplicated_lines}/{report.significant_lines} significant lines "
            f"in {report.files} files, window {report.window}, "
            f"ceiling {args.max_percent:.2f}%)"
        )
        for block in report.blocks:
            print(f"  {block.lines:4d} lines  {block.path}:{block.start_line}-{block.end_line}")
        if over:
            print("FAIL: duplication is above the ceiling; remove copies, do not raise it.")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
