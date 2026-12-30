# Operator guide

This guide walks through a working day at a frozen-food 3PL running
Frostline: setting the site up, receiving a delivery, shipping an
order, counting and quarantining stock, and closing the month with
invoices. Every command shown exists; run any of them with `--help`
for the full option list, or see the [CLI reference](cli-reference.md).

Conventions used throughout:

- `export FROSTLINE_DB=warehouse.db` once per shell, so commands do
  not repeat `--db`. Use a real path on the warehouse machine, and
  back it up (see [month end](#month-end-and-backups)).
- `export FROSTLINE_ACTOR=sam` with your own name. It lands in the
  audit log on every change you make; shared logins make the audit
  trail worthless.
- Authorization enforcement is off unless you opt in. With
  `export FROSTLINE_REQUIRE_AUTH=1`, every command needs a session
  token (`export FROSTLINE_SESSION=...` after `operators login`) or
  an API key (`FROSTLINE_API_KEY`): viewers only read, operators
  mutate, and only admins manage operator accounts and API keys.
  Refusals exit with code 9. Create the first admin and log in
  before turning it on.
- Codes are case-insensitive (`fz-01` finds `FZ-01`) and stored in
  upper case. Money is typed as money (`5000.00`), temperatures as
  Celsius (`-18.5`), timestamps as UTC ISO 8601 (`2026-12-26T04:30:00Z`)
  or a bare date. Naive local times are rejected on purpose.
- Add `--json` to any command when a script, not a person, is
  reading the output.

## 1. Set up the site

### Chambers and sensors

A chamber is a temperature-controlled room with a permitted band and
a target. Kinds are `chiller`, `freezer`, `blast`, and `ambient`.
Creating one also asks for your site's excursion grading policy —
how far beyond the band is `minor`, how far is `major` (beyond that
`critical`), and how long sustained before the grade escalates.
No standard sets these numbers, so Frostline does not invent them;
the values below are this site's stated policy, yours will differ.

```bash
frostline chamber add FZ-01 --name "Freezer 1" --kind freezer \
    --min-temp -25 --max-temp -18 --target-temp -21 \
    --severity-minor-limit 2 --severity-major-limit 5 \
    --severity-sustained-minutes 240
frostline chamber add CH-01 --name "Chiller 1" --kind chiller \
    --min-temp 0 --max-temp 5 --target-temp 2.5 \
    --severity-minor-limit 1 --severity-major-limit 3 \
    --severity-sustained-minutes 120
frostline chamber list
frostline chamber summary FZ-01
```

Mount sensors and record their calibration state. A sensor with no
calibration due date shows up in the due report as never calibrated,
so fill these in.

```bash
frostline sensor add FZ-01-S1 --chamber FZ-01 --name "North wall" \
    --last-calibrated-at 2026-11-01T09:00:00Z
frostline sensor calibration-due --within-days 30
frostline sensor calibrate FZ-01-S1 --interval-days 180
```

Record readings as they come in, by hand, from a probe, or by CSV
import (see [importing data](#importing-and-exporting-data)).

```bash
frostline reading add FZ-01-S1 --temp -20.4
frostline reading list --chamber FZ-01 --out-of-range
frostline reading history --chamber FZ-01 --since 2026-12-25
```

If a reading falls outside the chamber band, Frostline opens an
excursion graded `minor`, `major`, or `critical` by the grading
thresholds you stated for that chamber. A chamber whose grading was
never stated (for example one imported without it) records
excursions as `ungraded` until you state all three thresholds with
`chamber update`; the incident is still recorded and worked the
same way, just without an invented grade. Work it like this:

```bash
frostline excursion list --status open
frostline excursion show 3
frostline excursion ack 3 --note "Door seal iced; engineer called"
# ... temperature back in band, engineer gone ...
frostline excursion resolve 3 --note "Seal replaced; product core temps checked, all below -18"
frostline excursion report --chamber FZ-01 --since 2026-12-01
```

Returning to range stamps the excursion's end time but never
auto-resolves it: resolution requires acknowledgement first and a
note saying what happened. The full playbook is in
[troubleshooting](troubleshooting.md#excursion-response-playbook).

Taking a chamber out of service: `--status maintenance` while work
is done, `--status decommissioned` when it is gone for good.
Decommissioning is refused while sensors are still active or
excursions unresolved, and it is terminal.

```bash
frostline chamber update FZ-01 --status maintenance
frostline chamber update FZ-01 --status active
```

### Locations

Locations are the slots stock sits in: `pallet`, `shelf`, `bulk`,
`quarantine`, and `dock`. Capacity is in units; `0` means
uncapacitated bulk space. Lay out a whole rack range at once — the
batch is all-or-nothing, so a code that already exists rejects the
whole layout instead of half-creating it.

```bash
frostline location bulk-add --chamber FZ-01 --aisle A --racks 1-12 \
    --levels 1-4 --capacity 40
frostline location add Q-01 --chamber FZ-01 --kind quarantine --capacity 100
frostline location add DOCK-3 --chamber FZ-01 --kind dock
frostline location list --chamber FZ-01
frostline location occupancy --chamber FZ-01
frostline location find --chamber FZ-01 --units 30 --kind pallet
```

Always keep at least one quarantine location per chamber: damaged
and expired stock needs somewhere to go that is not a pick face.

### Customers and products

```bash
frostline customer add ACME --name "Acme Foods" \
    --email ops@acme.example --terms-days 30 --credit-limit 5000.00
frostline product add ACME PEAS-1KG --name "Frozen peas 1 kg" \
    --unit case --temp-class frozen \
    --allowed-chamber-kinds freezer,blast \
    --shelf-life-days 365 --weight-grams 12000
frostline customer summary ACME
frostline product summary ACME PEAS-1KG
```

Where a product may live is stated per product, from its
specification: `--allowed-chamber-kinds` names the chamber kinds
that may hold it, and putaway into any other kind is refused with
the stated kinds named. Frostline may suggest kinds from the
temperature class (frozen peas: freezer or blast), but the
suggestion is only a starting point — the stated list is what is
enforced, and a product whose kinds were never stated is refused
at putaway until they are. Dock and quarantine locations are
exempt (transit and isolation).

Suspend a customer to stop new business without losing history;
closing is terminal. A credit limit of `0` means "not configured"
and disables the credit guard described below.

```bash
frostline customer status ACME suspended
frostline customer status ACME active
```

## 2. Receive a delivery

Book the expected delivery when the customer sends the ASN, under
the authorization number on its paperwork — every receiving carries
one, and booking the same number twice is refused. One
`--line SKU:LOT:QTY[:EXPIRY]` per expected lot. Lines can still be
added while the receipt is `expected` or `arrived`.

```bash
frostline receipt create AUTH-1001 --customer ACME --dock-door D3 \
    --carrier ColdHaul --expected-at 2026-12-26 \
    --line PEAS-1KG:LOT-2601:100:2027-06-30 \
    --line PEAS-1KG:LOT-2602:50:2027-03-31
frostline receipt schedule
```

When the truck is on the door, arrive it and start unloading. Then
receive against each line by its line id (shown by `receipt show`),
naming the putaway location for good units. Ask for a suggestion if
you do not have a slot in mind — suggestions rank locations already
holding the same lot or product first, then free space.

```bash
frostline receipt arrive AUTH-1001 --dock-door D3
frostline receipt start AUTH-1001
frostline receipt show AUTH-1001
frostline receipt suggest-putaway AUTH-1001 --line 1 --qty 100
frostline receipt receive AUTH-1001 --line 1 --qty 100 --location A-01-1
```

Damaged units are received in the same step but land in quarantine,
in a sibling lot (`LOT-2601-DMG`) with an open damage event, so the
good lot is never quarantined by association:

```bash
frostline receipt receive AUTH-1001 --line 2 --qty 47 --location A-01-2 \
    --damaged 3 --damaged-location Q-01 \
    --damage-reason "Forklift puncture, cases crushed"
```

Guards you will meet, all deliberate:

- Receiving more than expected is refused unless `--allow-over`.
- A lot whose expiry is already past is refused at booking and again
  at receiving unless `--allow-expired` — short-dated goods are a
  decision, not an accident.
- A lot code that already exists with a different expiry date is a
  conflict; the date FEFO relies on is never silently overwritten.
- Suspended or closed customers cannot book receipts, and
  discontinued products cannot be lined.

Complete when every line is fully counted. A short delivery can be
short-closed, but only with a note — that note is the evidence for
the carrier claim. A receipt cannot be cancelled once any unit has
landed; short-close it and handle the goods through inventory.

```bash
frostline receipt complete AUTH-1001
frostline receipt complete AUTH-1002 --short-close \
    --note "12 cases short against ASN; driver signed the count"
frostline receipt discrepancies --from 2026-12-01 --to 2026-12-31
```

## 3. Ship an order

Create the order as a draft, then confirm it. Confirmation reserves
stock first-expired-first-out across lots and locations, all or
nothing: if any line is short, nothing is reserved and the error
names the product and the shortfall. `--partial` reserves what
exists and reports the shortfalls instead. If the customer is over
their credit limit, confirmation is refused unless
`--override-credit`, which is recorded in the audit log with your
name on it.

```bash
frostline order create ORD-2001 --customer ACME \
    --ship-at 2026-12-27 --carrier ColdHaul --priority 5 \
    --line PEAS-1KG:40
frostline order confirm ORD-2001
frostline order pick-list ORD-2001
```

The pick list is in warehouse-walk order (chamber, aisle, rack,
level). Pick each allocation by id; `--qty` picks part of one and
splits the remainder for later. If the slot holds less than was
reserved, say so with `short-pick`: the good units are picked and
the missing remainder is written off the books with a reason, so
stock stops promising units that are not there.

```bash
frostline order pick ORD-2001 1
frostline order pick ORD-2001 2 --qty 10
frostline order short-pick ORD-2001 3 7 --reason "2 cases water-damaged"
```

Pack when everything is picked. Lines that came up short block
packing unless short-closed with `--allow-short` and a note. Then
ship with carrier and tracking, and mark delivered when the POD
comes back.

```bash
frostline order pack ORD-2001
frostline order ship ORD-2001 --carrier ColdHaul --tracking CH-8841
frostline order deliver ORD-2001
frostline order list --status confirmed
frostline order overdue
frostline order fill-rate --from 2026-12-01 --to 2026-12-31
```

Cancelling a draft, confirmed, or picking order releases its
reservations and returns picked units to their locations exactly.
Packed and shipped orders cannot be cancelled — that stock has left
the building or is about to.

Before confirming a large order, check the FEFO plan and the stock
position without changing anything:

```bash
frostline stock plan-fefo --customer ACME --sku PEAS-1KG --qty 40
frostline stock show --customer ACME --sku PEAS-1KG
frostline lot expiring --within-days 30
```

## 4. Counts, damage, and expiry

### Cycle counts

Count a location blind: the sheet hides expected quantities so the
counter counts what is there, not what the system hopes is there.
Completing applies the variances as signed ledger corrections. If a
count would take a position below its reserved quantity, completion
is refused outright rather than clamped — somebody's order is
promised against those units, and that needs a human decision.

```bash
frostline count due --days 90
frostline count start A-01-1 --by sam
frostline count blind 1
frostline count record 1 --lot ACME:PEAS-1KG:LOT-2601 --qty 58
frostline count show 1
frostline count complete 1
frostline count accuracy --from 2026-12-01 --to 2026-12-31
```

Lots found that were not expected are recorded the same way (they
start from an expected quantity of zero). `--allow-uncounted` on
complete closes a count with lines nobody counted; use it sparingly
and say why in `--note`.

### Damage

Report damage where it is found. Disposition `quarantine` moves the
units to a quarantine location (named, or the best fit in the same
chamber); `dispose` and `return` take them out of stock with a
ledger row saying why. Reserved units are never damaged out from
under an order.

```bash
frostline damage report --lot ACME:PEAS-1KG:LOT-2601 \
    --location A-01-1 --qty 3 --reason "Crushed cases" \
    --disposition quarantine
frostline damage list --status open
frostline damage quarantine
frostline damage resolve 1 --note "Customer accepted destruction; cert filed"
frostline damage summary --since 2026-12-01 --until 2026-12-31
```

Releasing a lot from quarantine requires no open damage events and
a reason; `--to` moves the units back to a working location.

```bash
frostline expiry release ACME:PEAS-1KG:LOT-2601 \
    --reason "QA cleared after core-temp check" --to A-02-1
```

### Expiry

A lot is expired when its date is strictly before today — goods
dated today can still ship today. Sweep regularly: expired lots are
marked and their unreserved stock moved to quarantine (or flagged
in place if quarantine has no room). Units reserved on expired lots
are never touched silently; the sweep reports them as red flags with
their allocation ids so the orders can be re-planned.

```bash
frostline expiry near --days 30
frostline expiry sweep
frostline expiry stock
frostline expiry dispose-expired --yes
```

Disposal requires `--yes` and still leaves reserved units alone.

## 5. Billing run

Rate cards price storage per unit-day plus receiving, picking, and
shipping handling, with an optional minimum charge and tax in basis
points (875 = 8.75%). A customer card beats the site default; among
cards of the same scope, the latest effective date wins. Prices are
typed as money and stored as exact cents.

```bash
frostline rate add --name "Acme 2026" --customer ACME \
    --from 2026-01-01 --storage 0.10 --receiving 0.50 \
    --picking 0.30 --shipping 5.00 --min-charge 25.00 --tax-bps 1000
frostline rate resolve ACME --on 2026-12-31
```

Preview a period before invoicing it. Storage is reconstructed day
by day from the movement ledger — units received on a day are
charged for that day, units picked on a day are not — so the number
can be explained lot by lot. An invoice is only for a finished
period, so preview December on 2026-12-31 as an estimate until
today, then generate it next morning, 2027-01-01, once December
has finished; generating a period ending today or later is
refused. Generating the same customer and period twice is refused
while a non-void invoice overlaps it; `--force` overrides the
overlap, never the finished-period rule, and the overlap will be
visible to anyone who looks.

```bash
# 2026-12-31: preview the open period, estimate until today
frostline invoice preview ACME --start 2026-12-01 --end 2026-12-31
# 2027-01-01, next morning: generate the finished period
frostline invoice generate ACME --start 2026-12-01 --end 2026-12-31
frostline invoice show INV-2026-0001
frostline invoice adjust INV-2026-0001 -12.50 \
    --description "Goodwill credit for late putaway"
frostline invoice issue INV-2026-0001
```

Adjustments are draft-only and tax is recomputed at the original
rate. Issuing sets the due date from the customer's terms. Record
payments as they arrive; partial payments are fine, overpayment is
rejected with the exact balance (credit belongs on a future invoice
as an adjustment). Voiding is blocked once any payment exists. A
voided invoice stays in its issue month on the revenue report and
the customer statement, with a reversing line in the void month,
so a closed month never changes. Credit notes reverse revenue in
their issue month the same way; they carry no net/tax split, so
the full note amount reverses revenue and tax is not adjusted.

```bash
frostline payment add INV-2026-0001 250.00 --method bank \
    --reference TXN-8841
frostline payment list --customer ACME
frostline invoice balance ACME
frostline invoice overdue-sweep
frostline invoice aging
frostline invoice revenue --from-month 2026-01 --to-month 2026-12
```

## 6. Reports customers ask for

```bash
frostline report dashboard
frostline report occupancy
frostline report compliance --from 2026-12-01 --to 2026-12-31
frostline report throughput --from 2026-12-01 --to 2026-12-31
frostline report statement ACME
frostline report valuation
```

The statement is the document a 3PL sends its clients: products,
lots, units, and earliest expiry per customer. Compliance reports
readings in range and excursion minutes per chamber over a window —
the evidence pack when a customer asks whether their goods stayed
cold.

## 7. Multi-site transfers

One database can run several physical cold stores. Register each
site and assign its chambers; chambers without a site keep working
and show up in an `(unassigned)` bucket in site reports. The site
timezone is a label for humans — timestamps stay UTC.

```bash
frostline site add EAST --name "East depot" --timezone Africa/Cairo \
    --city "Port Said" --country Egypt
frostline site add WEST --name "West depot" --timezone Africa/Cairo
frostline site assign FZ-01 --site EAST
frostline site assign FZ-02 --site WEST
frostline site summary EAST
frostline site occupancy
```

Moving stock between sites is a transfer, not a stock move, so the
units are accounted for while they are on the road. Create a draft
with one `--line CUSTOMER:SKU:LOT:FROM:TO:QTY` per lot (FROM and TO
are location codes at the two sites), dispatch it when the truck
leaves, and record the arrival at the other end — in parts if the
truck is unloaded over two shifts.

```bash
frostline transfer create --from EAST --to WEST --carrier ColdHaul \
    --line ACME:PEAS-1KG:LOT-2601:A-01-1:B-02-1:40
frostline transfer dispatch TRF-2026-0001
frostline transfer in-transit --site WEST
# 38 good, 2 damaged into quarantine Q-09 at the destination:
frostline transfer arrive TRF-2026-0001 --line 1:38:2:Q-09 \
    --damage-reason "Cases crushed in transit"
frostline transfer show TRF-2026-0001
```

Things to know:

- A draft reserves nothing. Dispatch re-checks availability,
  expiry, temperature compatibility, and destination capacity, so
  plan the destination slot before the truck leaves, not after.
- Reserved units never transfer, and neither does stock sitting in
  quarantine or dock locations. Release or re-plan first.
- Partial arrivals accumulate. `--close` on the final arrival books
  whatever is still in transit as short — that is the carrier-claim
  evidence, same as short-closing a receipt.
- Damaged arrivals need a quarantine location at the destination
  (the fourth field of `--line`); without one they are disposed of
  with a damage event and never stocked.
- Only drafts can be cancelled. Once dispatched, the units are
  accounted in transit until they arrive or are closed short.
- Deactivating a site blocks new transfers and dispatch, but goods
  already travelling may still arrive. Closing a site is terminal
  and refused while chambers are active or transfers are open.

`movement verify` reconciles throughout: dispatch and arrival are
ordinary signed movements, and storage billing follows the units
between sites automatically.

## 8. Quality inspections

Quality runs on checklist templates. Build the template once with
its items — boolean checks, or numeric checks with a permitted
band — then schedule inspections against a chamber or a named area.

```bash
frostline quality checklist create DAILY-PROBE "Daily probe checks"
frostline quality checklist add-item DAILY-PROBE \
    --prompt "Freezer air temperature" --type numeric \
    --min -25 --max -18 --unit C --severity critical
frostline quality checklist add-item DAILY-PROBE \
    --prompt "Door seal intact" --severity major
frostline quality checklist add-item DAILY-PROBE \
    --prompt "Floor dry" --severity minor --optional
frostline quality inspection schedule DAILY-PROBE \
    --date 2026-12-27 --chamber FZ-01 --assigned sam \
    --every-days 1 --occurrences 7
frostline quality inspection due --within-days 7
```

Run the inspection by recording each item. Numeric items are judged
from the measured value, so record the measurement, not just a
verdict; link the lot or excursion when the failure touches stock
or temperature evidence. Results can be corrected before
completion, and every correction is audited.

```bash
frostline quality inspection record 12 --item 1 --measured -19.5
frostline quality inspection record 12 --item 2 --outcome fail \
    --observed "Seal torn at hinge" --note "Photos filed"
frostline quality inspection record 12 --item 3 --outcome na
frostline quality inspection complete 12
```

Each item states its site-defined severity on failure
(`--severity` is required; there is no default severity, and the
words mean what your site defines them to mean). Completing
refuses while required items are unrecorded, and raises a
nonconformance (NCR) for every failed item at that item's
severity. Work the NCR: record containment, assign corrective
actions with owners and due dates, and close it only when the
actions are settled.

```bash
frostline quality ncr list --status open
frostline quality ncr contain 4 --note "Stock moved to FZ-02"
frostline quality action add 4 --title "Replace door seal" \
    --owner lee --due 2026-12-30
frostline quality action start 7
frostline quality action complete 7 --note "Seal replaced"
# Verification must come from someone other than the completer,
# so run this with your own --actor, not lee's:
frostline --actor sam quality action verify 7 \
    --note "Core temps stable for 24h"
frostline quality ncr close 4 --note "Verified on re-inspection"
frostline quality summary
```

Self-verification is refused even with different capitalisation or
spacing in the actor name — that guard is only as honest as the
actor names, which is why everyone operates under their own.
Checklist items cannot be added while an inspection using the
template is scheduled or in progress; retire the template and
create a new one instead of rewriting evidence requirements
mid-flight. NCRs can also be raised by hand
(`quality ncr raise`) when something is found outside an
inspection, linked to a chamber, lot, or excursion.

## 9. Maintenance and calibration

Register the plant: compressors, evaporators, doors, forklifts,
generators. Link equipment to its chamber and site so reports can
say what a failure affects, and record warranty dates while the
paperwork is in hand.

```bash
frostline maintenance equipment add COMP-1 "Main compressor" \
    --kind compressor --chamber FZ-01 --site EAST \
    --manufacturer FrostKing --model FK-900 --serial SN-118 \
    --installed-on 2025-03-01 --warranty-until 2028-03-01
frostline maintenance equipment list --status out_of_service
```

Preventive plans carry an interval; completing one rolls the next
due date forward from the day the work was actually done, so a late
service does not stay overdue forever. Check what is due in the
morning roundup:

```bash
frostline maintenance plan add COMP-1-SVC COMP-1 \
    "Quarterly service" --interval-days 90 \
    --checklist "Oil, filters, belt tension, leak check"
frostline maintenance plan due --within-days 14
frostline maintenance calibration due --within-days 30
frostline maintenance report summary
```

Work orders track the jobs themselves, planned or reactive. A work
order raised from a plan inherits its equipment; completing it
with `--complete-plan` closes the plan in the same step. Record
cost in exact cents and downtime minutes — the cost and downtime
reports are only as good as these two numbers.

```bash
frostline maintenance work create "Quarterly service" \
    --plan COMP-1-SVC --priority normal --assignee lee
frostline maintenance work start WO-2026-0001
frostline maintenance work complete WO-2026-0001 \
    --cost-cents 45000 --downtime-minutes 90 --complete-plan
frostline maintenance work list --open
```

When plant fails, log the downtime as it happens and end it when
the chamber recovers; open outages stay visible in the summary
until closed. Link the work order that fixed it so the story reads
end to end.

```bash
frostline maintenance downtime log --equipment COMP-1 \
    --reason "Compressor trip on high pressure"
frostline maintenance downtime list --open
frostline maintenance downtime end 3
frostline maintenance report downtime --since 2026-12-01
frostline maintenance report cost --since 2026-01-01
```

Sensor calibration lives here too: the due list includes sensors
never calibrated, and recording a calibration keeps the certificate
reference with the history.

```bash
frostline maintenance calibration record FZ-01-S1 \
    --certificate CERT-2026-118 --interval-days 180
```

Retiring equipment is refused while work orders are open or plans
are active — close or cancel the work, retire the plans, then
retire the machine.

One strictness to know: a plan completion must fall strictly
after the plan's recorded last-done date. If two work orders for
the same plan finish on the same day, the first `--complete-plan`
rolls the due date forward and the second is refused — complete
that second work order without the flag. The guard exists so a
duplicated completion can never roll the schedule forward twice.

## 10. Demand planning cycle

Forecasting is read-only and runs off shipped history, so it
needs no setup — but it is only as good as the shipping record.
Run it weekly, before the replenishment and labour planning
round:

```bash
# What will ship in the next four weeks, per product?
frostline forecast demand --horizon-days 28
# What runs out first at that pace (FEFO, expiry-aware)?
frostline forecast stockout --horizon-days 30
# How much should customers bring in for 30 days of cover?
frostline forecast replenishment --target-cover-days 30
```

`forecast stockout` simulates day by day against usable stock —
unreserved, not quarantined, not expired — and wastes units the
morning after their lot expires, so a wall of short-dated stock
shows up as thin cover, not comfort. Products graded at a week of
cover or less are the conversation to have with the customer this
week, not next.

Before trusting the numbers for a new product or after a range
change, score the model on your own recent history:

```bash
frostline forecast backtest --holdout-days 28
```

The backtest holds out the last 28 days, fits on what came
before, and reports mean absolute error and MAPE next to a naive
daily-average baseline. If the model is not beating the baseline
for a product, treat its forecast as a rough average and say so.
There is no holiday calendar and no promotion effect in the model:
around known peaks, adjust by judgement and note that you did.

Narrow any forecast with `--customer` and `--sku`; a mistyped
code is a not-found error rather than a silently empty report.

## 11. Service levels and the portal bundle

Agree the targets per customer once, then review against them
monthly. Targets are dispatch lead hours, an OTIF percent, and
how many excursion minutes in their chambers are tolerated in a
period:

```bash
frostline sla set ACME --lead-hours 12 --otif-target 97.5 \
    --excursion-tolerance-minutes 60 --effective-from 2026-12-01
frostline sla show ACME
frostline sla list
```

The first service level must state all three targets from the
customer agreement — there are no defaults to fall back on. Later
updates are partial: set only the field that changed, and the rest
keep their stored values. A customer with no row has no targets
(`configured: false`) and is not judged: evaluation says
`not_configured`, and breach reports count them separately rather
than scoring them against invented numbers. Closed customers
cannot be given a service level. `frostline sla clear ACME`
removes the row, leaving the customer with no targets.

The monthly review:

```bash
frostline sla breaches --from 2026-12-01 --to 2026-12-31
frostline sla evaluate ACME --from 2026-12-01 --to 2026-12-31
```

Breaches come back worst-first (`critical`, `major`, `minor`):
OTIF below target, open orders already past their promised ship
time, and excursion exposure beyond tolerance. Punctuality is
judged against the order's promised ship time, or creation plus
the contracted lead hours when no promise was recorded — so
recording `requested_ship_at` on orders is what makes the report
fair. Excursion exposure counts minutes in chambers where the
customer currently holds stock; the report states that basis
plainly, because stock moved after an excursion cannot
reconstruct who was exposed at the time.

For the customer handover, export a portal bundle — a directory
you can send as-is:

```bash
frostline portal export ACME bundles/acme-2026-12 \
    --from 2026-12-01 --to 2026-12-31
frostline portal verify bundles/acme-2026-12
```

It holds `portal.json` (contract, SLA evaluation, stock, open
orders, invoices), CSV extracts of the same, and a
`manifest.json` with a SHA-256 for every file. Verify before
sending, and the customer can verify on receipt: any tampered or
missing file fails the check with exit code `1`. Exporting into
a non-empty directory is refused unless you pass `--overwrite`,
so last month's bundle is never silently replaced.

## 12. Energy meters and monthly allocation

Register one meter per chamber, or one per site if that is how
the plant is wired — exactly one of the two:

```bash
frostline energy meter add M-FZ01 "Freezer 1 meter" \
    --chamber FZ-01 --serial SN-4471 --installed-on 2026-01-15
frostline energy tariff add STD-2026 "Standard 2026" \
    --cents-per-kwh 18 --from 2026-01-01
```

Readings are the cumulative dial value. Take them on a fixed
rhythm — month boundaries at minimum, because allocation is only
as honest as the readings bracketing the period:

```bash
frostline energy reading add M-FZ01 --kwh 48210.500 \
    --at 2026-12-01T00:00:00Z
frostline energy reading add M-FZ01 --kwh 51980.250 \
    --at 2027-01-01T00:00:00Z
frostline energy consumption M-FZ01 \
    --from 2026-12-01 --to 2026-12-31
```

Guards you will meet: a normal reading below the previous dial
value is refused (the dial only moves forward), future readings
are refused, and `--kwh` takes at most three decimals — extra
precision is rejected, never rounded. When a meter is swapped or
its dial reset, record the old dial's final value as a normal
reading first, then the new starting value with
`--kind replacement` (or `reset`); that reading starts a new
baseline and claims no consumption itself. Energy used between
the last old reading and an unrecorded reset is unmetered and
stays unclaimed — record the final reading before retiring a
meter, because readings on a retired meter are refused.

Month-end allocation shares each meter's cost across customers in
proportion to the unit-days they stored in the metered chambers,
reconstructed from the movement ledger exactly like storage
billing:

```bash
frostline energy allocate --from 2026-12-01 --to 2026-12-31
frostline energy efficiency --from 2026-12-01 --to 2026-12-31
```

Allocated cents sum to the meter cost exactly. Read the honesty
flags before quoting numbers: a meter with no reading at or
before the period start reports `complete: false` with its real
coverage window, and cost with no stored unit-days behind it
lands in `unallocated_cents` instead of being spread over
whoever happens to be present. The tariff is resolved at the
period start unless you name one with `--tariff`. Efficiency
(milli-kWh per unit-day, by chamber and chamber kind, against the
preceding equal-length period) is the number to watch after a
door-seal or compressor change: it separates "we stored more"
from "the plant got worse".

## 13. Handling a customer return

Authorize before the truck arrives, against the shipped order when
there is one, with the declared unit value from the customer's
paperwork — order lines carry no goods price, so this is the only
place the value enters:

```bash
frostline returns authorize ACME --reason "Wrong item shipped" \
    --order ORD-2001 --line PEAS-1KG:10:12.50 \
    --restock-fee-percent 10
```

Guards you will meet: the order must be ACME's and shipped or
delivered, and authorizations across all open RMAs cannot exceed
what actually shipped — two RMAs cannot both claim the same cases.
Receive into a quarantine location, partial deliveries included;
nothing returned goes back into sellable stock on trust:

```bash
frostline returns receive RMA-2026-0001 PEAS-1KG 8 --location Q-01
frostline returns inspect RMA-2026-0001 PEAS-1KG restock 6 \
    --expiry 2027-06-30 --to A-01-1
frostline returns inspect RMA-2026-0001 PEAS-1KG dispose 2 \
    --reason "Crushed cases, temperature abused"
```

Restock requires a future expiry date; without one the units stay
in quarantine or are disposed, they do not re-enter FEFO. Close
when every received unit is dispositioned — units that never
arrived stay visible as outstanding rather than blocking the close:

```bash
frostline returns show RMA-2026-0001   # suggested credit lives here
frostline returns close RMA-2026-0001
# issue the credit through billing (section 5), then record it:
frostline returns credit-note RMA-2026-0001 CN-2026-0003
frostline returns report --aging       # open RMAs by age
```

The suggested credit is restocked value less the restocking fee;
quarantined and disposed units earn nothing. Cancelling is only
possible before anything is received — after that, disposition and
close, so the audit trail shows where the goods went.

## 14. Pallet exchange reconciliation

Register each pool type once, with its deposit. One-way pallets
are stock only:

```bash
frostline pallets type add EUR "Euro pallet" --deposit 12.50
frostline pallets type add ONE "One-way pallet" --non-exchangeable
```

Record every crossing at the dock, naming the customer and the
document it rode on:

```bash
frostline pallets move EUR received_in 100 \
    --reference-kind manual --reference-code POOL-TOPUP
frostline pallets move EUR shipped_out 26 --customer ACME \
    --reference-kind order --reference-code ORD-2001
frostline pallets move EUR returned 20 --customer ACME \
    --reference-kind receipt --reference-code RCV-1001
frostline pallets move EUR damaged 2 --customer ACME \
    --reason "Forklift damage at customer site"
```

The weekly reconciliation is three questions — what is on site,
who owes us pallets, and what is it worth:

```bash
frostline pallets stock
frostline pallets balance
frostline pallets aging
frostline pallets liability
frostline pallets verify
```

Balances are computed from the ledger, never counters. A negative
customer balance is normal — the warehouse holds pallets the
customer supplied — and returns are never capped at what is owed.
Warehouse stock cannot go negative, so shipping pallets you do not
have is refused; check `pallets stock` before promising a pool
top-up. Damage at the warehouse goes to the repair pool
(`damaged` with no customer, then `repaired`); damage at a
customer writes off their balance with a mandatory reason and
cannot exceed what they owe. Paper exchange notes may be backdated
with `--at`; `pallets verify` replays the ledger and flags where
a late note broke history. Changing a deposit revalues liability
immediately — agree the new rate with customers before you run it,
not after the invoice queries arrive.

## 15. Blast-freeze and tempering jobs

Schedule against specific lots; units are committed at scheduling
so they cannot be promised to an order or another job meanwhile:

```bash
frostline tempering limit BLAST-1            # default: 1 running job
frostline tempering schedule --kind blast_freeze --chamber BLAST-1 \
    --target -18.5 --planned-minutes 240 \
    --start-at 2026-12-27T06:00:00Z \
    --rate-cents-per-unit-hour 3 \
    --line ACME:PEAS-1KG:LOT-2601:100
frostline tempering start JOB-2026-0001
# ... probe the core temperature when the cycle ends ...
frostline tempering complete JOB-2026-0001 --achieved -19.2
```

Guards you will meet: blast jobs run only in blast chambers that
can reach a below-zero target, temper jobs only in chiller or
ambient rooms containing the target, and the chamber must be
active at scheduling and at start — a chamber sent to maintenance
strands its scheduled jobs until it returns (cancel and
re-schedule; there is no reschedule command). Starting more than
30 minutes early is refused, as is starting when the chamber's
running-job limit is full. Stock shipped out from under a
scheduled job blocks the start.

The completion temperature is the verdict: recording an achieved
core temperature that misses the target fails the job instead of
completing it, holds its lots in quarantine, and charges zero.
That is deliberate — a warm core is a quality event, not a
discount. Release held lots through the normal quarantine path
(section 4) once QA clears them. The charge on a completed job is
units × rate × started hours, stored on the job for billing;
`tempering report --from ... --to ...` gives outcomes, chamber
utilization, and jobs running past their scheduled end.

## 16. Audit review

Every mutation lands in the append-only audit log with its actor.
The review questions are who did what, and whether the trail
itself is intact:

```bash
frostline audit list --actor-prefix ops- --since 2026-12-01
frostline audit list --action-prefix order. --entity order \
    --entity-id ORD-2001
frostline audit show 42
frostline audit summary --since 2026-12-01 --top 5
frostline audit integrity
```

Prefixes match literally, a bare `--until` date covers its whole
day, and detail payloads come back with secret-looking keys
redacted. For an external auditor, export a bounded slice rather
than handing over the database:

```bash
frostline audit export audit-2026-12.csv \
    --since 2026-12-01 --until 2026-12-31
frostline audit retention --retention-days 730
```

Export refuses to overwrite without `--overwrite` and reports
`truncated` if the row limit cut the slice. Retention is a report,
never a deletion: it counts what is beyond the horizon so a human
can decide, and the output says so. Run `audit integrity` after
any restore or suspected tampering — id gaps, backwards
timestamps, and blank fields exit `1` with samples. Actors are
only as honest as the `--actor` names operators pass, so agree
real names per person; a trail full of `operator` proves timing,
not responsibility.

## 17. Roster, shifts, and task assignment

Register the crew once, roster shifts ahead, and raise the day's
work as tasks against them:

```bash
frostline labour worker add W-01 "Ana Ruiz" --role picker --rate 18.50
frostline labour shift add W-01 2026-12-27T06:00:00Z \
    2026-12-27T15:30:00Z --break-minutes 30 \
    --standard-minutes 480 --overtime-bps 15000
frostline labour task add pick "Pick ORD-2001" --planned-minutes 45 \
    --priority high --reference-kind order --reference-code ORD-2001
frostline labour task assign TASK-2026-0001 W-01 --shift 12
frostline labour task start TASK-2026-0001
frostline labour task complete TASK-2026-0001 --actual-minutes 50
```

Pay needs no spreadsheet: the shift snapshots Ana's rate, the
30-minute break is unpaid, and under the site labour policy stated
on the command above — 480 standard minutes, overtime at 15000
basis points — the first 480 paid minutes are plain time and the
rest is time-and-a-half, rounded once to the cent. Both policy
values are required on every `shift add`, with no default, because
working time and overtime premia are set by law and contract at
each site; state your own site's values. A pay rise
(`labour worker update W-01 --rate 19.25`) changes future shifts only. Shifts cannot overlap for one worker,
suspended workers take no new shifts or tasks, and `left` is
terminal — a rehired worker gets a new code.

One task in progress per worker is deliberate: starting a second
while the first runs is refused, so the board never claims someone
is in two aisles at once. Unassign returns a task to the open pool;
`labour report aging` shows what nobody has picked up, oldest
first. At period end, `labour report cost` gives cost by worker
(summing each shift's rounded pay, night shifts counted on their
start date) and `labour report throughput` compares planned with
actual minutes by worker and kind — use it for estimating, not
blame: a kind that always overruns is mis-planned, not mis-worked.

## 18. A dock day

Book carrier windows before the trucks arrive; the door cannot be
double-booked, and adjacent windows are fine:

```bash
frostline dock door add DOOR-1 --kind both --site NORTH
frostline dock carrier add COLDHAUL "ColdHaul Logistics"
frostline dock appointment book DOOR-1 COLDHAUL receive \
    2026-12-27T08:00:00Z 2026-12-27T10:00:00Z \
    --reference-kind receipt --reference-code RCPT-1042 \
    --detention-rate 0.85
frostline dock appointment list --date 2026-12-27
frostline dock appointment check-in APT-2026-0001
frostline dock appointment loading APT-2026-0001
frostline dock appointment complete APT-2026-0001
```

Check-in stamps the real arrival — early or late against the window
is derived from it, never typed in. Completion settles detention:
minutes past the booked window end times the rate stored on the
appointment, no grace beyond the window. A truck that never comes
is a no-show only after the window end plus 30 minutes; before that
the carrier keeps the benefit of the doubt. Cancel frees the door
immediately. Doors in maintenance and suspended carriers take no
new bookings, so a broken door stops attracting trucks on paper
before it does on the yard.

Weekly, `dock report utilization` shows booked against occupied
minutes per door (are windows too long?), `dock report punctuality`
ranks carriers by on-time arrivals in exact basis points, and
`dock report detention` totals what late departures cost each
carrier — the evidence for the conversation about window lengths.
Detention is recorded, not invoiced; billing it is a manual
adjustment line for now.

## 19. Month-end tempering billing

Completed tempering jobs bill through the ordinary invoice run
(section 5) — there is no separate tempering invoice to remember.
Before generating, preview what will land:

```bash
frostline tempering bill-preview ACME \
    --from 2026-12-01 --to 2026-12-31
frostline tempering unbilled --customer ACME
# next morning, once the period has finished, generate and issue
# as in section 5; tempering lines join storage
frostline tempering billed --invoice INV-2026-0001
```

Each completed, positively-charged job that finished in the period
appears as a `tempering` line before minimum charge and tax, claimed
exactly once when the draft is generated — even a draft holds the
claim, so a second run cannot double-charge it. If an invoice is
voided, its jobs become billable again on the next covering run
automatically; `tempering release INV-2026-0001` clears the claim
explicitly when you would rather not wait, and is refused while the
invoice is live. The one leak to watch is a job finished late in a
period already invoiced: it cannot price until a covering period
runs, so check `tempering unbilled` at month end and let its aging
buckets tell you what is stranded. Failed jobs charge zero and
zero-rate completions are counted in the preview but never billed.

## 20. A wave picking day

Group the day's orders into waves instead of confirming them one by
one. A wave is a planning shell — release still confirms each order
through ordinary FEFO allocation, so nothing about stock rules
changes.

```bash
frostline waves create --zone freezer
frostline waves add WAVE-2026-0001 ORD-2026-0102
frostline waves add WAVE-2026-0001 ORD-2026-0103
frostline waves release WAVE-2026-0001 --planned-minutes 90
frostline waves pick-list WAVE-2026-0001
```

Read the release outcome before sending anyone out: each member is
reserved, already reserved, or failed with its reason (a short
order stays draft and holds nothing). Fix the cause — receive
stock, adjust the order — and release again; only the failed
members retry. The pick list merges all members into location
stops in walk order, each stop naming the orders it serves, so the
picker visits every slot once. Pick against allocation ids from
the list; a short pick records what was actually taken and why,
exactly as on a plain order.

```bash
frostline waves pick WAVE-2026-0001 57
frostline waves short-pick WAVE-2026-0001 58 \
    --picked-qty 38 --reason "two cases crushed"
frostline waves report progress
frostline waves report aging
```

Release also raises one open pick task in the labour group when
labour is in use — assign it like any other task (section 17) and
close it with actual minutes so planned-versus-actual stays
honest. A member picked outside the wave still counts: wave status
derives from the order rows, and the wave completes itself when
every member is done. Cancelling a wave frees its orders untouched,
but once units are picked the wave must run its course.

## 21. Recall response

When a supplier notice or a quality finding condemns stock, open
the recall first and argue later: opening snapshots the affected
lots and every customer who already received units, and that
snapshot is the record you will be audited against.

```bash
frostline recall open ACME PEAS-1KG \
    --reason "supplier notice SN-114" --severity critical \
    --lot LOT-2601
frostline recall contain REC-2026-0001
frostline recall report REC-2026-0001 --notifications
```

Contain quarantines every affected lot so FEFO stops allocating
it. If a lot is partly reserved, containment reports it blocked —
release or fulfil that reservation deliberately, then contain
again; re-running is safe. Notify customers from the notification
list, then mark them told:

```bash
frostline recall notify REC-2026-0001
frostline recall recover REC-2026-0001 ACME ORD-2026-0090 \
    LOT-2601 returned 40 --reference RMA-2026-0007
frostline recall report REC-2026-0001 --exposure
```

Record every shipped unit's fate: returned against its RMA,
destroyed with a certificate reference, or written off with a
reason. Recovery can never exceed the outstanding exposure, so the
exposure table is always the truth about what is still out there.
Close only when containment is done and the outstanding count is
zero — or write the remainder off explicitly at close, with the
reason on record. Lots stay quarantined after closure; releasing
them is a quality decision, not a recall side effect. Watch
`recall report --aging` weekly: an old open recall is either
unfinished containment or unrecovered product, and both matter.

## 22. Filing a spoilage claim

Insurance recovery starts with the damage record, not the claim:
spoilage must exist as damage events (section on counts and
damage) before it can be declared. Register the policy once, then
file per incident.

```bash
frostline claims policy add POL-26 "North Mutual" excursion \
    --deductible 500.00 --limit 250000.00 \
    --valid-from 2026-01-01 --valid-to 2026-12-31
frostline claims claim create POL-26 excursion \
    2026-12-20T02:00:00Z 2026-12-20T09:30:00Z \
    --description "compressor trip, chamber F1"
frostline claims line add CLM-2026-0001 \
    --qty 120 --unit-value 18.50 --damage-event 44
frostline claims evidence add CLM-2026-0001 excursion 17
frostline claims claim show CLM-2026-0001
```

Check the net figure on the claim before submitting: claimed value
is capped at the policy's remaining aggregate limit, then the
deductible comes off. A claim that nets to zero cannot be approved
— do not file it, or deny it on record. The same damage event
cannot sit on two live claims, so a loss is never recovered twice;
if a claim is denied, its events free up for a corrected filing.

```bash
frostline claims claim submit CLM-2026-0001
frostline claims claim review CLM-2026-0001
frostline claims claim approve CLM-2026-0001 --amount 1720.00
frostline claims claim payout CLM-2026-0001 1720.00 \
    --reference WIRE-881
frostline claims claim close CLM-2026-0001
frostline claims report recovery
frostline claims report utilization
```

Record payouts as the money actually arrives — partial settlements
accumulate against the approved amount and the outstanding balance
stays visible until the claim is fully paid and closed. Review
utilization before renewing: approvals already held consume the
aggregate limit whether or not the cash has landed.

## 23. Setting up a customer contract

A contract prices volume: draft it, add tiers, then activate.
Terms are editable only while draft, so agree the numbers before
activating — changing an active contract means terminating it and
drafting a successor (or renewing into the next window).

```bash
frostline contracts create ACME --valid-from 2026-01-01 \
    --valid-to 2026-12-31 --committed-units 500 \
    --shortfall-fee-bps 2500
frostline contracts tier add CTR-2026-0001 \
    --min-unit-days 10000 --storage 0.08 --picking 0.25
frostline contracts tier add CTR-2026-0001 \
    --min-unit-days 20000 --storage 0.06
frostline contracts activate CTR-2026-0001
frostline invoice preview ACME --start 2026-12-01 --end 2026-12-31
```

The preview names the contract and tier it applied; if it does
not, the period either fell below the lowest threshold or the
contract does not cover the whole period, and card prices apply.
A tier field you leave unset keeps the card price, so a tier can
discount storage alone. Check the commitment monthly:

```bash
frostline contracts report shortfall CTR-2026-0001 --month 2026-12
frostline contracts report summary
```

The shortfall fee invoices itself: once a month's covered window
has fully elapsed, the settled fee joins the next covering
billing run as a `shortfall` line, claimed once per contract and
month. Work the unbilled list at month end like detention
(section 24) — an `unpriced` fee has no reached tier and no card
to price it, and waits rather than landing on a guess:

```bash
frostline contracts unbilled
frostline contracts bill-preview ACME --from 2026-12-01 --to 2026-12-31
# next morning, once the period has finished, generate and issue
# as in section 5; shortfall lines join storage
frostline contracts billed --customer ACME
```

A running month never settles on partial actuals, a fulfilled
month charges nothing, and voiding an invoice carrying shortfall
makes the fee billable again (`contracts release INV-2026-0002`
clears the stale link explicitly). Renew before the window ends;
the successor starts as a draft with terms copied, ready to amend
and activate.

## 24. Detention billing at month end

Detention settles on the appointment at departure; invoicing it
is part of the billing run. The one thing to keep clean is who
pays: an operator assignment beats the customer behind the
appointment's receipt or order reference, and anything unresolved
waits in the unbilled report instead of landing on a guess.

```bash
frostline dock unbilled
frostline dock bill-assign APT-2026-0042 ACME \
    --note "customer-caused delay, per agreement"
frostline dock bill-preview ACME --from 2026-12-01 --to 2026-12-31
# next morning, once the period has finished, generate and issue
# as in section 5; detention lines join storage
frostline dock billed --customer ACME
```

Work the unbilled list before generating: unassigned rows need a
`bill-assign`, and old assigned rows mean a covering period has
not run. If an invoice carrying detention is voided, the charge
becomes billable again on the next covering run; `dock release
INV-2026-0002` clears the stale link explicitly. Reassigning a
payer is refused while a live invoice holds the charge — void
first, then reassign.

## 25. Tax profiles

Customers without a tax profile keep paying the rate card's tax
rate. Set a profile when a customer's tax depends on where they
are or on an exemption, and the invoice then carries a per-kind
breakdown snapshotted at generation.

```bash
frostline tax jurisdiction add CA-ON "Ontario"
frostline tax rule add CA-ON all 1300 --valid-from 2026-01-01
frostline tax rule add CA-ON storage 0 --valid-from 2026-01-01
frostline tax profile set ACME CA-ON
frostline invoice preview ACME --start 2026-12-01 --end 2026-12-31
```

The preview shows the breakdown by charge kind; a kind with no
covering rule falls back to the card rate and says so. Contract
shortfall fees are their own kind (`shortfall`), so a jurisdiction
that taxes them differently gets its own rule instead of riding
the `all` rate. For an
exempt customer, record the certificate and its expiry together —
an expired exemption refuses the preview rather than silently
taxing, so renew certificates before they lapse:

```bash
frostline tax profile set BETA CA-ON --exempt \
    --certificate EX-2026-114 --expires 2027-06-30
frostline tax report 2026-12-01 2026-12-31
```

The report totals issued tax by jurisdiction and kind from the
snapshotted breakdowns; card-priced tax shows as `unassigned` so
the filing total reconciles with the invoices. Rate changes are
new rules with a later `--valid-from` (retire the old one to free
its window); issued invoices never change.

## 26. The ABC count programme

Counting everything on one interval wastes the crew on slow
locations and starves the fast ones. A count policy classes
locations by movement velocity and counts each class on its own
frequency. Preview a draft before activating it — classification
and due lists work on drafts, generation does not:

```bash
frostline count-policies create ABC-2027 --name "ABC programme" \
    --a-min-units 5000 --b-min-units 1000 \
    --a-days 30 --b-days 90 --c-days 180 --tolerance-bps 200
frostline count-policies classify-locations --policy ABC-2027
frostline count-policies due --policy ABC-2027 --horizon-days 7
frostline count-policies activate ABC-2027
```

Only one policy is active at a time. Each week (or shift, for
A locations), generate the schedule and raise the labour tasks;
counters work the tasks, and counts complete through the normal
`count` commands from section 6:

```bash
frostline count-policies generate --horizon-days 7
frostline count-policies tasks
frostline count-policies schedule --status task_created
```

Generating again is safe: locations already scheduled or with an
open count are skipped with the reason named, and a location
counted since scheduling closes its item against that count.
Never-counted locations are due immediately and head the list —
they are the blind spots the programme exists to eliminate.
Monthly, review accuracy and compliance before touching the
thresholds:

```bash
frostline count-policies report variance --from 2026-12-01 --to 2026-12-31
frostline count-policies report compliance
```

Shrinkage and surplus are reported separately, never netted.
Retiring a policy cancels its open items; tasks already raised
stay with the dispatcher to finish or cancel.

## 27. Month-end statement packs

After invoices are issued (section 5), send each customer one
pack that reconciles the month: statement, invoices with lines,
open balances as of period end, credit notes, payments, storage
summary, and the SLA summary, checksummed in a manifest.

```bash
frostline portal coverage --month 2026-12
frostline portal pack ACME packs/acme-2026-12 --month 2026-12
frostline portal verify-pack packs/acme-2026-12
```

`coverage` lists every non-closed customer and who is still
missing a pack, so month end is a checklist, not a memory test.
Packs are deterministic: regenerating over unchanged data
produces byte-identical files and reuses the same `PACK-` number,
so re-sending after a correction is safe — if the contents
actually moved, a new pack registers and the old one stays as
history (`portal packs --customer ACME`). Balances are as of
period end; a payment that lands in January does not rewrite
December's pack. `portal summary ACME --month 2026-12` shows the
same numbers without writing anything, for answering a customer
query on the phone.

## 28. EDI onboarding

A depositor whose ERP emits 940 warehouse shipping orders drops
files instead of phoning orders in. Stage first, inspect, then
apply — staging creates no orders:

```bash
frostline edi stage inbox/940-0001.edi
frostline edi list --status staged
frostline edi show 3
frostline edi apply 3
```

The file must name depositors by Frostline customer code
(`N1*DE*...*92*<code>`) and lines by the customer's SKU
(`W01*<qty>*<uom>*SK*<sku>`); agree those two mappings with the
depositor before the first file. Unknown customers or SKUs,
closed customers, and references that already exist land as
per-segment errors on that order only — clean orders in the same
file still apply, and `edi show` names every bad segment so the
depositor can fix their extract. Re-sending the same file is a
conflict (same sender and control number), never a double
booking. Applied orders are drafts: confirm them through the
normal flow (section 4), where FEFO allocation and the credit
guard still apply.

When an EDI order ships, send the 945 advice back:

```bash
frostline edi ack ORD-1001 --out outbox/945-ord-1001.edi
frostline edi acks --reference ORD-1001
frostline edi report
```

Each advice is recorded with an outbound control number that is
never reused, and the receiver defaults to the sender that
brought the order in.

## 29. A yard day

Trailers and containers wait in the yard between dock
appointments (section 18). Register spots and vehicles once —
reefer equipment needs its setpoint — then work check-in, moves,
temperature checks, and check-out as the day runs:

```bash
frostline yard spot add Y-01 --kind reefer_plug --site NORTH
frostline yard vehicle add TRL-441 --kind reefer_trailer \
    --carrier COLDHAUL --setpoint -18.5
frostline yard check-in TRL-441 Y-01 --appointment APT-2026-0001
frostline yard temp-check TRL-441 -17.9
frostline yard report occupancy
frostline yard report reefer
```

Plug spots take only reefer equipment; a reefer parked on a
plain spot is reported unplugged, so work the occupancy report
before assuming anything parked is cold. The reefer report flags
excursions (deviation beyond tolerance, too cold counts) and
parked reefers whose last check is stale — a reefer nobody has
probed is a claim waiting to happen (section 22). Link the stay
to its dock appointment so the yard and the door tell the same
story; if the vehicle arrives before the appointment exists,
link it later with `yard link`. Check out when the tractor takes
it, and review dwell weekly: long-stay equipment is usually a
customer conversation, not a parking problem.

```bash
frostline yard move TRL-441 Y-02
frostline yard check-out TRL-441
frostline yard report dwell
```

## 30. Billing in another currency

Rate cards price in the base currency until assigned another.
Set the base first, register the currencies you bill in, record
exact FX rates with their source, and assign the card:

```bash
frostline currency add USD "US dollar" --minor-units 2 --base
frostline currency add EUR Euro --minor-units 2
frostline currency fx add EUR USD 108 100 \
    --valid-from 2026-12-01 --source "treasury sheet"
frostline currency rate-card assign 2 EUR
frostline invoice preview ACME --start 2026-12-01 --end 2026-12-31
```

The preview prices in the card's currency and shows the base
equivalent at the rate covering the period end. If no rate
covers it, the preview refuses rather than inventing one — record
the rate first. At issue, the base equivalent freezes at the
issue-date rate; later FX moves never rewrite an issued invoice.
Month end, restate what is still open:

```bash
frostline currency report exposure
frostline currency report revaluation
```

Revaluation compares open non-base invoices at today's rate
against their snapshot rate and reports the unrealised gain or
loss; invoices with no current rate are named and excluded from
totals, so a missing rate is visible, not averaged away. Payments
settle in the invoice currency. A credit note against a
currency-snapshotted invoice freezes the same rate the invoice
froze, so the credit reverses the original charge in base terms
even after the FX window has moved on; `credit show` carries the
snapshot next to the amount. Changing the base designation
later is allowed, but snapshots keep their original base — do it
deliberately, with finance, not mid-run.

## 31. Proving the chamber: mapping and calibration

A fixed sensor proves one point. A mapping study proves the
room: place loggers at the door, the top rack, the far corner —
wherever product actually sits — run them for the study window,
and import their readings as evidence.

```bash
frostline mapping study create FZ-01 \
    --from 2026-12-01T00:00:00Z --to 2026-12-08T00:00:00Z \
    --protocol "loaded, normal door traffic" --tolerance 2.0
frostline mapping placement add MAP-2026-0001 DOOR-TOP \
    --logger LOG-7 --zone door --level top
frostline mapping placement add MAP-2026-0001 FAR-LOW \
    --logger LOG-8 --zone far-wall --level low
frostline mapping study start MAP-2026-0001
# after the window, import each logger's export
frostline mapping readings import MAP-2026-0001 loggers.csv
frostline mapping analysis MAP-2026-0001
frostline mapping study complete MAP-2026-0001
```

The analysis names the hot and cold spots and the spread between
placement means. Completion refuses a placement short of its
minimum readings — collect more evidence rather than failing the
room on thin data — but a real spread or out-of-band mean stamps
the study `fail`, and that is a quality event: hold product
decisions for the hot spot until engineering answers. Study
readings never open excursions; live monitoring (section 2)
stays the alarm path. `mapping report uniformity` shows the
latest completed study per chamber, which is the page an auditor
asks for.

Calibration is the same discipline on the sensors themselves.
Give each sensor a plan, record every certificate with its
as-found and as-left error, and work the overdue list before it
works you:

```bash
frostline mapping calibration plan FZ-01-S1 \
    --interval-days 180 --tolerance 0.5 --provider CALCO
frostline mapping calibration record FZ-01-S1 \
    --certificate CERT-118 --as-found 0.8 --as-left 0.1
frostline mapping report overdue --within-days 30
frostline mapping report drift
```

A failed certificate marks the sensor faulty on the spot — its
readings stop being evidence until it is repaired or replaced.
Drift (as-found minus the previous as-left) trending the same
direction visit after visit means the sensor is ageing out;
replace it on your schedule, not during an excursion.

## 32. Buying consumables: purchase orders and payables

Film, tape, labels, gloves — the warehouse buys things too.
Register the supplier with its payment terms, draft the order,
approve it, and record deliveries against it as they arrive:

```bash
frostline purchasing supplier add PACKCO "Packaging Co" --terms 30
frostline purchasing po create PACKCO \
    --line FILM-500:20:1450 --line TAPE-48:100:320 \
    --expected 2026-12-20
frostline purchasing po approve PO-2026-0001
frostline purchasing po receive PO-2026-0001 \
    --line 1:18:2 --line 2:100 --reference DN-991
```

Rejected units are recorded but never fulfil the order, and
over-delivery shows as variance instead of being refused at the
door. When the supplier's invoice lands, record it against the
order — line `0` carries freight and other unmatched charges:

```bash
frostline purchasing invoice record PACKCO INV-881 PO-2026-0001 \
    --issued 2026-12-21 --line 1:20:1450 --line 2:100:320 \
    --line 0:1:2500
frostline purchasing report match --variances-only
```

The three-way match is the control: ordered vs received vs
invoiced, per line, with price variance in exact cents. Work the
variances before paying — `invoiced_over_received` on the film
line above is the two rejected rolls being billed anyway. Pay
in part or in full; the balance is always derived from payments,
and an invoice with any payment cannot be voided, only settled
or credited by the supplier.

```bash
frostline purchasing invoice pay PACKCO INV-881 50000 \
    --reference PAY-104
frostline purchasing report aging
```

Aging groups what is still owed by supplier and days past due —
the payables page for month end.

## 33. Cross-dock: goods that never sit down

Some receipts are already sold. Flag the receipt line for
cross-dock, stage it in a dock lane, allocate it straight to the
outbound order, and dispatch — storage is never touched, but the
ledger still explains every unit.

```bash
frostline crossdock lane add DOCK-1 --sla-minutes 180
frostline crossdock plan RCV-1001 3 DOCK-1 --order ORD-1001
frostline crossdock stage XD-2026-0001 --qty 40
frostline crossdock allocate XD-2026-0001
frostline crossdock dispatch XD-2026-0001
frostline crossdock report board
```

The lane's dwell SLA is the promise: staged goods that sit past
it breach on the board and dwell reports, breaching first, so
the floor works the oldest problem, not the loudest. Damaged
units stage into quarantine and hold the flow on exception —
allocation continues, dispatch waits until someone resolves it.
A short delivery does not block dispatching what arrived; record
the exception and ship. If the order falls through, divert the
unallocated units into storage and they become ordinary
FEFO-visible stock:

```bash
frostline crossdock exception XD-2026-0001 short \
    --note "12 short against ASN"
frostline crossdock resolve XD-2026-0001
frostline crossdock divert XD-2026-0001 A-01-1
frostline crossdock report throughput \
    --since 2026-12-01 --until 2026-12-31
```

Throughput reports staged, damaged, dispatched, and diverted
units with SLA compliance — the number that says whether
cross-dock is a flow or just outdoor storage with extra steps.

## 34. When something goes wrong: incidents and CAPA

An excursion, a breakdown, a near-miss — report it as an
incident, contain it, find the root cause, and fix it with
owned, dated actions. The incident cannot close on a promise:
closure needs the root cause, every action settled with at
least one completed, and a passed effectiveness check.

```bash
frostline incidents create temperature "Freezer warming" \
    --severity high --chamber FZ-01 \
    --containment "Stock moved to FZ-02"
frostline incidents investigate INC-2026-0001
frostline incidents root-cause INC-2026-0001 \
    --text "Compressor belt failed"
frostline incidents action add INC-2026-0001 corrective \
    "Replace belt and inspect pulleys" \
    --owner sam --due 2026-12-28
frostline incidents action add INC-2026-0001 preventive \
    "Monthly belt inspection on the PM plan" \
    --owner sam --due 2027-01-15
frostline incidents action complete 4 --note "Belt replaced"
frostline incidents verify INC-2026-0001
frostline incidents effectiveness INC-2026-0001 pass \
    --by qa-lead --note "Held band for 7 days"
frostline incidents close INC-2026-0001
```

A failed effectiveness check sends the incident back to
investigating — the failure stays on the timeline, and more
actions are expected, not a quieter checker. Link the related
excursion, claim, or work order by reference so the next reader
can follow the thread. The overdue report is the weekly chase
list, severity first:

```bash
frostline incidents report overdue
frostline incidents report stats \
    --from 2026-12-01 --to 2026-12-31
```

## 35. Onboarding a customer: paper before product

A new depositor's licence, insurance, food-safety certificate,
and tax identity are checked before their first pallet arrives,
not after their first claim. Open a case from a checklist
template, record each document as it arrives, verify it, set
the risk rating, and approve.

```bash
frostline onboarding template add STANDARD "Standard depositor" \
    --item TRADE-LICENCE:licence:required:expiry \
    --item INSURANCE:insurance:required:expiry \
    --item FOOD-SAFETY:food_safety:required:expiry \
    --item TAX-ID:tax_id:required
frostline onboarding case open ACME STANDARD
frostline onboarding case record ONB-2026-0001 TRADE-LICENCE \
    --reference LIC-881 --expires 2027-06-30
frostline onboarding case verify ONB-2026-0001 TRADE-LICENCE
frostline onboarding case risk ONB-2026-0001 medium
frostline onboarding case submit ONB-2026-0001
frostline onboarding case approve ONB-2026-0001
frostline onboarding check ACME
```

Approval refuses while required paper is unverified, waived
without a reason, or expired. The compliance flag is advisory —
it never blocks an order by itself — but it names its reasons,
so the weekly review is a list of named gaps, not a feeling:

```bash
frostline onboarding report compliance
frostline onboarding report expiry --within-days 60
frostline onboarding report reviews
```

Renewals are recorded on the same case and sit unverified until
checked; the flag says so, which is the point. Suspend when
paper lapses, reinstate when it is current again — reinstatement
re-runs the same approval gate.

## 36. Deliveries: routes and proof of delivery

Plan the route, load the stops in sequence, depart, and record
proof of delivery at each door. The route record is the
evidence for what the customer signed for; order fulfilment
stays where it was, and shortages surface as exceptions for the
office, not silent stock adjustments.

```bash
frostline transport route create --date 2026-12-27 \
    --plate TRL-441 --driver "Sam Reyes" --temp-max -18
frostline transport stop add RTE-2026-0001 ORD-2001 \
    --planned-at 2026-12-27T09:00:00Z
frostline transport stop add RTE-2026-0001 ORD-2002 \
    --planned-at 2026-12-27T11:00:00Z
frostline transport depart RTE-2026-0001
frostline transport temp-check RTE-2026-0001 --temp -21.5
frostline transport arrive RTE-2026-0001 1
frostline transport pod RTE-2026-0001 1 \
    --received 40 --signature "J. Park"
frostline transport pod RTE-2026-0001 2 \
    --received 25 --exception short \
    --note "5 cases refused, crushed corner"
frostline transport complete RTE-2026-0001 \
    --fuel-cents 8200 --driver-cents 15000
```

A full delivery needs a signature; a short one needs a named
exception; zero received is a failed stop. Costs are exact
cents, and the reports price the route per stop, per delivered
order, and per unit, with punctuality against the plan:

```bash
frostline transport report cost
frostline transport report on-time
frostline transport report exceptions
frostline transport report temp --number RTE-2026-0001
```

## 37. The rota: patterns, swaps, and leave

Define the pattern once, assign workers from an anchor date, and
generate the roster a month at a time. Generation is safe to
re-run: existing dates are skipped and counted, clashes are
named as conflicts, and approved leave days arrive already
marked as leave.

```bash
frostline scheduling pattern create DAYS4 "4 on 4 off" \
    --day work:06:00:480:30:picker \
    --day work:06:00:480:30:picker \
    --day work:06:00:480:30:picker \
    --day work:06:00:480:30:picker \
    --day rest --day rest --day rest --day rest
frostline scheduling assign create W-101 DAYS4 --from 2026-12-28
frostline scheduling roster generate 3 \
    --from 2026-12-28 --to 2027-01-31
frostline scheduling roster list \
    --since 2026-12-28 --until 2027-01-03
```

Swaps and leave are requests with an approval step; approval
re-judges the roster as it stands, so a swap into someone's
approved leave or an overlap is refused at decision time, not
discovered on the day:

```bash
frostline scheduling swap request 42 57 --reason "Family event"
frostline scheduling swap approve SWP-2026-0001 --by lead
frostline scheduling leave policy W-101 \
    --minutes-per-month 840 --cap-minutes 10080 --enforce
frostline scheduling leave accrue --period 2026-12
frostline scheduling leave request W-101 \
    --from 2027-01-11 --to 2027-01-15 --minutes 2400
frostline scheduling leave approve LVE-2026-0001 --by lead
frostline scheduling leave balance W-101
```

Leave minutes are stated by the operator (part-days and
non-rostered staff included), and balances are a ledger you can
audit entry by entry. Set the coverage floor per weekday and
start time, then check the holes before the week starts:

```bash
frostline scheduling coverage set --weekday monday \
    --start 06:00 --required 4 --role picker
frostline scheduling coverage report \
    --from 2026-12-28 --to 2027-01-03 --only-shortfalls
frostline scheduling coverage conflicts
```

The roster is the plan; `labour` shifts remain the record of
what was actually worked and paid.

## 38. Capital assets and depreciation

Register each capitalised machine once, with exact-cent cost
and a useful life; the schedule, book value, and journal then
recompute from the register and the revaluation ledger, so the
three can never disagree.

```bash
frostline assets add COMP-01 "Compressor 1" refrigeration \
    --acquired 2026-01-15 --cost-cents 4500000 \
    --salvage-cents 300000 --life-months 120 --site MAIN \
    --equipment COMP-01
frostline assets schedule COMP-01
frostline assets list --category refrigeration --as-of 2026-12-31
frostline assets report book --as-of 2026-12-31
frostline assets report journal --from 2026-01 --to 2026-12
```

Depreciation is monthly, full-month from the acquisition month,
straight-line by default or declining-balance with `--method
declining_balance` (double-declining unless `--rate-bp` says
otherwise); charges land exactly on salvage. A valuation
restates the book from its month, and disposal freezes the
gain or loss against proceeds:

```bash
frostline assets revalue COMP-01 --on 2027-01-01 \
    --new-book-cents 3000000 --reason "Insurance valuation"
frostline assets transfer COMP-01 --site NORTH
frostline assets dispose COMP-01 --on 2030-06-30 \
    --kind sale --proceeds-cents 200000
```

The journal rows debit Depreciation expense against Accumulated
depreciation (revaluations against Revaluation reserve), ready
to hand to accounting; there is no tax-book dual schedule.

## 39. Customer tickets and SLA targets

Every customer problem gets a ticket with deadlines snapshotted
from its priority, so changing a target later never rewrites a
promise already made. Assigning at creation starts the ticket.

```bash
frostline servicedesk sla list
frostline servicedesk create ACME "Short delivery" \
    --category delivery --priority high \
    --description "5 cases missing on ORD-2002" \
    --assignee sam
frostline servicedesk reply TKT-2026-0001 \
    "Checking the pick list now"
frostline servicedesk note TKT-2026-0001 \
    "Wave 12 short-picked; credit to follow"
frostline servicedesk wait TKT-2026-0001
frostline servicedesk resolve TKT-2026-0001 \
    --note "Credit issued for the short cases"
frostline servicedesk csat TKT-2026-0001 5
frostline servicedesk close TKT-2026-0001
```

The first public agent reply stamps first response; internal
notes never do. A customer reply on a resolved ticket reopens
it automatically. The clock is elapsed time and keeps running
while a ticket waits — park tickets deliberately. Work the
breach list worst-first and review the month's numbers:

```bash
frostline servicedesk report breaches
frostline servicedesk report stats \
    --from 2026-12-01 --to 2026-12-31
frostline servicedesk sla set urgent \
    --response-minutes 30 --resolution-minutes 240
```

## 40. The year in numbers: budgets and actuals

Set the year up once, then feed it monthly. Cost centres are
the buckets spend lands in; categories are your own codes
(`ENERGY`, `LABOUR`, `MAINTENANCE` — pick a spelling and keep
it, a typo is a separate report row).

```bash
frostline budgets centre add WH-OPS "Warehouse operations" --site MAIN --manager sam
frostline budgets centre add TRANSPORT "Transport" --kind transport
frostline budgets create 2027
frostline budgets line-annual 2027 WH-OPS LABOUR --annual-cents 12000000
frostline budgets line-set 2027 WH-OPS ENERGY --month 1 --amount-cents 450000
frostline budgets approve 2027
```

Approval needs at least one line and freezes the plan's
meaning: after it, a line change without `--reason` is
refused, and with one it lands in the revision ledger
(`budgets revisions 2027`) with the old and new amounts, so
anyone can reconstruct what was approved and what changed.
Post actuals as the month closes, by hand or from the
accounting export:

```bash
frostline budgets actual 2027 WH-OPS ENERGY --month 1 --amount-cents 438210 --reference INV-881
frostline budgets import 2027 actuals-jan.csv
frostline budgets report variance 2027 --through-month 1
frostline budgets report forecast 2027 --through-month 1
```

References are unique per year, so re-importing the same file
skips what is already posted instead of doubling it; one bad
row rejects the whole file by line number, so fix the export
rather than posting around it. Credits post as negative
amounts. Read variance as budget minus actual: positive is
under budget. Spend with no budget line shows as its own row
— that is the report working, not an error — and the forecast
is a plain run-rate, so a seasonal warehouse should read it
as "if the year so far repeats", not a promise. Lock the year
when finance closes it (`budgets lock 2026`); locking is
terminal, and a closed cost centre refuses new lines and
actuals while its history stays readable.

## 41. Competent to work: training and expiry

Define what each role must hold, then let the matrix chase
people instead of a spreadsheet.

```bash
frostline training course add FORKLIFT "Forklift operation" --category equipment --validity-months 36 --role picker --role loader
frostline training course add FOOD-HYGIENE "Food hygiene" --category food_safety --validity-months 24 --role picker --role loader --role supervisor
frostline training report compliance
```

The matrix lists every active worker against the courses
their role requires: current, expiring soon, expired, or
missing, with a compliance figure. A worker with no role, or
a misspelt one, shows nothing required — check the role
spelling before celebrating a clean matrix. Run sessions
against the gaps:

```bash
frostline training session schedule FORKLIFT --on 2027-01-15 --trainer "Sam Reyes" --capacity 8
frostline training session enrol TRN-2027-0001 W-101
frostline training session mark TRN-2027-0001 W-101 --attended --assessment pass --score 92
frostline training session complete TRN-2027-0001
```

Completion is the moment competencies are minted, and it
refuses while anyone is unmarked or an attendee has no
result, so the register never certifies by omission. Only
passes mint; a fail stays on the session record and the
worker stays missing in the matrix. Certificates earned
elsewhere go in with `training competency record`, with the
expiry derived from the course validity unless the paper
says otherwise. Chase renewals from
`training report expiry --within-days 60` — most urgent
first — and use `training report hours` for the training
time actually attended in a period; external certificates
carry no hours, so the figure is delivered training, not
paper held.

## 42. At the gate: visitors and contractors

Approve the company before its people arrive, and the gate
check becomes mechanical.

```bash
frostline visitors company add COOLFIX "CoolFix Refrigeration" --insurance-expiry 2027-06-30 --insurance-ref POL-881
frostline visitors company approve COOLFIX
frostline visitors visit add "Jo Park" --host sam --purpose "Compressor service" --company COOLFIX --site MAIN
frostline visitors visit check-in VIS-2027-0001 --badge B-12 --induction
frostline visitors report on-site
frostline visitors visit check-out VIS-2027-0001
```

Check-in refuses when induction is unacknowledged, the
company is pending or suspended, or a contractor's insurance
is missing or expired on the day — the expiry day itself
still passes, so renew before the morning it lapses, from
`visitors report compliance`, which lists blocked companies
first and warns inside the horizon. A badge is held by one
checked-in visitor at a time across all sites, and the same
person from the same company cannot be on site twice; both
refusals name the holder, which usually means a check-out was
missed. Unannounced arrivals use `visitors walk-in`, which
registers and checks in together — a refusal leaves no
phantom visit behind. During the day, `report on-site` is
the evacuation list, longest-staying first, and
`report overstays --grace-minutes 30` finds people still in
past their expected departure; exactly at departure is not
an overstay. Close the loop on expected visits that never
happened with `visit no-show` or `visit cancel`, so history
stays honest.

## 43. Dangerous work: permits to work

Hot work, confined-space entry, and cold-room work run under
a permit that names the hazards before anyone starts.

```bash
frostline permits create --type hot_work --chamber FZ-01 --work "Weld evaporator bracket" --issuer jo --acceptor sam --from 2026-12-27T08:00:00Z --until 2026-12-27T16:00:00Z
frostline permits hazard add PTW-2026-0001 "Sparks near packaging" --risk high
frostline permits control add PTW-2026-0001 "Fire watch posted"
frostline permits control confirm PTW-2026-0001 1 --by jo
frostline permits isolation add PTW-2026-0001 "Evaporator fan breaker" --lock L-44
frostline permits issue PTW-2026-0001
frostline permits isolation apply PTW-2026-0001 1 --by sam
frostline permits accept PTW-2026-0001
frostline permits report board
frostline permits close PTW-2026-0001 --handback "Area clear, fan running" --restore-isolations
```

Issuer and acceptor are different people, and the window is
capped at fourteen days. Issuing refuses until at least one
hazard and one control are named and every control is
confirmed, and it holds the chamber: a second live permit
overlapping the same chamber is refused, while one starting
exactly as the first ends is fine. Acceptance is the named
acceptor confirming every isolation point is applied, inside
the window. During the day `report board` is the live list
judged against the clock and `report alerts` names permits
expired or expiring inside the horizon — an expired permit
is not a status change, it is work that must stop or be
extended with a reason, which re-checks the chamber clash.
Suspend for alarm tests and breaks in the work; resuming
refuses if someone restored an isolation meanwhile. Close is
the handback: a note, and every applied isolation restored,
either one by one or stamped with `--restore-isolations`.
Cancel a draft or issued permit that will not run; cancelling
with isolations still applied is refused, so nothing is left
locked out on paper only.

## 44. Paper that matters: documents and retention

Procedures and records live in a register with versions,
review dates, and a retention policy per category.

```bash
frostline documents policy set PROCEDURE --years 7 --action archive
frostline documents create "Chamber defrost procedure" --category PROCEDURE --owner qa.lead --site NORTH
frostline documents submit DOC-2026-0001
frostline documents approve DOC-2026-0001 --by ops.manager
frostline documents ack-require DOC-2026-0001 W-101 W-102
frostline documents ack DOC-2026-0001 W-101
frostline documents report acknowledgements --outstanding
frostline documents report review-due --within-days 60
```

Approval stamps the effective date and the next review date;
`report review-due` is the chase list, overdue first. A new
version of an approved document sends it back to draft for a
fresh review cycle, and acknowledgements of the old version
stop counting — require the current version again and chase
the outstanding list by name. Retire superseded documents
with `obsolete` and a reason; the disposition date is
derived from that date plus the category policy, so
tightening a policy re-judges everything already obsolete.
`report disposition` separates what is due, what is held, and
what has no policy at all — a category with no policy is
never disposable and shows up there instead of vanishing.
When a claim or audit touches a document, place a legal hold
with the reason; disposition refuses while the hold stands
whatever the dates say, and releasing the hold needs its own
reason. Record the final destruction or archiving with
`dispose`; repeating it conflicts, so the register keeps one
honest ending. The files themselves live outside Frostline —
the register is the index and the evidence trail.

## 45. What could hurt us: the risk register

Score the risk before controls, credit the controls, then
treat what is left or accept it deliberately.

```bash
frostline risks create temperature "Compressor failure in FZ-01" --likelihood 3 --impact 5 --owner maintenance --chamber FZ-01
frostline risks control add RSK-2026-0001 "Standby compressor auto-start" --effectiveness partial
frostline risks assess RSK-2026-0001 --likelihood 2 --impact 5 --by qa-lead --note "Standby covers single failure"
frostline risks action add RSK-2026-0001 "Second standby unit" --owner engineering --due 2027-03-31 --target-likelihood 1 --target-impact 5
frostline risks treat RSK-2026-0001
frostline risks report heat-map
frostline risks report overdue-reviews
frostline risks report overdue-actions
```

The inherent score is likelihood × impact before controls;
assessment records the residual score the controls earn, and
the effective score — residual once assessed — orders the
register and fills the heat map, extreme (15–25) first in
front of management. Treatment needs an open action with an
owner and a due date; monitoring starts only when actions
are settled with at least one completed. Acceptance is a
named person with a reason and no actions open, and accepted
risks stay on the review cycle, so `report overdue-reviews`
still chases them — acceptance is a decision, not a burial.
Every assessment and review reschedules the next review one
interval out, and the first review falls due even before
assessment, so an unassessed risk cannot sit quietly.
Reopen a closed or accepted risk when the world changes —
the standby unit is decommissioned, the supplier folds — and
it returns to treating with a fresh review date.

## 46. Customer access: portal tokens

Statement packs and SLA bundles (section 27) are files; whoever
serves them to the customer gates the fetch with a token. Issue
one per customer system, scoped to what it may read:

```bash
frostline portal token create ACME --label "AP system" \
    --scope statements --scope invoices --valid-days 90 \
    --daily-limit 250
frostline portal token list --customer ACME
frostline portal token verify flp_… --scope statements \
    --resource PACK-2026-0001
frostline portal token usage --customer ACME
frostline portal token expiring --within-days 14
```

The token itself prints exactly once at creation — hand it over
then, because only its hash is kept and a lost token is revoked
and reissued, never recovered. Verification answers granted or
denied with a reason and an exit code scripts can gate on, and
every attempt lands in the access log (`portal token log`), so a
denied flood or a scope probe is visible rather than silent.
Granted requests spend the daily limit the issuing admin stated
for that customer (`--daily-limit` is required; there is no
built-in cap); watch `usage` before a customer's month-end job
hits it. Rotate on staff changes at the
customer: `portal token revoke ID --reason "staff change"`, then
create the replacement. Closing a customer stops their tokens
verifying; suspending one does not, so revoke explicitly if a
suspension should cut portal access too.

Failures on your side of the fence can report themselves: set
`FROSTLINE_SENTRY_DSN` to a Sentry project DSN (hosted or
self-hosted) and failed commands arrive there as redacted
envelopes, alongside or instead of the error webhook. It is off
when unset, needs no SDK, and can never change a command's
output or exit code — see the CLI reference for the variables.

## 47. Telling other systems: webhooks and the audit chain

When the billing system, the customer's ERP, or a dashboard
needs to hear about Frostline events, subscribe it to the audit
actions it cares about:

```bash
frostline webhooks create "billing sync" https://example.com/hook \
    --event invoice --event credit
frostline webhooks ping 1 --dry-run
frostline webhooks ping 1
frostline webhooks dispatch --limit 100
frostline webhooks deliveries --status failed
frostline webhooks stats
```

The signing secret prints once at creation — hand it to the
receiving system's operator then, because only its hash is kept
and a lost secret is rotated, never recovered. `ping --dry-run`
shows the exact payload and signature without sending, so the
receiver can build its verifier before anything goes live; the
real ping exits non-zero unless the receiver answers 2xx. Run
`dispatch` from cron every few minutes: events queue in an
outbox, so a receiver that is down retries on a backoff (1m to
6h, six attempts) instead of blocking warehouse work, and
`deliveries --status failed` plus `attempts` show what happened
before you `requeue`. Pause a subscription during the
receiver's maintenance — events during a pause are skipped, not
held, so resume deliberately and expect a gap the receiver
reconciles from its own records.

For auditors, the plain audit export proves little once the file
leaves the building. The hash chain does:

```bash
frostline audit chain export audit-2026-12.jsonl --since 2026-12-01
frostline audit chain verify audit-2026-12.jsonl
frostline audit chain verify audit-2026-12.jsonl --against-db
frostline audit chain summary --since 2026-12-01
```

Each record hashes the one before it and a trailer seals the
count and head hash, so an altered, deleted, reordered, or
truncated record breaks verification at a named line.
`--against-db` goes further and compares every record to the
live audit row, catching edits made to the database after
export. Record the head hash the export prints somewhere the
file cannot reach — a ticket, an email to the auditor — because
that anchor is what catches a wholesale rewrite. Details are
redacted before hashing, so the chain never carries a secret
out with it.

## 48. Reports on a schedule: subscriptions

The morning occupancy mail and the month-end valuation should
not depend on someone remembering. Register them once:

```bash
frostline report-subscriptions create "morning occupancy" \
    --report occupancy --cadence daily \
    --recipient ops@example.com --send-time 06:00
frostline report-subscriptions create "weekly compliance" \
    --report compliance --cadence weekly --weekday monday \
    --format csv --recipient qa@example.com
frostline report-subscriptions create "month-end valuation" \
    --report valuation --cadence monthly --day-of-month 1 \
    --recipient finance@example.com
```

Frostline schedules and ledgers; it does not send mail, so no
transport credentials live in the database. An operator script
on cron polls what is due, produces each report, sends it, and
ledgers the run:

```bash
frostline report-subscriptions due
frostline report occupancy
frostline report-subscriptions mark-run 1 --note "sent to ops"
frostline report-subscriptions runs --subscription 1
```

`due` names the exact period each run covers, so the script
knows what to produce before marking. Periods tile with no gaps:
if the script is down for a week, one late mark stretches back
to where the previous run stopped and settles every missed
period at once — nothing is silently dropped, and nothing is
sent twice, because double-marking is race-safe. Pause a
subscription while its audience is away; paused periods are
skipped rather than caught up, and resuming starts from now
without rescheduling anything the ledger already covers. A
monthly day of 31 clamps to month-end, so February still gets
its report.

## 49. Letting other systems in: API keys

Portal tokens (section 46) are per-customer; integrations that
act for the warehouse itself — a WMS sync, a reporting job — get
an API key instead. Issue one per integration, with the narrowest
scope that works:

```bash
frostline api-keys create wms-sync --scope read --scope write \
    --valid-days 180
frostline api-keys list --status active
frostline api-keys expiring --within-days 14
```

The key prints exactly once; only its hash is stored, so a lost
key is revoked and reissued, never recovered. Scopes nest —
`admin` implies `write` implies `read` — and the default grant is
read-only. Whatever serves the integration verifies the presented
key and gates on the exit code:

```bash
frostline api-keys verify flk_... --scope write
```

Verification reports why a key was denied (`unknown_key`,
`revoked`, `expired`, `scope_not_granted`) without raising, and a
granted check bumps the usage counter and last-used stamp, so
`list` shows which integrations are actually alive. Rotate before
expiry: create the replacement under a new name (names are never
recycled), move the integration over, then revoke the old key
with a reason. The `expiring` list is the chase list — put it in
the month-end order below so no sync dies quietly.

## 50. Keeping logs from growing forever: retention

Operational logs grow without bound unless someone decides how
much history is enough. Retention policies make that decision
explicit per log — and only for logs: the sweepable targets are
the portal access log, webhook delivery attempts, and sensor
readings. The audit log and every financial table cannot be
swept here at all.

```bash
frostline retention list
frostline retention set portal_access_log --days 90 \
    --note "customer dispute window"
frostline retention set webhook_delivery_attempts --days 180
frostline retention preview
```

Always preview before the first sweep: it names the cutoff and
exactly how many rows would go, and `--days` on a named target
sizes a horizon before you arm it. A row exactly that many days
old is kept. Webhook attempts under a still-pending delivery are
never deleted — they are the retry evidence. Sensor readings are
archive-counts only: preview tells you how many rows an archive
would cover, and sweep skips them, because readings are the
cold-chain evidence behind excursion verdicts.

```bash
frostline retention sweep --batch-size 500
frostline retention sweeps
```

Sweeps delete in bounded batches and ledger every run, including
zero-delete ones, so "when did we last clean this, and how much
went" always has an answer. Pause a policy while an incident
needs the history, and resume it after; updating the horizon on
a paused policy does not re-arm it. Nothing sweeps on its own —
run it from cron, after a backup, and check the ledger at month
end.

## 51. Named humans: operator accounts and sessions

The `--actor` name in the audit log is a claim; operator accounts
make it a person. Create one account per human, with the narrowest
role that fits — `viewer` reads, `operator` works, `admin`
administers:

```bash
frostline operators create sam.reed --password '...' --role admin
frostline operators create jo.park --password '...' --role operator
frostline operators list --status active
```

Passwords (at least 10 characters) are stored only as PBKDF2
digests, never recoverable — a forgotten password is an admin
reset, which also revokes the operator's live sessions. Passwords
on the command line are visible in shell history and process
listings, so feed them from a secrets manager or an interactive
wrapper rather than typing them where they linger.

Whatever serves the warehouse floor logs the operator in and gates
on the exit code; the session token prints exactly once and only
its hash is kept:

```bash
frostline operators login sam.reed --password '...' --valid-hours 8
frostline operators verify-session fls_... --role operator
frostline operators logout fls_...
```

The operator states the session lifetime at each login
(`--valid-hours` is required, maximum 720; there is no default
lifetime). Sessions are judged against the operator's current
status and role, so demoting or disabling someone takes effect at
the next check, not at token expiry. Passwords of at least 10
characters and a lockout after five failed logins for fifteen
minutes are site security policy — no law or standard sets these
numbers, and they are not adjustable at runtime. Attempts during
the lock are logged but do not extend it, and `operators unlock`
clears a lockout early once you know it was fat fingers, not an
attack. Every attempt, including
unknown usernames, is in the login audit:

```bash
frostline operators history --outcome denied
frostline operators sessions --username sam.reed
```

When someone leaves, disable the account with a reason: their
sessions die immediately and the username is never recycled, so
old audit entries keep meaning one person. Review the denied
history and the active session list at month end.

## 52. Turning behaviour on gradually: feature flags

A new picking flow or a stricter expiry rule should not land on
everyone at once. A flag starts off, then rolls out by percent,
with overrides for the site or customer who goes first — or last:

```bash
frostline flags create new-picking-flow \
    --description "Wave picking v2"
frostline flags override new-picking-flow customer ACME --on
frostline flags update new-picking-flow --enable --rollout 25
frostline flags evaluate new-picking-flow --customer ACME
```

Evaluation is boring on purpose: a customer override decides, then
a site override, then the master switch, then the rollout bucket —
a deterministic hash of the subject, so the same customer is
consistently in or out and raising the percent only ever adds
people. `evaluate` exits 0 when on and 1 when off, with a
machine-readable reason either way; an unknown flag is off, never
an error, so a typo in a flag check cannot crash the operation it
gates (it also cannot turn anything on — check `flags list` when a
rollout seems inert).

Raise the percent in steps, watch the operation, and keep the
override list short: overrides force on or off regardless of
switch and rollout, so a forgotten one silently exempts a customer
forever. `flags show` lists them and `flags history` answers who
changed what, when. When the behaviour is simply how things work,
set the rollout to 100 and remove the overrides; there is no flag
deletion, so disable retired flags and let the history stand.

## 53. Wording that cannot drift: notification templates

The excursion alert should say the same thing every time, on every
channel, and nobody should discover a broken placeholder while a
chamber is warming. Keep the wording as a versioned template per
key and channel:

```bash
frostline templates create excursion-alert email \
    --subject "Chamber {chamber} is warm" \
    --body "Chamber {chamber} is at {temperature} C, above its {limit} C limit."
frostline templates create excursion-alert sms \
    --body "Chamber {chamber} is at {temperature} C (limit {limit} C)."
frostline templates preview excursion-alert email --var chamber=FZ-01
frostline templates render excursion-alert email \
    --var chamber=FZ-01 --var temperature=-8.5 --var limit=-18
```

Frostline renders; it does not send. The sender script consumes
the rendered subject and body and owns delivery — and HTML
escaping, if it embeds values into HTML mail. Rendering is strict
in both directions: a missing variable or an extra one fails by
name instead of shipping a half-filled alert or hiding that the
caller and wording have drifted apart. `preview` is the lenient
path for eyeballing wording, filling missing values with `<name>`
markers and reporting them. Placeholders are a deliberately tiny
grammar — `{name}`, with `{{` and `}}` for literal braces in a
JSON webhook body — and malformed wording is refused when saved,
not when the alert fires. Email needs a subject, SMS has none and
reports its segment count, and a webhook subject is an optional
event name.

Wording changes are versions, not edits:

```bash
frostline templates revise excursion-alert email \
    --body "Chamber {chamber} is now {temperature} C (limit {limit} C)." \
    --note "shorter alert"
frostline templates versions excursion-alert email
frostline templates rollback excursion-alert email 1
frostline templates show excursion-alert email --version 1
```

Revising appends an immutable version and points the template at
it; identical wording saves nothing, and a description-only change
creates no version. Rollback moves only the pointer — the version
rolled away from stays on record, and the next revision numbers
past every version ever saved, so "what did the alert say last
Tuesday" stays answerable. When a message is retired, archive it:
history is kept and preview still works, but rendering, revising,
and rolling back refuse until it is reactivated.

## 54. Recurring work on the record: scheduled jobs

Backups, expiry sweeps, retention sweeps, and report runs should
not depend on someone remembering — or on a cron line nobody can
audit. Register each recurring job once, with the interval and a
label naming what the operator script runs:

```bash
frostline jobs create "nightly backup" \
    --command "backup --full" --interval 1440
frostline jobs create "expiry sweep" \
    --command "expiry sweep" --interval 360
frostline jobs list --enabled
```

Frostline is the registry and the evidence, not the executor: it
never runs the command label. A timer polls what is due, runs the
work, and ledgers the outcome:

```bash
frostline jobs due
frostline jobs mark-run "nightly backup" --duration 312
frostline jobs mark-run "expiry sweep" --failure \
    --note "chamber controller offline"
frostline jobs runs --status failure
```

`due` lists enabled jobs whose moment has arrived, most overdue
first, with how overdue each is and how many whole intervals were
missed. Marking a run advances the schedule by whole intervals
past the finish, keeping its phase — a daily 02:00 job stays at
02:00 — so a weekend outage settles in one catch-up run instead of
bursting on recovery. Two pollers racing the same due job cannot
both ledger it, though execution itself has no claim or lease, so
keep the work idempotent. Start, finish, and duration are judged
as a set: give any two and the third is derived; give all three
and they must agree. A failure ledgers exactly like a success —
`mark-run` still exits 0 — and the consecutive-failure streak on
the job row is the chase list, reset by the next success.

Running a job early is explicit: mark it `--manual` and the
cadence resets from that finish. Disabling a job skips its runs
rather than catching them up, and re-enabling after the moment
passed schedules one interval out. Names are never recycled and
there is no delete, so a retired job is disabled and its ledger
stays answerable. Check `jobs due` and the failure ledger at month
end; a job that is always overdue or always failing is a schedule
nobody owns.

## 55. Who do we call: the address book

When a chamber alarms at 04:40, the question is never whether a
phone number exists somewhere — it is whose, and whether it is
current. The address book keeps people, not accounts: each contact
has a name, a kind (`customer`, `supplier`, `carrier`, `other`),
an organisation in free text, and ordered email and phone
channels, the first of each being the primary one to try.

```bash
frostline contacts create "Sam Reed" carrier \
    --organisation "Nile Cold Transport" \
    --phone "+20 100 123 4567" --tag night-shift
frostline contacts list --kind carrier --tag night-shift
frostline contacts search 4567
```

A contact always keeps at least one reachable channel: creation
without an email or phone is refused, and so is an update that
edits the last channel away — swapping an email for a phone in
one update is fine. Phones are stored as digits with an optional
`+`, so `+20 100 123 4567` and `+201001234567` are the same number
and searching the last digits finds it. A shared switchboard may
sit on several contacts; identity is the name within its kind, so
the same person can be both a supplier contact and a carrier
contact without the records colliding.

```bash
frostline contacts update "Sam Reed" carrier \
    --email sam@example.com --tag night-shift --tag weekend
frostline contacts archive "Sam Reed" carrier
frostline contacts reactivate "Sam Reed" carrier
```

Updates replace the channel and tag lists wholesale, so name
every channel that should survive an edit. When someone leaves,
archive them: they leave list and search results, refuse edits,
and keep their name reserved, so a later create under the same
name points you at reactivating the old record instead of quietly
starting a second one. Tags are the rota in miniature —
`night-shift`, `weekend`, `escalation` — keep them few and
consistent, and the 04:40 question answers itself.

## 56. The same list every shift: saved views

Every shift re-runs the same handful of list filters: lots
expiring this week, open claims, chambers in excursion. A saved
view gives one filter a name, per owner and entity, so it is
looked up instead of retyped — and two operators can each keep
their own "Expiring soon" over lots without colliding, because
the owner is part of the identity and defaults to whoever is
running the command.

```bash
frostline views create "Expiring soon" lots \
    --filter '{"status": "available", "days": 7}' --default
frostline views create "Open claims" claims \
    --filter '{"status": "open"}' --shared
frostline views list --entity lots
frostline views default lots
```

The filter is one JSON object of scalar or scalar-list values,
validated before it is stored — identifier-shaped keys, bounded
size, no nested objects, no non-finite numbers — and stored
canonically, so the same filter spelled two ways is the same
view content and a no-op edit writes no audit entry. An empty
filter is legitimate: the whole list, named. Frostline stores
and returns the filter; applying it to the list stays with the
operator tooling, the same split as report subscriptions and
scheduled jobs.

Marking a view `--shared` makes it visible to everyone, while
only its owner edits it — share the team's standard views, keep
personal ones private. Each owner has at most one default per
entity, the view a list opens with: setting a new default clears
the old one in the same transaction, and deleting the default
simply leaves none.

```bash
frostline views update "Expiring soon" lots \
    --filter '{"status": "available", "days": 3}'
frostline views set-default "Open claims" claims
frostline views delete "Expiring soon" lots
```

Views are convenience, not evidence, so they delete outright
rather than archiving; every create, update, default change, and
deletion is still audited. When a filter stops matching how the
shift actually works, update it in place — the name the team
knows survives, and the audit trail shows when the meaning
changed.

## 57. Cases, pounds, and gallons: units of measure

Stock arrives in cases, is weighed in pounds, and is billed in
kilograms, and every hand conversion between them is a rounding
error waiting for a customer to find. The units registry holds
each unit's exact size in its dimension's base — mass in
kilograms, volume in litres, count in eaches — as a fraction,
never a rounded decimal, so a conversion is exact arithmetic
with the rounding shown rather than hidden.

```bash
frostline units seed
frostline units create case24 "case of 24" count --factor 24
frostline units convert 2.5 lb kg
frostline units list --dimension mass
```

`units seed` installs the standard metric and imperial units in
one idempotent step; register pack sizes like a case of 24 as
count units of your own. `convert` prints the result rounded
half-up beside the exact fraction, so anyone checking the maths
sees both numbers. Quantities are exact decimals — a float that
has already lost precision is refused rather than converted —
and converting across dimensions, pounds to litres, is refused
outright.

A unit's code, dimension, and factor never change once created:
redefining a case from 24 to 12 would silently rewrite every
conversion already made with it. When a supplier changes a pack
size, retire the old unit and register the new one under a new
code; retired units refuse new conversions but stay on the
record, codes are never recycled, and the base units cannot be
retired at all.

```bash
frostline units retire case24 --reason "supplier moved to cases of 12"
frostline units create case12 "case of 12" count --factor 12
```

## 58. Days the warehouse is closed: the holiday calendar

Delivery promises, count schedules, and payment terms all count
business days, and business days depend on which days the
warehouse is actually closed. The holiday calendar records
those days — global holidays for every site, plus each site's
own — and answers the arithmetic against them instead of
leaving it to whoever is holding the calendar.

```bash
frostline holidays create 2026-12-25 "Christmas Day" --recurring
frostline holidays create 2026-12-28 "North depot stocktake" --site north
frostline holidays list --year 2027 --site north
frostline holidays check 2026-12-28 --site north
```

A recurring holiday repeats yearly from its first occurrence —
29 February is observed on 28 February in non-leap years — and
a site's calendar is the global entries plus its own, so
`list --site` shows exactly the days that site is closed. A
named site must exist in the register, so a typo cannot create
a holiday nobody's calendar includes.

```bash
frostline holidays add 2026-12-23 3
frostline holidays count 2026-12-01 2026-12-31 --site north
frostline holidays next 2026-12-25
```

Business days are Monday to Friday that are not holidays for
the site. `check` exits 1 on a weekend or holiday, so a script
can gate a dispatch on it; `add` walks business days forwards
or backwards without counting the start date, which is how a
three-business-day promise made before Christmas lands on the
right date; `count` separates weekend days from weekday
holidays so a holiday falling on a Saturday is never
double-counted. When a closure moves, update the entry in
place — or move it between a site and global — and the audit
trail shows when the calendar changed.

## 59. What the euro was worth that day: FX reference rates

When finance asks what rate a December conversion used, the answer
should be a record, not a memory. The reference-rate history keeps
the figure a source published for one currency pair on one date —
one euro bought 1.0850 dollars — with its source beside it, exact
to the decimal as published.

```bash
frostline fx-history record EUR USD 2026-12-24 1.0850 --source ECB
frostline fx-history lookup EUR USD 2026-12-27
frostline fx-history convert 1250.00 EUR USD 2026-12-27
frostline fx-history pairs
```

Lookup is nearest-prior: a Sunday resolves to Friday's published
rate, the result says how many days old that rate is, and a future
rate is never used for a past date. `--max-age-days` refuses a
rate that has gone stale instead of converting at it quietly —
worth setting on any scripted conversion, so a missed week of
recordings fails loudly rather than pricing on old evidence.
`convert` shows the rounded result beside the exact product, so
the rounding is visible to whoever checks the maths.

One rate per pair per date: if the source republishes a corrected
figure, `fx-history correct` replaces it in place and the audit
trail keeps both values, rather than a second rate making lookup
a coin toss. Record the direction you actually convert in — the
inverse pair is its own series, because a reciprocal is generally
not an exact decimal. And this history reprices nothing: the
operational rates billing converts at live in the currency
register, so recording a reference rate is evidence for reporting,
never a silent invoice change.

```bash
frostline fx-history correct EUR USD 2026-12-24 --rate 1.0860 --source ECB
frostline fx-history list --base EUR --quote USD --from 2026-12-01
```

## 60. When the doors are open: site hours and time zones

A dispatch promised for "Monday morning" means different hours
in Cairo and Berlin, and a night shift that starts Friday
evening is still Friday's shift at 03:00 on Saturday. Site
hours publish each warehouse's weekly pattern in its own time
zone, so "is it open?" is answered against the pattern instead
of guessed from the caller's clock.

```bash
frostline site-hours set-timezone NORTH Africa/Cairo
frostline site-hours set-day NORTH monday 08:00 17:00
frostline site-hours set-day NORTH friday 22:00 06:00
frostline site-hours close-day NORTH sunday
frostline site-hours show NORTH
frostline site-hours check NORTH --at 2026-12-28T06:30:00Z
```

Create the profile first — the zone defaults from the site
register, and afterwards the two are independent, so moving
one never silently moves the other — then publish one window
per weekday the site trades; a weekday with no window is
closed. Windows are local wall-clock and half-open: open at
the opening minute, closed again at the closing minute. A
close earlier than the open runs overnight into the next day,
which is how the Friday 22:00–06:00 shift above still covers
Saturday's small hours, and `00:00`–`24:00` is a full day.

`check` takes a UTC instant (or now), converts it into the
site's zone with daylight-saving included, and says whether
the site is open, which window covers it, and when the answer
next flips. It exits 1 while closed, so a script can gate a
dispatch on it the same way `holidays check` gates a date.
The two compose but neither replaces the other: site hours
answer the weekly pattern, the holiday calendar answers which
days are closed outright, and a site can be inside its Monday
window on a Monday that is a holiday.

## 61. Next year's holidays in one go: holiday packs

Every December the same published list gets typed into the
calendar date by date, and one typo quietly moves a closure.
A holiday pack records the published list once, with where it
came from, and applies it to a calendar when it is ready —
reviewed as a list first, not discovered entry by entry.

```bash
frostline holiday-packs create EG-2027 "Egypt public holidays 2027" --source "Official gazette"
frostline holiday-packs add-entry EG-2027 2027-01-07 "Coptic Christmas" --recurring
frostline holiday-packs add-entry EG-2027 2027-04-25 "Sinai Liberation Day"
frostline holiday-packs show EG-2027
frostline holiday-packs apply EG-2027 --dry-run
frostline holiday-packs apply EG-2027
frostline holiday-packs apply EG-2027 --site NORTH
```

Defining or editing a pack changes no calendar; only `apply`
copies entries in, globally or to one site's calendar. Run
`--dry-run` first: it reports exactly what would be created,
what is already there, and what clashes, and writes nothing.
Identical entries already in the calendar are skipped, so
applying twice — or applying the same pack to a second site —
is safe. A clash (same date and name, but a different
recurring flag or note, or an occurrence collision with a
recurring holiday) is reported and left unchanged for a human
to settle in the calendar; the pack never overwrites what is
stored. Deleting the pack afterwards removes only the list:
holidays it applied stay in the calendar, and there is no
un-apply.

## 62. The door is out of service: blackout windows

A door goes down for a seal replacement and the booking
board still shows it free, so trucks get promised a door
that cannot open. A blackout records the window when the
door must not be booked, with the reason, so anyone checking
the door sees the closure before promising it.

```bash
frostline blackouts create DOCK-1 2026-12-28T06:00:00Z 2026-12-28T18:00:00Z "Seal replacement"
frostline blackouts check DOCK-1 --at 2026-12-28T09:00:00Z
frostline blackouts window DOCK-1 2026-12-29T06:00:00Z 2026-12-29T10:00:00Z
frostline blackouts update 1 --ends-at 2026-12-28T20:00:00Z
frostline blackouts list --door DOCK-1
frostline blackouts cancel 1
```

Windows are UTC and half-open: the door is blacked out from
the start instant and free again at the end instant, so a
second blackout can start exactly where the first ends, but
two active blackouts on one door never overlap. Recording
one over appointments that still hold the door is refused —
reschedule those trucks first, or pass `--allow-booked` to
record the closure anyway and get the appointments reported
back, untouched, for someone to move. `check` answers for
one instant and `window` for a proposed span; both exit 0
when the door is usable and 1 when it is not. Booking an
appointment consults blackouts too, so a booking into a
blacked-out window is refused with the window and reason
named; `window` is still the way to test a span before
promising a door. Cancelling keeps the window and
its reason in history and frees the slot; there is no
delete.

## 63. Coils on a timetable: defrost schedules

A freezer chamber defrosts on a weekly rhythm — Monday and
Thursday at half past two, forty-five minutes while the
coils run hot — and nobody should have to remember which
chamber is warm when. A defrost schedule records one
weekly run per chamber so the pattern is written down and
checkable.

```bash
frostline defrost create FZ-01 monday 02:30 45 --note "Coil A"
frostline defrost create FZ-01 thursday 02:30 45
frostline defrost list --chamber FZ-01
frostline defrost next FZ-01 --after 2026-12-28T00:00:00Z
frostline defrost next --after 2026-12-28T00:00:00Z
frostline defrost check FZ-01 --at 2026-12-28T02:45:00Z
frostline defrost update 1 --starts-at 03:00 --duration 60
```

Times are UTC, and a run belongs to the weekday it starts
on even when it spills past midnight — a Sunday 23:40 run
still counts as Sunday's, and it blocks a Monday 00:15 run
on the same chamber. Two enabled runs on one chamber may
touch but never overlap anywhere in the week. Parking a
seasonal pattern is `--disabled` on create, or
`defrost update ID --disabled`: a disabled run never runs
and never blocks, and switching it back on into an overlap
is refused. `next` with a chamber shows its first run at
or after the moment; without one it lists every chamber's
next run, soonest first, which is the board to check
before a night shift. `check` exits 0 while the chamber is
cooling and 1 while it is defrosting. Deleting a schedule
removes it outright — disabling is the way to keep the
pattern on paper. There are no per-date exceptions, so
skipping one run means disabling and re-enabling around
it, and excursions are not suppressed automatically during
a defrost window.

## 64. Due before it drifts: calibration reminders

Every sensor type drifts on its own clock — temperature
probes every six months, humidity probes every quarter —
and the warning has to arrive before the due date, not
after an auditor finds it. A reminder rule pins one
sensor type to its calibration interval and how many days
ahead the warning starts; an assignment says which type
each sensor is, because sensors carry no type of their
own.

```bash
frostline calibration-reminders create TEMPERATURE 180 --warn-before 30
frostline calibration-reminders create HUMIDITY 90 --warn-before 14
frostline calibration-reminders assign TEMP-01 TEMPERATURE
frostline calibration-reminders assignments --sensor-type TEMPERATURE
frostline calibration-reminders due --at 2026-12-28T00:00:00Z
frostline calibration-reminders update TEMPERATURE --interval 365
frostline calibration-reminders unassign TEMP-01
```

`due` is the morning board: assigned sensors overdue or
inside their warning window, never-calibrated first, then
soonest due. The due moment is the earlier of last
calibration plus the rule interval and the sensor's own
recorded due date, so a shorter promise on the sensor
itself is never hidden by a generous rule. `--horizon`
looks further ahead than each rule's window when planning
a calibration round. `due` exits 1 while any listed
sensor is overdue, so a cron job can page on it. Retired
sensors drop off the board, and a disabled rule reminds
nobody — park a type whose programme is suspended with
`--disabled` rather than deleting it. Deleting a rule
with sensors still assigned is refused; unassign them
first, or reassign them to their new type. Recording a
calibration does not read the rule for its interval yet —
the rule drives the reminder, the calibration record
still carries its own due date.

## 65. A ceiling per chamber: chamber energy budgets

A freezer hall's power bill arrives as one number, but the
overspend usually lives in one chamber — a door seal gone,
a coil icing, a setpoint someone lowered. A chamber energy
budget pins one chamber to one calendar month and a kWh
ceiling, so the month can be judged chamber by chamber
while there is still time to act.

```bash
frostline chamber-budgets create FZ-01 2026-12 12500 --alert-percent 90
frostline chamber-budgets create CH-01 2026-12 8000.5
frostline chamber-budgets list --month 2026-12
frostline chamber-budgets variance 2026-12
frostline chamber-budgets update FZ-01 2026-12 --kwh 13000
frostline chamber-budgets delete FZ-01 2026-12
```

`variance` is the month-end board: each enabled budget
against the consumption summed over the chamber's meters,
worst first — `over` past the ceiling, `tight` past the
alert share, `within`, then `unmetered`. Unmetered means
nothing measures the chamber, so there is no actual to
report; it never reads as zero consumption, and the
`complete` flag says whether every meter brackets the
month with a baseline and a closing reading. `variance`
exits 1 while any listed chamber is over, so a cron job
can page on it before the invoice lands. Parking a
chamber that is shut for the season is `--disabled` on
create, or `update --disabled`: a parked budget stays off
the report without losing the recorded ceiling. Deleting
removes the budget outright. A decommissioned chamber
takes no new budget or ceiling change, but rewording,
parking, and deleting its recorded months still work, so
history stays tidy. Site-level meters do not feed chamber
variance — only meters on the chamber itself count.

## 66. The leveller is coming apart: door maintenance windows

A blackout says a door must not be booked; a maintenance
window says why, who is doing the work, and under which
work order. Schedule the window before the contractor
arrives and the door stops taking bookings for exactly
that span — no more, because completing the work early
frees the rest of it.

```bash
frostline door-maintenance create DOCK-1 2026-12-28T06:00:00Z 2026-12-28T18:00:00Z "Leveller overhaul" --contractor "Doorworks Ltd" --work-order WO-1042
frostline door-maintenance list --door DOCK-1 --status scheduled
frostline door-maintenance check DOCK-1 --at 2026-12-28T09:00:00Z
frostline door-maintenance update 1 --ends-at 2026-12-28T20:00:00Z
frostline door-maintenance complete 1
frostline door-maintenance cancel 1
```

Scheduling over appointments that still hold the door is
refused, so a clash surfaces while there is time to move
the work or the trucks; `--allow-booked` schedules anyway
and reports the appointments it left alone. Two scheduled
windows on one door may not overlap, but a window may sit
inside a blackout — planned work during a yard closure is
exactly when to do it. `check` exits 1 while the door is
under maintenance, so a script can gate work on it.
Completing frees the door from that moment; cancelling
calls the work off; both keep the record, so last
quarter's door history is still there to read. A retired
door takes no new or rescheduled maintenance, but
rewording, completing, and cancelling its recorded
windows still work.

## 67. No more on credit: customer credit holds

When a customer's invoices age past arguing about, put
the hold on the record instead of in someone's memory:
why, how much is at risk, and who placed it. One hold
per customer is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline credit-holds place ACME "Invoices 60 days overdue" --note "Chased twice" --exposure 12500.00
frostline credit-holds list --status active
frostline credit-holds check ACME
frostline credit-holds update 1 --exposure 9000
frostline credit-holds release 1 --note "Paid in full"
```

`check` exits 1 while a hold is active, so a script can
gate new credit work on it before anyone picks stock.
Placing a second hold is refused naming the one already
in force — reword that one as the story changes instead.
Releasing keeps the row with its release note, so last
quarter's hold is still there to read, and a fresh hold
can be placed if the customer slips again. A closed
customer takes no new hold, but rewording and releasing
its recorded one still work. The hold does not itself
suspend the customer or touch their credit limit; it is
the register the decision is recorded in.

## 68. Fenced off: location quarantine zones

When a location turns suspect — pest droppings, a
temperature excursion, damaged racking — fence it on the
record instead of with tape and memory: why, what kind
of zone, and when it gets reviewed. One hold per
location is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline quarantine place A-01-2 "Pest droppings found" --kind pest --review-by 2027-01-15
frostline quarantine list --status active
frostline quarantine check A-01-2
frostline quarantine update 1 --review-by 2027-01-20
frostline quarantine release 1 --note "Deep cleaned and cleared"
```

`check` exits 1 while a hold is active, so a script can
gate stock movement on it before anyone picks from or
puts away into the location. Placing a second hold is
refused naming the one already in force — reword that
one as the story changes instead. Releasing keeps the
row with its release note, so last quarter's quarantine
is still there to read, and a fresh hold can be placed
if the location slips again. A decommissioned location
takes no new hold, but rewording and releasing its
recorded one still work. The hold does not itself block
the location row or move stock out; it is the register
the decision is recorded in.

## 69. No more orders: supplier quality holds

When a supplier's goods turn suspect — split gloves, a
broken cold chain, missing certificates — put the hold
on the record instead of in someone's memory: why, how
severe, and when it gets reviewed. One hold per
supplier is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline supplier-holds place GLOVE-CO "Nitrile gloves split on arrival" --category contamination --severity critical --review-by 2027-01-15
frostline supplier-holds list --status active
frostline supplier-holds check GLOVE-CO
frostline supplier-holds update 1 --review-by 2027-01-20
frostline supplier-holds release 1 --note "Replacement batch passed inspection"
```

`check` exits 1 while a hold is active, so a script can
gate ordering on it before anyone raises a purchase
order. Placing a second hold is refused naming the one
already in force — reword that one as the story changes
instead. Releasing keeps the row with its release
note, so last quarter's hold is still there to read,
and a fresh hold can be placed if the supplier slips
again. A closed supplier takes no new hold, but
rewording and releasing its recorded one still work.
The hold does not itself close the supplier or cancel
open orders; it is the register the decision is
recorded in.

## 70. Nobody goes in: chamber access holds

When a chamber turns unsafe — a refrigerant leak,
contamination, a security incident — put the hold on
the record instead of in someone's memory: why, how
severe, and when it gets reviewed. One hold per
chamber is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline chamber-holds place FZ-01 "Refrigerant leak at evaporator" --category safety --severity critical --review-by 2027-01-15
frostline chamber-holds list --status active
frostline chamber-holds check FZ-01
frostline chamber-holds update 1 --review-by 2027-01-20
frostline chamber-holds release 1 --note "Leak repaired and chamber aired"
```

`check` exits 1 while a hold is active, so a script can
gate entry and stock movement on it before anyone
opens the door. Placing a second hold is refused
naming the one already in force — reword that one as
the story changes instead. Releasing keeps the row
with its release note, so last quarter's hold is still
there to read, and a fresh hold can be placed if the
chamber slips again. A decommissioned chamber takes
no new hold, but rewording and releasing its recorded
one still work, and a chamber already in maintenance
may still be held. The hold does not itself change
the chamber's status or move stock out; it is the
register the decision is recorded in.

## 71. No trucks at this door: dock door access holds

When a dock door turns unsafe — a cracked leveller
plate, a torn seal, a spill on the apron — put the
hold on the record instead of in someone's memory:
why, how severe, and when it gets reviewed. One hold
per door is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline door-holds place DOCK-1 "Leveller plate cracked" --category damage --severity critical --review-by 2027-01-15
frostline door-holds list --status active
frostline door-holds check DOCK-1
frostline door-holds update 1 --review-by 2027-01-20
frostline door-holds release 1 --note "Leveller replaced and load-tested"
```

`check` exits 1 while a hold is active, so a script can
gate bookings on it before a truck is sent to the
door. Placing a second hold is refused naming the one
already in force — reword that one as the story
changes instead. Releasing keeps the row with its
release note, so last quarter's hold is still there to
read, and a fresh hold can be placed if the door slips
again. A retired door takes no new hold, but rewording
and releasing its recorded one still work, and a door
already in maintenance may still be held. The hold
does not itself change the door's status or cancel
booked appointments; it is the register the decision
is recorded in.

## 72. Do not trust this sensor: sensor holds

When a sensor starts lying — drifting high, dropping
out, overdue for calibration — put the hold on the
record instead of in someone's memory: why, how
severe, and when it gets reviewed. One hold per
sensor is active at a time, so the register always
answers with the hold in force, not a pile of them.

```bash
frostline sensor-holds place FZ-01-S1 "Drifting 2 degrees high" --category drift --severity critical --review-by 2027-01-15
frostline sensor-holds list --status active
frostline sensor-holds check FZ-01-S1
frostline sensor-holds update 1 --review-by 2027-01-20
frostline sensor-holds release 1 --note "Recalibrated against reference"
```

`check` exits 1 while a hold is active, so a script
can gate reading trust on it before acting on the
numbers. Placing a second hold is refused naming
the one already in force — reword that one as the
story changes instead. Releasing keeps the row with
its release note, so last quarter's hold is still
there to read, and a fresh hold can be placed if
the sensor slips again. A retired sensor takes no
new hold, but rewording and releasing its recorded
one still work, and a sensor already marked faulty
may still be held. The hold does not itself change
the sensor's status or resolve open excursions; it
is the register the decision is recorded in.

## 73. Do not serve this customer: customer holds

When a customer must not be served — an export
licence under review, missing paperwork, an open
dispute — put the hold on the record instead of in
someone's memory: why, how severe, and when it gets
reviewed. One hold per customer is active at a
time, so the register always answers with the hold
in force, not a pile of them. This is the
operational fence; the credit hold is the separate
money fence, and either can stand without the
other.

```bash
frostline customer-holds place ACME "Export licence under review" --category compliance --severity critical --review-by 2027-01-15
frostline customer-holds list --status active
frostline customer-holds check ACME
frostline customer-holds update 1 --review-by 2027-01-20
frostline customer-holds release 1 --note "Licence confirmed in date"
```

`check` exits 1 while a hold is active, so a script
can gate serving on it before receiving, picking,
or shipping for the customer. Placing a second
hold is refused naming the one already in force —
reword that one as the story changes instead.
Releasing keeps the row with its release note, so
last quarter's hold is still there to read, and a
fresh hold can be placed if the customer slips
again. A closed customer takes no new hold, but
rewording and releasing its recorded one still
work, and a customer already suspended may still
be held. The hold does not itself change the
customer's status or cancel open orders; it is the
register the decision is recorded in.

## 74. Do not use this slot: location holds

When a storage slot must not be used — a bent
rack upright, structural damage, contamination —
put the hold on the record instead of in
someone's memory: why, how severe, and when it
gets reviewed. One hold per location is active
at a time, so the register always answers with
the hold in force, not a pile of them. This is
the access fence; the location quarantine zone
is the separate stock-isolation fence, and
either can stand without the other.

```bash
frostline location-holds place A-01-2 "Rack upright bent" --category structural --severity critical --review-by 2027-01-15
frostline location-holds list --status active
frostline location-holds check A-01-2
frostline location-holds update 1 --review-by 2027-01-20
frostline location-holds release 1 --note "Upright replaced and inspected"
```

`check` exits 1 while a hold is active, so a
script can gate putaway, picking, or movement
through the slot on it. Placing a second hold
is refused naming the one already in force —
reword that one as the story changes instead.
Releasing keeps the row with its release note,
so last quarter's hold is still there to read,
and a fresh hold can be placed if the slot is
damaged again. A decommissioned location takes
no new hold, but rewording and releasing its
recorded one still work, and a location already
blocked may still be held. The hold does not
itself change the location's status or move
stock out; it is the register the decision is
recorded in.

## 75. Do not use this asset: asset holds

When a compressor, forklift, or vehicle must
not be operated, moved, or relied on — a cracked
mast chain, a safety finding, an inspection
failure — put the hold on the record instead of
in someone's memory: why, how severe, and when
it gets reviewed. One hold per asset is active
at a time, so the register always answers with
the hold in force, not a pile of them. This is
the service fence; disposal is the separate
end-of-life state, and a hold never disposes of,
transfers, or revalues anything by itself.

```bash
frostline asset-holds place FORK-1 "Mast chain cracked" --category damage --severity critical --review-by 2027-01-15
frostline asset-holds list --status active
frostline asset-holds check FORK-1
frostline asset-holds update 1 --review-by 2027-01-20
frostline asset-holds release 1 --note "Chain replaced and load-tested"
```

`check` exits 1 while a hold is active, so a
script can gate operating, moving, or relying
on the asset on it. Placing a second hold is
refused naming the one already in force —
reword that one as the story changes instead.
Releasing keeps the row with its release note,
so last quarter's hold is still there to read,
and a fresh hold can be placed if the asset is
damaged again. A disposed asset takes no new
hold, but rewording and releasing its recorded
one still work. The hold does not itself change
the asset's status, dispose of it, or cancel
maintenance; it is the register the decision is
recorded in.

## 76. Do not roll this vehicle: vehicle holds

When a trailer or container must not be
dispatched, loaded, or moved — a cracked
landing leg, a safety finding, an inspection
failure, missing documentation — put the hold
on the record instead of in someone's memory:
why, how severe, and when it gets reviewed.
One hold per vehicle is active at a time, so
the register always answers with the hold in
force, not a pile of them. This is the
roadworthiness fence; retirement is the
separate end-of-life state, and a hold never
retires, moves, or reassigns anything by
itself.

```bash
frostline vehicle-holds place TRL-204 "Landing leg cracked" --category damage --severity critical --review-by 2027-01-15
frostline vehicle-holds list --status active
frostline vehicle-holds check TRL-204
frostline vehicle-holds update 1 --review-by 2027-01-20
frostline vehicle-holds release 1 --note "Leg replaced and inspected"
```

`check` exits 1 while a hold is active, so a
script can gate dispatch, loading, or moving
the vehicle on it. Placing a second hold is
refused naming the one already in force —
reword that one as the story changes instead.
Releasing keeps the row with its release note,
so last quarter's hold is still there to read,
and a fresh hold can be placed if the vehicle
is damaged again. A retired vehicle takes no
new hold, but rewording and releasing its
recorded one still work. The hold does not
itself change the vehicle's status, retire it,
or cancel a stay or route; it is the register
the decision is recorded in.

## 77. Do not issue this pool: pallet holds

When pallets of a type must not be issued,
exchanged, or loaded — cracked deck boards, a
contamination finding, an inspection failure,
missing documentation — put the hold on the
record instead of in someone's memory: why, how
severe, and when it gets reviewed. One hold
per pallet type is active at a time, so the
register always answers with the hold in force,
not a pile of them. This is the pool fence;
retiring the type is the separate end-of-life
state that freezes its deposit terms, and a
hold never retires a type, writes pallets off,
moves stock, or forgives a customer balance by
itself.

```bash
frostline pallet-holds place EUR-1 "Deck boards cracked" --category damage --severity critical --review-by 2027-01-15
frostline pallet-holds list --status active
frostline pallet-holds check EUR-1
frostline pallet-holds update 1 --review-by 2027-01-20
frostline pallet-holds release 1 --note "Pool inspected and sorted"
```

`check` exits 1 while a hold is active, so a
script can gate issuing, exchanging, or loading
pallets of the type on it. Placing a second
hold is refused naming the one already in force
— reword that one as the story changes instead.
Releasing keeps the row with its release note,
so last quarter's hold is still there to read,
and a fresh hold can be placed if the pool is
damaged again. A retired type takes no new
hold, but rewording and releasing its recorded
one still work. The hold does not itself change
the type's status, retire it, or cancel
movements; it is the register the decision is
recorded in.

## 78. Do not handle this box: container holds

When a container must not be stuffed,
stripped, sealed, or released for loading — a
torn door seal, a contamination finding, a
customs examination, an inspection failure,
missing documentation — put the hold on the
record instead of in someone's memory: why, how
severe, and when it gets reviewed. One hold
per container is active at a time, so the
register always answers with the hold in force,
not a pile of them. This is the cargo fence;
the vehicle hold is the separate
roadworthiness fence on dispatch, and retiring
the container is the end-of-life state. A hold
never retires, dispatches, moves, or reassigns
anything by itself.

```bash
frostline container-holds place MSKU-204 "Door seal torn" --category damage --severity critical --review-by 2027-01-15
frostline container-holds list --status active
frostline container-holds check MSKU-204
frostline container-holds update 1 --review-by 2027-01-20
frostline container-holds release 1 --note "Customs cleared the box"
```

`check` exits 1 while a hold is active, so a
script can gate stuffing, stripping, sealing,
or releasing the box on it. Placing a second
hold is refused naming the one already in force
— reword that one as the story changes instead.
Releasing keeps the row with its release note,
so last quarter's hold is still there to read,
and a fresh hold can be placed if the box is
held again. A retired container takes no new
hold, but rewording and releasing its recorded
one still work. The hold does not itself change
the container's status, retire it, or cancel a
stay or dispatch; it is the register the
decision is recorded in.

## 79. Do not operate this site: site holds

When a site must not operate — a roof leak over
the chamber row, a contamination finding, a
security incident, a regulatory order — put the
hold on the record instead of in someone's
memory: why, how severe, and when it gets
reviewed. One hold per site is active at a
time, so the register always answers with the
hold in force, not a pile of them. This is the
operations fence; closing the site is the
end-of-life state. A hold never closes a site,
cancels a transfer, moves stock, or changes a
chamber assignment by itself.

```bash
frostline site-holds place NORTH "Roof leak over chamber row" --category maintenance --severity critical --review-by 2027-01-15
frostline site-holds list --status active
frostline site-holds check NORTH
frostline site-holds update 1 --review-by 2027-01-20
frostline site-holds release 1 --note "Roof repaired and inspected"
```

`check` exits 1 while a hold is active, so a
script can gate receiving or dispatch work on
it. Placing a second hold is refused naming
the one already in force — reword that one as
the story changes instead. Releasing keeps the
row with its release note, so last quarter's
hold is still there to read, and a fresh hold
can be placed if the site is held again. A
closed site takes no new hold, but an inactive
site may still be held so the fence is in
force when it returns to service, and
rewording and releasing a closed site's
recorded hold still work. The hold does not
itself change the site's status, close it, or
cancel a transfer; it is the register the
decision is recorded in.

## Importing and exporting data

CSV export covers sites, chambers, locations, customers, products,
lots, stock, movements, orders, invoices, equipment, energy
meters, service levels, returns, pallets, tempering jobs and
billing links, the audit trail, labour workers/shifts/tasks, dock
doors/carriers/appointments, insurance policies/claims/lines/
evidence, picking waves and members, recalls with their lots,
exposures, and recoveries, customer contracts and tiers, detention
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
treatment actions, and reviews, portal tokens (metadata only —
credentials never export) with their access log and daily
usage, credit-note currency snapshots, webhook
subscriptions (metadata only — signing secrets never export)
with deliveries and attempts, report subscriptions with
their run ledger, API keys (metadata only — key hashes never
export), retention policies with their sweep ledger, operators
and their sessions (metadata only — password and session token
hashes never export) with the login-attempt history, feature
flags with their overrides and change history, message templates
with their immutable versions, scheduled jobs with their run
ledger, address book contacts with their ordered channels
and tags, saved views, units of measure, holidays, FX
reference rates, site hours profiles with their opening
windows, holiday packs with their entries, dock door
blackouts, chamber defrost schedules, calibration
reminder rules with their sensor assignments, chamber
energy budgets, dock door maintenance windows, customer
credit holds, location quarantine holds, supplier quality
holds, chamber access holds, dock door access holds,
sensor holds, customer holds, location holds, asset
holds, vehicle holds, pallet holds, and container holds.
Import covers
customers, products, locations,
readings, and stock, with strict headers: unknown
or missing columns are rejected with
the expected list, and every bad row is reported by line number.
Imports are all-or-nothing by default; `--dry-run` validates without
applying, and `--skip-errors` applies the good rows.

```bash
frostline export stock --out stock.csv
frostline import customers customers.csv --dry-run
frostline import stock delivery.csv --entry-kind receiving \
    --authorization-number AUTH-1001
frostline import stock opening-stock.csv --entry-kind opening
```

Two things to know. Imported temperature readings are evidence
however late they arrive: a reading outside the chamber limits
raises an excursion that a named operator must acknowledge and
resolve with a note, and the compliance report lists it, so a
logger dump cannot bury an incident. And a stock file states what it is: a
receiving carries its authorization number and importing the same
number again is refused, while opening balance stands on its own as
`opening` movements and is charged receiving fees only if you add
`--charge-receiving`. Either way the import is additive with
capacity and expiry checks, so the ledger still reconciles from
day one.

## Month end and backups

A sane month-end order:

```bash
frostline expiry sweep
frostline movement verify
frostline doctor
frostline invoice overdue-sweep
# preview today; next morning, once the period has finished,
# generate and issue per customer (section 5)
frostline report statement
# service-level review and energy allocation (sections 11-12)
frostline sla breaches --from 2026-12-01 --to 2026-12-31
frostline energy allocate --from 2026-12-01 --to 2026-12-31
# returns, pallets, tempering, audit (sections 13-16)
frostline returns report --from 2026-12-01 --to 2026-12-31
frostline pallets liability
frostline pallets verify
frostline tempering report --from 2026-12-01 --to 2026-12-31
frostline audit integrity
# workforce, dock, tempering billing (sections 17-19)
frostline labour report cost --since 2026-12-01 --until 2026-12-31
frostline labour report aging
frostline dock report detention --since 2026-12-01 --until 2026-12-31
frostline tempering unbilled
# contracts, detention billing, tax (sections 23-25)
frostline contracts report summary
frostline contracts unbilled
frostline dock unbilled
frostline tax report 2026-12-01 2026-12-31
# count programme, statement packs, EDI (sections 26-28)
frostline count-policies report compliance
frostline portal coverage --month 2026-12
frostline edi report
# yard and currency (sections 29-30)
frostline yard report occupancy
frostline yard report reefer
frostline currency report exposure
frostline currency report revaluation
# mapping, purchasing, cross-dock (sections 31-33)
frostline mapping report uniformity
frostline mapping report overdue
frostline purchasing report match --variances-only
frostline purchasing report aging
frostline crossdock report board
frostline crossdock report throughput --since 2026-12-01 --until 2026-12-31
# incidents, onboarding, transport (sections 34-36)
frostline incidents report overdue
frostline incidents report stats --from 2026-12-01 --to 2026-12-31
frostline onboarding report compliance
frostline onboarding report expiry --within-days 60
frostline onboarding report reviews
frostline transport report cost --since 2026-12-01 --until 2026-12-31
frostline transport report on-time --since 2026-12-01 --until 2026-12-31
frostline transport report exceptions --since 2026-12-01 --until 2026-12-31
# scheduling, assets, service desk (sections 37-39)
frostline scheduling leave accrue --period 2026-12
frostline scheduling coverage report --from 2027-01-01 --to 2027-01-31 --only-shortfalls
frostline scheduling coverage conflicts
frostline assets report book --as-of 2026-12-31
frostline assets report journal --from 2026-12 --to 2026-12
frostline servicedesk report breaches
frostline servicedesk report stats --from 2026-12-01 --to 2026-12-31
# budgets, training, visitors (sections 40-42)
frostline budgets report variance 2026 --through-month 12
frostline budgets report forecast 2026 --through-month 12
frostline training report compliance
frostline training report expiry --within-days 60
frostline visitors report compliance
frostline visitors report history --from 2026-12-01 --to 2026-12-31
# permits, documents, risks (sections 43-45)
frostline permits report history --from 2026-12-01 --to 2026-12-31
frostline documents report review-due --within-days 60
frostline documents report disposition
frostline documents report acknowledgements --outstanding
frostline risks report heat-map
frostline risks report overdue-reviews
frostline risks report overdue-actions
# portal tokens (section 46)
frostline portal token expiring --within-days 14
frostline portal token usage
# webhooks and audit chain (section 47)
frostline webhooks stats
frostline webhooks deliveries --status failed
frostline audit chain export audit-2026-12.jsonl --since 2026-12-01 --until 2026-12-31
# report subscriptions (section 48)
frostline report-subscriptions due
frostline report-subscriptions runs
# api keys and retention (sections 49-50)
frostline api-keys expiring --within-days 14
frostline retention preview
frostline retention sweeps
# operators and flags (sections 51-52)
frostline operators history --outcome denied
frostline operators sessions --status active
frostline flags list --enabled
# templates and jobs (sections 53-54)
frostline templates list --status active
frostline jobs due
frostline jobs runs --status failure
# address book and saved views (sections 55-56)
frostline contacts list --all
frostline views list
# units, holidays, fx history, site hours, holiday packs, blackouts, defrost, calibration reminders, chamber budgets, door maintenance, credit holds, quarantine, supplier holds, chamber holds, door holds, sensor holds, customer holds, location holds, asset holds, vehicle holds, pallet holds, container holds, site holds (57-79)
frostline units list --include-retired
frostline holidays list --year 2027
frostline fx-history pairs
frostline site-hours list
frostline holiday-packs list
frostline blackouts list --status active
frostline defrost list
frostline calibration-reminders due
frostline chamber-budgets variance 2026-12
frostline door-maintenance list --status scheduled
frostline credit-holds list --status active
frostline quarantine list --status active
frostline supplier-holds list --status active
frostline chamber-holds list --status active
frostline door-holds list --status active
frostline sensor-holds list --status active
frostline customer-holds list --status active
frostline location-holds list --status active
frostline asset-holds list --status active
frostline vehicle-holds list --status active
frostline pallet-holds list --status active
frostline container-holds list --status active
frostline site-holds list --status active
frostline backup create --dir backups --label month-end
frostline backup list --dir backups
```

`movement verify` recomputes every lot's stock from the ledger and
exits non-zero on drift; investigate before invoicing, not after.
`doctor` reports integrity problems as errors and operational rot
(silent sensors, overdue calibration, stuck orders, unmarked overdue
invoices) as warnings. Backups are verified copies with a SHA-256
manifest; restoring refuses a corrupt or newer-schema file and keeps
a safety copy of the database it replaces. The full runbook is in
[troubleshooting](troubleshooting.md#backup-and-restore-runbook).

Keep backups somewhere that is not the warehouse machine, and test a
restore before you need one.

## Where to go next

- [CLI reference](cli-reference.md) — every command and option.
- [Data model](data-model.md) — entities, invariants, and the
  ledger convention behind the numbers above.
- [Troubleshooting](troubleshooting.md) — errors, doctor findings,
  and playbooks.
- [Architecture](architecture.md) — how the code is layered, for
  contributors.
