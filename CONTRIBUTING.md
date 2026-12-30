# Contributing to Frostline

## Development setup

```bash
uv sync --locked --extra dev
source .venv/bin/activate
make check
```

`uv.lock` is the source of truth for the exact lint, type-check,
and test tool versions CI installs. `requirements-dev.lock`
mirrors those pins for `pip-audit` and the release workflow; keep
the two files in step. Frostline itself has no runtime
dependencies; the `[dev]` extra in `pyproject.toml` only declares
the tool ranges the lockfiles resolve.

`make check` runs the linter, the strict type checker, and the test
suite with coverage. All three must pass before a change is merged,
along with the gates CI enforces:

- **Coverage floor:** 90% (`fail_under` in `pyproject.toml`, mirrored
  in the CI workflow; raise both together, never lower either).
- **Duplication gate:** `python scripts/check_duplication.py` must
  pass. Its ceiling only ratchets down; extract shared helpers
  instead of raising it.
- **File size:** no source file over 500 lines, enforced in CI by
  `python scripts/check_file_sizes.py`. Split at a real seam and
  re-export from the original module so the public API does not
  move; never compress lines to fit. The sole deliberate
  exception is `src/frostline/db_migrations.py`, the append-only
  migration registry whose order is its whole content. Three
  files are currently over the limit and are recorded in the
  checker at their exact sizes until they are split:
  `holidays.py`, `interchange_snapshot.py`, and
  `interchange_import_yard_stays.py`. They are debt, not further
  exceptions: they may not grow, their recorded sizes only
  ratchet down, and no new file may join the list.
- **Formatting:** `ruff format` is part of the lint gate, not a
  matter of taste.

## Design rules

These rules keep Frostline trustworthy as a system of record for
temperature-sensitive goods. Please do not break them without a
discussion first.

1. **Money is integer cents.** Never use floats for amounts, prices, or
   tax. Tax rates are basis points. See `frostline/money.py`.
2. **Temperatures are integer milli-degrees Celsius.** A reading of
   -18.5 C is stored as `-18500`, exactly as the sensor reported it.
3. **Timestamps are UTC ISO 8601.** Naive local times are rejected at
   the boundary; excursion evidence must never be ambiguous.
4. **One operation, one transaction.** Every service function that
   changes state wraps its work in `db.transaction` and records an
   audit entry inside the same transaction.
5. **Stock changes are movements.** Any quantity change writes a
   `movements` row so on-hand can always be reconciled from the
   ledger.
6. **Validate at the boundary.** Services validate input with
   `frostline/validation.py` helpers and raise typed errors from
   `frostline/errors.py` with messages an operator can act on.
7. **No runtime dependencies.** Frostline runs offline on a stock
   Python 3.11+ install. Development tools are the only extras, and
   optional integrations (such as the error-reporting webhook in
   `frostline/error_tracking.py`) are standard-library only,
   opt-in via environment variables, and redacted like the logs.

## Adding a command group

Command groups live in `src/frostline/commands_<group>.py` and are
discovered automatically. A group module exposes
`register(subparsers)` and registers leaves through
`frostline.command_common`: `group(subparsers, name, help)` for the
group itself and `leaf(subparsers, name, help, handler)` per
subcommand, which attaches the common `--json`/`--actor` options so
they work after the subcommand. Use `emit_result` / `emit_rows`
from the same module to print results. Handlers receive `args`
with `args.conn`, `args.actor`, and `args.json`, and return an exit
code. Business logic belongs in a service module, not in the
handler.

## Schema changes

Append the new DDL constant to `_DDL` in
`src/frostline/db_migrations.py`; its position is the migration
number, and `MIGRATIONS` and `SCHEMA_VERSION` are derived from the
tuple. Never edit a migration that has shipped. Migrations must be
safe to run against a database that already holds warehouse data,
and a test must prove an older database migrates with its data
intact.

## Tests

Every service function needs tests for its happy path, its validation
failures, and its state-transition guards. CLI tests drive
`frostline.cli.main` against a temporary database. Prefer the
seeding helpers in `tests/helpers.py` over hand-rolled setup, and
pin distinct behaviour per test rather than padding counts.
Coverage must not drop below the configured floor.

## Updating the dev lockfiles

After changing the `[dev]` extra, refresh `uv.lock`, regenerate
the mirrored pip pins, and restore the explanatory header:

```bash
uv lock
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pip freeze --exclude-editable > requirements-dev.lock
```

The two lockfiles must pin the same tool versions. CI installs
with `uv sync --locked`, audits `requirements-dev.lock` with
`pip-audit`, and the release workflow installs from that mirrored
file; Dependabot proposes pin updates weekly.

## Releases

Releases are cut by tagging `vX.Y.Z` where the tag matches
`version` in `pyproject.toml` (and `__version__` in
`src/frostline/__init__.py`). The release workflow verifies the
match, runs the full gate, builds the sdist and wheel, and stores
them with SHA-256 checksums as workflow artifacts. Nothing is
published automatically; distribution is a deliberate manual step.
Update `CHANGELOG.md` in the same change that bumps the version.

## Security

Report vulnerabilities privately as described in
[SECURITY.md](SECURITY.md). Never commit secrets, customer data,
or a real database file; `.env` files and `*.db` files are ignored
by git for exactly this reason.
