# Frostline

Frostline runs the day-to-day operations of a cold-storage warehouse
from a local screen (with the same work available from the command
line): refrigerated and frozen chambers with
temperature limits, sensor readings with excursion alerts, storage
locations, customers and products, expiry-dated lots picked
first-expired-first-out (FEFO), inbound receiving, outbound orders,
cycle counts, damage handling, and storage billing in exact cents.

It is built for a third-party logistics (3PL) site that stores other
companies' frozen and chilled goods and has to prove, months later,
what temperature the goods sat at, which lot shipped to whom, and why
the invoice says what it says. Everything lives in a single SQLite
database file, so a site can run Frostline offline on one machine,
script it from cron or a handheld, and back the whole warehouse up by
copying one file.

## A full working day

A normal user runs the warehouse from the screen, not the command
line. First day only, install Frostline on the warehouse machine
(it needs Python 3.10 or newer; run this in the Frostline folder):

```bash
pip install .
```

Then start it and open it in a browser:

```bash
frostline --db frostline.db --actor sam web
# then visit http://127.0.0.1:8765/
```

Use your own operator name instead of `sam`; it is recorded in the
audit log for everything you do. Across the top of the screen are
**Today**, **Set up**, **Receive goods**, **Orders**,
**Import orders**, **Import a file**, **Temperature proof**,
**Billing**, **Invoices**, and **Payments**, and one ordinary day
goes like this:

1. **First day only: set up (Set up).** On a brand-new database the
   **Today** page points you to **Set up your cold store**. A
   checklist walks you through six forms in order — cold room
   (for this day code `FZ-01`, name Freezer 1, type `freezer`,
   coldest allowed `-25`, warmest allowed `-18`, target `-21`,
   from your food-safety plan; nothing is prefilled and the
   morning reading is judged against exactly that band),
   temperature sensor (for this day `FZ-01-S1` in that room),
   storage locations (for this day `A-01-1` and `A-01-2`, location
   type `pallet` for both — the type is required and starts blank;
   capacity is optional, so leave it blank unless your site states
   one, because a capacity below the delivery quantity refuses the
   putaway; the delivery file puts stock in exactly those
   locations), customer
   (for this day code `HARBOUR`, name Harbour Foods, `30` days to
   pay from the contract), products (for this day `SALMON-5KG`
   named Salmon fillets 5 kg and `PEAS-10KG` named Frozen peas
   10 kg — the name is required — unit `case`, temperature class
   `frozen`, with the
   allowed chamber kinds from the product specification — `freezer`
   for both; a product whose kinds were never stated is refused at
   putaway, and the delivery and orders files use exactly those
   product codes), and price list (the rates,
   tax, and minimum charge per invoice from the customer contract;
   for this day name it `Harbour 2026` for HARBOUR from
   `2026-12-01`, with storage `0.10`, receiving `0.50`, picking
   `0.30`, shipping `5.00`, tax `10%`, and minimum charge `0`
   because the contract has none — every value is required and
   never guessed) — marking each
   **Done** as you go, until it says setup is complete. Later days
   skip this.
2. **Morning check (Today).** Look at the temperature alerts, the
   cold rooms and their allowed ranges, and stock on hand. Record
   the morning temperature reading — for this day `-20.6` degrees
   on sensor `FZ-01-S1`, recorded at `2026-12-28T07:00:00Z`, inside
   the room's allowed band. If a room is out of range,
   press **I have seen this** with a note, fix the cause, and
   **Resolve** it once the temperature is back in range; Frostline
   refuses to resolve an alert that is still out of range.
3. **Receive the delivery (Import a file).** Check the delivery
   spreadsheet before importing it: choose `stock`, set
   **Entry kind** to **Receiving: a delivery** and type the authorization
   number from the delivery paperwork as the reference — for this
   day `AUTH-2606`; Frostline requires you to state what a stock
   file is and never guesses it — pick the file,
   leave **Apply the good rows** unticked, and press **Check /
   import file**. Checking changes nothing and lists every problem
   by line, with how to fix it. A blank `expiry_date` cell is
   allowed — the lot is recorded with no expiry date — but the
   result warns how many lots in the file have no expiry date, so
   a date left blank by accident is spotted before applying. The
   example file
   [`examples/workday/receiving.csv`](examples/workday/receiving.csv)
   has the three mistakes people actually make, and each is named
   exactly:
   - a date typed `31/03/2027` — `expiry_date must be a date like
     2026-12-26, got '31/03/2027'`; retype it `2027-03-31` (dates
     are always year-month-day, never guessed);
   - a blank quantity — `qty_units must be greater than zero, got
     0`; count the cases and fill the cell in;
   - a row pasted twice — `duplicate stock row: lot LOT-2606 at
     A-01-1 repeats row 2 exactly; importing both would
     double-count the quantity, so remove the repeated row`;
     delete the repeated row.

   Fix the file, check again, then tick **Apply the good rows** and
   import — tick it only once the check is clean, because applying
   the good rows spends the authorization number and the corrected
   file cannot be received under it again. The corrected file is
   [`examples/workday/receiving-fixed.csv`](examples/workday/receiving-fixed.csv).
   A single delivery can instead be typed into **Receive goods**,
   where damaged cases are quarantined separately.
4. **Store.** Imported lots sit in their locations, earliest expiry
   first on the **Today** page, and every movement is in the
   ledger, so on-hand stock can be recomputed at any time.
5. **Take orders (Import orders).** Pick the customer's orders file
   (or paste it), leave **Create the good orders as drafts**
   unticked, and press **Check / import orders file**: checking
   creates nothing and lists each problem with how to fix it. The
   example [`examples/workday/orders.csv`](examples/workday/orders.csv)
   has three problems: a blank quantity, a ship date typed
   `29/12/2026`, and the ORD-4001 line pasted twice. The check
   therefore says `0 order(s) would be created as drafts, 0 skipped,
   3 problem(s) found` — neither order is created until its own
   problem is fixed. Fix all three (delete the repeated line),
   check again, then tick the box to create the orders as
   drafts. The corrected file is
   [`examples/workday/orders-fixed.csv`](examples/workday/orders-fixed.csv).
   Re-importing an existing order is refused, never double-booked;
   tick **Skip orders that already exist** only when re-running a
   file that was half applied. A single order can instead be typed in on the
   **Orders** page.
