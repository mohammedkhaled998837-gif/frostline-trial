# Data model

Frostline stores one warehouse in one SQLite file. This page
describes the entities, how they relate, the invariants the code
defends, and the exactness rules that make the records usable as
evidence. For the code layout see [architecture](architecture.md);
for the commands that act on these entities see the
[CLI reference](cli-reference.md).

## Exactness rules

Three representations carry the whole system, and none of them is a
float:

- **Money is integer cents.** Prices, limits, invoice lines, tax,
  and payments are whole cents. Operators type `12.50`; the database
  stores `1250`. Tax rates are basis points (875 = 8.75%), so a rate
  is exact too. Rounding, where unavoidable (tax, proration), is
  half-up and documented at the function.
- **Temperature is integer milli-degrees Celsius.** A reading of
  −18.5 °C is stored as `-18500`, exactly as reported. Input with
  more than three decimal places is rejected rather than rounded:
  excursion evidence should say what the sensor said. Readings
  outside −80…+80 °C are rejected as implausible typos, wide enough
  never to hide a real failure.
- **Time is UTC.** Timestamps are ISO 8601 UTC strings
  (`2026-12-26T04:30:00Z`); calendar dates are `YYYY-MM-DD`. Naive
  local datetimes are rejected at the boundary, because a cold-chain
  log that mixes local times across a daylight-saving change is
  worse than useless. Empty string means "not set" for optional
  timestamps and dates.

Codes are the names operators shout across the warehouse, so they
are stored in one canonical upper case and looked up
case-insensitively: `fz-01` and `FZ-01` are the same chamber.

## Entities

### Facility

```
chambers 1───* sensors 1───* readings
    │              │
    │              └───* excursions *───1 chambers
    └───* locations
```

- **Chamber** — a temperature-controlled room: unique `code`, `kind`
  (`chiller`, `freezer`, `blast`, `ambient`), permitted band
  `temp_min_milli ≤ target_milli ≤ temp_max_milli` (enforced by a
  CHECK constraint), `status`
  (`active`/`maintenance`/`decommissioned`), and the operator's
  excursion grading policy (`severity_minor_limit_milli`,
  `severity_major_limit_milli`, `severity_sustained_minutes` — all
  three stated together, or all NULL when grading was never stated;
  the CLI requires them at creation, imports may omit them).
- **Sensor** — mounted in one chamber, unique `code`, calibration
  timestamps, `status` (`active`/`faulty`/`retired`). Only active
  sensors may report.
- **Reading** — one sensor, one timestamp, one milli-degree value, a
  `source` (`manual`/`import`/`probe`). Readings are evidence and
  are never edited; a correction is a new reading.
- **Excursion** — an out-of-band episode for one sensor in one
  chamber: `started_at`, `ended_at` (empty while ongoing),
  `peak_milli`, `direction` (`above`/`below`), `severity`
  (`minor`/`major`/`critical` graded by the chamber's stated
  thresholds, or `ungraded` when the chamber has none), and the
  acknowledgement/resolution trail. Lifecycle `open` →
  `acknowledged` → `resolved`, strictly ordered; returning to range
  only stamps `ended_at`. A stored severity never changes when the
  chamber's thresholds are later stated or changed.
- **Location** — a slot in a chamber: unique `code`, address parts
  (aisle/rack/level/position), `kind`
  (`pallet`/`shelf`/`bulk`/`quarantine`/`dock`), `capacity_units`
  (0 = uncapacitated), `status`
  (`active`/`blocked`/`decommissioned`). Code, chamber, and kind are
  immutable identity.

### Catalog

```
customers 1───* products 1───* lots
```

- **Customer** — unique `code`, contact fields, `billing_terms_days`,
  `credit_limit_cents` (0 = not configured, guard disabled),
  `status` (`active`/`suspended`/`closed`; closed is terminal).
- **Product** — belongs to one customer; `sku` is unique *per
  customer*, not globally, because two customers may both store a
  `PEAS-1KG`. Carries `unit`, `temp_class`
  (`frozen`/`chilled`/`ambient`), `allowed_chamber_kinds` (the
  chamber kinds the operator stated for this product, stored
  comma-separated; NULL means never stated), `shelf_life_days`,
  `weight_grams`, and `status` (`active`/`discontinued`).
- Placement follows the stated `allowed_chamber_kinds`, not the
  temperature class: putaway into a chamber of any other kind is
  refused, and an unstated product is refused naming the choice.
  The class table (`frozen` → freezer/blast, `chilled` → chiller,
  `ambient` → ambient or chiller) survives only as Frostline's
  labelled starting suggestion for that choice. Capacity planning
  likewise assigns inbound only to stated kinds and lists unstated
  or unplaceable inbound under `excluded_inbound`. Dock and
  quarantine locations are exempt.

### Inventory

```
lots 1───* stock *───1 locations
lots 1───* movements (from/to locations, either may be NULL)
```

- **Lot** — a batch of one product: `lot_code` unique per product,
  `expiry_date` (may be empty for undated goods), `received_at`,
  `status`
  (`available`/`quarantine`/`damaged`/`expired`/`depleted`). A lot
  is expired when its date is strictly before today. Damaged goods
  from receiving live in a sibling lot `<lot_code>-DMG` so the good
  lot is never quarantined by association.
- **Stock** — the position of one lot at one location:
  `qty_units` and `reserved_units`, unique per (lot, location).
  Available is always `qty − reserved`. Zero-quantity rows are kept
  so positions stay reconcilable with the ledger.
- **Movement** — the append-only ledger of every quantity change:
  `kind`, lot, from/to locations, signed `qty_units` (never zero),
  `reference`, `actor`, `note`, `created_at`. See the convention
  below.

### Flow

```
customers 1───* receipts 1───* receipt_lines *───1 products
customers 1───* orders   1───* order_lines   1───* allocations
locations 1───* counts   1───* count_lines
lots/locations 1───* damage_events
```

- **Receipt / receipt line** — an expected delivery and its expected
  lots: `expected_qty`, `received_qty`, `damaged_qty`, and the last
  putaway location (full placement history is in movements).
  Lifecycle `expected` → `arrived` → `receiving` → `completed`, or
  `cancelled` before any unit lands.
- **Order / order line / allocation** — an outbound order
  (`draft` → `confirmed` → `picking` → `packed` → `shipped` →
  `delivered`, or `cancelled`), its lines (ordered/picked/shipped
  quantities; duplicate SKUs merge into one line), and the FEFO
  reservations against specific lots and locations
  (`reserved`/`picked`/`released`/`shipped`). Partial picks split an
  allocation row so the remainder stays reserved.
- **Count / count line** — a cycle count of one location with
  expected quantities snapshotted at start, counted quantities
  recorded blind, and variances applied on completion. One open
  count per location.
- **Damage event** — damaged units of a lot at a location, a reason,
  a `disposition` (`quarantine`/`dispose`/`return`), and
  `open`/`resolved` status. Quarantine is a place; lot status is a
  summary that becomes `quarantine` only when all of the lot's stock
  sits in quarantine locations.

### Returns, pallets, and tempering

```
customers 1───* return_authorizations 1───* return_lines *───1 products
pallet_types 1───* pallet_movements *───0..1 customers
chambers 1───0..1 tempering_chamber_limits
chambers/customers 1───* tempering_jobs 1───* tempering_job_lines *───1 lots
```

- **Return authorization / return line** — an RMA (`RMA-YYYY-NNNN`)
  against one customer, optionally linked to a shipped order, with
  one line per product (`UNIQUE(return_id, product_id)`): authorized,
  received, restocked, quarantined, and disposed quantities, plus
  the declared unit value captured at authorization (order lines
  carry no goods price) and a restocking fee in basis points.
  Lifecycle `authorized` → `received` → `inspected` → `closed`, or
  `cancelled` before any receiving. Received units sit in a
  dedicated quarantine lot `<RMA number>-L<line id>`; restocked
  units move to a sibling `-RST` lot with a future expiry date.
  The suggested credit (restocked value less fee, half-up) is
  computed, never stored as money owed; the issued billing credit
  note number is recorded once, after checking it belongs to the
  same customer.
- **Pallet type / pallet movement** — a pool type (unique `code`,
  deposit in cents, exchangeable or one-way, `active`/`retired`)
  and the append-only movement ledger (`received_in`,
  `shipped_out`, `returned`, `damaged`, `lost`, `repaired`), each
  movement optionally naming a customer and a document reference
  (`receipt`/`order`/`transfer`/`manual` plus code, stored as data
  without a foreign key). Warehouse stock, customer balances,
  repair pool, and deposit liability are always computed from the
  ledger; no balance is ever stored as a counter.
- **Tempering job / job line / chamber limit** — a `blast_freeze`
  or `temper` job (`JOB-YYYY-NNNN`) for one customer in one
  chamber: target core temperature in milli-degrees, tolerance
  band, planned minutes, scheduled window, rate in cents per
  unit-hour, and the exact computed charge. Lines commit units of
  specific lots at scheduling. Lifecycle `scheduled` → `running`
  → `completed`/`failed`, or `scheduled` → `cancelled`. A failed
  job sets `quality_hold` on every line and quarantines each lot
  whole when the inventory transition allows it. The per-chamber
  concurrent-job limit is reference data keyed by chamber (default
  one); the chambers table itself is unaltered.
- **Tempering job billing link** — `tempering_job_billing` ties a
  completed job to the invoice that claimed its charge: job,
  invoice, claimed charge in cents, billed at/by, and release
  stamps. A partial unique index allows at most one *active*
  (unreleased) link per job, so charge-once is a database fact, not
  application hope. Voiding an invoice makes its jobs billable
  again; the next claim (or an explicit release) stamps the stale
  link released with a reason, preserving the history. Zero-charge
  and failed jobs are never linked.

### Workforce and dock

```
labour_workers 1───* labour_shifts
labour_workers 1───* labour_tasks *───0..1 labour_shifts
dock_doors 1───* dock_appointments *───1 dock_carriers
sites 1───* dock_doors            (site optional)
```

- **Worker / shift / task** — a worker (unique `code`, role, hourly
  rate in cents, `active`/`suspended`/`left` with `left` terminal);
  a shift snapshots the rate at creation and stores break, standard
  minutes, and overtime basis points, so pay — paid minutes beyond
  the standard threshold at the multiplier, rounded once half-up —
  is reproducible forever. Shifts never overlap per worker and are
  immutable once created. A task (`TASK-YYYY-NNNN`; kind
  `receive`/`pick`/`count`/`inspect`/`temper`/`other`, priority,
  planned and actual minutes, optional document reference stored as
  data, optional time window) moves `open` → `assigned` →
  `in_progress` → `done`, or `cancelled` from open/assigned; at most
  one in-progress task per worker.
- **Door / carrier / appointment** — a door (unique `code`, kind
  `inbound`/`outbound`/`both`, optional site, `active`/
  `maintenance`/`retired`) and a carrier (unique `code`, contacts,
  `active`/`suspended`/`closed`). An appointment
  (`APT-YYYY-NNNN`) books one door for one carrier over a UTC
  window for `receive` or `ship`, with an optional receipt/order
  reference as data and a detention rate in cents per minute stored
  at booking. Lifecycle `booked` → `checked_in` → `loading` →
  `completed`, or `cancelled`/`no_show` from `booked`; holding
  statuses never overlap on a door (adjacency allowed). Arrival,
  loading, and departure stamps are actuals; variance and detention
  (minutes past window end × stored rate) are derived, never
  edited. Detention is recorded on the appointment and invoiced
  through billing (see Contracts, detention billing, and tax).

### Picking, recall, and claims

```
picking_waves 1───* wave_orders *───1 orders
products 1───* recalls 1───* recall_lots *───1 lots
recalls 1───* recall_exposures *───1 customers
recalls 1───* recall_recoveries
insurance_policies 1───* insurance_claims 1───* insurance_claim_lines
insurance_claims 1───* insurance_claim_evidence
```

