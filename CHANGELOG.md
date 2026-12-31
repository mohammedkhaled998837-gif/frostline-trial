# Changelog

All notable changes to Frostline are documented here. The format
follows Keep a Changelog, and versions follow Semantic Versioning.

## [0.78.4] - 2026-12-31

### Fixed

- Adjusting a draft invoice at its minimum charge floor now asks
  which kind of negative amount it is: `--choice discount` comes
  off the floored total (a 550.00 draft less a 60.00 discount
  totals 484.00 with tax), while `--choice correction` keeps the
  floor in place and the total stays 550.00. A negative amount on
  a floored draft without a stated choice is refused.
- Voiding an invoice with a void date in a closed month now needs
  explicit confirmation (`--yes` on the CLI, `confirm=True` in the
  API), so a backdated void cannot land in a closed month by
  accident.
- Refusals to adjust or void a paid invoice, or to invoice a
  period that is already invoiced, now name the correction route:
  a dated settlement line on the next invoice, with the full
  command to record it. A paid invoice is never told to void
  first; its month keeps its figures and the settlement line is
  dated in the month it is recorded. The month named is the first
  later one without an issued invoice, and the line carries
  `--choice settlement`, which keeps it outside that month's
  minimum charge: a 550.00 draft at its floor becomes 543.95 after
  -5.50 for an earlier month and 557.70 after +7.00.

### Changed

- Web screen paths are dispatched through route tables instead of
  a chain of path checks, with the GET page methods in
  `webui_route_pages`; the screens and their behaviour are
  unchanged.
- Three oversized modules were split at real seams
  (`holidays_business_days`, `interchange_import_yard_coherence`,
  and `interchange_snapshot_quality`, re-exported from their
  original modules), so no source file is over the 500-line limit
  and the checker's recorded over-limit list is empty.
- SECURITY.md and CONTRIBUTING.md now state the Python 3.10+
  floor the package actually requires.

## [0.78.3] - 2026-12-31

### Fixed

- Voiding an invoice no longer erases it from its issue month:
  revenue (amount, quantity, and tax) and customer statements keep
  the invoice where it was issued and reverse it in the void
  month, dated by the new `voided_at` stamp or, for older voids,
  the audit void line.
- Credit notes now reach the revenue report as a `credit_note`
  line in their issue month, and voiding a note reverses it in
  the void month. Credit notes carry no net/tax split, so the
  full note amount reverses revenue and tax is not adjusted; the
  report states this explicitly.
- The tax report and statement pack follow the same rule: a void
  reverses in its void period instead of restating the issue
  period.
- The dashboard overdue total and the customer-balance overdue
  figure judge overdue by the due date, so they no longer read
  zero in the morning before the overdue sweep has run.
- Correcting a draft invoice re-derives its minimum-charge top-up
  at the floor stored when the invoice was generated, instead of
  keeping the frozen top-up or re-reading today's rate card.

## [0.78.2] - 2026-12-30

### Fixed

- Shipping into an invoiced period or the future is refused, billed-day charges carry forward, and future money dates are rejected.
- The tutorial previews the open period today and invoices it the next morning, and the guides show invoice generation only for finished periods.

## [0.78.1] - 2026-12-30

### Fixed

- One Receive or Pick press is all or nothing, and billing runs bill only finished periods while previews stop at today.
- Stored timestamps parse on Python 3.10, and dates in any shape except YYYY-MM-DD are rejected.

## [0.78.0] - 2026-12-30

### Changed

- Frostline now runs on Python 3.10, 3.11, and 3.12 (CI also
  covers 3.13). On Windows, installation now pulls in tzdata, the
  time-zone database Windows does not ship, so site time zones
  resolve there; other platforms still need no runtime
  dependencies.
- SECURITY.md supported versions track the 0.78.x line, and a
  version-consistency test keeps that table in step with the
  package version.

### Fixed

- Every GitHub Actions step in the CI and release workflows is
  pinned to a full commit hash with its version noted beside it.

## [0.77.1] - 2026-12-29

### Fixed

- Package, lockfile, and changelog versions now agree with the
  release tag.

## [0.77.0] - 2026-12-29

### Added

- First-time setup on the operator screen: a guided checklist
  (cold room, sensor, location, customer, product, price list)
  so a brand-new database no longer needs the command line.
- Orders-file import on the screen, check-first with per-order
  fix guidance, and a temperature-proof page showing in-band
  time beside honest reading coverage.
- Billing on the screen: save a price list, preview a period
  without saving, create a draft invoice, and issue it.