6. **Ship orders (Orders).** Open ORD-4001 — the salmon order;
   ORD-4002 stays draft today — and press **Confirm
   and reserve earliest-expiry stock (FEFO)**: the shortest-dated
   lot is reserved first, and quarantined, damaged, or expired
   lots are never allocated. Then **Pick everything reserved**,
   **Pack**, and **Ship** — typing the carrier and the tracking
   number the driver gives you into the ship form (for this day
   carrier `ColdHaul`, tracking `CH-5520`), so the shipped
   order carries them.
7. **Prove the temperature (Temperature proof).** Choose the cold
   room and the period — for this day `2026-12-28` to `2026-12-29`,
   the day the morning reading covers; blank means the last seven
   days and gives a different coverage figure — enter the
   **longest gap between readings that still counts** from your
   site's policy — for this day, `60` minutes; Frostline requires
   it and never guesses it — and press **Show temperature proof**.
   It shows how much of the window was
   in band and how much of it actually has readings (coverage),
   side by side, with the period's temperature alerts — 100% in
   band on 4% coverage is one reading, not a day of proof, and
   Frostline says so.
8. **Preview the invoice (Billing).** On **Billing**, save the
   customer's price list if it is not there yet, then pick the
   customer and the period — for this day `2026-12-01` to
   `2026-12-29`, through today; the period dates start blank and
   are never guessed, and the storage charge depends on them — and
   press **Preview charges**: storage, receiving, picking, and
   shipping are reconstructed day by day from the movement ledger,
   and nothing is saved. The preview is written as an estimate
   until today only, because an invoice is only for a finished
   period and today is not finished yet, so there is no draft
   button today. The invoice is made next morning, when the period
   has finished: create the draft, check it, then **Issue
   invoice**; the invoice page then names the payment due date —
   30 days on for this customer, so an invoice issued on
   2026-12-30 is due 2027-01-29 — ready to tell the customer. A
   customer leaving for good today gets their final invoice
   tomorrow, once today has finished.
9. **Close the day.** No temperature alert left unacknowledged,
   every delivery note imported or corrected, today's orders
   shipped or visibly still draft (on this day ORD-4002 ends the
   day still draft on the **Orders** page), invoice preview
   checked, then back up: on **Payments**, under **Backup**, press
   **Create backup** — it writes a verified copy of the whole
   database into the backup folder shown there.

Prices and temperature limits are your site's and customers'
settings, entered from the contract and the food-safety plan —
Frostline does not invent them. Which rules come from a law or
standard, which are country settings, and which are your choice is
documented in
[docs/rules-and-sources.md](docs/rules-and-sources.md). The whole
day, with the exact messages and the command equivalent of each
step, is walked through in [docs/workday.md](docs/workday.md),
using the files in [`examples/workday/`](examples/workday/).

## Features

- **Temperature evidence.** Chambers carry a permitted band and a
  target; sensors report readings; an out-of-band reading opens an
  excursion that is graded by deviation and duration and stays open
  until an operator acknowledges and resolves it with a note.
- **FEFO inventory.** Stock arrives as expiry-dated lots. Confirming
  an order reserves the shortest-dated available stock first and
  never touches quarantined, damaged, or expired lots.
- **A ledger you can reconcile.** Every quantity change writes a
  signed movement row, so on-hand stock can be recomputed from the
  ledger at any time (`frostline movement verify`).
- **Receiving with damaged-goods handling.** Expected deliveries are
  booked, arrived, unloaded line by line, and put away; damaged units
  land in a quarantine sibling lot instead of contaminating good
  stock.
- **Counts, damage, and expiry.** Blind cycle counts apply variances
  as ledger corrections, damage moves units to quarantine or out of
  the building, and expiry sweeps quarantine expired stock without
  silently touching units reserved for orders.
- **Billing from the ledger.** Rate cards price storage per unit-day
  plus receiving, picking, and shipping handling. Storage accrual is
  reconstructed day by day from movements, so a past period prices
  what was actually stored. Money is integer cents; tax is basis
  points; no floats ever touch an amount.
- **Reports and interchange.** Dashboard, occupancy, temperature
  compliance, throughput, and customer stock statements, plus CSV
  import/export with per-row error reporting, whole-site JSON
  snapshots (format v44, site holds included),
  printable labels,
  and system-to-system feeds (order
  import, audit JSON Lines, fixed-width shipment file in Frostline's
  own layout).
- **Temperature analytics and planning.** Sensor-health detectors
  (stuck, silent, noisy, drifting), time-in-band compliance with
  honest coverage, mean kinetic temperature, excursion escalation
  ages, and read-only planning: replenishment, slotting, dock-door
  assignment, the day's task queue, and capacity projection.
- **Billing depth.** Credit notes applied or refunded against
  invoices, period statements with a running balance, dunning
  escalation with cooldowns, prorated pricing across mid-period
  rate-card changes, and a recurring billing run that invoices
  every active customer and reports one outcome per customer.
- **Multi-site operation.** Several physical cold stores in one
  database, chambers assigned to sites, and inter-site transfers
  with in-transit accounting: partial, damaged, and short arrivals
  stay explained in the movement ledger at every step.
- **Quality and maintenance.** HACCP checklist templates, scheduled
  inspections that raise nonconformances on failure, corrective
  actions verified by someone other than the completer, plus an
  equipment registry, preventive maintenance plans, work orders,
  downtime logging, and sensor calibration tracking.
- **Demand forecasting.** Level/trend plus day-of-week seasonality
  over shipped history, FEFO stock-out cover simulation that wastes
  short-dated lots instead of flattering the figure, replenishment
  suggestions to a target cover, and a backtest against a naive
  baseline so the model's accuracy is measured, not asserted.
