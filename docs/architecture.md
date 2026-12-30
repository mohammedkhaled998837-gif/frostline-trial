# Frostline architecture

Frostline is a layered command line application over a single SQLite
database. The layers are deliberately boring: each one can be read,
tested, and changed without surprises from the others.

## Layers

```
commands_*.py   argument parsing and terminal rendering only
      |
service modules one family per domain area (see module map)
      |
core            errors, money, timeutil, validation, audit, render
      |
db.py           SQLite connection and transactions
db_migrations   numbered schema migrations (append-only)
```

- **Command groups** (`commands_*.py`) parse arguments, call one
  service function, and render the result as a table or JSON. They
  contain no business rules. The entry point in `cli.py` discovers
  them by module name, so a new group needs no central registration.
  Shared registration and rendering helpers live in
  `command_common.py` (singular on purpose: a `commands_common`
  module would be discovered as a command group) and `render.py`.
- **Service modules** own the business rules: state transitions,
  capacity and availability checks, FEFO allocation, billing math.
  Each public function takes a database connection first, validates
  its inputs, runs writes in one transaction, records an audit entry,
  and returns plain dictionaries. Large families are split at real
  seams into sibling modules (`orders_allocation`, `sites_arrivals`,
  `quality_ncr`, …) with the original module kept as a facade that
  re-exports the public surface, so callers never chase internals.
  Source files are capped at 500 lines, enforced in CI by
  `scripts/check_file_sizes.py`. The migration registry
  (`db_migrations`) is the sole deliberate exception, since
  migration order is its whole content. Three files are currently
  over the cap and are recorded in the checker at their exact
  sizes until they are split: `holidays`, `interchange_snapshot`,
  and `interchange_import_yard_stays`. They are debt, not further
  exceptions: they may not grow, their recorded sizes only
  ratchet down, and no new file may join the list.
- **Core modules** hold the exactness guarantees: money in integer
  cents, temperatures in integer milli-degrees, timestamps in UTC,
  typed errors with stable exit codes.
- **Storage** is one SQLite file in WAL mode with foreign keys on.
  The schema evolves through numbered migrations recorded in
  `schema_migrations`; a database newer than the code is refused.

## Module map