### Changed

- README and the working-day guide now walk every step of the
  day from the screen, with commands shown only as equivalents.

## [0.76.0] - 2026-12-29

### Added

- Operator web screen (`frostline web`): today dashboard with
  temperature alerts, receiving, FEFO orders, CSV import with
  per-row fix guidance, and invoices, for non-programmers.
- Full working-day guide with ordinary faulty example files and
  a rules-and-sources document.

### Fixed

- Duplicated stock rows in one import file are refused with a
  plain-language error instead of silently double-counting.

## [0.75.0] - 2026-12-28

### Fixed

- Release-repair: date-anchored test pins that rotted as the
  calendar moved (crossdock, inventory movements, review and deep
  suites), future-snapshot-version pins that can no longer rot,
  and a resume expectation corrected to the documented
  skip-the-gap contract. Full suite green in shards with 92%
  coverage, zero xfails.
- Duplication ceiling corrected once to the measured baseline and
  ratcheted down to 3.14 after unifying eight hold registers on
  one binding factory (live 3.13%).

## [0.74.0] - 2026-12-28

### Added

- Opt-in authorization enforcement: with `FROSTLINE_REQUIRE_AUTH`
  enabled, commands require a valid session token or API key and
  the viewer/operator/admin hierarchy (read/write scopes for keys)
  governs what may run; the audit actor is bound to the accepted
  credential. Disabled by default, so local use is unchanged.
- Remaining hold fences wired: chamber and location holds stop
  putaway, moves, and picking; asset and vehicle holds stop
  transfers, maintenance starts, routes, and yard handling;
  pallet, container, and site holds stop pallet issue, container
  yard handling, and site transfers at both ends. All thirteen
  registers now fence their operating transactions.

### Fixed

- Interchange handler scan raises typed errors instead of
  `StopIteration`; per-row import runners catch typed errors only
  and propagate importer bugs after rollback.
- Authorization classification hardened by adversarial review:
  mutating leaves no longer classify as viewer, `--out` writes
  require operator, and command-path walking covers joined
  group dests.

### Changed

- CSV export and health ops modules consolidated further onto
  spec tables (export ops14-15/37-39, health ops19-25).
- SECURITY.md supported versions track the 0.74.x line.

## [0.73.0] - 2026-12-28

### Added

- Hold fences are wired into operating transactions: credit and
  customer holds refuse order confirmation, supplier quality holds
  refuse purchase-order creation and approval, quarantine refuses
  putaway and stock moves, door holds refuse dock booking and
  check-in, and sensor holds refuse reading records (rounds 80-82).

### Fixed

- No `assert` remains in production code: invariant guards raise
  typed fail-closed errors, so behaviour is identical under
  optimized bytecode (rounds 81-82).

### Changed

- CSV export ops23-29 consolidated onto one spec module
  (round 80).

## [0.72.0] - 2026-12-28

### Added

- Snapshot format v44: site holds export, import, and CSV, so a
  standing site fence survives a restore instead of vanishing
  silently (v1-v43 still import; round 75). Doctor and health
  judge the site-hold register for incoherence and holds left
  standing on closed sites (round 74).

### Fixed

- A snapshot carrying the same hold identity twice is refused
  instead of restoring duplicate history (round 76).
- SQL identifiers in shared helpers fail closed: table, column,
  field, order, and status text must match fixed shapes, and
  table names read back from the database are quoted (round 75).

### Changed

- Thirteen thin hold-health modules and seven hold-doctor modules
  consolidated onto spec tables in `observability_health_holds`
  and `backup_doctor_holds`; names, findings, and SQL unchanged
  (rounds 76-77). Duplication ceiling 2.25.

## [0.71.0] - 2026-12-28

### Changed

- Split hold register specifications into `holds_spec` (operations
  590 to 459 lines) and snapshot-import upserts into
  `interchange_import_upserts` (guards 560 to 297 lines), bringing
  both families back under the 500-line cap with no behaviour
  change (round 73).
- Billing preview assembly is a typed record defined once, and the
  customer is resolved once per preview (round 73). Duplication
  ceiling 2.28.

### Fixed

- Snapshot-import guard primitives live below both guard modules,
  so direct-first imports no longer cycle (round 73).

## [0.70.0] - 2026-12-28

### Fixed

- Refreshed `uv.lock` so the editable Frostline package version
  matches 0.69.0 and locked installs resolve again (round 70).
- Made facade re-exports explicit, clearing 836 Mypy strict
  implicit-reexport errors; Ruff check and format are clean
  (round 70).