- **Service levels and portal bundles.** Per-customer dispatch
  lead time, OTIF target (exact basis points, integer comparison),
  and excursion-exposure tolerance; breach reports worst-first;
  customers without a contract are flagged against documented
  defaults, never silently invented one. A portal export bundles
  contract, SLA evaluation, stock, open orders, and invoices as
  JSON + CSV with a SHA-256 manifest the customer can verify.
- **Energy metering and allocation.** Cumulative meters per
  chamber or site in exact milli-kWh, flat tariffs, consumption
  with coverage honesty (partial periods say so), cost allocated
  to customers by ledger-reconstructed unit-days summing to the
  cent, and efficiency in milli-kWh per unit-day against the
  preceding period.
- **Customer returns.** RMA authorizations against shipped orders,
  receiving into quarantine under a dedicated lot, inspection
  dispositions (restock with a future expiry date, quarantine, or
  dispose), and a suggested credit — restocked value less the
  restocking fee — recorded against the issued billing credit note.
- **Pallet exchange pools.** Types with deposits, an append-only
  movement ledger for every pallet crossing the dock, customer
  balances and deposit liability computed from the ledger (negative
  balances are a real state, reported as such), FIFO aging of
  pallets still out, and ledger replay verification.
- **Blast-freeze and tempering jobs.** Chamber-kind and capacity
  guards, lot units committed at scheduling so they cannot be
  promised twice, completion judged by measured core temperature —
  a miss fails the job, holds its lots in quarantine, and charges
  zero — and exact charges by unit, rate, and started hour, invoiced
  through the normal billing run exactly once per job, with void
  releasing the charge for rebilling and an unbilled aging report
  catching jobs finished in an already-invoiced period.
- **Labour roster and tasks.** Workers with hourly rates, shifts
  that snapshot the rate and pay exact overtime (basis points,
  rounded once), and tasks assigned against shifts with a
  one-in-progress-per-worker guard; cost and planned-vs-actual
  throughput reports reconcile with the shift list to the cent.
- **Carrier dock appointments.** Doors and carriers, conflict-free
  booking windows, check-in/loading/departure actuals, no-show
  grace, detention settled at departure in exact cents, and
  utilization, punctuality, and detention reports per carrier.
- **Picking waves.** Orders grouped into waves, released through
  the same FEFO confirmation as plain orders (one short order fails
  alone and retries later), a merged pick list in walk order so
  each slot is visited once, and a labour task raised for the walk.
- **Lot recall.** Scope snapshot of affected lots and customer
  exposure at opening, containment quarantine that stops FEFO
  allocation, notification tracking, and recovery accounting —
  returned, destroyed, or written off — that must balance before
  closure.
- **Spoilage insurance claims.** Policies with deductible and
  aggregate limit, claims declared against damage events with a
  double-recovery guard, excursion and nonconformance evidence,
  approval and payout lifecycle, and recovery and utilization
  reporting in exact cents.
- **Customer contracts.** Validity windows that never overlap,
  volume tiers overriding rate-card prices in billing previews
  field by field, commitment shortfall invoiced through the
  billing run once a month settles (charge-once, void releases),
  and renewal into a successor draft with terms copied.
- **Detention billing.** Dock detention invoiced through the
  normal billing run exactly once per appointment, with the payer
  resolved by operator assignment, then the appointment's
  reference customer, and otherwise reported unassigned — never
  silently billed to a guess.
- **Tax rules.** Jurisdictions with per-charge-kind rates,
  customer tax profiles and exemptions with certificate expiry,
  and a per-kind tax breakdown snapshotted on each invoice so
  issued tax never rewrites when rules change.
- **ABC cycle-count programme.** Locations classed A/B/C by
  movement velocity from the ledger, each class counted on its
  own frequency, due scheduling with labour tasks, and variance
  and compliance analytics with shrinkage kept separate from
  surplus.
- **Customer statement packs.** A deterministic monthly bundle
  per customer — statement, invoices with lines, open balances
  as of period end, credit notes, payments, storage and SLA
  summaries — checksummed, registered, and verifiable, with a
  coverage checklist so no customer is missed at month end.
- **EDI orders.** Inbound 940 warehouse shipping orders staged
  with a per-segment error report and duplicate control-number
  guard, applied to draft orders only when clean, and 945
  shipping advice generated per shipped order.
- **Yard management.** Spots, trailers and containers, stays and
  moves with one vehicle per spot, reefer-plug occupancy with
  unplugged reefers called out, and temperature checks judged
  against a snapshotted setpoint and tolerance.
- **Multi-currency billing.** Rate cards priced in an assigned
  currency, exact rational FX rates with validity windows, the
  base equivalent frozen on the invoice at issue, and revaluation
  and exposure reports over open receivables.
- **Temperature mapping and calibration.** Logger placements
  around a chamber, readings imported as evidence, and a
  pass/fail uniformity verdict from placement means and spread —
  plus calibration plans, an append-only certificate ledger with
  derived results, overdue reporting, and drift tracking per
  sensor.
- **Purchasing and payables.** Suppliers with payment terms,
  purchase orders for consumables, deliveries recorded against
  the order with rejected units kept visible, supplier invoices
  matched three ways (ordered vs received vs invoiced, price
  variance in exact cents), partial payments, and payables aging
  by supplier.
- **Cross-dock.** Receipt lines flagged to bypass storage:
  staging lanes with a dwell SLA, allocation straight from the
  lane to the outbound order, exception holds for short or
  damaged arrivals, divert-to-storage when plans change, and
  throughput with SLA compliance — every unit still explained by
  the movement ledger.
- **Incidents and CAPA.** Incident lifecycle with an append-only
  timeline, corrective and preventive actions with owners and
  due dates, and closure gated on root cause, settled actions,
  and a passed effectiveness check — a failed check reopens the
  investigation instead of closing the paperwork.
- **Customer onboarding.** Checklist templates for licences,
  insurance, food-safety certificates, and tax identity,
  snapshotted into a compliance case per customer; approval,
  suspension, reinstatement, and periodic review behind one
  gate, with a derived block flag naming its reasons and expiry
  alerts before paper lapses.