- **Wave / member** — a wave (`WAVE-YYYY-NNNN`, optional zone and
  chamber planning tags, `planned`/`released`/`picking`/
  `completed`/`cancelled`) groups orders through member rows.
  Members join while draft or confirmed; a partial unique index
  allows an order in at most one open wave, and removed or done
  memberships remain as history. The wave owns no stock:
  reservation and picking live on the orders' allocations, member
  and wave status derive from order rows, and release outcomes
  (reserved, already reserved, failed with reason) are recorded
  per member. Migration 17.
- **Recall / lot / exposure / recovery** — a recall
  (`REC-YYYY-NNNN`, reason, severity, `open`/`contained`/`closed`/
  `cancelled`) scopes one product by lot codes, expiry range, or
  received window. Opening snapshots affected lots (on-hand and
  shipped units, lot status at the time) and customer exposure
  from shipped allocations; the snapshot never rewrites. Recovery
  rows are an append-only ledger (`returned`/`destroyed`/
  `written_off`) capped at outstanding exposure in the service and
  by CHECK. Closure requires containment and full accounting, or
  an explicit write-off of the remainder. Migration 18.
- **Policy / claim / line / evidence** — a policy (unique `code`,
  insurer, coverage kind, deductible and aggregate limit in cents,
  validity window, `active`/`cancelled` with expiry computed) and
  claims (`CLM-YYYY-NNNN`) whose cause matches the coverage and
  whose incident window falls inside validity. The deductible is
  snapshotted at filing; net claimed is
  `max(0, min(claimed, limit) − deductible)`, approvals held by
  other claims consume the aggregate limit, and payouts accumulate
  against the approved amount. Lines link damage events and lots
  at an exact declared unit value, capped at the event's recorded
  units; a damage event on a non-denied claim cannot join another.
  Evidence cites excursions, nonconformances, or other references
  as data. Migration 16.

### Contracts, detention billing, and tax

```
customers 1───* customer_contracts 1───* contract_tiers
dock_appointments 1───0..1 dock_detention_assignments *───1 customers
dock_appointments 1───* dock_detention_billing *───1 invoices
tax_jurisdictions 1───* tax_rules
customers 1───0..1 customer_tax_profiles *───1 tax_jurisdictions
invoices 1───* invoice_tax_lines
```

- **Contract / tier** — a contract (`CTR-YYYY-NNNN`, customer,
  validity window, `draft`/`active`/`expired`/`cancelled`,
  committed minimum units per month, shortfall fee basis points,
  SLA reference as data, renewal lineage) and volume tiers
  (unit-day threshold, unique per contract, nullable rate fields —
  null keeps the rate-card price). Draft/active windows per
  customer never overlap; terms change only while draft. Billing
  previews apply the highest reached tier of an active contract
  covering the whole period. Migration 19.
- **Detention assignment / billing link** — an operator assignment
  names the customer who pays one appointment's detention,
  overriding the reference-derived payer; unassigned detention is
  reported, never billed. The billing link claims an appointment
  for one invoice (one active claim, partial unique index, same
  discipline as tempering): void releases, explicit release
  cleans up, and the claim re-derives minutes, amount, and payer
  under the write lock. Migration 20, which also rebuilds
  `invoice_lines` for the `detention` kind.
- **Jurisdiction / rule / profile / tax line** — a jurisdiction
  (unique `code`, `active`/`retired`), rate rules per charge kind
  or `all` (basis points, validity window, open-ended allowed,
  active windows for one jurisdiction+kind never overlap), one
  tax profile per customer (jurisdiction, optional exemption with
  certificate reference and expiry stored together), and the
  per-kind tax breakdown snapshotted onto each invoice at
  generation, recording the rate and its source (rule, exemption,
  or rate-card fallback). Migration 21.

### Count policies, statement packs, and EDI

```
count_policies 1───* count_schedule_items *───1 locations
customers 1───* portal_packs
edi_interchanges 1───* edi_staged_orders 1───* edi_staged_lines
edi_interchanges 1───* edi_segment_errors
edi_acknowledgements (one row per generated 945)
```

- **Count policy / schedule item** — a policy (unique `code`,
  `draft`/`active`/`retired`, velocity window, A/B thresholds in
  gross movement units, per-class count frequency in days,
  variance tolerance in basis points, planned count minutes) and
  its schedule items (location, class at generation, due date,
  `scheduled`/`task_created`/`completed`/`cancelled`, the count
  and labour task that closed it). Exactly one policy is active;
  a partial unique index allows one open item per policy and
  location. Velocity excludes `count` movements. Migration 22.
- **Portal pack** — the registry row for one exported statement
  pack: `PACK-YYYY-NNNN` number, customer, period, content
  SHA-256, directory, and the closing/net-owed balances snapshot.
  Unique on customer + period + content hash, so regeneration
  over unchanged data reuses the row and only changed contents
  register a new pack. The bundle files themselves live on disk,
  not in the database. Migration 23.
- **EDI interchange / staged order / line / segment error /
  acknowledgement** — one staged 940 file (sender, control
  number, unique as a pair; `staged`/`partial`/`applied`/
  `rejected`), its staged orders (reference, customer code as
  sent, requested ship date, carrier, note, applied order link)
  and lines (quantity, unit of measure as sent, SKU), the
  per-segment error report (segment index, tag, raw text,
  message), and one row per generated 945 advice with its
  outbound control number, never reused. Staged rows keep exactly
  what the file asked for, including references that never
  resolved. Migration 24.

### Yard, currency, and shortfall billing

```
sites 1───* yard_spots 1───* yard_stays *───1 yard_vehicles
dock_carriers 1───* yard_vehicles
dock_appointments 1───* yard_stays
yard_stays 1───* yard_moves
yard_stays 1───* yard_temp_checks
currencies 1───* fx_rates (from and to)
rate_cards 1───0..1 rate_card_currencies *───1 currencies
invoices 1───0..1 invoice_currencies *───1 currencies
customer_contracts 1───* contract_shortfall_billing *───1 invoices
```

- **Yard spot / vehicle / stay / move / temp check** — a spot
  (unique `code`, optional site, `trailer`/`container`/
  `reefer_plug`, `active`/`maintenance`/`retired`), a vehicle
  (unique plate, `trailer`/`container`/`reefer_trailer`/
  `reefer_container`, optional carrier, reefer setpoint and
  tolerance in exact milli-degrees — setpoint required for
  reefers, forbidden for dry kinds, enforced by CHECK), a stay
  (vehicle, spot, optional dock appointment, `parked`/`departed`,
  check-in/out stamps; partial unique indexes allow one parked
  vehicle per spot and one spot per vehicle), the append-only
  move ledger (`check_in`/`move`/`check_out`), and temperature
  checks snapshotting setpoint and tolerance, with deviation and
  excursion flag CHECK-consistent. Migration 25.
- **Currency / FX rate / assignments** — a currency (unique
  three-letter code, minor units 0–4, `active`/`retired`, exactly
  one base by partial unique index; the base is always active),
  FX rates as exact rationals (numerator/denominator converting
  major units, validity window, open-ended allowed, source note;
  active windows for one ordered pair never overlap), one
  currency assignment per rate card (absent means base pricing),
  and one currency record per invoice: the invoice currency from
  generation, and the base equivalent with its rate snapshotted
  inside the issue transaction. Migration 26.
- **Shortfall billing link** — one row per claim of a settled
  contract month (contract, `YYYY-MM` month, invoice, shortfall
  unit-days, storage rate, fee basis points, charge cents,
  billed/released stamps; one active claim per contract and
  month by partial unique index, same discipline as tempering
  and detention). Void releases, explicit release cleans up, and
  the claim re-derives the fee under the write lock. Migration
  27, which also rebuilds `invoice_lines` for the `shortfall`
  kind.

### Mapping, purchasing, and cross-dock

```
chambers 1───* mapping_studies 1───* mapping_placements 1───* mapping_readings
sensors 1───0..1 sensor_calibration_plans
sensors 1───* sensor_calibrations
suppliers 1───* purchase_orders 1───* purchase_order_lines
purchase_orders 1───* purchase_receipts 1───* purchase_receipt_lines
suppliers 1───* supplier_invoices 1───* supplier_invoice_lines
supplier_invoices 1───* supplier_payments
locations(dock) 1───0..1 crossdock_lanes
receipt_lines 1───* crossdock_flows 1───* crossdock_flow_allocations *───1 allocations
```

- **Mapping study / placement / reading** — a study
  (`MAP-YYYY-NNNN`, chamber, protocol, window, spread tolerance
  and minimum readings per placement, `draft`/`running`/
  `completed`/`cancelled`, verdict stamped at completion),
  placements (label unique per study, optional registered sensor
  of the same chamber and/or temporary logger code, zone/level/
  height), and readings as imported evidence rows — exact
  milli-degrees, `(placement, recorded_at)` unique, whole-batch
  validation before any row lands. Pass means coverage met,
  every placement mean inside the chamber band, and mean spread
  within tolerance. Migration 28.
- **Calibration plan / certificate** — one plan per sensor
  (interval days, error tolerance, provider, active flag) and an
  append-only certificate ledger (unique reference per sensor,
  signed as-found/as-left errors in milli-degrees, result derived
  `pass`/`adjusted`/`fail` and CHECK-enforced, due date from plan
  or override interval). Recording refreshes the sensor's
  calibration dates in the same transaction; a fail marks an
  active sensor faulty. Migration 28.
- **Supplier / purchase order / receipt** — a supplier (unique
  code, payment terms in days, `active`/`closed`), purchase
  orders (`PO-YYYY-NNNN`, `draft`/`approved`/
  `partially_received`/`received`/`cancelled`; lines are
  consumable item codes as data, quantity and exact unit cents,
  line numbers never reused) and an append-only receipt ledger
  whose lines update received/rejected counters on the order
  line in the same transaction. Over-receipt is variance, not
  refusal; rejected units never fulfil. Migration 29.
- **Supplier invoice / payment** — the supplier's own invoice
  number, unique per supplier, against one purchase order,
  line-by-line with line `0` for unmatched charges (freight,
  fees); due date defaults to issue plus supplier terms.
  Payments accumulate to at most the invoice total; state
  (`open`/`partially_paid`/`paid`/`void`) and outstanding balance
  are derived, never stored. Migration 29.
- **Cross-dock lane / flow** — a lane is a `dock` location plus
  a dwell SLA in minutes and its own lifecycle
  (`active`/`maintenance`/`retired`, retired terminal, out of
  service refused while holding staged units); a flow
  (`XD-YYYY-NNNN`) flags one receipt line — one open flow per
  line by partial unique index — with an optional target order
  of the same customer, staged/damaged/dispatched/diverted
  counters, and exception state. Staged units are ordinary lot
  stock at the lane location; flow allocations link to ordinary
  allocation rows. Migration 30.

### Incidents, onboarding, and transport

```
sites/chambers 1───* incidents 1───* incident_timeline
incidents 1───* incident_actions
onboarding_templates 1───* onboarding_template_items
customers 1───* onboarding_cases 1───* onboarding_documents
transport_routes 1───* transport_stops *───1 orders
transport_routes 1───* transport_temp_checks
```

- **Incident / timeline / action** — an incident
  (`INC-YYYY-NNNN`, category `temperature`/`equipment`/`safety`/
  `quality`/`security`, severity, optional site and chamber —
  site derived from the chamber, a mismatched pair refused —
  containment, root cause, and excursion/claim/work-order
  references as plain text), `open`/`investigating`/
  `awaiting_verification`/`closed`/`cancelled`. The timeline is
  append-only, automatic entries beside operator notes, notes
  accepted after closure but never before `occurred_at`. CAPA
  actions (`corrective`/`preventive`, owner and due date
  required) run `open` → `in_progress` → `completed`/
  `cancelled`. Closure is gated in the service and backstopped
  by CHECKs: closed implies a passed effectiveness check,
  cancelled implies a reason. Migration 33.