| Area | Modules |
|---|---|
| Facility | `chambers` (+ `chambers_common/sensors/monitoring/excursions`), `locations`, `monitoring` (+ `monitoring_compliance/excursions/alerts`) |
| Sites | `sites` (+ `sites_common/reports/transfers/arrivals/transfer_common/schema`) |
| Catalog | `catalog`, `catalog_products` |
| Inventory | `inventory` facade over `inventory_lots/stock/reservations/queries/common` |
| Flow | `receiving` (+ `receiving_core/booking/putaway/reports`), `orders` (+ `orders_common/allocation/fulfilment/shipping/reports`), `counts` (+ `counts_common/damage/expiry/reports`) |
| Planning | `planning`, `planning_schedule`, `planning_capacity`, `forecast` (+ `forecast_backtest`) (read-only) |
| Money | `billing` (+ `billing_rates/invoices/invoice_store/reports`), `billing_extras` (+ `billing_extras_apply/statements/dunning/runs`) |
| Quality | `quality` facade over `quality_common/checklists/inspections/actions/ncr/reports/render/schema` |
| Maintenance | `maintenance`, `maintenance_work`, `maintenance_calibration`, `maintenance_downtime`, `maintenance_schema` |
| Service levels | `sla`, `sla_reports` (evaluation, breaches, portal bundle), `sla_schema` |
| Energy | `energy` (meters/readings/consumption), `energy_allocation` (tariffs/allocation/efficiency), `energy_schema` |
| Returns & pallets | `returns` (+ `returns_inspection/reports/schema`), `pallets` (+ `pallets_common/reports/schema`) |
| Tempering | `tempering` (+ `tempering_reports/hold/schema`), `tempering_billing` (+ `tempering_billing_schema`) — charge-once hook into billing previews and draft persistence |
| Workforce | `labour` (workers/shifts, exact pay), `labour_tasks`, `labour_reports`, `labour_schema` |
| Dock | `dock` (booking lifecycle), `dock_registry` (doors/carriers), `dock_reports`, `dock_schema` |
| Picking & recall | `waves` (+ `waves_common/picking/reports/schema`) composing order allocation, `recall` (+ `recall_recovery/reports/schema`) |
| Claims | `claims` (+ `claims_common/policies/lifecycle/reports/schema`) — spoilage policies, double-recovery guard |
| Commercial | `contracts` (+ `contracts_common/lifecycle/reports/schema`) — volume tiers into billing previews; `detention_billing` (+ `detention_billing_reports/schema`) and `shortfall_billing` (+ `shortfall_billing_reports/schema`) — charge-once hooks like tempering, shared release in `billing_charge_links`; `tax` (+ `tax_billing/reports/schema`) — per-kind rules, snapshotted invoice breakdown; `currency` (+ `currency_billing/reports/schema`) — exact rational FX, invoice base-equivalent snapshot |
| Yard | `yard` (+ `yard_registry/reports/schema`) — spots, vehicles, stays and moves, reefer temperature checks |
| Mapping | `mapping` (+ `mapping_calibration/reports/schema`) — mapping studies, placements, reading evidence, uniformity verdicts; calibration plans, certificates, drift |
| Purchasing | `purchasing` (+ `purchasing_suppliers/invoices/reports/schema`) — suppliers, purchase orders, receipt ledger, supplier invoices, three-way match, payables aging |
| Cross-dock | `crossdock` (+ `crossdock_dispatch/reports/schema`) — staging lanes with dwell SLA, flows composing ordinary lots and allocations, exceptions, throughput |
| Incidents | `incidents` (+ `incidents_common/capa/reports/schema`) — lifecycle, append-only timeline, CAPA actions, effectiveness-gated closure |
| Onboarding | `onboarding` (+ `onboarding_common/templates/documents/reports/schema`) — checklist templates snapshotted into cases, compliance documents, approval gate, derived block flag |
| Transport | `transport` (+ `transport_stops/common/reports/schema`) — delivery routes and stops, proof of delivery that never mutates fulfilment, exact-cent route costs |
| Scheduling | `scheduling` (+ `scheduling_common/roster/swaps/balances/requests/reports/schema`) — rota patterns and assignments, explicit roster entries, swaps, leave ledger and accrual, coverage |
| Assets | `assets` (+ `assets_depreciation/reports/schema`) — fixed-asset register, exact-cent depreciation engine, revaluations, disposals, journal export |
| Service desk | `servicedesk` (+ `servicedesk_common/reports/schema`) — customer tickets, SLA policies with snapshotted deadlines, append-only thread, CSAT |
| Budgets | `budgets` (+ `budgets_common/centres/actuals/reports/schema`) — cost centres, annual budgets with revision ledger, actuals import, variance and run-rate forecast |
| Training | `training` (+ `training_common/sessions/reports/schema`) — courses and required roles, sessions and enrolments, competency records and compliance matrix |
| Visitors | `visitors` (+ `visitors_common/companies/reports/schema`) — outside companies with insurance gate, pre-registration, badge check-in/out, overstay and compliance reports |
| Permits | `permits` (+ `permits_common/children/lifecycle/reports/schema`) — permits to work, hazard/control checklist, isolation gates, chamber conflict check, handback |
| Documents | `documents` (+ `documents_common/workflow/acknowledgements/reports/schema`) — controlled register, version ledger, retention policies, legal hold, worker acknowledgements |
| Risks | `risks` (+ `risks_common/treatment/reports/schema`) — 5×5 inherent/residual scoring, controls, treatment actions, heat map, overdue reviews |
| Count programme | `count_policies` (+ `count_policies_schedule/tasks/reports/schema`) — ABC velocity classes, due schedule, labour count tasks |
| Portal packs | `portal` (+ `portal_document/reports/schema`) — deterministic statement bundles, registry, verification; shares the `portal` group with the SLA bundle |
| Portal tokens | `portal_tokens` (+ `portal_tokens_common/reports/schema`) — hashed-at-rest customer access tokens, scopes, daily rate limits, append-only access log |
| Webhooks | `webhooks` (+ `webhooks_common/deliveries/schema`) — audit-prefix subscriptions, signed outbox deliveries, retry backoff, attempt log |
| Report subscriptions | `report_subscriptions` (+ `report_subscriptions_schedule/runs/common/schema`) — cadence scheduling, due list, tiling run ledger; sends nothing itself |
| API keys | `api_keys` (+ `api_keys_schema`) — hashed-at-rest integration keys, scope hierarchy, expiry, revocation, usage counter |
| Retention | `retention` (+ `retention_schema`) — allowlisted log-retention policies, preview, batched sweeps, sweep ledger; readings archive-counts only |
| Operators | `sessions` (+ `sessions_accounts/common/schema`) — operator accounts, PBKDF2 passwords, lockout, hashed session tokens, login audit |
| Feature flags | `flags` (+ `flags_evaluate/schema`) — master switch, deterministic percentage rollout, site/customer overrides, change history |
| Templates | `templates` (+ `templates_common/render/schema`) — versioned notification wording per channel, strict rendering, preview, archive |
| Jobs | `jobs` (+ `jobs_runs/schema`) — scheduled-jobs registry, due list, phase-keeping run ledger; executes nothing itself |
| Contacts | `contacts` (+ `contacts_common/schema`) — address book, ordered channels with a primary each, tags, literal search, archive |
| Views | `views` (+ `views_common/schema`) — saved named list filters per owner and entity, shared visibility, one default each; applies nothing itself |
| Units | `units` (+ `units_common/schema`) — exact rational unit factors per dimension, immutable definitions, retire/reactivate, standard seed |
| Holidays | `holidays` (+ `holidays_common/schema`) — global and per-site holiday calendar, yearly recurrence, business-day arithmetic |
| FX history | `fxhistory` (+ `fxhistory_common/schema`) — published reference rates per ordered pair and date, exact decimals, nearest-prior lookup; reprices nothing |
| Site hours | `sitehours` (+ `sitehours_schema`) — per-site IANA time zone and weekly opening windows, overnight shifts, open check with next flip; weekly pattern only |
| Holiday packs | `holidaypack` (+ `holidaypack_schema`) — named published holiday lists held apart from the calendar, apply with skip/conflict reporting; never overwrites |
| Blackouts | `blackout` (+ `blackout_schema`) — dock door blackout windows, half-open UTC spans, booked-appointment refusal or reporting, instant/window checks; booking refuses overlaps |
| Defrost | `defrost` (+ `defrost_schema`) — weekly chamber defrost runs in UTC, whole-cycle overlap judgement incl. midnight spill, next-run and defrosting checks; disabled runs park |
| Calibration reminders | `calibremind` (+ `calibremind_schema`) — one interval/warning rule per sensor type, sensor assignments, due list joining the register; disabled rules remind nobody |
| Chamber budgets | `chamberbudget` (+ `chamberbudget_schema`) — one monthly kWh ceiling per chamber, variance report against the chamber meters worst first; unmetered is never zero, disabled budgets park |
| Door maintenance | `doormaint` (+ `doormaint_common/schema`) — planned dock door maintenance windows, half-open UTC spans with contractor and work order, booked-appointment refusal or reporting; booking refuses overlaps, completing frees the door |
| Credit holds | `credithold` (+ `credithold_schema`) — one active credit hold per customer with reason and exact exposure, release keeps history; a register other work consults, it suspends nobody itself |
| Quarantine | `quarantine` (+ `quarantine_schema`) — one active quarantine hold per location with zone kind, reason, and review date, release keeps history; a register movement work consults, it moves no stock itself |
| Supplier holds | `supplierhold` (+ `supplierhold_schema`) — one active quality hold per supplier with category, severity, reason, and review date, release keeps history; a register purchasing work consults, it closes no supplier itself |
| Chamber holds | `chamberhold` (+ `chamberhold_schema`) — one active access hold per chamber with category, severity, reason, and review date, release keeps history; a register movement work consults, it changes no chamber status itself |
| Door holds | `doorhold` (+ `doorhold_schema`) — one active access hold per dock door with category, severity, reason, and review date, release keeps history; a register booking work consults, it changes no door status itself |
| Sensor holds | `sensorhold` (+ `sensorhold_schema`) — one active hold per sensor with category, severity, reason, and review date, release keeps history; a register reading work consults, it changes no sensor status itself |
| Customer holds | `customerhold` (+ `customerhold_schema`) — one active service hold per customer with category, severity, reason, and review date, release keeps history; a register serving work consults, it changes no customer status itself |
| Location holds | `locationhold` (+ `locationhold_schema`) — one active access hold per location with category, severity, reason, and review date, release keeps history; a register movement work consults, it changes no location status itself |
| Asset holds | `assethold` (+ `assethold_schema`) — one active service hold per asset with category, severity, reason, and review date, release keeps history; a register operating work consults, it changes no asset status itself |
| Vehicle holds | `vehiclehold` (+ `vehiclehold_schema`) — one active roadworthiness hold per vehicle with category, severity, reason, and review date, release keeps history; a register dispatch work consults, it changes no vehicle status itself |
| Pallet holds | `pallethold` (+ `pallethold_schema`) — one active pool hold per pallet type with category, severity, reason, and review date, release keeps history; a register issue and exchange work consults, it changes no pallet type status itself |
| Container holds | `containerhold` (+ `containerhold_schema`) — one active cargo hold per container with category, severity, reason, and review date, release keeps history; a register handling work consults, it changes no container status itself |
| Site holds | `sitehold` (+ `sitehold_schema`) — one active hold per site with category, severity, reason, and review date, release keeps history; a register operating work consults, it changes no site status itself |
| Hold core | `holds_spec` (register specifications), `holds_operations`/`holds_code_operations` (shared judgement and bound operations), `holds_service`, `holds_cli` — every register above binds this core instead of copying its shape |
| EDI | `edi` (+ `edi_parse/reports/schema`) — 940 staging with per-segment errors, apply to draft orders, 945 advice |
| Insight | `reports` (+ `reports_common/periods`), `transfer` (+ `transfer_rows/export`), `interchange` facade over `interchange_snapshot/import*`/`orders/labels/feed` (snapshot format v44, imports v1–v44; terminal-state guards in `interchange_import_guards`, upsert shapes in `interchange_import_upserts`), `backup` (+ `backup_doctor/domains/holds/ops`) |
| Operations | `observability`, `observability_metrics`, `observability_health` (+ `observability_health_holds` spec table for hold checks), `error_tracking`, `audit`, `audit_query`, `audit_reports`, `audit_export` (hash-chained trail export/verification) |
| Core | `errors`, `money`, `timeutil`, `validation`, `argsutil`, `render`, `command_common`, `cli` |
| Storage | `db`, `db_migrations` |