- **Transport and proof of delivery.** Delivery routes with
  sequenced order stops, manual temperature checks against the
  route band, signed proof of delivery with named exceptions,
  exact-cent route costs priced per stop and unit, and on-time
  reporting against the plan.
- **Rota scheduling and time off.** Immutable rota patterns
  assigned from an anchor date, roster generation that is safe to
  re-run (clashes named, approved leave pre-marked), shift swaps
  re-judged at approval, leave balances as a signed minute
  ledger with monthly accrual and caps, and coverage shortfalls
  against a required headcount per weekday and start time.
- **Fixed assets and depreciation.** A capitalised register
  (compressors, forklifts, racking) with exact-cent cost and
  salvage, straight-line or declining-balance schedules that
  land exactly on salvage, revaluations, disposals with frozen
  gain/loss, book-value reporting as of any date, and a
  depreciation journal accounting can post from.
- **Customer service desk.** Tickets with response and
  resolution deadlines snapshotted from per-priority SLA
  targets, an append-only public/internal thread, first-response
  stamping, auto-reopen on customer reply, once-only CSAT, and
  breach and statistics reporting that never flatters an empty
  population.
- **Budgets and cost centres.** One budget per year planned as
  monthly exact-cent lines per centre and category; approval
  freezes the plan's meaning, later changes need a reason and
  land in a revision ledger, actuals import idempotently by
  reference, and variance plus run-rate forecast surface
  unbudgeted spend as its own row instead of hiding it.
- **Training and competency.** Courses mandatory by worker
  role, sessions with strict capacity, attendance and
  assessment marking, and completion that mints competencies
  only for passes — plus external certificates, a compliance
  matrix naming who is current, expiring, expired, or missing,
  and expiry alerts before paper lapses.
- **Visitors and contractors.** Companies approved before
  their people arrive, contractor insurance checked at the
  gate on the day, pre-registration or atomic walk-in, badge
  check-in and check-out with one holder per badge, an on-site
  board for evacuation, and overstay and compliance reports.
- **Permits to work.** Hot work, confined-space, electrical,
  working-at-height, and cold-room entry under a permit that
  names hazards and controls before issue, holds its chamber
  against overlapping live permits, gates acceptance on every
  isolation point applied, and closes only with a handback
  and isolations restored — with a live board and expiry
  alerts judged against the clock.
- **Document register and retention.** Controlled documents
  with a version ledger, review dates, and worker
  acknowledgements per version; retention policy per category
  derives the disposition date from obsolescence, a legal
  hold blocks disposition whatever the dates say, and a
  category with no policy surfaces instead of disappearing.
- **Risk register.** Likelihood × impact on a 5×5 matrix,
  inherent then residual crediting controls, treatment
  actions with owners and due dates, deliberate acceptance
  that stays on the review cycle, a heat map by effective
  score, and overdue review and action chase lists.
- **Portal access tokens.** Per-customer credentials for whatever
  serves statement packs and SLA bundles: shown once, stored only
  as a SHA-256 hash, scoped to statements/invoices/SLA, with
  expiry, revocation, a per-day rate limit, and an append-only
  access log recording every granted and denied attempt.
- **Webhooks.** Outbound subscriptions to audit-action prefixes
  with HMAC-signed deliveries from an outbox: retry backoff,
  an attempt log, pause/resume, secret rotation, and a test ping
  that scripts can gate on — a dead receiver never blocks
  warehouse work.
- **Report subscriptions.** Daily, weekly, and monthly report
  schedules with a due list naming the exact period each run
  covers and a tiling run ledger — Frostline schedules and
  ledgers, operator tooling produces and sends.
- **API keys.** Operator-issued integration credentials: shown
  once, stored only as a SHA-256 hash, scoped `read`/`write`/
  `admin` with the hierarchy judged at verification, expiry,
  revocation, and a usage counter with last-used stamp.
- **Data retention.** Per-log retention policies over a fixed
  allowlist (portal access log, webhook attempts, sensor
  readings) with a dry-run preview, batched sweeps, and a sweep
  ledger — the audit log and financial tables are unreachable,
  and readings are archive-counts only, never deleted.
- **Operator accounts.** Named humans with `admin`/`operator`/
  `viewer` roles, PBKDF2-hashed passwords, login lockout after
  five failures, hashed session tokens shown once, and an
  append-only login audit that records denied attempts too.
- **Feature flags.** Master switches with deterministic
  percentage rollout and per-site/customer overrides, a
  machine-readable reason for every evaluation, and an
  append-only change history — an unknown flag is off, never an
  error.
- **Notification templates.** Versioned alert wording per channel
  (email, SMS, webhook) with a tiny placeholder grammar judged at
  save time, strict rendering that refuses missing or extra
  variables by name, lenient preview, rollback without rewriting
  history, and archive instead of deletion — Frostline renders,
  operator tooling sends.
- **Scheduled jobs.** A registry and run ledger for recurring
  operator work: interval schedules with a due list, phase-keeping
  catch-up that settles missed intervals in one run, failure
  streaks, and manual early runs — Frostline schedules and
  ledgers, an external timer executes.
- **Address book.** Contacts by kind (customer, supplier, carrier,
  other) with ordered email/phone channels and a primary each, at
  least one channel always, canonical tags, literal search across
  every field, and archive instead of deletion — independent of
  the commercial registers.
- **Saved views.** Named list filters per owner and entity, with
  the filter JSON validated and stored canonically, shared views
  visible to everyone while only the owner edits, and at most one
  default per owner and entity — Frostline stores the filter,
  operator tooling applies it.
- **Units of measure.** Exact rational conversion factors for
  mass, volume, and count — a pound is a fraction of a kilogram,
  never a rounded decimal — with immutable definitions, retire
  instead of deletion, and a standard metric/imperial seed.
- **Holiday calendar.** Global and per-site holidays with yearly
  recurrence, and business-day check/add/count/next judged
  against the calendar instead of guessed.
- **FX reference-rate history.** Published daily rates per ordered
  currency pair as exact decimals with their source, nearest-prior
  lookup so a weekend resolves to the last publication day, and
  conversion with the rounding shown — evidence for reporting,
  separate from the operational rates billing converts at.