- **Onboarding template / case / document** — a template is an
  immutable checklist (`active`/`retired`; items with kind
  `licence`/`insurance`/`food_safety`/`tax_id`/`other`,
  required flag, expiry flag, review interval 30–1825 days).
  Opening a case (`ONB-YYYY-NNNN`) snapshots items into
  document rows; one live (non-rejected) case per customer by
  partial unique index. Documents run `pending` → `received` →
  `verified`, plus `rejected`/`waived` with reasons; a renewal
  returns a document to `received` until re-verified. Approval
  needs a risk rating and every required document verified or
  waived and unexpired; `next_review_at` is the earlier of the
  review interval and the first required expiry. The compliance
  block flag is derived at read time with named reasons; order
  flow never reads it. Migration 31.
- **Transport route / stop / temperature check** — a route
  (`RTE-YYYY-NNNN`, date, vehicle plate as text, driver,
  optional temperature band in exact milli-degrees, exact-cent
  fuel/tolls/driver costs, `planned`/`in_progress`/`completed`/
  `cancelled`); stops link one order each by sequence, expected
  quantity snapshotted from the order lines at add time, one
  open route per order enforced in the write transaction.
  Proof of delivery (received quantity, signature, named
  exception `short`/`damaged`/`refused`/`late`/`other`) never
  mutates order fulfilment. Manual temperature checks judge
  excursion against the route band. Migration 32.

### Scheduling, assets, and service desk

```
labour_workers 1───* scheduling_assignments *───1 scheduling_patterns
scheduling_patterns 1───* scheduling_pattern_days
labour_workers 1───* scheduling_roster_entries
scheduling_roster_entries 1───* scheduling_swaps
labour_workers 1───* scheduling_leave_requests
labour_workers 1───* scheduling_leave_balances (signed ledger)
sites 1───* fixed_assets 1───* asset_revaluations
customers 1───* service_tickets 1───* service_ticket_messages
service_sla_policies (one row per priority)
```

- **Rota pattern / assignment / roster entry** — a pattern is an
  immutable cycle (1–56 days) of work days (start minute,
  duration, break, role) and rest days, `active`/`retired`.
  An assignment anchors a worker to a pattern from a date (day 0
  of the cycle, optional end); overlapping active assignments
  for one worker are refused in the write transaction, and
  ending one leaves published entries standing. Roster entries
  are explicit (`scheduled`/`leave`/`cancelled`, UTC start/end,
  night shifts end next day, work date is the start date),
  generated idempotently per assignment and date or added
  ad-hoc; generation skips and counts rest/already-generated
  days, names overlaps as conflicts, and creates approved-leave
  days as `leave` entries linked to the request. Scheduling
  never writes `labour_shifts`. Migration 36.
- **Swap / leave / balance ledger** — a swap (`SWP-YYYY-NNNN`)
  exchanges two entries; approval re-judges both sides in the
  write transaction (still scheduled, workers active, no overlap
  created, neither in their own approved leave), and a duplicate
  pending pair is refused either direction. Leave
  (`LVE-YYYY-NNNN`, kind `annual`/`sick`/`unpaid`/`other`, whole
  minutes over a date range, operator-stated) records its
  conflicting roster entries while pending; approval debits the
  ledger and marks scheduled entries in range as `leave`,
  cancelling approved leave reverses both. Balances are a
  signed ledger per worker and kind (accrual/usage/adjustment/
  reversal), never a stored total; a policy sets minutes per
  month, a cap (0 = uncapped), and whether approval enforces
  the balance (annual enforced by default). Accrual is
  idempotent per worker, kind, and period by partial unique
  index, cap truncation reported, departed workers skipped.
  Coverage requirements are per weekday, start minute, and role
  (empty = any), set-replaces; the report counts only
  `scheduled` entries. Migration 36.
- **Fixed asset / revaluation** — code unique estate-wide,
  category, optional site (closed sites refused),
  `equipment_code` as plain text naming the maintenance record,
  acquisition date, exact-cent cost and salvage (salvage below
  cost), useful life 1–600 months, method `straight_line` or
  `declining_balance` (rate in basis points, default
  double-declining). Monthly periods, acquisition month is the
  first charge month, disposal month carries no charge;
  straight-line cumulative half-up rounding lands exactly on
  salvage, declining-balance floors at salvage with a final
  plug. Revaluations are ledger rows (previous book, new book,
  delta CHECK-enforced, reason, optional remaining-life reset),
  effective at the start of their month, one per asset per
  month. Disposal is terminal (`sale`/`scrap`/`write_off`);
  gain/loss against proceeds is frozen on the row and
  CHECK-backed. Nothing else derived is stored — schedule,
  book value, and journal recompute from the asset row plus the
  revaluation ledger. Migration 34.
- **SLA policy / ticket / message** — one policy row per
  priority (seeded urgent 30/240, high 120/480, normal
  480/1440, low 1440/4320 response/resolution minutes; resolution
  at least response). A ticket (`TKT-YYYY-NNNN`, customer,
  category, priority, channel, requester) snapshots its
  deadlines at creation and recomputes them from opening on
  priority change, so policy edits never rewrite promises in
  flight; elapsed minutes only, no business-hour calendar.
  Statuses `open`/`in_progress`/`waiting`/`resolved`/`closed`;
  naming an assignee at creation starts the ticket; reopen
  clears resolution/closure stamps and increments a counter.
  Messages are an append-only thread (`public` agent/customer,
  `internal` agent-only, `system` lifecycle); the first public
  agent message stamps first response, a customer reply on a
  resolved ticket auto-reopens it, and closed tickets refuse
  messages. CSAT 1–5 is once-only, after resolution only.
  Migration 35.

### Budgets, training, and visitors

```
sites 1───* cost_centres 1───* budget_lines *───1 budgets (one per year)
cost_centres 1───* budget_actuals *───1 budgets
budgets 1───* budget_revisions (append-only ledger)
training_courses 1───* training_course_roles
training_courses 1───* training_sessions 1───* training_enrolments *───1 labour_workers
labour_workers 1───* training_competencies *───1 training_courses
visitor_companies 1───* visits *───1 sites
```

- **Cost centre / budget / line** — a centre has a unique
  code, kind (`operations`/`warehouse`/`transport`/
  `maintenance`/`admin`/`sales`/`other`), optional site
  (closed sites refused), manager, and `active`/`closed`
  status; closed centres refuse new lines and actuals. One
  budget per calendar year (2000–2100), `draft` → `approved`
  → `locked` (terminal); approval requires at least one line
  and stamps actor and time. Lines are monthly exact cents
  per centre and category (categories are operator codes,
  upper-cased, not a fixed list); an annual spread puts
  remainder cents on the earliest months and sums back
  exactly. Draft edits are free; approved changes require a
  reason and append to the revision ledger (old/new amounts,
  actor, ordered revision number), and approval and locking
  are ledgered too. Migration 39.
- **Budget actual / revision** — actuals are append-only
  signed postings (credits negative, zero refused) against
  approved, unlocked budgets only; a non-empty reference is
  unique per year by partial unique index, so manual
  double-posting conflicts and import re-runs skip known
  references. Import validates every row before posting
  (atomic, row-numbered errors). Variance and forecast share
  one summed-rows query over the union of planned and actual
  keys, so unbudgeted spend is its own row with
  `variance_bp = None`; forecast is run-rate (year-to-date
  scaled to twelve months, half-up once). Migration 39.
- **Course / session / enrolment** — a course has a unique
  code, category (`safety`/`equipment`/`food_safety`/
  `quality`/`compliance`/`other`), validity months (0 never
  expires), duration, and whether assessment is required;
  required roles live in their own table, stored lower-case
  and matched case-insensitively, and a course with no roles
  is optional. Retirement is refused with sessions scheduled
  and removes the course from the compliance matrix. A
  session (`TRN-YYYY-NNNN`) has trainer, location, and strict
  capacity; enrolment is for active workers, duplicates
  conflict, and re-enrolling after unenrolling revives the
  same row. Attendance is `attended`/`absent` with optional
  pass/fail and score; completion refuses unmarked
  enrolments or attendees without a result where assessment
  is required, and mints competencies for passes only (all
  attendees on attendance-only courses). Migration 38.
- **Competency** — history accumulates per worker and course;
  a renewal is a new record and the latest is in force, with
  expiry at achievement plus validity months clamped to month
  end, or explicit for external certificates. Status is
  derived (`current`/`expiring_soon` within 30 days/
  `expired`, with days left). The compliance matrix joins
  active workers to courses required for their role; hours
  count attended minutes in completed sessions only.
  Migration 38.
- **Visitor company / visit** — a company has a unique code,
  kind (`contractor`/`supplier`/`other`), status
  `pending` → `approved` ⇄ `suspended`, insurance expiry and
  policy reference, and contact details; approve/suspend are
  idempotent and renewal updates expiry and reference. A
  visit (`VIS-YYYY-NNNN`) names visitor, optional company
  and site, host, purpose, expected window (departure
  defaults to arrival +12h), escort flag, and vehicle plate;
  lifecycle `expected` → `checked_in` → `checked_out`, plus
  `cancelled`/`no_show`. The check-in gate runs in the write
  transaction: induction acknowledged, company approved,
  contractors insured and unexpired on the check-in date
  (expiry day passes), recorded-but-expired insurance blocks
  any kind; badge unique among checked-in visits by partial
  unique index, one on-site visit per person and company.
  Walk-in registers and checks in in one transaction.
  Migration 37.

### Permits, documents, and risks

```
sites 1───* permits *───1 chambers
permits 1───* permit_hazards / permit_controls / permit_isolations
permits 1───* permit_events (append-only timeline)
document_retention_policies (one per category)
sites 1───* documents 1───* document_versions
documents 1───* document_acknowledgements *───1 labour_workers
sites/chambers 1───* risks
risks 1───* risk_controls / risk_actions / risk_reviews
```

- **Permit** — `PTW-YYYY-NNNN`, type (`hot_work`/
  `confined_space`/`electrical`/`working_at_height`/
  `cold_room_entry`/`other`), optional site and chamber (the
  chamber's site is derived, disagreement conflicts,
  decommissioned chamber and closed site refused), work
  description, issuer and acceptor (must differ), validity
  window capped at fourteen days. Lifecycle `draft` →
  `issued` → `active` ⇄ `suspended` → `closed`, `cancelled`
  from draft/issued; expiry is derived against the clock,
  never a stored status. Hazards (risk `low`/`medium`/`high`)
  and controls are draft-only; isolation points (method
  `lockout`/`tagout`/`valve_closed`/`blanked`/`other`, lock
  reference) can be added draft/issued and applied
  draft/issued/suspended. Issue requires at least one hazard,
  one control, every control confirmed, and passes the
  chamber conflict check (half-open windows, live statuses
  only, drafts hold nothing, site-only permits never
  conflict). Accept requires the named acceptor inside the
  window with every isolation applied; restore is refused
  while active; close requires a handback note and every
  applied isolation restored. Every transition appends to
  the event timeline. Migration 40.
- **Document / retention policy** — one policy per category
  (years 1–100, disposition action `destroy`/`archive`/
  `review`). A document (`DOC-YYYY-NNNN`) has title, category
  code, owner, optional site (closed sites refused), review
  period in months (1–120, default 12), and status `draft` →
  `in_review` → `approved` → `obsolete`; edits only in
  draft/in-review. Approval stamps effective and next-review
  dates (clamped to month end). Versions accumulate in a
  ledger (number, change summary, author); adding one to an
  approved document returns it to draft and clears the
  approval stamp. The disposition due date is derived
  (obsolete date plus current policy years, 29 February
  clamped to the 28th), so tightening a policy re-judges the
  register; a category with no policy is never disposable.
  Legal hold (reason required, audited) freezes disposition
  regardless of dates; final disposition records date,
  method (`destroy`/`archive`), and executor, and repeating
  it conflicts. Acknowledgements are per active worker per
  version of an approved document, idempotent to require,
  conflicting to repeat; compliance is exact basis points
  with outstanding workers named. Migration 41.