Schema DDL for later domains lives with its family
(`quality_schema`, `sites_schema`, `maintenance_schema`,
`sla_schema`, `energy_schema`, `indexes_schema`, `pallets_schema`,
`tempering_schema`, `returns_schema`, `labour_schema`,
`dock_schema`, `audit_indexes_schema`, `tempering_billing_schema`,
`claims_schema`, `waves_schema`, `recall_schema`,
`contracts_schema`, `detention_billing_schema`, `tax_schema`,
`count_policies_schema`, `portal_schema`, `edi_schema`,
`yard_schema`, `currency_schema`, `shortfall_billing_schema`,
`mapping_schema`, `purchasing_schema`, `crossdock_schema`,
`onboarding_schema`, `transport_schema`, `incidents_schema`,
`assets_schema`, `servicedesk_schema`, `scheduling_schema`,
`visitors_schema`, `training_schema`, `budgets_schema`,
`permits_schema`, `documents_schema`, `risks_schema`,
`portal_tokens_schema`, `billing_completeness_schema`,
`webhooks_schema`, `report_subscriptions_schema`,
`api_keys_schema`, `retention_schema`, `flags_schema`,
`sessions_schema`, `templates_schema`, `jobs_schema`,
`contacts_schema`, `views_schema`, `units_schema`,
`holidays_schema`, `fxhistory_schema`, `sitehours_schema`,
`holidaypack_schema`, `blackout_schema`, `defrost_schema`,
`calibremind_schema`, `chamberbudget_schema`, `doormaint_schema`,
`credithold_schema`, `quarantine_schema`,
`supplierhold_schema`, `chamberhold_schema`,
`doorhold_schema`, `sensorhold_schema`,
`customerhold_schema`, `locationhold_schema`,
`assethold_schema`, `vehiclehold_schema`,
`pallethold_schema`, `containerhold_schema`,
`sitehold_schema`) as a constant that `db_migrations` wires in as
a numbered migration;
the family module also provides an idempotent apply function and a
typed guard so commands against a pre-migration database fail with
a clear `DatabaseError` instead of a raw SQLite error.