- **Site hours and time zones.** Each site publishes its weekly
  opening windows in its own IANA time zone — overnight shifts
  belong to the weekday they start on — and an open check
  answers for any UTC instant, daylight-saving included, with
  when the answer next flips.
- **Holiday packs.** A published holiday list recorded once with
  its source, reviewed as a list, then applied to the global or a
  site calendar — identical entries skip, clashes are reported
  and never overwrite, and re-applying is safe.
- **Dock door blackouts.** Windows when a door must not be
  booked, with the reason recorded — recording over booked
  appointments is refused or reported, and instant/window
  checks answer with an exit code scripts can gate on.
- **Chamber defrost schedules.** Each chamber's weekly defrost
  runs in UTC, overlap-judged across the whole week including
  midnight spill, with disabled runs parked on paper and
  next-run / defrosting checks scripts can gate on.
- **Sensor calibration reminders.** One interval and
  warning-window rule per sensor type, sensors assigned
  to their type, and a due board — never-calibrated
  first, then soonest due — that exits non-zero while
  any sensor is overdue.
- **Chamber energy budgets.** One exact kWh ceiling per
  chamber per month, with a variance board against the
  chamber meters — over, tight, within, unmetered, worst
  first — that exits non-zero while any chamber is over.
- **Dock door maintenance windows.** Planned work on a
  door with its contractor and work order recorded,
  blocking bookings like a blackout until the work is
  completed or called off, with a check scripts can
  gate on.
- **Customer credit holds.** One active hold per
  customer with the reason and amount at risk on the
  record, a check that exits non-zero while a hold is
  in force, and release that keeps the history.
- **Location quarantine zones.** One active hold per
  location with the zone kind, reason, and review date
  on the record, a check that exits non-zero while a
  location is fenced off, and release that keeps the
  history.
- **Supplier quality holds.** One active hold per
  supplier with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while a supplier is fenced off from new
  orders, and release that keeps the history.
- **Chamber access holds.** One active hold per
  chamber with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while a chamber is fenced off from entry
  and stock movement, and release that keeps the
  history.
- **Dock door access holds.** One active hold per
  dock door with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while a door is fenced off from bookings,
  and release that keeps the history.
- **Sensor holds.** One active hold per sensor with
  the category, severity, reason, and review date on
  the record, a check that exits non-zero while a
  sensor's readings must not be trusted, and release
  that keeps the history.
- **Customer holds.** One active service hold per
  customer with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while a customer must not be served, and
  release that keeps the history.
- **Location holds.** One active access hold per
  location with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while a slot must not be used, and
  release that keeps the history.
- **Asset holds.** One active service hold per
  asset with the category, severity, reason, and
  review date on the record, a check that exits
  non-zero while an asset must not be operated,
  and release that keeps the history.
- **Vehicle holds.** One active roadworthiness
  hold per vehicle with the category, severity,
  reason, and review date on the record, a check
  that exits non-zero while a vehicle must not
  roll, and release that keeps the history.
- **Pallet holds.** One active pool hold per
  pallet type with the category, severity,
  reason, and review date on the record, a check
  that exits non-zero while a pool must not be
  issued, and release that keeps the history.
- **Container holds.** One active cargo hold per
  container with the category, severity, reason,
  and review date on the record, a check that
  exits non-zero while a box must not be
  handled, and release that keeps the history.
- **Operational safety.** Verified backups with a checksum manifest,
  a `doctor` health check, a `health` verdict and `metrics` KPIs
  (table, JSON, or Prometheus text) for supervisors, opt-in
  structured logging and redacted error tracking (webhook and/or
  Sentry), and an
  append-only audit log naming the actor behind every state change,
  with filtered inspection, redacted exports for auditors, activity
  summaries, retention reporting, integrity checks, and a
  tamper-evident hash-chained export whose verification names the
  altered line.
- **Scriptable.** Every command accepts `--json` for
  machine-readable output and `--actor NAME` for the audit log, and
  failures exit with stable, documented codes.

## Install

Frostline needs Python 3.10 or newer. On Windows it also installs
tzdata, the time-zone database Windows does not ship; on other
platforms it has no runtime dependencies.

```bash
pip install .
frostline --version
frostline --help
```

For development:

```bash
pip install -e ".[dev]"
make check        # lint, strict type check, tests with coverage
```

## Quick start

The sequence below builds a small frozen-food operation end to end:
a freezer, a sensor, a customer, a delivery of peas, and an order
shipped against it. It is executed verbatim by
`tests/test_docs_examples.py`, so it cannot silently rot.

```bash
# Point Frostline at a database file (created on first use) and say
# who is operating, for the audit log.
export FROSTLINE_DB=warehouse.db
export FROSTLINE_ACTOR=sam

# A freezer chamber held between -25 and -18 C, target -21 C,
# with one sensor and two locations. The excursion grading
# thresholds come from your site policy (here: 2 degrees out of
# band is minor, 5 is major, and 240 sustained minutes escalate
# a grade) and are never guessed. State each location kind
# yourself (pallet here, quarantine for the hold slot); Frostline
# never guesses what a slot is.
frostline chamber add FZ-01 --name "Freezer 1" --kind freezer --min-temp -25 --max-temp -18 --target-temp -21 --severity-minor-limit 2 --severity-major-limit 5 --severity-sustained-minutes 240
frostline sensor add FZ-01-S1 --chamber FZ-01
frostline reading add FZ-01-S1 --temp -20.4
frostline location add A-01-1 --chamber FZ-01 --kind pallet --aisle A --rack 01 --level 1 --capacity 500
frostline location add Q-01 --chamber FZ-01 --kind quarantine --capacity 100

# A customer and the product they store here. The allowed chamber
# kinds come from the product specification (freezer for these
# peas); a product whose kinds were never stated is refused at
# putaway, so state them when you register the product.
frostline customer add ACME --name "Acme Foods" --email ops@acme.example --terms-days 30 --credit-limit 5000.00
frostline product add ACME PEAS-1KG --name "Frozen peas 1 kg" --unit case --temp-class frozen --allowed-chamber-kinds freezer --shelf-life-days 365 --weight-grams 12000

# Book the delivery, then arrive, unload, put away, and complete it.
frostline receipt create RCV-1001 --customer ACME --dock-door D3 --carrier ColdHaul --line PEAS-1KG:LOT-2601:100:2027-06-30
frostline receipt arrive RCV-1001 --dock-door D3
frostline receipt start RCV-1001
frostline receipt receive RCV-1001 --line 1 --qty 100 --location A-01-1
frostline receipt complete RCV-1001

# Order 40 cases. Confirming reserves stock FEFO; the pick list
# shows allocation 1, which we pick, pack, and ship.
frostline order create ORD-2001 --customer ACME --line PEAS-1KG:40
frostline order confirm ORD-2001
frostline order pick-list ORD-2001
frostline order pick ORD-2001 1
frostline order pack ORD-2001
frostline order ship ORD-2001 --carrier ColdHaul --tracking CH-8841

# What is left, proof the ledger reconciles, and the site summary.
frostline stock list --customer ACME
frostline movement verify
frostline report dashboard
frostline doctor
```