- **Risk** — `RSK-YYYY-NNNN`, category (`temperature`/
  `equipment`/`safety`/`quality`/`security`/`operational`/
  `compliance`/`environmental`/`financial`/`people`),
  optional site/chamber links (site derived, disagreement
  conflicts), owner, identified date (never future), review
  interval 1–1825 days (default 90), first review due one
  interval after identification even before assessment.
  Inherent likelihood × impact (1–5 each); residual is NULL
  until assessed, scores CHECK-tied to their factors. Bands
  low 1–4, medium 5–9, high 10–14, extreme 15–25; effective
  score is residual once assessed, inherent before. Assess
  is the first residual judgement, review re-judges; each
  appends a review history row and reschedules the next
  review, with backdating before identification or the
  previous review refused. Controls (kind `preventive`/
  `detective`/`corrective`, effectiveness `effective`/
  `partial`/`ineffective`/`untested`, status `active`/
  `planned`/`retired`; cannot start retired, retire
  idempotent) and treatment actions (owner, due date,
  optional target factor pair) hang off the risk. Workflow
  `identified` → `assessed` → `treating` (at least one open
  action) → `monitoring` (actions settled, at least one
  completed) → `closed`; `accepted` needs a named accepter,
  a note, and no open actions, and stays on the review
  cycle; reopen returns closed/accepted to treating with
  stamps cleared. Migration 42.

### Portal tokens and billing completeness

```
customers 1───* portal_tokens 1───* portal_access_log
portal_tokens 1───* portal_token_usage   (one row per UTC day)
credit_notes 1───0..1 credit_note_currencies
```

- **Portal token** — per-customer access credential for whatever
  serves statement packs and SLA bundles. Only the SHA-256 hash
  is stored (unique), with a short non-secret prefix; the token
  itself is shown once at creation. Scopes are a non-empty subset
  of `statements`/`invoices`/`sla`, stored sorted; status
  `active`/`revoked` (revoke idempotent, first stamp stands),
  optional admin-chosen expiry, and a per-UTC-day granted-request
  limit stated by the issuing admin for that customer (required;
  no built-in cap).
  Verification judges inside the write transaction — unknown,
  revoked, expired, closed-customer, wrong-scope, and
  rate-limited presentations are denied with a reason, never an
  exception — and every attempt appends to `portal_access_log`
  (unknown tokens log with no token or customer). Granted
  requests increment `portal_token_usage` for the day and stamp
  `last_used_at`; denied ones spend nothing. Migration 43.
- **Credit-note currency snapshot** — at issue, a credit note
  against a currency-snapshotted invoice freezes the invoice's
  currency, base currency, exact FX numerator/denominator, and
  base-equivalent cents, converting at the rate the invoice
  itself froze. An unsnapshotted invoice prices at the rate
  covering the credit's issue date, and no covering rate refuses
  the issue. Notes with no currency record have no row and keep
  their legacy shape. The same migration admits `shortfall` as a
  tax rule kind, rebuilding `tax_rules` so existing databases
  accept it. Migration 44.

### Webhooks

```
webhook_subscriptions 1───* webhook_deliveries 1───* webhook_delivery_attempts
```

- **Webhook subscription** — a named outbound endpoint hearing
  audit-action prefixes (`invoice` hears `invoice.issued`; `*`
  hears all, at most 20 prefixes). Status `active`/`paused`;
  pausing skips new events rather than holding them. Only the
  SHA-256 hash of the signing secret is stored, with a short
  fingerprint; the secret itself is shown once at creation and
  rotation. Signing is HMAC-SHA256 over the canonical JSON body,
  keyed by that digest — hashing protects the secret from reuse
  elsewhere, not against signature forgery from a leaked
  database, which is inherent to symmetric signing.
- **Delivery / attempt** — one outbox row per matching active
  subscription per event, payload stored as canonical JSON so
  retries send identical bytes. Status `pending`/`delivered`/
  `failed`; a non-2xx answer retries after 1m, 5m, 15m, 1h, and
  6h, failing after 6 attempts until requeued with a fresh
  budget. Attempts are append-only with status code or error per
  try. Dispatch runs outside transactions and records each
  outcome in its own, so a dead receiver never blocks the
  operation that produced the event. Migration 45.

### Report subscriptions

```
report_subscriptions 1───* report_subscription_runs
```

- **Report subscription** — a named recurring report
  (`dashboard`/`occupancy`/`compliance`/`throughput`/`statement`/
  `valuation`) on a `daily`/`weekly`/`monthly` cadence at a UTC
  send time, in `json` or `csv`, to 1-20 recipients. Weekly rows
  carry a weekday, monthly rows a day of month clamped to
  month-end, daily rows neither. Status `active`/`paused`, with
  the next due moment maintained on the row.
- **Run** — the append-only ledger of completed runs: the exact
  period covered, format and recipients snapshotted per run, who
  marked it and when. Periods tile with no gaps or overlaps — a
  late mark stretches back to where the previous run stopped —
  and paused periods are skipped, not caught up. Frostline
  schedules and ledgers only; producing and sending stay with
  operator tooling, so no transport credentials live here.
  Migration 46.

### API keys and retention

```
api_keys
retention_policies 1───* retention_sweeps
```

- **API key** — an operator-issued integration credential with a
  unique, never-recycled name. Only the SHA-256 hash is stored,
  with a short non-secret prefix; the key itself is shown once at
  creation. Scopes are a subset of `read`/`write`/`admin` stored
  in canonical hierarchy order, and verification judges the
  hierarchy (`admin` ⊃ `write` ⊃ `read`), expiry, and revocation
  inside the write transaction. Status `active`/`revoked`, with a
  usage counter and last-used stamp that never rewinds. No
  owner or customer binding, no rate limit, no access log —
  deliberately lighter than portal tokens. Migration 47.
- **Retention policy** — one per sweepable target from a fixed
  allowlist (`portal_access_log`, `webhook_delivery_attempts`,
  `readings`), enforced in the service and by CHECK, so the
  audit log and financial tables cannot be added by
  configuration. `retain_days` 1-36500, status `active`/`paused`;
  updating the horizon keeps the status.
- **Sweep** — the append-only ledger of retention runs: target,
  cutoff, horizon, rows deleted, batches, who swept and when. A
  row exactly `retain_days` old is kept; webhook attempts go
  only under terminal deliveries; `readings` are archive-counts
  only and are never deleted, so they never ledger a sweep.
  Migration 48.

### Operators and feature flags

```
operators 1───* operator_sessions
operators 1───* login_attempts   (operator_id NULL = unknown name)
feature_flags 1───* feature_flag_overrides
feature_flags 1───* feature_flag_history
```

- **Operator** — a named human account: username (3-64 characters,
  stored lower-case, unique, never recycled), display name, role
  (`admin` ⊃ `operator` ⊃ `viewer`), status `active`/`disabled`.
  The password exists only as a PBKDF2-HMAC-SHA256 digest string
  (600,000 iterations, per-account salt); listings never select
  it. Failed-attempt count and lockout stamp live on the row.
  Passwords of at least 10 characters and a lockout after five
  consecutive failures for fifteen minutes are site security policy
  (no standard sets them; not adjustable at runtime); attempts
  during the lock neither extend it nor count.
- **Session** — a bearer token (`fls_` plus 32 random bytes) shown
  once at login; only its SHA-256 hash and a short prefix are
  stored. Status `active`/`revoked`, expiry from the lifetime the
  operator stated at login (`--valid-hours`, required, maximum 720
  hours under site security policy; no default), last-seen stamp
  that never rewinds. Verification
  judges the operator's current status and role, so disabling an
  account or changing its password — both of which revoke all
  live sessions — takes effect immediately.
- **Login attempt** — the append-only login audit: username as
  presented, outcome, denial reason (`unknown_user`,
  `bad_password`, `disabled`, `locked`), and stamp, including
  attempts against usernames that do not exist. Account lifecycle
  and lockouts are also audited in the main trail as `operator.*`.
  Migration 50.
- **Feature flag** — a canonical lower-case key (unique, at most
  80 characters), description, master `enabled` switch, and
  `rollout_percent` 0-100; created off at 0% by default.
  Evaluation precedence: customer override, site override, master
  switch, then the subject's deterministic hash bucket (0-99)
  below the percent — stable across processes, and raising the
  percent only adds subjects. An unknown flag evaluates off with
  reason `unknown_flag`, never an error.
- **Flag override** — one per flag, subject type (`site`/
  `customer`), and subject code, forcing on or off regardless of
  switch and rollout. The subject must exist when set; the code
  is stored as text, not a foreign key.
- **Flag history** — append-only: every creation, update, and
  override change with actor, stamp, and from/to detail, written
  in the same transaction as the change. No flag deletion;
  disable is the path. Migration 49.

### Notification templates and scheduled jobs

```
message_templates 1───* message_template_versions
scheduled_jobs 1───* scheduled_job_runs
```

- **Message template** — the register row for one outbound
  message on one channel: canonical lower-case key (unique per
  channel case-insensitively, at most 80 characters), channel
  (`email`/`sms`/`webhook`), description, status
  (`active`/`archived`), and a `current_version` pointer. The same
  key usually exists once per channel it is sent on, with wording
  fitted to that channel.
- **Template version** — immutable wording: subject, body, the
  placeholder names parsed from both (a JSON list in order of
  first appearance), note, actor, and stamp. Placeholders are
  `{name}` with a lower-case name; `{{`/`}}` are literal braces,
  and anything outside that grammar is refused when saved. Email
  requires a subject, SMS forbids one and caps the body at 1,600
  characters, and a webhook subject is optional. Revising appends
  a version and moves the pointer; rollback moves only the
  pointer, and the next revision numbers past every version ever
  saved, so version numbers are never reused. Identical wording
  saves no version, and a description-only change updates the
  register alone. Archived templates refuse revise, rollback, and
  render but may be previewed. Rendering is strict in both
  directions — missing and extra variables are both refused —
  while preview fills missing values with `<name>` markers.
  Frostline renders only; sending stays with operator tooling.
  Migration 51.
- **Scheduled job** — a named piece of recurring operator work:
  whitespace-collapsed name (unique case-insensitively, never
  recycled), a `command_label` naming what the operator script
  runs, description, `interval_minutes` 1-525600, enabled flag,
  and the next due moment maintained on the row. Frostline never
  executes the label; an external scheduler polls the due list,
  runs the work, and marks the outcome. The first run is one
  interval after creation unless staged explicitly. Counters on
  the row — last run and status, total runs and failures, and the
  consecutive-failure streak a success resets — summarise the
  ledger at a glance. Disabling skips runs: re-enabling after the
  moment passed recomputes the next run one interval out.
  Changing the interval rephases from the last run (or the
  judgement moment if never run); label and description changes
  keep the phase.
- **Job run** — the append-only ledger of marked runs: status
  (`success`/`failure`), start, finish, duration (at most seven
  days), manual flag, note, and actor. Start, finish, and duration
  are judged as a set — any two determine the third, all three
  must agree — and a window starting before the job existed or
  before the previous run finished is refused. Marking advances
  the next due moment by whole intervals to the first scheduled
  moment strictly after the finish, keeping the cadence phase, so
  one late catch-up run settles every missed interval. A run
  before its moment is refused unless explicitly manual, which
  resets the cadence from its finish; two pollers racing the same
  due job cannot both ledger it. Migration 52.

### Address book contacts

```
contacts 1───* contact_methods
contacts 1───* contact_tags
```

- **Contact** — a person worth reaching: name (whitespace
  collapsed, unique case-insensitively within its kind), kind
  (`customer`/`supplier`/`carrier`/`other`), organisation as free
  text, notes, and status (`active`/`archived`). The same name
  under another kind is a different contact. There is no foreign
  key to the customer or supplier registers — a contact is a
  person, not a billing account — and archiving never frees the
  name, so creating over an archived contact conflicts with a
  reactivate hint. Archived contacts refuse edits until
  reactivated; archive and reactivate are idempotent. Migration
  53.