## Data model

The schema groups into these areas (full detail in the
[data model](data-model.md)):

- **Facility**: `chambers` (temperature band, target, optional
  `site_id`), `sensors`, `readings`, `excursions`, and `locations`
  (pallet/shelf/bulk/quarantine/dock slots with unit capacity).
- **Sites**: `sites`, `site_transfers`, `site_transfer_lines` with
  planned/dispatched/received/damaged/short quantities per line.
- **Catalog**: `customers` and their `products` (SKU, temperature
  class, shelf life, weight).
- **Inventory**: `lots` (expiry-dated batches of a product), `stock`
  (quantity and reserved quantity per lot per location), and
  `movements` (the append-only ledger of every quantity change).
- **Flow**: `receipts`/`receipt_lines` inbound; `orders`/
  `order_lines`/`allocations` outbound; `counts`/`count_lines` for
  cycle counting; `damage_events` for damaged stock.
- **Quality**: `quality_checklists`/`quality_checklist_items`,
  `quality_inspections`/`quality_inspection_results`,
  `quality_nonconformances`, `quality_corrective_actions`.
- **Maintenance**: `maintenance_equipment`, `maintenance_plans`,
  `maintenance_work_orders`, `maintenance_calibrations`,
  `maintenance_downtime`.
- **Service levels**: `customer_service_levels` (one row per
  customer; lead hours, OTIF basis points, excursion tolerance
  minutes). Evaluation is computed, never stored.
- **Energy**: `energy_meters` (exactly one of chamber/site),
  `energy_meter_readings` (cumulative milli-kWh), `energy_tariffs`
  (flat cents per kWh, effective window).
- **Returns, pallets, tempering**: `return_authorizations`/
  `return_lines`, `pallet_types`/`pallet_movements` (balances always
  computed from the ledger), `tempering_jobs`/`tempering_job_lines`/
  `tempering_chamber_limits`, and `tempering_job_billing` (one
  active claim per job, partial unique index).
- **Workforce**: `labour_workers`, `labour_shifts` (rate snapshot,
  exact pay inputs), `labour_tasks`.
- **Dock**: `dock_doors`, `dock_carriers`, `dock_appointments`
  (holding windows never overlap on a door).
- **Picking, recall, claims**: `picking_waves`/`wave_orders` (one
  open wave per order, partial unique index), `recalls`/
  `recall_lots`/`recall_exposures`/`recall_recoveries` (frozen
  scope snapshot, append-only recovery ledger),
  `insurance_policies`/`insurance_claims`/`insurance_claim_lines`/
  `insurance_claim_evidence` (deductible snapshot, aggregate
  limit).
- **Commercial**: `customer_contracts`/`contract_tiers` (draft/
  active windows never overlap per customer),
  `dock_detention_assignments`/`dock_detention_billing` (one
  active claim per appointment), `tax_jurisdictions`/`tax_rules`/
  `customer_tax_profiles`/`invoice_tax_lines` (per-kind breakdown
  snapshotted at generation).
- **Count programme, packs, EDI**: `count_policies`/
  `count_schedule_items` (one active policy, one open item per
  policy and location), `portal_packs` (unique on customer +
  period + content hash), `edi_interchanges` (unique sender +
  control number)/`edi_staged_orders`/`edi_staged_lines`/
  `edi_segment_errors`/`edi_acknowledgements`.
- **Yard, currency, shortfall**: `yard_spots`/`yard_vehicles`/
  `yard_stays` (one parked vehicle per spot, one spot per
  vehicle, partial unique indexes)/`yard_moves`/
  `yard_temp_checks` (setpoint snapshot, CHECK-consistent
  excursion flag), `currencies` (exactly one base)/`fx_rates`
  (exact rational, active windows never overlap per ordered
  pair)/`rate_card_currencies`/`invoice_currencies` (base
  equivalent snapshotted at issue), `contract_shortfall_billing`
  (one active claim per contract and month).
- **Mapping, purchasing, cross-dock**: `mapping_studies`/
  `mapping_placements`/`mapping_readings` (evidence rows, unique
  per placement and instant), `sensor_calibration_plans`/
  `sensor_calibrations` (append-only certificates, derived
  result), `suppliers`/`purchase_orders`/`purchase_order_lines`/
  `purchase_receipts`/`purchase_receipt_lines` (append-only
  receipt ledger), `supplier_invoices`/`supplier_invoice_lines`/
  `supplier_payments` (state and balance derived),
  `crossdock_lanes` (dock location plus dwell SLA)/
  `crossdock_flows` (one open flow per receipt line)/
  `crossdock_flow_allocations`.
- **Incidents, onboarding, transport**: `incidents`/
  `incident_timeline` (append-only)/`incident_actions`
  (effectiveness-gated closure, CHECK-backstopped),
  `onboarding_templates`/`onboarding_template_items`/
  `onboarding_cases` (one live case per customer, partial
  unique index)/`onboarding_documents` (checklist snapshot),
  `transport_routes`/`transport_stops` (one open route per
  order)/`transport_temp_checks`.