An out-of-range reading, for contrast, opens an excursion:

```bash
frostline reading add FZ-01-S1 --temp -12.0
frostline excursion list --status open
```

See the [operator guide](docs/operator-guide.md) for the full
workflows behind these commands, including the billing run.

## Command map

| Area | Groups | What they do |
|---|---|---|
| Facility | `chamber`, `sensor`, `reading`, `excursion`, `location`, `monitor` | Rooms, temperature evidence, alerts, storage slots, sensor health and compliance analytics |
| Sites | `site`, `transfer` | Physical cold stores, chamber assignment, inter-site transfers with in-transit accounting |
| Catalog | `customer`, `product` | Who stores what, and at what temperature class |
| Inventory | `lot`, `stock`, `movement` | Expiry-dated lots, positions, the signed ledger |
| Flow | `receipt`, `order`, `count`, `count-policies`, `damage`, `expiry`, `returns`, `edi`, `crossdock`, `transport` | Goods in, goods out, counts and the ABC count programme, quarantine, sweeps, customer returns (RMA), EDI 940 staging and 945 advice, cross-dock staging lanes and direct dispatch, delivery routes and proof of delivery |
| Pallets & work | `pallets`, `tempering` | Exchange-pool ledger, balances and deposit liability; blast-freeze/temper jobs with quality hold and charge-once billing |
| Workforce, dock & yard | `labour`, `scheduling`, `dock`, `yard` | Workers, shifts with exact pay, task assignment; rota patterns, roster, swaps, leave balances, coverage; carrier appointments, detention billing, punctuality; yard spots, vehicles, reefer checks |
| Picking, recall, claims | `waves`, `recall`, `claims` | Wave picking over FEFO allocation; lot recall containment and recovery; spoilage insurance policies and claims |
| Quality | `quality`, `incidents`, `onboarding`, `servicedesk`, `training`, `visitors`, `permits`, `documents`, `risks` | HACCP checklists, inspections, nonconformances, corrective actions; incident management and CAPA; customer compliance onboarding; support tickets with SLA targets and CSAT; training courses, sessions, and competency compliance; visitor and contractor gate management; permits to work with isolation gates; document register, retention, and legal hold; risk register with heat map |
| Maintenance | `maintenance`, `mapping` | Equipment, preventive plans, work orders, downtime, calibration; temperature mapping studies and the calibration programme |
| Planning | `plan`, `forecast` | Replenishment, slotting, dock doors, task queue, capacity projection; demand forecast, stock-out risk, backtest (read-only) |
| Money | `rate`, `contracts`, `tax`, `currency`, `invoice`, `payment`, `credit`, `statement`, `dunning`, `billing`, `purchasing`, `assets`, `budgets` | Rate cards, contract volume tiers and shortfall billing, jurisdiction tax rules, multi-currency FX, invoicing, credit notes, statements, overdue chasing, prorated and recurring billing; suppliers, purchase orders, three-way match, payables; fixed-asset register and depreciation; cost centres, annual budgets, actuals, variance |
| Service levels | `sla`, `portal` | Customer targets, breach reports, verifiable portal bundles, monthly statement packs, and scoped portal access tokens |
| Energy | `energy` | Meters, cumulative readings, tariffs, consumption, cost allocation, efficiency |
| Insight | `report`, `report-subscriptions`, `export`, `import`, `snapshot`, `label`, `feed` | Dashboards, scheduled report subscriptions with a run ledger, CSV and JSON interchange, labels, system feeds |
| Safety | `backup`, `doctor`, `audit`, `health`, `metrics`, `log`, `webhooks`, `api-keys`, `retention`, `operators`, `flags`, `templates`, `jobs`, `contacts`, `views`, `units`, `holidays`, `fx-history`, `site-hours`, `holiday-packs`, `blackouts`, `defrost`, `calibration-reminders`, `chamber-budgets`, `door-maintenance`, `credit-holds`, `quarantine`, `supplier-holds`, `chamber-holds`, `door-holds`, `sensor-holds`, `customer-holds`, `location-holds`, `asset-holds`, `vehicle-holds`, `pallet-holds`, `container-holds`, `site-holds` | Verified backups, health verdict, KPI metrics, structured logging, audit inspection, hash-chained export, signed webhook deliveries, scoped integration keys, log-retention sweeps, operator accounts and sessions, feature flags, versioned notification templates, scheduled-jobs registry, address book, saved views, exact unit conversions, holiday calendar, FX reference-rate history, site opening hours, holiday packs, dock door blackouts, chamber defrost schedules, sensor calibration reminders, chamber energy budgets, dock door maintenance windows, customer credit holds, location quarantine zones, supplier quality holds, chamber access holds, dock door access holds, sensor holds, customer holds, location holds, asset holds, vehicle holds, pallet holds, container holds, site holds |

The [CLI reference](docs/cli-reference.md) lists every subcommand
with its key options and an example.