- Removed real-clock assumptions from date-sensitive tests and
  corrected the audit-index test for its wired migration
  (round 71).
- Credit, quarantine, and supplier hold fences judge every stored
  row, so padded or lookalike codes fail closed instead of evading
  the register (round 72).
- Hold updates judge caller fields in signature order again
  (round 72).

### Changed

- Credit and quarantine registers adopt the shared hold head;
  portal token lists and code filters share one implementation.
  Duplication ceiling 2.29 (rounds 71-72).

## [0.69.0] - 2026-12-26

### Fixed

- Bound hold call errors match explicit wrappers (round 69).

## [0.68.0] - 2026-12-26

### Fixed

- Place/list/check hold wrappers unified; duplication ceiling 2.34.

## [0.67.0] - 2026-12-26

### Fixed

- Hold wrappers unified; duplication ceiling 2.40 (round 67).

## [0.66.0] - 2026-12-26

### Added

- Site holds (migration 77).

### Fixed

- Duplication ceiling 2.47; six modules split (round 66).

## [0.65.0] - 2026-12-26

### Added

- Snapshot format v43: container holds (v1-v42 still import).

### Fixed

- Adversarial review of container holds (round 65).

## [0.64.0] - 2026-12-26

### Added

- Container holds (migration 76).

### Fixed

- Duplication ceiling 2.50; six modules split (round 64).

## [0.63.0] - 2026-12-26

### Added

- Snapshot format v42: pallet holds (v1-v41 still import).

### Fixed

- Adversarial review of pallet holds (round 63).

## [0.62.0] - 2026-12-26

### Added

- Pallet holds (migration 75).

### Fixed

- Duplication ceiling 2.51; six modules split (round 62).

## [0.61.0] - 2026-12-26

### Added

- Snapshot format v41: vehicle holds (v1-v40 still import).

### Fixed

- Adversarial review of vehicle holds (round 61).

## [0.60.0] - 2026-12-26

### Added

- Vehicle holds (migration 74).

### Fixed

- Duplication ceiling 2.52; six modules split (round 60).

## [0.59.0] - 2026-12-26

### Added

- Snapshot format v40: asset holds (v1-v39 still import).

### Fixed

- Adversarial review of asset holds (round 59).

## [0.58.0] - 2026-12-26

### Added

- Asset holds (migration 73).

### Fixed

- Duplication ceiling 2.59; six modules split (round 58).

## [0.57.0] - 2026-12-26

### Added

- Snapshot format v39: location holds (v1-v38 still import).

### Fixed

- Adversarial review of location holds (round 57).

## [0.56.0] - 2026-12-26

### Added

- Location holds (migration 72).

### Fixed

- Duplication ceiling 2.60; six modules split (round 56).

## [0.55.0] - 2026-12-26

### Added

- Snapshot format v38: customer holds (v1-v37 still import).

### Fixed

- Adversarial review of customer holds (round 55).

## [0.54.0] - 2026-12-26

### Added

- Customer holds (migration 71).

### Fixed

- Duplication ceiling 2.63; six modules split (round 54).

## [0.53.0] - 2026-12-26

### Added

- Snapshot format v37: sensor holds (v1-v36 still import).

### Fixed

- Adversarial review of sensor holds (round 53).

## [0.52.0] - 2026-12-26

### Added

- Sensor holds (migration 70).

### Fixed

- Duplication ceiling 2.66; six modules split (round 52).

## [0.51.0] - 2026-12-26

### Added

- Snapshot format v36: door holds (v1-v35 still import).

### Fixed

- Adversarial review of door holds (round 51).

## [0.50.0] - 2026-12-26

### Added

- Dock door holds (migration 69).

### Fixed

- Duplication ceiling 2.69; six modules split (round 50).

## [0.49.0] - 2026-12-26

### Added

- Snapshot format v35: chamber holds (v1-v34 still import).

### Fixed

- Adversarial review of chamber holds (round 49).

## [0.48.0] - 2026-12-26

### Added

- Chamber access holds (migration 68).

### Fixed

- Duplication ceiling 2.72; six modules split (round 48).

## [0.47.0] - 2026-12-26

### Added

- Snapshot format v34: supplier holds (v1-v33 still import).

### Fixed

- Adversarial review of supplier holds (round 47).

## [0.46.0] - 2026-12-26

### Added

- Supplier quality holds (migration 67).

### Fixed

- Duplication ceiling 2.75; six modules split (round 46).