- **Scheduling, assets, service desk**:
  `scheduling_patterns`/`scheduling_pattern_days` (immutable
  cycles)/`scheduling_assignments`/`scheduling_roster_entries`/
  `scheduling_swaps`/`scheduling_leave_requests`/
  `scheduling_leave_balances` (signed ledger, never a stored
  total)/`scheduling_coverage_requirements`, `fixed_assets`/
  `asset_revaluations` (derived figures recompute, disposal
  gain/loss frozen), `service_sla_policies` (one row per
  priority, seeded)/`service_tickets` (deadlines snapshotted)/
  `service_ticket_messages` (append-only thread).
- **Budgets, training, visitors**: `cost_centres`/`budgets`
  (one per year)/`budget_lines` (monthly exact cents)/
  `budget_actuals` (append-only, reference unique per year)/
  `budget_revisions` (append-only ledger),
  `training_courses`/`training_course_roles`/
  `training_sessions`/`training_enrolments`/
  `training_competencies` (history accumulates, latest in
  force), `visitor_companies` (approval and insurance gate)/
  `visits` (badge unique among checked-in, partial unique
  index).
- **Permits, documents, risks**: `permits`/`permit_hazards`/
  `permit_controls`/`permit_isolations`/`permit_events`
  (append-only timeline, expiry derived),
  `document_retention_policies` (one per category)/`documents`/
  `document_versions`/`document_acknowledgements`
  (disposition date derived, legal hold freezes it),
  `risks` (scores CHECK-tied to factors)/`risk_controls`/
  `risk_actions`/`risk_reviews` (append-only judgements).
- **Portal access**: `portal_tokens` (SHA-256 hash only, scopes,
  expiry, daily limit), `portal_access_log` (append-only, every
  attempt), `portal_token_usage` (granted count per token per UTC
  day).
- **Webhooks**: `webhook_subscriptions` (secret hash only,
  audit-action prefixes), `webhook_deliveries` (outbox, canonical
  payload, retry schedule), `webhook_delivery_attempts`
  (append-only).
- **Report subscriptions**: `report_subscriptions` (cadence,
  recipients, next due maintained on the row),
  `report_subscription_runs` (append-only ledger, periods tile
  with no gaps).
- **API keys and retention**: `api_keys` (SHA-256 hash only,
  scope hierarchy, usage counter), `retention_policies` (one per
  allowlisted log target), `retention_sweeps` (append-only sweep
  ledger).
- **Operators and flags**: `operators` (PBKDF2 password digest
  only, role, lockout counters), `operator_sessions` (SHA-256
  token hash only, expiry), `login_attempts` (append-only login
  audit, unknown names included), `feature_flags` (switch,
  rollout percent), `feature_flag_overrides` (per site/customer),
  `feature_flag_history` (append-only).
- **Templates and jobs**: `message_templates` (key/channel
  register, current-version pointer), `message_template_versions`
  (immutable wording with its placeholder list),
  `scheduled_jobs` (interval, command label, next due maintained
  on the row, run counters), `scheduled_job_runs` (append-only run
  ledger).
- **Contacts**: `contacts` (name unique within kind, organisation
  free text, archive instead of deletion), `contact_methods`
  (ordered email/phone channels, first of each primary, at least
  one always), `contact_tags` (canonical labels).
- **Views**: `saved_views` (owner/entity/name identity, canonical
  filter JSON, shared flag, at most one default per owner and
  entity).
- **Units and holidays**: `units_of_measure` (code identity,
  dimension, exact reduced rational factor to the base unit,
  retire instead of deletion), `holidays` (date/name/site
  identity, site NULL is global, yearly recurrence from the
  stored first occurrence).