## Configuration

Frostline is configured by command line and environment variables;
there is no config file to drift out of sync.

| Setting | Where | Meaning |
|---|---|---|
| `--db PATH` | global option | SQLite database file |
| `FROSTLINE_DB` | environment | Default database file (`frostline.db` if unset) |
| `--actor NAME` | global option, any subcommand | Operator recorded in the audit log |
| `FROSTLINE_ACTOR` | environment | Default actor (`operator` if unset) |
| `--json` | global option, any subcommand | Machine-readable output |
| `--log-level LEVEL` | global option | Enable structured logging (`DEBUG`…`CRITICAL`); off unless set |
| `--log-format json\|human` | global option | Log record format (default `human`) |
| `--log-file PATH` | global option | Log to this file instead of stderr |
| `FROSTLINE_LOG_LEVEL` / `_FORMAT` / `_FILE` | environment | Same three logging settings; flags beat the environment |
| `FROSTLINE_ERROR_WEBHOOK_URL` | environment | Opt-in redacted error reports to an HTTP(S) webhook; off when unset |
| `FROSTLINE_ERROR_WEBHOOK_TOKEN` / `_TIMEOUT_SECONDS` | environment | Bearer token header and send timeout for error reports |
| `FROSTLINE_SENTRY_DSN` | environment | Opt-in Sentry error tracking: failed commands sent as redacted envelopes to the project DSN; off when unset |

Global options are accepted before or after the subcommand, so both
`frostline --json chamber list` and `frostline chamber list --json`
work. Codes (chambers, locations, customers, SKUs, references) are
case-insensitive on input and stored in one canonical upper case.

Exit codes are stable and safe to branch on in scripts: `0` success,
`2` validation, `3` not found, `4` conflict, `5` wrong state, `6`
insufficient stock, `7` capacity, `8` database problem, `1` anything
else. Errors print as a single `error: ...` line on stderr.

## Concepts

- **Chambers** are temperature-controlled rooms (`chiller`,
  `freezer`, `blast`, `ambient`) with a permitted band and a target.
  **Sensors** report **readings**; a reading outside the band opens
  an **excursion** (`open` → `acknowledged` → `resolved`). Returning
  to range stamps the end time but does not auto-resolve: a human
  still has to say what happened.
- **Locations** are pallet, shelf, bulk, quarantine, or dock slots
  inside a chamber. `capacity 0` means uncapacitated bulk space.
- **Customers** own **products**; a product has a temperature class
  (`frozen`, `chilled`, `ambient`) and the allowed chamber kinds the
  operator states from the product specification — putaway refuses
  a product whose kinds were never stated instead of guessing them
  from the class. Physical stock arrives as **lots** with
  expiry dates, and picking allocates first-expired-first-out.
- **Receipts** bring stock in against an expected delivery;
  **orders** reserve, pick, pack, and ship it out. Every quantity
  change is a **movement** and an audit entry.
- **Billing** charges storage per unit-day plus handling, from a
  rate card, in integer cents with tax in basis points.

The [data model](docs/data-model.md) describes the entities,
relationships, and invariants in full.

## Data safety

- Timestamps are stored in UTC as ISO 8601; naive local times are
  rejected so excursion evidence stays unambiguous across
  daylight-saving changes.
- Each business operation runs in one database transaction: a
  half-picked order or half-posted invoice cannot persist.
- The audit log is append-only and records actor, action, and record
  for every state change.
- `frostline backup create` writes a verified copy of the database
  with a SHA-256 manifest; `frostline backup restore` refuses a
  corrupt or newer-schema backup and keeps a safety copy of what it
  replaces. `frostline doctor` checks integrity and consistency.
- A database created by a newer Frostline is refused rather than
  silently misread.

The [troubleshooting guide](docs/troubleshooting.md) covers common
errors, every doctor finding, the backup/restore runbook, and the
excursion response playbook.

## Documentation

- [Tutorial](docs/tutorial.md) — one worked scenario from empty
  database to month-end billing, executed by the test suite.
- [Operator guide](docs/operator-guide.md) — day-in-the-life
  workflows from setup to month end.
- [CLI reference](docs/cli-reference.md) — every command, its key
  options, and an example.
- [Data model](docs/data-model.md) — entities, invariants, the
  movement ledger, and exactness rules.
- [Troubleshooting](docs/troubleshooting.md) — errors, doctor
  findings, backup/restore, excursion playbook.
- [Architecture](docs/architecture.md) — layers and design rules for
  contributors. See also [CONTRIBUTING.md](CONTRIBUTING.md).

## Development

```bash
pip install -e ".[dev]"
make test         # pytest
make lint         # ruff check + format check
make typecheck    # mypy --strict
make coverage     # tests with coverage (floor: 90%)
make check        # all of the above
```

The design rules that keep Frostline trustworthy — integer cents,
milli-degree temperatures, UTC timestamps, one transaction per
operation, stock changes as movements — are listed in
[CONTRIBUTING.md](CONTRIBUTING.md). Please do not break them without
a discussion first.

## Roadmap

Demand forecasting, customer service-level reporting with portal
export bundles, energy metering with cost allocation, customer
returns, pallet exchange pools, blast-freeze/tempering jobs with
billing-run invoicing, audit inspection, labour roster and tasks,
carrier dock appointments, picking waves, lot recall, spoilage
insurance claims, customer contracts with volume tiers and
shortfall invoicing, detention invoiced through billing,
jurisdiction tax rules, the ABC cycle-count programme, customer
statement packs, EDI 940/945 order interchange, yard management
with reefer checks, multi-currency rate cards with exact FX,
temperature mapping studies with a calibration programme,
purchasing with three-way match and payables aging,
cross-dock staging lanes, incident management with CAPA,
customer compliance onboarding, transport routes with
proof of delivery, rota scheduling with leave balances,
fixed-asset depreciation, a customer service desk with
SLA targets, budgets with cost centres and variance
reporting, training and competency records, visitor and
contractor management, permits to work, a document register
with retention and legal hold, a risk register, scoped
portal access tokens, signed webhook subscriptions, a
tamper-evident audit hash chain, scheduled report
subscriptions, scoped API keys, log-retention sweeps, operator
accounts with login sessions, feature flags, versioned
notification templates, the scheduled-jobs registry, the
address book, saved views, units of measure, the holiday
calendar, FX reference-rate history, site opening hours,
holiday packs, dock door blackouts, chamber defrost
schedules, sensor calibration reminders, chamber
energy budgets, dock door maintenance windows,
customer credit holds, location quarantine zones,
supplier quality holds, chamber access holds,
dock door access holds, sensor holds, customer
holds, location holds, asset holds, vehicle
holds, pallet holds, container holds, and site holds have
shipped (see Features).
Directions under consideration, none of which exist in the CLI yet:
interval (smart-meter) energy data with time-of-use tariffs,
holiday-aware forecasting, historical excursion-exposure
reconstruction from the movement ledger, and a served customer
portal on top of the export bundle. The guides above document
only what ships.