## [0.45.0] - 2026-12-26

### Added

- Snapshot format v33: quarantine holds (v1-v32 still import).

### Fixed

- Adversarial review of quarantine (round 45).

## [0.44.0] - 2026-12-26

### Added

- Location quarantine zones (migration 66).

### Fixed

- Duplication ceiling 2.78; six modules split (round 44).

## [0.43.0] - 2026-12-26

### Added

- Snapshot format v32: credit holds (v1-v31 still import).

### Fixed

- Adversarial review of credit holds (round 43).

## [0.42.0] - 2026-12-26

### Added

- Customer credit holds (migration 65).

### Fixed

- Duplication ceiling 2.80; six modules split (round 42).

## [0.41.0] - 2026-12-26

### Added

- Snapshot format v31: door maintenance (v1-v30 still import).

### Fixed

- Adversarial review of door maintenance (round 41).

## [0.40.0] - 2026-12-26

### Added

- Dock door maintenance windows (migration 64).

### Fixed

- Duplication ceiling 2.82; six modules split (round 40).

## [0.39.0] - 2026-12-26

### Added

- Snapshot format v30: chamber budgets (v1-v29 still import).

### Fixed

- Adversarial review of chamber budgets (round 39).

## [0.38.0] - 2026-12-26

### Added

- Chamber energy budgets (migration 63).

### Fixed

- Duplication ceiling 2.85; six modules split (round 38).

## [0.37.0] - 2026-12-26

### Added

- Snapshot format v29: calibration reminders (v1-v28 still import).

### Fixed

- Adversarial review of calibration reminders (round 37).

## [0.36.0] - 2026-12-26

### Added

- Sensor calibration reminders (migration 62).

### Fixed

- Duplication ceiling 2.90; six modules split (round 36).

## [0.35.0] - 2026-12-26

### Added

- Snapshot format v28: defrost schedules (v1-v27 still import).

### Fixed

- Adversarial review of defrost schedules (round 35).

## [0.34.0] - 2026-12-26

### Added

- Chamber defrost schedules (migration 61).

### Fixed

- Duplication ceiling 3.08; six modules split.

## [0.33.0] - 2026-12-26

### Added

- Snapshot format v27: blackouts (v1-v26 still import).
- Dock booking refuses blacked-out windows.

### Fixed

- Adversarial review of blackouts; six modules split.

## [0.32.0] - 2026-12-26

### Added

- Dock door blackout windows (migration 60).

### Fixed

- Duplication ceiling 3.15; six modules split.

## [0.31.0] - 2026-12-26

### Added

- Snapshot format v26: holiday packs (v1-v25 still import).

### Fixed

- Adversarial review of holiday packs; six modules split.

## [0.30.0] - 2026-12-26

### Added

- Holiday packs (migration 59).

### Fixed

- Adversarial review of interchange import.
- Duplication ceiling 3.22; six modules split.

## [0.29.0] - 2026-12-26

### Fixed

- Snapshot import guards for site hours.
- Duplication ceiling 3.27; six modules split.

## [0.28.0] - 2026-12-26

### Added

- Snapshot format v25: site hours (v1-v24 still import).

### Fixed

- Adversarial review of site hours.
- Duplication ceiling 3.32; twenty-four modules split.

## [0.27.0] - 2026-12-26

### Added

- Site opening hours and time zones (migration 58).
- Snapshot format v24: FX history (v1-v23 still import).

### Fixed

- Adversarial review of FX history.
- Duplication ceiling 3.38; sixteen modules split.

## [0.26.0] - 2026-12-26

### Added

- FX reference-rate history (migration 57).
- Snapshot format v23: units and holidays (v1-v22 still import).

### Fixed

- Adversarial review of units and holidays.
- Duplication ceiling 3.42; fourteen modules split.

## [0.25.0] - 2026-12-26

### Added

- Units of measure (migration 55) and holiday calendar
  (migration 56).
- Snapshot format v22: saved views (v1-v21 still import).

### Fixed

- Adversarial review of saved views: filter wipe, shadowing,
  corrupt-row fail-closed.
- Duplication ceiling 3.46; eight modules split.

## [0.24.0] - 2026-12-26

### Added

- Saved views (migration 54).
- Snapshot format v21: contacts (v1-v20 still import).

### Fixed

- Adversarial review of contacts: folding shadowing, bidi
  spoofing, corrupt-row fail-closed.
- Duplication ceiling 3.48; fifteen modules split.

## [0.23.0] - 2026-12-26

### Added