- **Contact method** — one ordered channel: type (`email` or
  `phone`), canonical value, and position, with the first of each
  type presented as primary. At least one channel exists at
  creation and after every update — editing the last one away is
  refused, swapping email for phone in one update works — at most
  ten per type, deduplicated in order, and a shared switchboard
  or inbox may sit on several contacts. Phones store as an
  optional `+` plus 7-15 digits, so formatting variants are one
  number; emails are lower-cased and comma-joined pairs refused.
  Updates replace the method and tag lists wholesale, rename or
  move kind with the clash check inside the transaction, and
  report the changed fields; a no-op writes no audit entry.
- **Contact tag** — a canonical lower-case label (`night-shift`),
  at most twenty per contact, stored sorted. Search is a literal
  substring match (wildcards escaped) across name, organisation,
  notes, channel values, and tags, with archived contacts
  excluded unless asked for.

### Saved views

```
saved_views (owner, entity, name) unique case-insensitively
saved_views (owner, entity) at most one is_default
```

- **Saved view** — a named list filter: owner (the actor unless
  named otherwise), entity from a fixed allowlist (`assets`,
  `chambers`, `claims`, `contacts`, `customers`, `documents`,
  `invoices`, `locations`, `lots`, `orders`, `pallets`,
  `returns`, `suppliers`), name (whitespace collapsed, unique
  case-insensitively within owner and entity, so two operators
  may each keep an "Expiring soon" lots view), the filter, a
  shared flag, and a default flag. A shared view is visible to
  everyone; mutations address a view by owner, so only its owner
  edits it. At most one default per owner and entity, enforced
  by a partial unique index plus clearing the previous default
  inside the same transaction; deleting the default leaves none.
  Views are convenience, not evidence, so they delete outright;
  every create, update, default change, and deletion is audited.
  Migration 54.
- **Filter** — one JSON object of scalar or scalar-list values,
  validated before storage: identifier-shaped keys (at most 32),
  text values of at most 500 characters, lists of at most 50
  values, no nested objects, no non-finite numbers, no duplicate
  keys, and the canonical stored form (sorted keys, compact
  separators) fits in 4000 characters, so equivalent spellings
  compare equal for no-op detection. An empty filter is a
  legitimate view. Frostline stores and returns the filter;
  applying it to a list stays with the caller. A corrupt stored
  filter fails closed on presentation rather than presenting
  leniently.

### Units of measure and holidays

```
units_of_measure (code) unique case-insensitively, stored as typed
holidays (date, name, site) unique case-insensitively; site NULL = global
```

- **Unit of measure** — a code (`kg`, `lb`, `case24`), a display
  name, a dimension (`mass`, `volume`, `count`), and an exact
  rational factor: numerator and denominator, stored reduced,
  giving the unit's size in the dimension's base unit (`kg`,
  `L`, `ea`). One pound is 45359237/100000000, never a rounded
  decimal or a float, and conversion is exact fraction
  arithmetic presented rounded half-up beside the unrounded
  fraction. Code, dimension, and factor are immutable after
  creation — redefining a unit would rewrite every conversion
  already made with it — so only name and description update.
  Units retire and reactivate instead of deleting, codes are
  never recycled, a retired unit refuses new conversions, and a
  dimension's base unit cannot be retired. Seeding installs
  fifteen standard metric/imperial units idempotently; a code
  already registered with a different definition aborts the
  whole seed. A corrupt stored row (unreduced factor, unknown
  dimension, redefined base) fails closed on presentation.
  Migration 55.
- **Holiday** — a stored date, a name (whitespace collapsed,
  unique case-insensitively within date and site), an optional
  site code stored as text with no foreign key (the named site
  must exist in the register at write time, so a typo cannot
  create an invisible holiday), a recurring flag, and a note.
  No site means global, applying at every site; a site's
  calendar is the global entries plus its own. A recurring
  holiday's stored date is its first occurrence and it repeats
  yearly on the same month and day, with 29 February observed
  on 28 February in non-leap years. Business days are days
  outside the stated weekend pattern (named Saturday/Sunday
  assumption when unstated, echoed in results) that are not
  holidays for the site; counting
  separates weekend days from weekday holidays so a weekend
  holiday never double-counts, and adding business days never
  counts the start date. Holidays delete outright — a calendar
  entry is a plan, not evidence — and every create, update,
  and deletion is audited. Migration 56.

### FX reference-rate history

```
fx_reference_rates (base_currency, quote_currency, rate_date) unique
```

- **Reference rate** — one published figure for one ordered
  currency pair on one date: the base and quote ISO codes (three
  letters, always different), the rate date, the rate itself, its
  source, and a note. The rate reads base-to-quote — `EUR/USD
  1.0850` means one euro bought 1.0850 dollars — and is stored as
  canonical exact decimal text, never a float, so the history says
  exactly what the source published. One rate per pair per date
  keeps nearest-prior lookup deterministic; the source is
  provenance for that day's figure, not part of the identity, and
  a correction replaces rate, source, and note together, audited
  with the old and new values. The inverse pair is a separate
  series. Lookup returns the most recent rate published on or
  before a date, with its age, and never a future rate; an
  optional age bound refuses a stale figure typed. Conversion
  multiplies exactly and presents the result rounded half-up
  beside the unrounded product. This is evidence and reporting
  input only: the operational rates billing converts at live in
  the currency register (`fx_rates` windows), and recording a
  reference rate reprices nothing. A corrupt stored row
  (non-canonical codes, date, or rate text, reversed stamps)
  fails closed on presentation. Migration 57.

### Site hours and time zones

```
site_hours_profiles (site_code unique, IANA timezone)
site_opening_hours (site_code, weekday) unique
```

- **Hours profile** — a site code pinned to an IANA time zone,
  with a note. The zone defaults from the site register at
  creation and is independent afterwards: the profile zone is
  authoritative for opening-hours checks, and neither record
  silently moves the other. When the register is present a
  profile needs a site that exists.
- **Opening window** — one per weekday (0 = Monday … 6 =
  Sunday) the site trades, as local wall-clock `HH:MM` times
  read half-open: open at the opening minute, closed again at
  the closing minute. A close earlier than the open runs
  overnight into the next local day and belongs to the weekday
  it starts on; `24:00` is a close only, `00:00`–`24:00` is a
  full day, and equal open and close is refused as empty. A
  weekday with no row is closed. Checking an instant converts
  it into the site zone (daylight-saving included), judges
  today's window plus yesterday's overnight spill, and reports
  when the answer next flips. The weekly pattern only: holiday
  closures live in the holiday calendar, and neither record
  reads the other. Stored rows are re-judged fail-closed
  (canonical code, zone, note, times, stamps) before
  presentation or mutation. Migration 58.

### Holiday packs

```
holiday_packs (code unique)
holiday_pack_entries (pack_code, date, name) unique
```

- **Holiday pack** — a named published list (code identity,
  name, description, source provenance) held apart from the
  calendar: defining, editing, or deleting a pack changes no
  calendar, and applied holidays live on after deletion.
- **Pack entry** — a dated holiday name with a recurring flag
  and note, judged by the holiday calendar's own cleaners and
  occurrence-collision rules, so an entry the calendar would
  refuse cannot sit in a pack. Applying a pack copies entries
  through the calendar in one transaction: identical existing
  entries skip (re-apply is safe), clashes are reported and
  never overwrite, an empty pack refuses, and a named site
  must exist when the register is present. No bulk text import
  and no un-apply. Stored rows are re-judged fail-closed
  before presentation or mutation. Migration 59.

### Dock door blackouts

```
dock_door_blackouts (door_code, starts_at, ends_at) active unique
```

- **Blackout window** — a UTC span when a door must not be
  booked, with a required reason. Half-open (the end instant
  is free), at most 366 days, and active windows on one door
  may touch but never overlap. When the door register is
  present the door must exist and a retired door takes no
  new windows. Recording over appointments still holding the
  door is refused unless explicitly allowed, in which case
  they are reported and left untouched; moving a window is
  re-judged the same way, rewording the reason is not.
  Cancelling keeps the row for history and frees the slot;
  there is no delete and no recurring blackout. Booking an
  appointment consults blackouts and is refused when it
  overlaps an active window. Stored rows
  are re-judged fail-closed before presentation or mutation.
  Migration 60.

### Chamber defrost schedules

```
chamber_defrost_schedules (chamber_code, weekday, starts_at) unique
```

- **Defrost schedule** — one weekly run for one chamber:
  weekday (0 = Monday … 6 = Sunday), a UTC `HH:MM` start,
  a duration of 1–720 minutes, a note, and an enabled flag.
  Times are UTC only; chambers carry no time zone. Enabled
  runs on one chamber may touch but never overlap anywhere
  in the weekly cycle, including spill past midnight and
  Sunday into Monday; a run belongs to the weekday it
  starts on. Disabled schedules never run and never block,
  and enabling one into an overlap is refused. When the
  chamber register is present the chamber must exist, and a
  decommissioned chamber takes no new, re-enabled, or
  timing-changed runs, while rewording, disabling, and
  deleting its recorded pattern still work. Deleting
  removes the row outright; disabling parks it. No per-date
  exceptions and no automatic excursion suppression during
  a window. Stored rows are re-judged fail-closed before
  presentation or mutation. Migration 61.

### Sensor calibration reminders

```
calibration_reminder_rules (sensor_type) unique
calibration_reminder_assignments (sensor_code) unique
```

- **Reminder rule** — one per sensor type: an interval of
  1–3650 days between calibrations, a warning window of
  0–365 days (default 30) that never exceeds the interval
  (re-judged on update, so shrinking an interval under
  its stored warning window refuses), a note, and an
  enabled flag. A disabled rule reminds nobody. Deleting
  a rule with assigned sensors is refused with the count.
- **Assignment** — which type one sensor code is; sensors
  carry no type column of their own. Assigning requires
  the rule to exist and, when the sensor register is
  present, the sensor to be real; reassigning moves the
  sensor, same-type assign is a no-op, unassign deletes
  outright. Codes are canonical text with no foreign
  keys, so rules and assignments can be recorded before
  the sensor register exists.
- **Due list** — joins assignments and enabled rules
  against the register. Rule due is last calibration
  plus the interval; the sensor's own recorded due date
  counts too and whichever is earlier is the effective
  due moment, both reported. Included when due within
  the rule's warning window (a horizon override applies
  to every rule); never-calibrated sensors are due now
  and sort first, then by days until due; retired
  sensors are skipped. An assignment naming a missing
  rule, or a non-canonical stored calibration stamp,
  fails closed. Recording a calibration does not consult
  the rule for its interval — rules drive reminders
  only. Stored rows are re-judged fail-closed before
  presentation or mutation. Migration 62.

### Chamber energy budgets

```
chamber_energy_budgets (chamber_code, period_month) unique
```

- **Chamber energy budget** — one per chamber per
  calendar month (`YYYY-MM`, a real month only): a
  ceiling in exact integer milli-kWh, an alert share of
  1–200 percent (default 90), a note, and an enabled
  flag. The chamber code is canonical text with no
  foreign key, so a budget can be recorded before the
  chamber register exists; whenever the register is
  present the chamber must exist, and a decommissioned
  chamber takes no new budget, ceiling or alert change,
  or re-enable, while rewording, parking, and deleting
  its recorded months still work. A disabled budget is
  parked off the variance report; deleting removes the
  row outright.
- **Variance report** — enabled budgets for one month
  joined against consumption summed over the chamber's
  meters, worst first: `over` past the ceiling, `tight`
  past the alert share, `within`, then `unmetered`. A
  chamber with no meter, or no energy tables, reports
  unmetered with no actual, never zero. Rows carry the
  exact percent used in basis points, the signed
  variance, the meter count, and a `complete` flag
  (baseline before the month and a closing reading at
  its end on every meter). Site-level meters do not
  feed chamber variance. Orphan budgets fail closed in
  get, list, and variance; delete is the repair path.
  Stored rows are re-judged fail-closed before
  presentation or mutation. Migration 63.

### Dock door maintenance windows

```
dock_door_maintenance_windows (door_code, starts_at, ends_at)
    unique among scheduled
```

