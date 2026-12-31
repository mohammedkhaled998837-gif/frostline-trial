# Security policy

Frostline is a system of record for temperature-sensitive goods:
its database holds customer, stock, billing, and temperature
evidence data. Treat a Frostline database file and its backups
with the same care as the paperwork they replace.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.78.x | Yes |
| < 0.78 | No |

Only the latest release line receives security fixes. Upgrading is
a package install plus the automatic, numbered schema migrations
that run when the database is next opened; take a backup first
(`frostline backup create`) so the pre-upgrade state is recoverable.

## Reporting a vulnerability

Please report suspected vulnerabilities privately to the maintainer
rather than in a public issue:

- Email: trial@example.invalid
- Or contact the maintainer through
  <https://github.com/trial-owner>

Include the Frostline version (`frostline --version`), the command
or input that triggers the problem, and what an attacker gains.
Do not include a production database, customer data, or secrets in
a report; a minimal reproduction against a fresh database is ideal.
You should expect an acknowledgement within a few days and a fix
or a mitigation plan before any public disclosure.

## How Frostline handles data

- **Local and offline by default.** All state lives in one SQLite
  file on the operator's machine. Frostline has no runtime
  dependencies, makes no network calls, and sends no telemetry.
- **Optional error reporting is opt-in.** Setting
  `FROSTLINE_ERROR_WEBHOOK_URL` sends one redacted JSON report per
  failed command to an endpoint the operator controls. Context
  values whose keys look like secrets are masked before sending,
  and the optional `FROSTLINE_ERROR_WEBHOOK_TOKEN` is sent only as
  an `Authorization` header, never in the payload. Unset the
  variable to disable reporting entirely.
- **Secrets stay out of the repository and the database.** Keep
  webhook tokens and similar credentials in environment variables
  or a local `.env` file (ignored by git), never in command-line
  arguments that land in shell history or the audit log.
- **The audit log is append-only** and records who did what;
  protect the database file with filesystem permissions so only
  the operators who need it can read or modify it.
- **Backups are full copies.** A backup archive contains the whole
  operational database. Store backups encrypted or access
  controlled, and rehearse restores (`frostline backup restore`)
  away from production data; restores verify the backup manifest
  and checksum before touching the target database.
- **Imports are guarded.** CSV and snapshot imports enforce the
  same validation as interactive commands, and CSV exports
  neutralise spreadsheet formula injection. Still, only import
  files from sources you trust, and review import reports before
  relying on the result.
- **Authorization enforcement is opt-in.** By default the database
  file is the trust boundary and commands run without a
  credential. Set `FROSTLINE_REQUIRE_AUTH=1` to make the CLI
  require a session token (`FROSTLINE_SESSION`, from
  `operators login`) or an API key (`FROSTLINE_API_KEY`) on every
  command: viewers (or `read` keys) may only read, operators (or
  `write` keys) may mutate, and only admins may manage operator
  accounts and API keys. The audit actor is bound to the accepted
  credential, so `--actor` cannot forge another identity while
  enforcement is on. Login, logout, and token/key verification
  stay reachable so a credential can be obtained. Refusals exit
  with code 9. Enforcement governs the CLI only; anyone who can
  read the database file directly can still bypass it, so keep
  filesystem permissions tight either way.
- **Credential limits are site security policy, stated not
  invented.** No law or standard sets Frostline's numbers, so they
  are labelled site security policy wherever they appear: the
  operator states the session lifetime at each login
  (`--valid-hours`, required, maximum 720 hours) and the issuing
  admin states each portal token's daily cap (`--daily-limit`,
  required); neither has a built-in default. The fixed guardrails
  around them -- passwords of at least 10 characters, lockout
  after 5 failed attempts for 15 minutes, and API-key/portal-token
  validity of at most 3650 days when the admin sets an expiry --
  are site policy, are not adjustable at runtime, and changing one
  is a deliberate code change under review. An API key's default
  scope is read only; any wider scope is stated by the admin. A
  portal token's scopes default to every scope
  (`statements`/`invoices`/`sla`) unless the issuing admin narrows
  them with repeatable `--scope` at issue.

## Dependency posture

Frostline itself depends only on the Python 3.10+ standard
library. Development tools are pinned in `uv.lock` and mirrored in
`requirements-dev.lock`; CI audits the mirrored pins with
`pip-audit`, and Dependabot keeps both current. A vulnerability
in a dev-only tool does not affect a deployed Frostline install,
but pinned updates are still applied promptly so the build
toolchain stays trustworthy.