- Address book contacts (migration 53).
- Snapshot format v20: templates and jobs (v1-v19 still import).

### Fixed

- Adversarial review of templates and jobs: header injection,
  backdated enable, corrupt-row fail-closed.
- Duplication ceiling 3.50; thirteen modules split.

## [0.22.0] - 2026-12-26

### Added

- Notification templates (migration 51) and scheduled jobs
  registry (migration 52).
- Snapshot format v19: operators metadata-only and feature
  flags (v1-v18 still import).

### Fixed

- Adversarial review of operators and flags: lockout oracle,
  session fixation, last-admin guard, corrupt-row fail-closed.
- Duplication ceiling 3.52; seven more modules split.

## [0.21.0] - 2026-12-26

### Added

- Operator accounts, sessions and login audit (migration 50);
  feature flags with rollout (migration 49).
- Snapshot format v18: api keys metadata-only and retention
  (v1-v17 still import).

### Fixed

- Adversarial review of api keys and retention: corrupt-row
  fail-closed, stale-plan sweep race, malformed timestamps.
- Duplication ceiling 3.55; seven more modules split.

## [0.20.0] - 2026-12-26

### Added

- API keys (migration 47) and data-retention sweeps (migration 48).
- Snapshot format v17: report subscriptions (v1-v16 still import).

### Fixed

- Adversarial review of report subscriptions: paused-period
  stretching, recipient corruption, calendar edges.
- Duplication 3.79% to 3.51% (ceiling 3.6); seven oversized
  modules split.

## [0.19.0] - 2026-12-26

### Added

- Scheduled report subscriptions (migration 46) with run ledger.
- Snapshot format v16: webhooks, secrets never export (v1-v15
  still import).

### Fixed

- Adversarial review of webhooks/audit chain: payload redaction,
  dispatch claim race, strict chain verification.
- Duplication 3.97% to 3.79% (ceiling 3.9); oversized test suites
  split; editorconfig and extra lint guards.

## [0.18.0] - 2026-12-26

### Added

- Webhook subscriptions (migration 45): signed deliveries, outbox,
  retry backoff, attempt log.
- Audit hash-chain export and verification with tamper detection.
- Snapshot format v15: portal tokens (metadata only, credentials
  never export) and credit-note FX (v1-v14 still import).

### Fixed

- Adversarial review of portal/billing/error-tracking: concurrent
  over-credit race, token scrubbing, Sentry envelope integrity.
- Duplication 4.10% to 3.97% (ceiling 4.0); oversized modules split.

## [0.17.0] - 2026-12-26

### Added

- Sentry envelope error reporting alongside the webhook sink.
- Portal access tokens (migration 43): hashed at rest, scopes,
  expiry, revocation, rate limits, access log.