- **FX history**: `fx_reference_rates` (ordered pair and date
  identity, exact decimal rate text with its source, nearest-
  prior lookup; evidence only, separate from the currency
  register's operational `fx_rates`).
- **Site hours**: `site_hours_profiles` (site code identity,
  IANA zone authoritative for checks, independent of the site
  register after creation), `site_opening_hours` (one half-open
  local window per weekday, overnight close belongs to the
  starting weekday).
- **Money and evidence**: `rate_cards`, `invoices`/`invoice_lines`
  (including `tempering`, `detention`, and `shortfall` lines
  claimed through their billing links), `payments`, `credit_notes`/
  `credit_note_lines`/`credit_applications`/`credit_refunds`/
  `credit_note_currencies` (base equivalent frozen at the source
  invoice's rate), `dunning_notices`, the append-only `audit_log`,
  and `settings`.

## Migrations

Migrations are append-only history in `db_migrations.py`: never
edit a released script. Append the DDL constant to `_DDL`; its
position is the migration number, and `MIGRATIONS` and
`SCHEMA_VERSION` are derived from the tuple. `db.connect` applies
pending migrations in order and refuses a database whose schema
is newer than the code.

| Version | Adds |
|---|---|
| 1 | Core schema: facility, catalog, inventory, flow, billing, audit, settings |
| 2 | Credit notes, applications, refunds, dunning notices |
| 3 | Quality checklists, inspections, results, nonconformances, corrective actions |
| 4 | Sites, `chambers.site_id`, inter-site transfers and lines |
| 5 | Maintenance equipment, plans, work orders, calibrations, downtime |
| 6 | Customer service levels |
| 7 | Energy meters, readings, tariffs |
| 8 | Query indexes (plan-pinned by performance tests) |
| 9 | Pallet types and the exchange movement ledger |
| 10 | Tempering chamber limits, jobs, and job lines |
| 11 | Return authorizations and return lines |
| 12 | Labour workers, shifts, and tasks |
| 13 | Dock doors, carriers, and appointments |
| 14 | Audit actor/action inspection indexes |
| 15 | Tempering billing links; `invoice_lines` rebuilt for the `tempering` kind |
| 16 | Insurance policies, claims, lines, and evidence |
| 17 | Picking waves and wave membership |
| 18 | Recalls, affected lots, exposures, and recoveries |
| 19 | Customer contracts and volume rate tiers |
| 20 | Detention assignments and billing links; `invoice_lines` rebuilt for the `detention` kind |
| 21 | Tax jurisdictions, rules, customer profiles, invoice tax lines |
| 22 | ABC cycle-count policies and schedule items |
| 23 | Customer statement pack registry |
| 24 | EDI interchanges, staged orders/lines, segment errors, acknowledgements |
| 25 | Yard spots, vehicles, stays, moves, reefer temperature checks |
| 26 | Currencies, FX rates, rate-card and invoice currency records |
| 27 | Contract shortfall billing links; `invoice_lines` rebuilt for the `shortfall` kind |
| 28 | Mapping studies, placements, readings, calibration plans and certificates |
| 29 | Suppliers, purchase orders, receipts, supplier invoices and payments |
| 30 | Cross-dock lanes, flows, and flow allocations |
| 31 | Onboarding templates, items, cases, and compliance documents |
| 32 | Transport routes, stops, and temperature checks |
| 33 | Incidents, timeline, and CAPA actions |
| 34 | Fixed assets and revaluations |
| 35 | Service-desk SLA policies, tickets, and messages |
| 36 | Scheduling patterns, assignments, roster, swaps, leave, coverage |
| 37 | Visitor companies and visits |
| 38 | Training courses, roles, sessions, enrolments, competencies |
| 39 | Cost centres, budgets, lines, actuals, revisions |
| 40 | Permits to work, hazards, controls, isolations, events |
| 41 | Document retention policies, register, versions, acknowledgements |
| 42 | Risks, controls, treatment actions, review history |
| 43 | Portal access tokens, access log, daily usage |
| 44 | Credit-note currency snapshots; `tax_rules` rebuilt for the `shortfall` kind |
| 45 | Webhook subscriptions, deliveries, delivery attempts |
| 46 | Report subscriptions, run ledger |
| 47 | API keys |
| 48 | Retention policies, sweep ledger |
| 49 | Feature flags, overrides, change history |
| 50 | Operator accounts, sessions, login attempts |
| 51 | Notification message templates, immutable versions |
| 52 | Scheduled jobs registry, run ledger |
| 53 | Address book contacts, channels, tags |
| 54 | Saved views (named list filters) |
| 55 | Units of measure (exact rational factors) |
| 56 | Holiday calendar (global and per-site) |
| 57 | FX reference-rate history (exact decimals, nearest prior) |
| 58 | Site hours profiles and opening windows |
| 59 | Holiday packs and entries |
| 60 | Dock door blackout windows |
| 61 | Chamber defrost schedules |
| 62 | Sensor calibration reminder rules and assignments |
| 63 | Chamber energy budgets |
| 64 | Dock door maintenance windows |
| 65 | Customer credit holds |
| 66 | Location quarantine holds |
| 67 | Supplier quality holds |
| 68 | Chamber access holds |
| 69 | Dock door access holds |
| 70 | Sensor holds |
| 71 | Customer holds |
| 72 | Location holds |
| 73 | Asset holds |
| 74 | Vehicle holds |
| 75 | Pallet holds |
| 76 | Container holds |
| 77 | Site holds |

## Transactions and concurrency

Every business operation runs inside `db.transaction`, which opens
with `BEGIN IMMEDIATE`: writers serialize at transaction entry
(subject to a 5-second `busy_timeout`, after which the loser gets a
typed `DatabaseError`), and nested blocks join the outer
transaction instead of committing it early.

Serialization alone is not enough, so service code follows one
rule: **state checks happen inside the transaction, on fresh
reads**. Pure input validation may run before it, but anything
that judges current state — order status before picking, invoice
overlap before generating, transfer status before dispatch,
identity before verifying a corrective action — is re-read after
`BEGIN IMMEDIATE`, and transitions claim their row with guarded
updates (`UPDATE … WHERE status = 'open'`) where two writers could
otherwise both succeed. Quantity changes use guarded relative
updates (`qty - reserved >= ?`) so reservations, stock deltas, and
credit applications cannot over-commit or lose an update. The
adversarial test suites (`tests/test_review_round*.py`) prove these
properties with two connections racing on a file database.

One caveat: the guarantee assumes top-level calls, as the CLI
makes. A caller already inside a deferred transaction joins it via
the nesting rule and does not get `BEGIN IMMEDIATE` semantics.

## Invariants

- `stock.reserved_units` never exceeds `stock.qty_units`; available
  stock is always `qty - reserved`.
- Picking allocates first-expired-first-out and never touches
  quarantined, damaged, expired, dock, or inactive-chamber stock.
- A location with `capacity_units > 0` never holds more than its
  capacity; zero means uncapacitated bulk space.
- Every quantity change has a `movements` row under the canonical
  sign convention (signed delta attributed to exactly one location;
  see the [data model](data-model.md#the-movement-ledger-convention)),
so on-hand
  can be reconciled from the ledger at any time — including stock
  in transit between sites.
- Every state change has an `audit_log` entry naming the actor.
- Invoice totals always equal the sum of their lines plus tax;
  payments and credit applications never exceed the invoice total;
  applied plus refunded credit never exceeds the note.
- A corrective action is never verified by the person who
  completed it, and an NCR never closes over an open action.
- Pallet warehouse stock never goes negative, and balances are
  computed from the movement ledger, never stored.
- A completed tempering job is charged at most once: one active
  billing link per job, claimed inside invoice generation, released
  only by void.
- A worker holds no overlapping shifts and at most one in-progress
  task; shift pay reproduces from its rate snapshot.
- Holding dock appointments never overlap on a door; detention
  derives from actual departure against the booked window.
- An order sits in at most one open picking wave, and a wave never
  bypasses FEFO confirmation or pick guards.
- Recall recovery never exceeds outstanding exposure, and closure
  requires containment plus full accounting or explicit write-off.
- A damage event is claimed at most once across live insurance
  claims, and approvals never exceed the net claim or the policy's
  remaining aggregate limit.
- Draft/active contract windows never overlap for one customer,
  and an active contract's terms are immutable.
- An appointment's detention is charged at most once, to the
  assigned or reference-derived payer, and never to a guess.
- Active tax rules never overlap for one jurisdiction and kind,
  and issued invoice tax reproduces from its snapshotted
  breakdown.
- Exactly one count policy is active, and a location carries at
  most one open schedule item per policy; generation is
  idempotent.
- A statement pack regenerates byte-identically over unchanged
  data and reuses its registered number.
- An EDI interchange (sender + control number) stages once, an
  order with segment errors never applies, and applied orders are
  drafts behind the normal confirmation guards.
- One parked vehicle per yard spot and one spot per vehicle;
  reefer-plug spots hold only reefer equipment, and a temperature
  check's excursion flag reproduces from its snapshotted setpoint
  and tolerance.
- Exactly one base currency; active FX windows never overlap for
  an ordered pair, conversion is exact rational arithmetic rounded
  half-up once, and an issued invoice's base equivalent never
  moves with later rates.
- A settled contract month's shortfall is charged at most once,
  only after its covered window fully elapses, and an unpriced
  fee is reported rather than invoiced to a guess.
- A mapping study completes only with coverage met at every
  placement; its verdict reproduces from the reading evidence,
  and a failed calibration certificate faults the sensor in the
  same transaction.
- Supplier invoice state and outstanding balance are derived
  from payments, never stored; payments never exceed the total,
  and rejected purchase receipts never fulfil an order.
- One open cross-dock flow per receipt line; staged units are
  ordinary lot stock at the lane, reserved units never divert,
  and a lane holding staged units cannot leave service.
- An incident closes only with a root cause, no open CAPA
  actions, at least one completed action, and a passed
  effectiveness check; a failed check returns it to
  investigating with the failure on the append-only timeline.
- One live onboarding case per customer; approval, reinstatement,
  and periodic review all re-run the same gate, and the derived
  block flag never mutates order flow.
- An order sits on at most one open transport route, the route
  clock never runs backwards, and proof of delivery never
  mutates order fulfilment.
- Roster generation is idempotent per assignment and date, a
  swap approval re-judges both entries in the write transaction,
  and a leave balance is always the sum of its signed ledger.
- Depreciation charges sum to the depreciable amount to the
  cent and land exactly on salvage; schedule, book value, and
  journal recompute from the same register and revaluation
  ledger, and disposal is terminal with gain/loss frozen.
- A ticket's SLA deadlines are snapshotted at creation and
  recomputed only on priority change; first response is the
  first public agent message, and CSAT is recorded once.
- An approved budget changes only through reasoned revisions,
  actuals post only against an approved unlocked year, and a
  referenced actual posts at most once per year.
- A session completes only with every enrolment marked (and
  assessed where required), and only passes mint competencies;
  the latest competency record per worker and course is the
  one in force.
- A visitor checks in only with induction acknowledged, an
  approved company, and — for contractors — insurance unexpired
  on the day; a badge is held by one checked-in visit at a
  time.
- A permit issues only with hazards named and every control
  confirmed, holds its chamber against overlapping live
  permits, and closes only with a handback and every applied
  isolation restored; issuer and acceptor differ.
- A document's disposition date derives from its obsolete
  date and the current category policy, and a legal hold
  blocks disposition regardless of dates; acknowledgements
  count only against the current approved version.
- A risk's effective score is its residual once assessed and
  its inherent before, acceptance needs a named accepter with
  no actions open, and accepted risks stay on the review
  cycle.
- A portal token exists in the database only as its hash;
  verification judges scope, expiry, customer status, and the
  daily limit inside the write transaction, and every attempt
  is logged whether granted or denied.
- A credit note's base equivalent freezes at the rate its
  source invoice froze, so a credit reverses the original
  charge in base terms whatever FX does later.
- A webhook secret exists in the database only as its hash;
  deliveries are signed over identical canonical bytes on every
  retry, dispatch never blocks the producing operation, and a
  paused subscription queues nothing new.
- Report run periods tile with no gaps or overlaps, and marking
  a run is race-safe: exactly one caller advances the schedule.
- An API key exists in the database only as its hash, its name
  is never recycled, and verification judges the scope hierarchy
  inside the write transaction.
- Retention can only ever delete from its fixed allowlist — the
  audit log and financial tables are unreachable — and sensor
  readings are counted for archive, never deleted.
- An operator password exists only as a PBKDF2 digest and a
  session token only as its hash; login never reveals whether a
  username exists, five failures lock the account, and disabling
  an operator or changing their password revokes every session.
- Flag evaluation is total and deterministic: customer override,
  site override, master switch, then hash bucket; an unknown flag
  is off, and raising the rollout percent only adds subjects.
- Template versions are immutable and rendering is strict in both
  directions: missing and extra variables are refused by name,
  rollback moves only the current-version pointer, and an archived
  template previews but never renders.
- A job run is ledgered once and advances the schedule by whole
  intervals past its finish, keeping the cadence phase; disabled
  periods are skipped, and Frostline never executes the command
  label itself.
- A contact always keeps at least one reachable channel, its name
  is unique within its kind and never freed by archiving, and
  search matches literally — wildcards are text, not patterns.
- A saved view's filter is validated and stored canonically, its
  name is unique within owner and entity, and an owner holds at
  most one default per entity; Frostline stores the filter and
  never applies it itself.
- A unit's factor is an exact reduced fraction to its dimension's
  base unit and never changes after creation; conversion is exact
  arithmetic with the rounding shown, codes are never recycled,
  and a base unit cannot be retired.
- A holiday applies globally or at one named site, recurring
  holidays repeat from their stored first occurrence, and
  business-day counting never double-counts a weekend holiday.
- A reference rate is one exact decimal per ordered pair per
  date, lookup is nearest-prior and never uses a future rate,
  and recording one reprices nothing — billing converts at the
  currency register's operational rates.
- A site's opening windows are local wall-clock in its profile
  zone, half-open, with an overnight close belonging to the
  starting weekday; the open check judges the weekly pattern
  only, never the holiday calendar.
- Enabled defrost runs on one chamber never overlap anywhere
  in the weekly cycle, midnight and Sunday-to-Monday spill
  included; a disabled run parks without blocking, and times
  are UTC because chambers carry no time zone.
- A calibration reminder rule's warning window never
  exceeds its interval, and the due list takes the
  earlier of rule due and the sensor's own recorded due
  date; recording a calibration never reads the rule.
- A chamber energy budget is one exact milli-kWh ceiling
  per chamber and month; variance sums only the chamber's
  own meters, an unmetered chamber reports no actual
  rather than zero, and a disabled budget parks off the
  report.
- Scheduled maintenance windows on one door never overlap,
  only scheduled windows block booking, and completing or
  cancelling frees the rest of the window while keeping
  its history; a window may overlap a blackout, and both
  block.
- At most one credit hold per customer is active; releasing
  keeps its history and frees the customer for a later
  hold, and a hold never suspends the customer or changes
  their credit limit itself.
- At most one quarantine hold per location is active;
  releasing keeps its history and frees the location for a
  later hold, and a hold never blocks the location row or
  moves stock out itself.
- At most one quality hold per supplier is active;
  releasing keeps its history and frees the supplier for a
  later hold, and a hold never closes the supplier or
  cancels open orders itself.
- At most one access hold per chamber is active;
  releasing keeps its history and frees the chamber for a
  later hold, and a hold never changes the chamber's
  status or moves stock out itself.
- At most one access hold per dock door is active;
  releasing keeps its history and frees the door for a
  later hold, and a hold never changes the door's status
  or cancels booked appointments itself.
- At most one hold per sensor is active; releasing
  keeps its history and frees the sensor for a later
  hold, and a hold never changes the sensor's status
  or resolves open excursions itself.
- At most one service hold per customer is active;
  releasing keeps its history and frees the customer
  for a later hold, and a hold never changes the
  customer's status or cancels open orders itself.
- At most one access hold per location is active;
  releasing keeps its history and frees the location
  for a later hold, and a hold never changes the
  location's status or moves stock out itself.
- At most one service hold per asset is active;
  releasing keeps its history and frees the asset
  for a later hold, and a hold never changes the
  asset's status or disposes of it itself.
- At most one roadworthiness hold per vehicle is
  active; releasing keeps its history and frees
  the vehicle for a later hold, and a hold never
  changes the vehicle's status or retires it
  itself.
- At most one pool hold per pallet type is
  active; releasing keeps its history and frees
  the pool for a later hold, and a hold never
  changes the type's status or retires it
  itself.
- At most one cargo hold per container is
  active; releasing keeps its history and frees
  the container for a later hold, and a hold
  never changes the container's status or
  retires it itself.
- At most one hold per site is active; releasing
  keeps its history and frees the site for a
  later hold, and a hold never changes the
  site's status or closes it itself.

## Failure behavior

Expected failures raise typed errors (`ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`,
`InsufficientStockError`, `CapacityError`, `DatabaseError`) which the
CLI prints as a single `error: ...` line with a stable exit code.
Because each operation is one transaction, a failed operation leaves
the database exactly as it was: no half-picked orders, no
half-posted invoices, no stock without a movement. A corrupt
database file is reported as a typed `DatabaseError` (exit 8), not
a traceback.

Observability is opt-in and failure-isolated: structured logging
(`--log-*` / `FROSTLINE_LOG_*`) redacts secret-looking values before
any handler sees them, and error tracking posts the same redacted
shape to an operator webhook (`FROSTLINE_ERROR_WEBHOOK_URL`) and/or
as a Sentry envelope to a project DSN (`FROSTLINE_SENTRY_DSN`,
hosted or self-hosted, standard library only — no SDK dependency);
none of it can change a command's output or exit code, and the
`health` verdict plus `metrics` exposition (table, JSON, or
Prometheus text) cover the pull side for supervisors.