- **Maintenance window** — planned work on one dock
  door as a half-open UTC span (at most 92 days): the
  work described, the contractor and work-order
  reference kept when known, and a status of
  `scheduled`, `completed`, or `cancelled`. The door
  code is canonical text with no foreign key, so work
  can be planned before the door register exists;
  whenever the register is present the door must exist,
  and a retired door takes no new or rescheduled
  maintenance, while rewording, completing, and
  cancelling its recorded windows still work.
- **Blocking** — only scheduled windows block: booking
  refuses an overlap, two scheduled windows on one door
  may not overlap (touching windows share cleanly), and
  scheduling over appointments that still hold the door
  is refused unless explicitly allowed, in which case
  they are reported and left alone. A scheduled window
  may overlap a blackout on the same door; both block.
  Completing early frees the rest of the window, both
  endings keep the row for history with its closing
  stamp, closing the same way again is a no-op, and
  closing the other way is refused. Orphan windows fail
  closed in get, list, and update; closing one is the
  repair path. Stored rows are re-judged fail-closed
  before presentation or mutation. Migration 64.

### Customer credit holds

```
customer_credit_holds (customer_code) unique among active
```

- **Credit hold** — the record that one customer must
  not take new work on credit: the reason, an optional
  note, the amount at risk in exact integer cents (zero
  meaning none was recorded), and a status of `active`
  or `released`. The customer code is canonical text
  with no foreign key, so a hold can be recorded before
  the customer register exists; whenever the register is
  present the customer must exist, and a closed customer
  takes no new hold, while rewording and releasing its
  recorded hold still work.
- **One active hold** — at most one hold per customer
  is active at a time; placing a second is refused
  naming the hold in force. Releasing keeps the row for
  history with its release stamp and note, releasing
  again is a no-op, a released hold cannot change, and
  after release a new hold can be placed. A hold does
  not itself suspend the customer or change their
  credit limit. Orphan holds fail closed when read;
  releasing one is the repair path. Stored
  rows are re-judged fail-closed before presentation or
  mutation. Migration 65.

### Location quarantine zones

```
location_quarantine_holds (location_code) unique among active
```

- **Quarantine hold** — the record that one storage
  location is fenced off: the reason, the kind of zone
  (`quality`, `pest`, `temperature`, `damage`, or
  `other`), an optional note, an optional review date,
  and a status of `active` or `released`. The location
  code is canonical text with no foreign key, so a hold
  can be recorded before the location register exists;
  whenever the register is present the location must
  exist, and a decommissioned location takes no new
  hold, while rewording and releasing its recorded hold
  still work.
- **One active hold** — at most one hold per location
  is active at a time; placing a second is refused
  naming the hold in force. Releasing keeps the row for
  history with its release stamp and note, releasing
  again is a no-op, a released hold cannot change, and
  after release a new hold can be placed. A hold does
  not itself block the location row or move stock out.
  Orphan holds fail closed when read; releasing one is
  the repair path. Stored rows are re-judged fail-closed
  before presentation or mutation. Migration 66.

### Supplier quality holds

```
supplier_quality_holds (supplier_code) unique among active
```