- Shortfall tax kind and credit-note FX snapshot (migration 44).
- Snapshot format v14: permits, documents, and risks round-trip
  (v1-v13 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of permits/documents/risks: chronology,
  legal-hold freeze, disposition policy enforcement.
- Duplication 4.35% to 4.10% (ceiling 4.1).

## [0.16.0] - 2026-12-26

### Added

- Permits to work (migration 40), document register with retention
  and legal hold (migration 41), risk register with heat map
  (migration 42).
- Snapshot format v13: budgets, training, and visitors round-trip
  (v1-v12 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of budgets/training/visitors: badge case
  canonicalisation, retired-course refusals, CSV strictness.
- Duplication ceiling ratcheted to 4.2.

## [0.15.0] - 2026-12-26

### Added

- Budgets and cost centres (migration 39): monthly lines, revision
  ledger, actuals import, variance and run-rate forecast.
- Training and competency (migration 38): courses, sessions,
  enrolments, competency expiry, compliance matrix.
- Visitors and contractors (migration 37): companies with insurance
  gate, pre-registration, badge check-in/out, overstay reports.
- Snapshot format v12: scheduling, assets, and service desk
  round-trip (v1-v11 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of scheduling/assets/servicedesk: stale swap
  supersession, disposal before revaluation refused, thread
  chronology.
- Duplication 4.38% to 4.17% (ceiling 4.3); migrations restructured
  to an append-only tuple.

## [0.14.0] - 2026-12-26

### Added

- Workforce scheduling (migration 36): rota patterns, assignments,
  roster generation, swaps, leave balances and accrual, coverage.
- Fixed assets (migration 34): register, straight-line and
  declining-balance depreciation, revaluations, disposals, journal.
- Service desk (migration 35): tickets, SLA policies and breaches,
  messages, CSAT.
- Snapshot format v11: incidents, onboarding, and transport
  round-trip (v1-v10 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of incidents/onboarding/transport: timeline
  forgery refused, approval-before-paper gate, route clock includes
  temperature checks.
- Duplication 4.65% to 4.34% (ceiling 4.5) via shared schema guards.

## [0.13.0] - 2026-12-26

### Added

- Incident management and CAPA (migration 33): lifecycle, timeline,
  corrective/preventive actions, effectiveness-gated closure.
- Customer onboarding (migration 31): checklist templates, compliance
  documents with expiry, approval gate, block flag.
- Transport (migration 32): delivery routes, stops, proof of
  delivery, route costs, on-time and temperature reports.
- Snapshot format v10: mapping, purchasing, and cross-dock
  round-trip (v1-v9 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of mapping/purchasing/crossdock: stale-verdict
  race, backdated calibration, PO cancel with live invoice,
  exception-hold downgrade, lane retirement with open flows.
- Duplication helpers shared across interchange handlers.

## [0.12.0] - 2026-12-26

### Added

- Temperature mapping studies and sensor calibration programme
  (migration 28): placements, readings, uniformity verdicts, drift.
- Purchasing (migration 29): suppliers, purchase orders, receipts,
  supplier invoices, three-way match, payables aging.
- Cross-dock (migration 30): staging lanes with dwell SLA, direct
  allocation and dispatch, exceptions, throughput.
- Snapshot format v9: yard, currency, and shortfall round-trip
  (v1-v8 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of yard/currency/shortfall: stay clock and
  overlap guards, FX exponent caps, ASCII month charge-once,
  claim invoice/customer verification.
- Duplication 5.22% to 4.82% (ceiling 4.9) via shared helpers.

## [0.11.0] - 2026-12-26

### Added

- Yard management (migration 25): spots, vehicles, stays and moves,
  reefer plug occupancy and temperature checks with excursion flags.
- Multi-currency (migration 26): currencies, exact rational FX
  rates, rate-card currency, invoice base-equivalent snapshot at
  issue, revaluation and exposure reports.
- Contract shortfall invoicing (migration 27): settled monthly
  shortfall fees join billing runs charge-once with void/release.
- Snapshot format v8: count policies, portal packs, and EDI
  round-trip (v1-v7 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of count policies/portal/EDI: manifest
  stripping and symlink members refused, EDI trailer state machine,
  giant/unicode numerals typed, calendar-edge dates clamped.
- Shared charge-link release and CLI test helpers; large modules
  split at seams.

## [0.10.0] - 2026-12-26

### Added

- ABC cycle-count policies (migration 22): velocity classification
  from the movement ledger, due scheduling, labour count tasks,
  variance analytics and compliance reporting.
- Customer statement packs (migration 23): deterministic JSON/CSV
  document bundle with manifest hashes, registry, verification,
  and month-end coverage checklist.
- EDI inbound orders (migration 24): 940 staging with per-segment
  error report and duplicate control guard, apply to draft orders,
  945 shipping advice generation.
- Snapshot format v7: contracts, detention, and tax round-trip
  (v1-v6 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of contracts/detention/tax: prorated previews
  now apply contract tiers like plain previews, non-string inputs
  typed across validation helpers, arithmetic caps, claim and tax
  reference hardening.
- Shared document numbering and CLI test helpers replace copied
  code (271 deletions against 50 insertions).

## [0.9.0] - 2026-12-26

### Added

- Customer contracts (migration 19): validity windows with overlap
  guard, volume tiers overriding rate-card prices in billing
  previews, commitment shortfall report, renewal.
- Detention billing (migration 20): dock detention joins billing
  runs with charge-once linking; payer resolved by operator
  assignment, then appointment reference customer, else reported
  unassigned and never silently billed.
- Tax rules (migration 21): jurisdictions, per-kind rates with
  overlap guard, customer profiles and exemptions, invoice tax
  breakdown snapshot, tax report reconciling card-taxed invoices.
- Snapshot format v6: claims, waves, and recalls round-trip
  (v1-v5 still import); doctor, health, and CSV cover them.

### Fixed

- Adversarial review of claims/waves/recall: wave cancel/pick and
  double-release races closed, RMA returns cannot be double-counted
  across recalls, money/quantity caps, hostile input types typed.
- Duplication measurement now drops whole import statements as
  documented; real dedup via shared where/pagination helpers;
  ceiling ratcheted to 5.0% (measured 4.93%).

## [0.8.0] - 2026-12-26

### Added

- Spoilage insurance (migration 16): policies with deductible and
  aggregate limit, claims against damage events with double-recovery
  guard, evidence references, approval and payout lifecycle.
- Picking waves (migration 17): group confirmed orders, release
  reserves per order through FEFO, merged pick list in walk order,
  labour task on release.
- Lot recall (migration 18): scope snapshot of affected lots and
  customer exposure, containment quarantine, recovery tracking,
  closure only when outstanding is accounted or written off.
- Snapshot format v5: labour, dock, and tempering billing links
  round-trip (v1-v4 still import); doctor, health, and CSV cover
  workforce and dock.

### Fixed

- Adversarial review of labour/dock/tempering billing: door
  double-occupancy closed, tempering claim bound to the invoice
  customer, task start inside its window and worker status,
  detention and punctuality on exact timestamps, arithmetic caps.
- Duplication ceiling ratcheted to 5.15%; largest test and source
  files split at domain seams.

## [0.7.0] - 2026-12-26

### Added

- Labour (migration 12): workers, shifts with exact pay (overtime
  basis points, single half-up rounding, rate snapshot), tasks with
  assignment guards and planned-vs-actual reports.
- Carrier dock appointments (migration 13): doors, carriers,
  conflict-guarded booking windows, check-in/loading lifecycle,
  no-show grace, detention fees, utilization and punctuality.
- Tempering charges flow into billing runs (migration 15):
  charge-once linking, void releases for rebilling, unbilled aging.
- Audit actor/action indexes (migration 14) with plan-pinned tests.
- Snapshot format v4: returns, pallets, and tempering round-trip
  losslessly (v1-v3 still import); doctor, health, and CSV cover
  the new domains.

### Fixed

- Adversarial review of returns/pallets/tempering/audit: void or
  double-spent credit notes refused, tempering unit double-commit
  at start closed, audit prefix matching is case-sensitive and
  literal, export refuses symlinks, secret redaction covers list
  payloads, and 24 proven defects in total are guarded by tests.
- Duplication back under the 5.2% ceiling (5.07%) via shared audit
  filter and code-resolve helpers; largest files split by domain.

## [0.6.0] - 2026-12-26

### Added

- Customer returns (migration 11): RMA authorizations linked to
  shipped orders, partial receiving into quarantine, inspection
  dispositions (restock/quarantine/dispose), suggested credit with
  restock fee, and aging/disposition reports.
- Pallet exchange pools (migration 9): types with deposits, movement
  ledger, per-customer balances, deposit liability, FIFO aging, and
  ledger replay verification.
- Tempering and blast-freeze jobs (migration 10): chamber-kind and
  capacity guards, unit commitment, core-temperature completion
  rules with quality hold on failure, and exact job charges.
- Audit inspection group: filtered list/show, redacted CSV/JSON
  export, activity summary, retention report, and integrity check
  (replaces the older report audit views).
- Snapshot format v3: energy meters/readings/tariffs and customer
  service levels round-trip losslessly (v1/v2 still import); doctor,
  health, and CSV export cover the new domains with typed guards.

### Changed

- Duplication down to about 5.0% (ceiling 5.2): movement-ledger
  inserts, forecast table columns, and lot-audit records are shared.
- Largest test file split by domain; every file is under 800 lines.

## [0.5.0] - 2026-12-26

### Added

- Demand forecasting: level/trend/weekday-seasonal model, FEFO-aware
  coverage simulation with expiry, stock-out risk, and backtesting
  against a naive baseline.
- Customer service levels (migration 6): OTIF, lead-time, and
  excursion-exposure targets in exact integer units, breach reports,
  and a verifiable customer portal export bundle with checksums.
- Energy tracking (migrations 7-8): cumulative meters in exact
  milli-kWh, tariffs, consumption with coverage honesty, cost
  allocation by reconstructed unit-days, and efficiency reporting;
  plus query indexes pinned by execution-plan tests.
- Snapshot format v2: sites, sensors, excursions, transfers, quality,
  and maintenance now round-trip losslessly (v1 documents still
  import); doctor and health checks cover the new domains.
- `uv.lock` generated with zero version drift; CI installs from it.

### Fixed

- Maintenance race-proofing: equipment/plan/work-order/downtime
  transitions judge state inside the write transaction; future
  maintenance dates rejected; site close and chamber decommission
  blocked by linked equipment.
- Error-tracking webhook hardening: credential/fragment URLs and
  CRLF tokens refused, redirects not followed, payloads bounded and
  scrubbed of the configured token.
- Snapshot import refuses unknown sections and mismatched counts
  instead of silently dropping data.

## [0.4.0] - 2026-12-26

### Added

- Maintenance: equipment registry, preventive plans, work orders,
  sensor calibration tracking, downtime log and reports (migration 5).
- Optional redacted error-tracking webhook (disabled by default),
  tag-triggered release workflow with checksums, SECURITY.md.
- 175 deep tests across commands, planning, monitoring, billing, and
  interchange/observability boundaries.

### Changed

- Every source file is now at most 500 lines: quality, sites,
  transfer, snapshot import, counts, and billing split at real seams;
  shared invoice persistence removes duplicated generation logic.
  Duplication down to about 5.1%.

### Fixed

- Race-proofing: order picking/shipping transitions, invoice
  generation and payments, transfer dispatch/arrival, and quality
  verification now judge state inside the write transaction, so
  concurrent writers cannot double-apply or resurrect records.
- Corrupt database files produce a clean typed error; count-due task
  detail no longer renders "last counted None".

## [0.3.0] - 2026-12-26

### Added

- Multi-site registry with chamber assignment and inter-site transfers
  (in-transit accounting, partial/damaged/short arrivals).
- Quality/HACCP: checklist templates, scheduled inspections,
  nonconformances, and corrective actions with independent verification.
- Schema migrations 3 (quality) and 4 (sites).
- Tutorial with executable commands and seeded invariant tests.

### Changed

- Large modules split at real seams (orders, interchange, database
  migrations, backup/doctor, reports, inventory); shared CLI command
  helpers replace duplicated registration and rendering code.
- Duplication gate ceiling lowered to 6.1%.

### Fixed

- Concurrency: serialized write transactions and guarded updates for
  reservations, stock deltas, count completion, and credit application.
- Future-dated temperature readings beyond a 15-minute clock-skew
  allowance are rejected; alert rules require fresh evidence from
  active sensors; snapshot import enforces service guards; log
  redaction recurses through lists and covers more secret keys.
- Manual ship movements now end storage accrual consistently.

## [0.2.0] - 2026-12-26

### Added

- Temperature analytics: sensor health, compliance coverage, mean
  kinetic temperature, excursion analytics, escalations, alert rules.
- Operations planning: replenishment, slotting, dock scheduling, task
  lists, capacity forecast.
- Billing depth: credit notes, statements, dunning, price-change
  proration, recurring billing runs (schema migration 2).
- Interchange: JSON snapshots, order import, Code 39 labels, audit and
  stock-change feeds, fixed-width EDI export.
- Structured logging, health checks, Prometheus metrics, Dockerfile
  and compose file, operator guide, CLI reference, troubleshooting
  and data-model documentation with executable examples.
- Duplication gate, pinned dev lockfile, dependency audit in CI.

### Fixed

- Quarantined, dock, and inactive-chamber stock can no longer be
  allocated; lot status cannot be laundered back to available; expired
  lots cannot be picked; CSV import enforces service guards; CSV
  export neutralizes spreadsheet formulas; hostile inputs produce
  typed errors instead of crashes.

## [0.1.0] - 2026-12-26

First working release: a complete cold-storage operation in one CLI.

### Added

- Project foundation: packaging, typed errors, exact money in integer
  cents, UTC time handling, input validation, SQLite storage with
  numbered migrations, and an append-only audit log.
- Chambers, sensors, temperature readings, and excursion alerts with
  severity grading, acknowledgement, and resolution.
- Storage locations with capacity and occupancy, bulk rack creation,
  customers with credit limits, and products with temperature classes.
- Lots, stock positions, a signed movement ledger that reconciles with
  stock, and a pure FEFO allocation planner.
- Inbound receiving with putaway, over-receipt and expiry guards, and
  damaged-goods quarantine in sibling lots.
- Outbound orders with all-or-nothing FEFO confirmation, credit guard,
  picking (including partial and short picks), packing, and shipping.
- Cycle counts with variance application, damage handling, and expiry
  sweeps that never touch reserved units silently.
- Billing: rate cards, storage accrual reconstructed from the ledger,
  invoices with tax in basis points, payments, aging, and revenue.
- Reports (dashboard, occupancy, compliance, throughput, customer
  statements), CSV import/export with per-row errors, verified
  backup/restore, a doctor health check, and audit views.
- Every command supports `--json` and `--actor`; CI runs lint, strict
  type checking, and tests with coverage on Python 3.11-3.13.