## License

Proprietary. See `LICENSE`.

## Not connected

Measured at commit `4269215`: starting from the screen modules
(`webui*.py`, `commands_web`) and the command modules behind the
working-day commands above (`chamber`, `sensor`, `reading`,
`excursion`, `location`, `customer`, `product`, `receipt`,
`order`, `stock`, `movement`, `report`, `doctor`, `backup`,
`import`, `export`, `rate`, `invoice`, `payment`), and following
imports through `src/frostline`, **553 of 986 modules are reached**
by the screen or the working day. The other 433 exist and are
tested, but a user following the working day never reaches them
yet. Nothing here is deleted; each area below is either connected
to the day with its real rule and source, or stays listed here.

- Other command groups (`commands_*`, 78 modules) — command-line
  groups outside the working day; not reachable from the screen
  or the day yet.
- Observability and error tracking (30) — logging, metrics, and
  error-reporting internals behind the day, not a user step.
- Billing extras (18) — credit notes, dunning, statements, and
  recurring runs beyond the day's preview, issue, and payment.
- Quality (15) — HACCP checklists, inspections, and corrective
  actions; not part of the working day yet.
- Cycle counts (16) — blind counts and count policies; not part
  of the working day yet.
- Budgets (11) — cost centres, budgets, and variance; not
  connected to the day yet.
- Customer onboarding (11) — compliance onboarding checks; not
  connected to the day yet.
- Multi-site operation (11) — sites and inter-site transfers;
  not connected to the day yet.
- Claims (10) — spoilage insurance policies and claims; not
  connected to the day yet.
- Documents (10) — document register, retention, and legal
  hold; not connected to the day yet.
- Customer portal (10) — portal bundles and access tokens; not
  connected to the day yet.
- Training (10) — courses, sessions, and competency records;
  not connected to the day yet.
- Audit extras (9) — audit export, filters, and hash-chain
  verification beyond the day's audit log.
- Maintenance (9) — equipment, preventive plans, and work
  orders; not connected to the day yet.
- Planning (9) — replenishment, slotting, and capacity
  projection; not connected to the day yet.
- Risk register (9) — risks and heat map; not connected to the
  day yet.
- EDI feeds (8) — fixed-width shipment and order interchange;
  not connected to the day yet.
- Incidents (8) — incident management and CAPA; not connected
  to the day yet.
- Permits to work (8) — permits and isolation gates; not
  connected to the day yet.
- Scheduling (8) — rota patterns, roster, swaps, and leave; not
  connected to the day yet.
- Visitors (8) — visitor and contractor gate management; not
  connected to the day yet.
- Webhooks (8) — signed webhook subscriptions and deliveries;
  not connected to the day yet.
- Operator sessions (7) — operator accounts and login sessions;
  the screen uses the operator name only.
- Wave picking (7) — wave picking over FEFO allocation; the day
  picks per order.
- Cross-dock (6) — staging lanes and direct dispatch; not
  connected to the day yet.
- Dock appointments (6) — carrier appointments and detention;
  not connected to the day yet.
- Tempering (6) — blast-freeze and temper jobs; not connected
  to the day yet.
- Transport (6) — delivery routes and proof of delivery; the
  day ships with carrier and tracking only.
- Energy (5) — meters, tariffs, and cost allocation; not
  connected to the day yet.
- Forecasting (5) — demand forecast and backtest; not connected
  to the day yet.
- Monitoring extras (5) — sensor-health detectors beyond the
  day's readings, alerts, and temperature proof.
- Yard (5) — yard spots, vehicles, and reefer checks; not
  connected to the day yet.
- Pallets (4) — exchange-pool ledger and deposit liability; not
  connected to the day yet.
- Report extras (4) — report subscriptions and scheduled runs
  beyond the day's dashboard.
- Returns (4) — customer returns (RMA); not connected to the
  day yet.
- Service desk (4) — support tickets and SLA targets; not
  connected to the day yet.
- Service levels (4) — per-customer SLA evaluation; not
  connected to the day yet.
- Notification templates (4) — versioned message templates; not
  connected to the day yet.
- FX history (3) — exchange-rate history; the day prices in one
  currency from the price list.
- Interchange extras (3) — snapshot and feed formats beyond
  the day's CSV import.
- Labour (3) — workers, shifts, and pay; not connected to the
  day yet.
- Purchasing (3) — suppliers, purchase orders, and payables;
  not connected to the day yet.
- Saved views (3) — saved list views; not connected to the
  screen yet.
- Contracts (2) — contract volume tiers and shortfall billing;
  not connected to the day yet.
- Currency (2) — multi-currency rate cards; not connected to
  the day yet.
- Temperature mapping (2) — mapping studies and calibration
  programme; not connected to the day yet.
- Recall (2) — lot recall containment and recovery; not
  connected to the day yet.
- Single modules (14) — fixed assets, authorisation, dock
  blackouts, calibration reminders, chamber energy budgets,
  the command-line loader itself, dock maintenance windows,
  holds, holiday packs, snapshots, tax rules, units of
  measure, and the package entry points; none is a step in the
  working day yet.