- **Quality hold** — the record that one supplier is
  fenced off from new orders: the reason, the category
  (`quality`, `contamination`, `temperature`,
  `documentation`, `audit`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional note,
  an optional review date, and a status of `active` or
  `released`. The supplier code is canonical text with
  no foreign key, so a hold can be recorded before the
  supplier register exists; whenever the register is
  present the supplier must exist, and a closed
  supplier takes no new hold, while rewording and
  releasing its recorded hold still work.
- **One active hold** — at most one hold per supplier
  is active at a time; placing a second is refused
  naming the hold in force. Releasing keeps the row
  for history with its release stamp and note,
  releasing again is a no-op, a released hold cannot
  change, and after release a new hold can be placed.
  A hold does not itself close the supplier or cancel
  open orders. Orphan holds fail closed when read;
  releasing one is the repair path. Stored rows are
  re-judged fail-closed before presentation or
  mutation. Migration 67.

### Chamber access holds

```
chamber_access_holds (chamber_code) unique among active
```

- **Access hold** — the record that one chamber is
  fenced off from entry and stock movement: the
  reason, the category (`safety`, `maintenance`,
  `contamination`, `security`, `calibration`, or
  `other`), the severity (`minor`, `major`, or
  `critical`), an optional note, an optional review
  date, and a status of `active` or `released`. The
  chamber code is canonical text with no foreign key,
  so a hold can be recorded before the chamber
  register exists; whenever the register is present
  the chamber must exist, and a decommissioned
  chamber takes no new hold, while rewording and
  releasing its recorded hold still work. A chamber
  already in maintenance may still be held.
- **One active hold** — at most one hold per chamber
  is active at a time; placing a second is refused
  naming the hold in force. Releasing keeps the row
  for history with its release stamp and note,
  releasing again is a no-op, a released hold cannot
  change, and after release a new hold can be placed.
  A hold does not itself change the chamber's status
  or move stock out. Orphan holds fail closed when
  read; releasing one is the repair path. Stored rows
  are re-judged fail-closed before presentation or
  mutation. Migration 68.

### Dock door access holds

```
dock_door_holds (door_code) unique among active
```

- **Access hold** — the record that one dock door is
  fenced off from bookings and truck movements: the
  reason, the category (`safety`, `maintenance`,
  `damage`, `security`, `contamination`, or `other`),
  the severity (`minor`, `major`, or `critical`), an
  optional note, an optional review date, and a status
  of `active` or `released`. The door code is canonical
  text with no foreign key, so a hold can be recorded
  before the door register exists; whenever the
  register is present the door must exist, and a
  retired door takes no new hold, while rewording and
  releasing its recorded hold still work. A door
  already in maintenance may still be held.
- **One active hold** — at most one hold per door is
  active at a time; placing a second is refused naming
  the hold in force. Releasing keeps the row for
  history with its release stamp and note, releasing
  again is a no-op, a released hold cannot change, and
  after release a new hold can be placed. A hold does
  not itself change the door's status or cancel booked
  appointments. Orphan holds fail closed when read;
  releasing one is the repair path. Stored rows are
  re-judged fail-closed before presentation or
  mutation. Migration 69.

### Sensor holds

```
sensor_holds (sensor_code) unique among active
```

- **Sensor hold** — the record that one sensor's
  readings must not be trusted: the reason, the
  category (`calibration`, `drift`, `damage`,
  `communication`, `power`, or `other`), the
  severity (`minor`, `major`, or `critical`), an
  optional note, an optional review date, and a
  status of `active` or `released`. The sensor code
  is canonical text with no foreign key, so a hold
  can be recorded before the sensor register exists;
  whenever the register is present the sensor must
  exist, and a retired sensor takes no new hold,
  while rewording and releasing its recorded hold
  still work. A sensor already marked faulty may
  still be held.
- **One active hold** — at most one hold per sensor
  is active at a time; placing a second is refused
  naming the hold in force. Releasing keeps the row
  for history with its release stamp and note,
  releasing again is a no-op, a released hold cannot
  change, and after release a new hold can be
  placed. A hold does not itself change the
  sensor's status or resolve open excursions.
  Orphan holds fail closed when read; releasing one
  is the repair path. Stored rows are re-judged
  fail-closed before presentation or mutation.
  Migration 70.

### Customer holds

```
customer_holds (customer_code) unique among active
```

- **Customer hold** — the record that one customer
  must not be served: the reason, the category
  (`compliance`, `documentation`, `dispute`,
  `quality`, `safety`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional
  note, an optional review date, and a status of
  `active` or `released`. It is the operational
  fence, distinct from the credit hold, which
  fences on money owed; either can be in force
  without the other. The customer code is canonical
  text with no foreign key, so a hold can be
  recorded before the customer register exists;
  whenever the register is present the customer
  must exist, and a closed customer takes no new
  hold, while rewording and releasing its recorded
  hold still work. A customer already suspended
  may still be held.
- **One active hold** — at most one hold per
  customer is active at a time; placing a second is
  refused naming the hold in force. Releasing
  keeps the row for history with its release stamp
  and note, releasing again is a no-op, a released
  hold cannot change, and after release a new hold
  can be placed. A hold does not itself change the
  customer's status or cancel open orders. Orphan
  holds fail closed when read; releasing one is
  the repair path. Stored rows are re-judged
  fail-closed before presentation or mutation.
  Migration 71.

### Location holds

```
location_holds (location_code) unique among active
```

- **Location hold** — the record that one
  storage slot must not be used: the reason, the
  category (`safety`, `maintenance`,
  `structural`, `security`, `contamination`, or
  `other`), the severity (`minor`, `major`, or
  `critical`), an optional note, an optional
  review date, and a status of `active` or
  `released`. It is the access fence, distinct
  from the location quarantine zone, which
  fences stock isolation; either can be in force
  without the other. The location code is
  canonical text with no foreign key, so a hold
  can be recorded before the location register
  exists; whenever the register is present the
  location must exist, and a decommissioned
  location takes no new hold, while rewording
  and releasing its recorded hold still work. A
  location already blocked may still be held.
- **One active hold** — at most one hold per
  location is active at a time; placing a second
  is refused naming the hold in force. Releasing
  keeps the row for history with its release
  stamp and note, releasing again is a no-op, a
  released hold cannot change, and after release
  a new hold can be placed. A hold does not
  itself change the location's status or move
  stock out. Orphan holds fail closed when read;
  releasing one is the repair path. Stored rows
  are re-judged fail-closed before presentation
  or mutation. Migration 72.

### Asset holds

```
asset_holds (asset_code) unique among active
```

- **Asset hold** — the record that one fixed
  asset must not be operated, moved, or relied
  on: the reason, the category (`safety`,
  `maintenance`, `damage`, `security`,
  `inspection`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional
  note, an optional review date, and a status of
  `active` or `released`. It is the service
  fence, distinct from disposal, which is the
  end-of-life state; a hold never disposes of,
  transfers, or revalues anything by itself. The
  asset code is canonical text with no foreign
  key, so a hold can be recorded before the
  fixed-asset register exists; whenever the
  register is present the asset must exist, and
  a disposed asset takes no new hold, while
  rewording and releasing its recorded hold
  still work.
- **One active hold** — at most one hold per
  asset is active at a time; placing a second is
  refused naming the hold in force. Releasing
  keeps the row for history with its release
  stamp and note, releasing again is a no-op, a
  released hold cannot change, and after release
  a new hold can be placed. A hold does not
  itself change the asset's status, dispose of
  it, or cancel maintenance. Orphan holds fail
  closed when read; releasing one is the repair
  path. Stored rows are re-judged fail-closed
  before presentation or mutation. Migration 73.

### Vehicle holds

```
vehicle_holds (vehicle_plate) unique among active
```

- **Vehicle hold** — the record that one yard
  vehicle must not be dispatched, loaded, or
  moved: the reason, the category (`safety`,
  `maintenance`, `damage`, `documentation`,
  `inspection`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional
  note, an optional review date, and a status of
  `active` or `released`. It is the
  roadworthiness fence, distinct from
  retirement, which is the end-of-life state; a
  hold never retires, moves, or reassigns
  anything by itself. The vehicle plate is
  canonical text with no foreign key, so a hold
  can be recorded before the yard vehicle
  register exists; whenever the register is
  present the vehicle must exist, and a retired
  vehicle takes no new hold, while rewording
  and releasing its recorded hold still work.
- **One active hold** — at most one hold per
  vehicle is active at a time; placing a second
  is refused naming the hold in force.
  Releasing keeps the row for history with its
  release stamp and note, releasing again is a
  no-op, a released hold cannot change, and
  after release a new hold can be placed. A
  hold does not itself change the vehicle's
  status, retire it, or cancel a stay or route.
  Orphan holds fail closed when read; releasing
  one is the repair path. Stored rows are
  re-judged fail-closed before presentation or
  mutation. Migration 74.

### Pallet holds

```
pallet_holds (pallet_code) unique among active
```

- **Pallet hold** — the record that pallets of
  one type must not be issued, exchanged, or
  loaded: the reason, the category (`safety`,
  `damage`, `contamination`, `inspection`,
  `documentation`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional
  note, an optional review date, and a status of
  `active` or `released`. It is the pool fence,
  distinct from retiring the pallet type, which
  is the end-of-life state that freezes its
  deposit terms; a hold never retires a type,
  writes pallets off, moves stock, or forgives
  a customer balance by itself. The pallet code
  is canonical text with no foreign key, so a
  hold can be recorded before the pallet-type
  register exists; whenever the register is
  present the type must exist, and a retired
  type takes no new hold, while rewording and
  releasing its recorded hold still work.
- **One active hold** — at most one hold per
  pallet type is active at a time; placing a
  second is refused naming the hold in force.
  Releasing keeps the row for history with its
  release stamp and note, releasing again is a
  no-op, a released hold cannot change, and
  after release a new hold can be placed. A
  hold does not itself change the type's
  status, retire it, or cancel movements.
  Orphan holds fail closed when read; releasing
  one is the repair path. Stored rows are
  re-judged fail-closed before presentation or
  mutation. Migration 75.

### Container holds

```
container_holds (container_plate) unique among active
```

- **Container hold** — the record that one
  container must not be stuffed, stripped,
  sealed, or released for loading: the reason,
  the category (`safety`, `damage`,
  `contamination`, `customs`, `inspection`,
  `documentation`, or `other`), the severity
  (`minor`, `major`, or `critical`), an optional
  note, an optional review date, and a status of
  `active` or `released`. It is the cargo fence,
  distinct from the vehicle hold's
  roadworthiness fence on dispatch and from
  retirement, which is the end-of-life state; a
  hold never retires, dispatches, moves, or
  reassigns anything by itself. The container
  plate is canonical text with no foreign key,
  so a hold can be recorded before the yard
  register exists; whenever the register is
  present the plate must name a container or
  reefer container, a plate registered as a
  trailer or reefer trailer is refused rather
  than fenced, and a retired container takes no
  new hold, while rewording and releasing its
  recorded hold still work.
- **One active hold** — at most one hold per
  container is active at a time; placing a
  second is refused naming the hold in force.
  Releasing keeps the row for history with its
  release stamp and note, releasing again is a
  no-op, a released hold cannot change, and
  after release a new hold can be placed. A
  hold does not itself change the container's
  status, retire it, or cancel a stay or
  dispatch. Orphan holds fail closed when read;
  releasing one is the repair path. Stored rows
  are re-judged fail-closed before presentation
  or mutation. Migration 76.

### Site holds

```
site_holds (site_code) unique among active
```

- **Site hold** — the record that one site
  must not operate: the reason, the category
  (`safety`, `maintenance`, `contamination`,
  `security`, `regulatory`, or `other`), the
  severity (`minor`, `major`, or `critical`),
  an optional note, an optional review date,
  and a status of `active` or `released`. It
  is the operations fence, distinct from
  closing the site, which is the end-of-life
  state; a hold never closes a site, cancels a
  transfer, moves stock, or changes a chamber
  assignment by itself. The site code is
  canonical text with no foreign key, so a
  hold can be recorded before the site
  register exists; whenever the register is
  present the site must exist, and a closed
  site takes no new hold, while an inactive
  site may still be held and rewording and
  releasing a closed site's recorded hold
  still work.
- **One active hold** — at most one hold per
  site is active at a time; placing a second
  is refused naming the hold in force.
  Releasing keeps the row for history with its
  release stamp and note, releasing again is a
  no-op, a released hold cannot change, and
  after release a new hold can be placed. A
  hold does not itself change the site's
  status, close it, or cancel a transfer.
  Orphan holds fail closed when read;
  releasing one is the repair path. Stored
  rows are re-judged fail-closed before
  presentation or mutation. Migration 77.
  Snapshot format v44 carries site holds.

### Money and evidence

```
customers 1───* rate_cards   (customer_id NULL = site default)
customers 1───* invoices 1───* invoice_lines
invoices  1───* payments
audit_log, settings, schema_migrations
```

- **Rate card** — storage cents per unit-day, receiving/picking
  cents per unit, shipping cents per order, minimum charge, tax in
  basis points, and an effective window. Resolution: customer card
  beats default, then latest `effective_from`, then newest.
- **Invoice / invoice line** — `INV-YYYY-NNNN`, billing period,
  issued/due dates, subtotal/tax/total/paid in cents, and lines by
  kind (`storage`/`receiving`/`picking`/`shipping`/`adjustment`/
  `minimum`/`tempering`/`detention`/`shortfall`). A tempering line
  is quantity one job at the job's exact charge — units × rate ×
  hours does not factor to an exact per-unit price, so the line
  does not pretend it does. A detention line is minutes × the
  appointment's stored per-minute rate, which does factor exactly.
  A shortfall line is quantity one at the settled month's fee, with
  the unit-days short, commitment, and basis points in its
  description. Tax is the
  card's basis points, or the snapshotted per-kind breakdown when
  the customer has a tax profile.
  Statuses `draft`/`issued`/`paid`/`overdue`/`void`.
- **Payment** — amount, method
  (`bank`/`card`/`cash`/`check`/`credit`), reference, received time.
  Payments never exceed the invoice total.
- **Audit log** — actor, action, entity, entity id, detail (JSON),
  timestamp. Append-only; never updated or deleted by application
  code. Indexed by `(entity, entity_id)` and `created_at` in the
  base schema, with `(actor, created_at)` and `(action, created_at)`
  inspection indexes for the `audit` command group. Inspection is
  read-only: queries, redacted exports, summaries, retention
  reporting (never deletion), and integrity checks over id gaps
  and timestamp ordering. The hash-chained export
  (`audit chain export`) is a file format over this table —
  manifest, per-record previous-hash links, trailer with count
  and head hash — not new tables; details are redacted before
  hashing.
- **Settings** — small key/value store (for example the invoice
  number sequence, reconciled against existing numbers so a restored
  database cannot reissue a taken number).
- **Schema migrations** — numbered, applied in order, recorded with
  timestamps. A database newer than the code is refused.

## The movement ledger convention

One convention, warehouse-wide, so stock can always be recomputed
from the ledger alone:

> Each movement row is a **signed delta attributed to exactly one
> location**: a positive quantity counts at its `to_location`, a
> negative quantity at its `from_location`.

Consequences, by operation:

| Operation | Rows written |
|---|---|
| Receive / putaway / opening stock | `+qty` at the putaway location |
| Move, quarantine transfer, release | `−qty` at source, `+qty` at target, one reference |
| Pick | `−qty` at the pick location |
| Ship (order) | `−qty` with both locations NULL — the staging-to-carrier leg; units already left storage at pick time |
| Ship (manual removal) | `−qty` at the source location — the units leave storage at this moment, with no preceding pick |
| Cancel returning picked units | `+qty` at the allocation location |
| Dispose / damage-out / return-out | `−qty` at the location |
| Count / adjust correction | signed variance at the counted location |
| Damage in place (already quarantined) | `−qty`/`+qty` pair at the same location, netting to zero |
| Reserve / release | no ledger row — reservations are audit-only |

`movement verify` sums signed deltas per lot and location and
compares with the stock table; any difference is drift. Storage
billing uses the same signed sums, excluding only the order-ship leg
(`ship` with both locations NULL, which would double-count the
pick); a manual ship removal counts, because that is when its units
leave storage. The invoice and the stock position therefore never
disagree about how many units were stored, and manually shipped
stock stops accruing on the day it ships.

## Invariants

Defended by CHECK constraints, service guards, and transactions —
in that order of last resort:

- `0 ≤ reserved_units ≤ qty_units` at every position; quantities
  never go negative.
- A location with `capacity_units > 0` never holds more than its
  capacity, across all lots.
- FEFO allocation skips quarantined, damaged, expired, and depleted
  lots, lots past expiry on the judged date, and blocked locations;
  undated lots pick last.
- Confirming an order is all-or-nothing unless partial confirmation
  was explicitly requested; a failed confirm leaves no reservation
  behind.
- Reserved units are never moved, counted away, damaged, expired, or
  disposed silently — each such path refuses or red-flags them.
- Invoice total = sum of lines + tax; paid ≤ total; adjustments only
  on drafts, never below a zero subtotal.
- Every quantity change has a movement row; every state change has
  an audit entry naming the actor.
- Cumulative returns authorized against an order never exceed what
  shipped; received never exceeds authorized; dispositioned never
  exceeds received.
- Pallet warehouse stock never goes negative, customer write-offs
  never exceed the balance owed, and repairs never exceed the
  repair pool — judged from the ledger inside the write
  transaction, and replayable after the fact.
- Tempering units committed to open jobs are never promised twice;
  a completion temperature that misses the target fails the job
  and holds its lots rather than completing at a discount.
- Each business operation is one transaction: a failed operation
  leaves the database exactly as it was.

## Snapshot format

The whole-database JSON snapshot is versioned separately from the
schema. Format v44 (current) carries sites, chambers, sensors,
excursions, locations, customers, products, lots, stock,
transfers, quality, maintenance, energy meters/readings/tariffs,
customer service levels, returns, pallets, tempering with its
billing links, labour, dock appointments, insurance claims,
picking waves, recalls, customer contracts and tiers, detention
assignments and billing links, tax jurisdictions, rules,
profiles, and invoice tax lines, count policies and schedule
items, statement pack registry rows, EDI interchanges with
staged orders, lines, segment errors, and acknowledgements, yard
spots, vehicles, stays, moves, and temperature checks,
currencies, FX rates, rate-card and invoice currency records,
shortfall billing links, mapping studies, placements, readings,
calibration plans and certificates, suppliers, purchase orders,
lines, receipts, supplier invoices, lines, and payments,
cross-dock lanes, flows, and flow allocations, incidents with
timeline and CAPA actions, onboarding templates, items, cases,
and documents, transport routes, stops, and temperature
checks, scheduling patterns, days, assignments, leave
requests, roster entries, swaps, leave policies and ledger,
and coverage requirements, fixed assets and revaluations,
service-desk SLA policies, tickets, and messages, cost
centres, budgets with lines, actuals, and revisions, training
courses, roles, sessions, enrolments, and competencies,
visitor companies and visits, permits with hazards, controls,
isolations, and events, document retention policies, documents
with versions and acknowledgements, risks with controls,
treatment actions, and reviews, portal tokens with access log
and daily usage (metadata only — token hashes never export, so
a restored credential does not verify until reissued),
credit-note currency snapshots, webhook subscriptions with
deliveries and attempts (metadata only — signing secrets never
export, so a restored subscription arrives paused until its
secret is rotated), report subscriptions with their run
ledger, API keys (metadata only — key hashes never export, so a
restored credential does not verify until reissued),
retention policies with their sweep ledger, operators and their
sessions (metadata only — password and session token hashes never
export, so a restored operator arrives disabled and an active
session restores revoked until reset, enable, and a fresh login),
login attempts, feature flags with overrides and change
history, message templates with their immutable versions,
scheduled jobs with their run ledger, address book contacts
with their ordered channels and tags, saved views, units of
measure, holidays, FX reference rates, site hours profiles
with their opening windows, holiday packs with their
entries, dock door blackouts, chamber defrost schedules,
calibration reminder rules with their sensor assignments,
chamber energy budgets, dock door maintenance windows,
customer credit holds, location quarantine holds, supplier
quality holds, chamber access holds, dock door access
holds, sensor holds, customer holds, location holds, asset
holds, vehicle holds, pallet holds, and container holds,
keyed by natural
codes wherever a record has one. v3 added energy and
service levels; v4 added returns, pallets, and tempering; v5
added labour, dock, and tempering billing links; v6 added
claims, waves, and recalls; v7 added contracts, detention, and
tax; v8 added count policies, portal packs, and EDI; v9 added
yard, currency, and shortfall billing; v10 added mapping,
purchasing, and cross-dock; v11 added incidents, onboarding,
and transport; v12 added scheduling, assets, and the service
desk; v13 added budgets, training, and visitors; v14 added
permits, documents, and risks; v15 added portal tokens and
credit-note currency snapshots; v16 added webhooks; v17 added
report subscriptions; v18 added API keys and retention; v19
added operators, sessions, login attempts, and feature flags;
v20 added message templates, template versions, scheduled jobs,
and job runs; v21 added contacts, contact channels, and contact
tags; v22 added saved views; v23 added units of measure and
holidays; v24 added FX reference rates; v25 added site hours
profiles and opening windows; v26 added holiday packs and
their entries; v27 added dock door blackouts; v28 added
chamber defrost schedules; v29 added calibration reminder
rules and assignments; v30 added chamber energy budgets;
v31 added dock door maintenance windows; v32 added
customer credit holds; v33 added location quarantine
holds; v34 added supplier quality holds; v35 added chamber
access holds; v36 added dock door access holds; v37 added
sensor holds; v38 added customer holds; v39 added location
holds; v40 added asset holds; v41 added vehicle holds;
v42 added pallet holds; v43 added container holds; v44 added
site holds.
Import accepts v1–v44:
sections
a document predates read as empty, unknown
sections and declared counts that do not match the rows are
refused, and terminal records re-import only identically.
Export → import → export is byte-equal, so a snapshot proves two
databases agree or seeds a new site with its full history.

## Known approximations

Honest edges of the current schema, documented so nobody over-trusts
a number:

- Excursion peak deviation and duration are computed at read time
  against the chamber's *current* band; editing a band after an
  incident slightly changes reported deviation (severity is frozen
  at close).
- There is no acknowledgement-note column; the note lives in the
  audit detail.
- `receipt_lines.location_id` remembers only the last putaway
  location per line; the full history is in movements.
- Damage events have no column for the quarantine location units
  moved to; it is in the service result, the audit entry, and the
  movement rows.
- Orders have no `picking_started_at`; "stuck in picking" checks
  approximate from `created_at`.
- Allocations have no picked/shipped timestamps, so pick-duration
  reporting is not possible yet.
- Pallet document references are stored as data, not foreign keys;
  a movement can name a receipt or order that does not exist.
- A return line is one per product, so the same product returned
  under two expiry dates needs two RMAs.
- Quarantined return units released later outside the RMA do not
  update the RMA's suggested credit.
- Tempering quarantine on failure is whole-lot even when the job
  covered part of the lot; the per-line hold flag records exactly
  which units were jobbed.
- A tempering job finished in a period already invoiced prices only
  when a later covering period runs; the unbilled aging report is
  the safety net, not an automatic catch-up.
- Dock detention invoices through billing, but the payer is only
  as good as the assignment or reference: an appointment whose
  reference names no local receipt or order stays unassigned until
  an operator names the payer.
- Contract tier volume is whole-period unit-days; a period
  straddling a contract start or end prices from the rate card
  rather than blending rates. A shortfall month settles only
  after its covered window fully elapses, and a fee no rate can
  price waits unpriced instead of invoicing a guess.
- Invoice tax is judged at the period end, not the issue date, so
  a draft generated late prices its own period's rules.
- Labour shifts have no edit or delete: a wrong shift is corrected
  in payroll outside Frostline, and the audit trail keeps the
  original. Task and appointment document references are data, not
  foreign keys, like pallet references.
- A recall snapshot is frozen at opening: lots received or shipped
  later that match the scope do not join it, and manual shipments
  without an order never appear in customer exposure.
- Claim lines naming only a lot are not capped against stock or
  damage quantities; event-linked lines are capped at the event's
  recorded units. Policy expiry is computed from the validity
  window, so occurrence-based claims for in-window incidents can
  still be filed after expiry (not after cancellation).
- Wave zone and chamber are planning tags only; allocation remains
  FEFO warehouse-wide, and the labour task raised on release is
  closed by dispatchers, not by wave completion.
- Count-policy velocity is gross touches: an internal move counts
  at both ends, and damage in place counts its pair. The class is
  computed at read time, so a location can change class between
  scheduling and counting; the schedule item keeps the class it
  was generated with.
- A statement pack's files live on disk; the registry row proves
  what was generated, but deleting the directory deletes the pack.
  Regeneration over unchanged data reproduces it byte-identically.
- The EDI profile is deliberately narrow: one functional group
  per file, new orders only (`W05*N`), `SK`/`VN` qualifiers, and
  whole-unit quantities with the unit of measure recorded but not
  converted. Change and cancel transactions stage as errors.
- One vehicle per yard spot is strict: tandem or double-stacked
  container spots would need a capacity field. Temperature
  checks require a parked stay, so gate-side checks before
  check-in are not recorded.
- Payments and statements stay in invoice-currency minor units
  without their own FX snapshot; the invoice carries a base
  equivalent frozen at issue, and a credit note freezes the same
  rate its source invoice froze. Credit application and refund
  amounts remain invoice-currency — only the issued note's base
  equivalent is frozen. Changing the base designation after
  invoices exist is allowed, and snapshots keep their original
  base code.
- Mapping readings are placement evidence only: they do not feed
  chamber excursions, so a logger out of band fails the study
  without opening an incident. A study's verdict judges placement
  means, not every reading; brief spikes inside a compliant mean
  are visible in min/max and in-band share, not in the verdict.
- Purchasing items are consumable codes as data, not catalog
  products: receiving a purchase order creates no lots or stock,
  and supplier invoices carry no currency or input tax — amounts
  are base-currency cents. Invoicing ahead of delivery is
  allowed; the three-way match is where the gap shows.
- A cross-dock flow's lot is shared with ordinary stock of the
  same lot code, so heavy same-lot reservations elsewhere can
  refuse a divert with a typed error. Throughput attributes a
  partially dispatched flow's cumulative units to its latest
  dispatch date.
- Incident excursion/claim/work-order references are unverified
  text: a mistyped reference is not caught, deliberately, so an
  incident stays readable if the target is archived. There are
  no per-severity SLA timers; the overdue-actions report covers
  action aging only.
- Onboarding document files are not stored — reference and
  dates only. Waiving a required document is allowed with a
  reason (an audited compliance decision), and the block flag
  is advisory: it never stops an order by itself.
- Transport proof of delivery does not mutate order fulfilment,
  and a POD recorded without a prior arrival fills arrival with
  the delivery time, so on-time then measures delivery. The
  vehicle plate is text, not a yard-registry foreign key.
- Leave minutes are operator-stated, not derived from roster
  entries, and approval does not check them against conflicting
  entries' paid minutes. A swap exchanges exactly two entries —
  there is no give-away or open-shift board — and coverage
  matches the exact start minute only, so a 06:30 start does
  not cover a 06:00 requirement.
- Asset depreciation is full-month with no charge in the
  disposal month; there is no pro-rata daily convention, no
  impairment separate from revaluation-down, no component
  depreciation, and no tax-book dual schedule. The equipment
  link is text, like pallet document references.
- Service-desk SLA clocks are elapsed time and keep running
  while a ticket waits on the customer; there is no
  business-hour calendar or pause-the-clock policy. CSAT cannot
  be corrected once recorded, and reopening does not clear it.
- One budget per year with no versioning: a mid-year
  re-forecast is revisions, not a second budget, unspent lines
  do not carry forward, and actuals are month-grained with no
  posting date inside the month. Budget categories are free
  codes, so a typo is a separate report row rather than an
  error; the unbudgeted-row surfacing makes it visible.
- A worker's role is free text from the labour register, so a
  missing or misspelt role shows no required courses in the
  training compliance matrix. There is no waitlist for full
  sessions and no pre-session reminder.
- Badge uniqueness is global among checked-in visits, not
  per-site: one badge pool across the estate. There are no
  recurring or standing visitor passes; each visit is its own
  record.
- Permit conflict scope is per chamber only: two site-level
  permits can overlap freely, and a site permit does not block
  a chamber permit at that site. There is no permit-holder
  crew list and no gas-test record for confined-space work;
  the acceptor is one named person.
- Document files are not stored — the register is metadata
  and evidence only. There are no automatic review reminders
  or acknowledgement escalations; the reports are the chase
  lists.
- A risk's residual score is operator-judged, not derived
  from control effectiveness, so a residual drop with no
  active controls is possible on paper. There is no risk
  appetite policy: acceptance records who and why, and does
  not gate extreme risks by seniority.
- Nothing auto-enqueues webhook deliveries from live audit
  writes yet: callers enqueue events and a timer runs
  `webhooks dispatch`, deliberately, so no mutation couples to
  the webhook tables existing. There is no per-subscription
  rate limit or payload size cap beyond the audit detail
  itself.
- Report subscriptions schedule and ledger only: nothing sends
  mail or runs a report by itself, and there are no
  per-subscription report parameters (a statement subscription
  covers every customer) or recipient editing after creation —
  pause and recreate is the path.
- API keys have no rotation helper, per-key rate limit, or
  access log: revoke and create under a new name is the path,
  and the usage counter plus last-used stamp are the only
  evidence of use.
- Retention sweeps commit in batches before the ledger row
  lands, so a crash mid-sweep leaves deleted batches without a
  ledger entry for that target; the next preview shows the
  remainder. Nothing sweeps on a schedule by itself.
- Operator passwords pass through CLI arguments, visible in shell
  history and process listings; there is no MFA, password-expiry
  or history policy, and no per-address throttling — lockout is
  per-account, and failed `change-password` proofs do not feed
  it.
- Feature flags have no deletion or archival, no scheduled
  enable/disable windows, and rollout is percent-only beyond
  site/customer overrides. Overrides store the subject code as
  text, so renaming a site or customer code (not a supported
  operation) would silently stop matching them.
- Notification templates render only: there is no send or
  delivery integration, no per-locale variant, and no template
  deletion (archive is the path). Placeholder values are plain
  text substitution with no HTML escaping, so a sender embedding
  them into HTML must escape at its own layer.
- Scheduled jobs are interval-only: no cron expressions,
  time-of-day anchoring beyond the phase the first run sets,
  jitter, or per-job timeout and retry policy — a failed job
  waits for its next interval. There is no run claim or lease, so
  two pollers can both execute a due job even though only one can
  ledger it; execution idempotence stays with the operator
  script. The command label is free text, never executed or
  validated against real commands.
- Contacts carry no per-channel labels (work/mobile), no postal
  address fields, and no merge-duplicates helper, and nothing
  links a contact to a customer or supplier code — organisation
  is free text, deliberately, so the address book stays
  independent of the commercial registers.
- Saved views store a filter only: nothing applies it to a list,
  there are no per-view sort or column settings and no owner
  transfer, and the entity allowlist is fixed in code, so a new
  list needs a one-line addition before views can name it.
- Units cover mass, volume, and count only — no length, and no
  temperature, which is already milli-°C native — and there are
  no per-product pack-size conversions: a case of 24 is just a
  count unit. Conversion writes no audit entry; it is read-only
  maths, consistent with the other calculators.
- The holiday weekend is a stated pattern, not a fixed rule:
  business-day calls accept `--weekend-days` (for example
  `fri,sat`, or `none`), and unstated they use the named
  Saturday/Sunday assumption, echoed as `weekend_pattern` in the
  result. There is no observed-day shifting when a holiday lands
  on a weekend (it simply does not reduce the business-day
  count), and no half-days.
- FX reference history is direct-pair only: no inverse-pair
  reciprocal lookup (a reciprocal is generally not an exact
  decimal, so the operator records the direction they use), no
  cross-rate triangulation through a third currency, and no bulk
  import of a published daily file — each rate is recorded, or
  corrected, one pair and date at a time.
- Site hours are one window per weekday: no split shifts, no
  date-specific exceptions, and the open check reads the weekly
  pattern only — a holiday closure is a separate record the
  caller composes, so a site can be inside its Monday window
  on a Monday holiday.

## See also

- [Architecture](architecture.md) — layers and failure behavior.
- [Operator guide](operator-guide.md) — the workflows that create
  these records.
- [Troubleshooting](troubleshooting.md) — what to do when an
  invariant check fires.
