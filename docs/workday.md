# A full working day in Frostline

This page walks one ordinary day at a small cold store, from opening
the screen in the morning to sending the invoice at the end of the
day. It is written for the person running the warehouse, not for a
programmer. Every step can be done from the Frostline screen; the
command shown under each step does exactly the same thing and is
there so the day can be checked, repeated, or run from a script.

The files for the day live in `examples/workday/`:

| File | What it is |
|---|---|
| `customers.csv` | The two customers whose goods we store |
| `products.csv` | Their products, with temperature class |
| `receiving.csv` | This morning's delivery note, **with three ordinary mistakes in it** |
| `receiving-fixed.csv` | The same delivery note after correction |
| `orders.csv` | Today's orders from the customer, **with mistakes in it** |
| `orders-fixed.csv` | The same orders after correction |

The mistakes are deliberate and realistic: a date typed the way
people type dates (`31/03/2027` instead of `2027-03-31`), a quantity
left blank, and a row pasted twice. The day below shows the exact
message Frostline gives for each one and how to fix it. Nothing is
silently guessed, rounded, or skipped: a bad row is named by its
line number and the rest of the file is untouched until you say so.

Dates and times in Frostline files are always written
year-month-day, like `2027-03-31`, and timestamps like
`2026-12-29T14:00:00Z`. That is the one format rule to learn; every
error below comes back to it or to a blank cell.

## 0. Open the screen and check the building

First day only, install Frostline on the warehouse machine (it
needs Python 3.10 or newer; run this in the Frostline folder):

```bash
pip install .
```

Then start the screen on the warehouse machine, and open it in a
browser:

```bash
frostline --db frostline.db --actor sam web
```

```text
http://127.0.0.1:8765/
```

Use your own operator name instead of `sam`; it is written into the
audit log for everything you do. The screen runs only on that
machine (address `127.0.0.1`), so it is not reachable from the
internet. Across the top are the pages you need all day:
**Today**, **Set up**, **Receive goods**, **Orders**,
**Import orders**, **Import a file**, **Temperature proof**,
**Billing**, **Invoices**, and **Payments**. Every step below is done on those
pages; commands are shown only as the equivalent for checking or
scripting.

The **Today** page is the morning board: temperature alerts needing
a person, a form to record a temperature reading, the cold rooms
with their allowed ranges, stock on hand earliest-expiry first, and
recent orders. If a room shows an open temperature alert, deal with
it before receiving anything into it: check the door seal, call the
engineer if needed, press **I have seen this** with a note saying
what you saw, and press **Resolve** once the temperature is back in
range. Frostline refuses to resolve an alert while the room is
still out of range, and says so in plain words.

The same checks from the command line:

```bash
export FROSTLINE_DB=warehouse.db
export FROSTLINE_ACTOR=sam
frostline report dashboard
frostline excursion list --status open
frostline health --exit-on down
```

### First day only: set up the freezer, locations, customers, products

On a brand-new database the **Today** page says nothing is set up
yet and links to **Set up your cold store**. Open **Set up**: a
checklist shows six steps, each **Not yet** until you do it, with
one form per step in the order they must be created:

1. **Cold room** — code `FZ-01`, name, room type, and the coldest
   and warmest allowed temperatures plus the target. The band is
   your site's own setting — Frostline does not invent temperature
   limits for you, and the fields start blank; enter the limits
   your food-safety plan requires for the goods you store (for
   this day: −25 to −18, target −21). Press **Add cold room**.
2. **Temperature sensor** — choose the room, sensor code
   `FZ-01-S1`, press **Add sensor**. (This form appears once a
   cold room exists.)
3. **Storage location** — room, code `A-01-1`, location type
   `pallet` (required, and it starts blank; choosing `quarantine`
   would strand ordinary stock); capacity is optional, so leave
   it blank unless your site states one — a capacity below the
   delivery quantity refuses the putaway. Press **Add location**,
   then add `A-01-2` the same way, also type `pallet`.
4. **Customer** — code `HARBOUR`, name Harbour Foods, and the days
   to pay from the customer contract (for this day `30`); press
   **Add customer**.
5. **Product** — the customer's product, its name (required), unit,
   temperature class, and allowed chamber kinds from the product
   specification (for this day `SALMON-5KG` named Salmon fillets
   5 kg and `PEAS-10KG` named Frozen peas 10 kg, unit `case`,
   temperature class `frozen`, allowed chamber kinds `freezer` for
   both — the delivery and orders files use exactly those product
   codes); press **Add product** for each product. A product whose
   allowed chamber kinds were never stated is refused at putaway.
   (This form appears once a customer exists.)
6. **Price list** — the storage, receiving, picking, and shipping
   prices, the minimum charge per invoice, and the tax percent from
   the contract; blank prices are refused, never guessed as zero.
   For this day name it `Harbour 2026`, choose customer `HARBOUR`,
   prices apply from `2026-12-01`, storage `0.10`, receiving
   `0.50`, picking `0.30`, shipping `5.00`, and tax `10`.
   Harbour's contract has no minimum charge, so enter `0` there.
   Press **Add price list** and
   the page says setup is complete.

A refused form (a duplicate code, a warmest-allowed below the
coldest-allowed, a blank price) re-renders the setup page with the
problem in plain words at the top and saves nothing, so you never
lose your place. Customers and products can instead be imported
from `examples/workday/customers.csv` and
`examples/workday/products.csv` on the **Import a file** page, the
same check-first way as the delivery note below.

The command equivalents of the same setup (the command also
requires the excursion grading thresholds from your site policy —
how far out of band counts as minor, then major, and how many
sustained minutes escalate a grade; for this day `2`, `5`, and
`240`, never guessed):

```bash
frostline chamber add FZ-01 --name "Freezer 1" --kind freezer --min-temp -25 --max-temp -18 --target-temp -21 --severity-minor-limit 2 --severity-major-limit 5 --severity-sustained-minutes 240
frostline sensor add FZ-01-S1 --chamber FZ-01
frostline location add A-01-1 --chamber FZ-01 --aisle A --rack 01 --level 1 --capacity 500
frostline location add A-01-2 --chamber FZ-01 --aisle A --rack 01 --level 2 --capacity 500
frostline import customers examples/workday/customers.csv
frostline import products examples/workday/products.csv
```

Both imports answer with a summary (`created: 2`, `created: 3`,
`errors: []`). If a file has a bad row, the summary names the row
instead of applying half the file.

Record the morning temperature reading on the **Today** page
(sensor, degrees, optional recorded-at time) — for this day
`-20.6` degrees on `FZ-01-S1` at `2026-12-28T07:00:00Z` — or
confirm the sensor feed already did. The command equivalent:

```bash
frostline reading add FZ-01-S1 --temp -20.6 --at 2026-12-28T07:00:00Z
```

A reading more than 15 minutes in the future is refused with
`recorded at ... is in the future; readings may be at most 15
minutes ahead of the warehouse clock (check the sensor clock)` —
usually a sensor clock set to the wrong time zone.

## 1. Receive the morning delivery

The truck brings salmon and peas for Harbour Foods. A single
delivery can be typed into the screen's **Receive goods** page
(damaged cases are quarantined separately there); this delivery
note was typed into a spreadsheet file, `receiving.csv`, so it is
checked and imported as a file:

```csv
customer_code,sku,lot_code,location_code,qty_units,expiry_date
HARBOUR,SALMON-5KG,LOT-2606,A-01-1,120,2027-06-30
HARBOUR,SALMON-5KG,LOT-2603,A-01-2,80,31/03/2027
HARBOUR,PEAS-10KG,LOT-P114,A-01-1,,2027-11-15
HARBOUR,SALMON-5KG,LOT-2606,A-01-1,120,2027-06-30
```

On the screen, open **Import a file**, choose `stock` under
**What is in the file?**, set **Entry kind** to **Receiving: a
delivery**, and type the authorization number from the delivery
paperwork as the reference — for this day, `AUTH-2606`. A stock
file must state what it is (a receiving under its authorization
number, or opening balance); Frostline requires the choice and
never guesses it, and the same authorization number can be
received only once. Pick `receiving.csv`, leave **Apply the
good rows** unticked, and press **Check / import file**. Checking
changes nothing; it reads the file and lists each problem by CSV
line, with a **How to fix it** column. The command equivalent is a
dry run:

```bash
frostline import stock examples/workday/receiving.csv --dry-run --entry-kind receiving --authorization-number AUTH-2606
```

Frostline answers (exit code 1, nothing applied):

```text
applied    : no
created    : 0
dry_run    : yes
entity     : stock
errors     : [{'row': 3, 'error': "expiry_date must be a date like 2026-12-26, got '31/03/2027'"}]
```

Row 3 is the second salmon lot: its expiry date is written
day/month/year. Frostline will not guess which number is the month,
because `05/03/2027` could be 5 March or May 3. Fix the cell to
`2027-03-31` in the spreadsheet and check the file again.

Check again after fixing the date and the next problem surfaces:
row 4, the peas, has a blank quantity. Importing with
`--skip-errors` (the screen's **Apply the good rows** tickbox)
shows both messages together:

```text
errors     : [{'row': 3, 'error': "expiry_date must be a date like 2026-12-26, got '31/03/2027'"},
              {'row': 4, 'error': 'qty_units must be greater than zero, got 0'}]
```

Count the peas on the truck — there are 60 cases — and put `60` in
the blank cell. A blank quantity is never treated as zero stock
received quietly; it is an error until a person states the number.

### The duplicate row

Row 5 is row 2 pasted again: the same lot, location, quantity, and
expiry. Within one file, a lot at one location may be listed only
once, so the check names the repeat instead of quietly adding the
quantities together:

```text
duplicate stock row: lot LOT-2606 at A-01-1 repeats row 2 exactly; importing both would double-count the quantity, so remove the repeated row
```

Delete the repeated row from the spreadsheet and check again. The
same lot split across two different locations is fine, and a later
delivery file can still add more of the same lot — the rule only
stops one file from counting the same row twice. If the same lot
and location appear with a different quantity or expiry, Frostline
names both rows and both values and asks you to combine them into
one row with the full quantity.

`receiving-fixed.csv` is the corrected file: ISO date, peas counted,
duplicate removed.

```bash
frostline import stock examples/workday/receiving-fixed.csv --entry-kind receiving --authorization-number AUTH-2606
```

```text
applied    : yes
created    : 3
errors     : []
total_rows : 3
```

The three lots are now stored: 120 cases of LOT-2606 in A-01-1,
80 cases of the shorter-dated LOT-2603 in A-01-2, and 60 cases of
peas. Every row wrote a `receive` movement, so the stock can be
recomputed from the ledger at any time (`frostline movement
verify`).

> If a quantity on the shelf record is ever wrong, do not edit the
> file and re-import — that adds the quantities again. Correct the
> shelf record with a cycle count of that location instead, which
> records the variance in the ledger with your name on it.

## 2. Take today's orders

Harbour Foods sends `orders.csv`:

```csv
reference,customer_code,sku,qty,requested_ship_at,carrier,note
ORD-4001,HARBOUR,SALMON-5KG,100,2026-12-29T14:00:00Z,ColdHaul,Deliver to gate 2
ORD-4002,HARBOUR,PEAS-10KG,,29/12/2026,ColdHaul,
ORD-4001,HARBOUR,SALMON-5KG,100,2026-12-29T14:00:00Z,ColdHaul,Deliver to gate 2
```

Check the file before importing it, on the screen's **Import
orders** page: pick `orders.csv` (or paste it), leave **Create
the good orders as drafts** unticked, and press **Check / import
orders file**. Checking creates nothing and lists each problem
with how to fix it; for this file it says `0 order(s) would be
created as drafts, 0 skipped, 3 problem(s) found`. A single order
can instead be typed in on the
**Orders** page with **Create draft order**. The command
equivalent of the check is a dry run:

```bash
frostline feed orders examples/workday/orders.csv --dry-run
```

```text
would create 0 order(s):
error: ORD-4002: row 3: qty must be a whole number
error: ORD-4002: row 3: requested ship time must be an ISO 8601
timestamp like 2026-12-26T04:30:00Z, got '29/12/2026'
error: ORD-4001: row 4: duplicate of row 2; the same order line
appears twice and would double the quantity
```

ORD-4002 has a blank quantity and a ship date written `29/12/2026`;
both problems are named in the one check, so the file is fixed once.
Orders import one at a time: a bad order never blocks
a good one, and each failure is reported with its reference — but
here both orders have a problem of their own, so none would be
created. Ask the customer how many cases of peas — 25 — fix the
quantity and write the ship time as `2026-12-29T15:00:00Z`.

The repeated ORD-4001 row is the third problem. Rows sharing a
reference are lines of the same order, but an exact repeat of a
line is flagged instead of quietly doubling its quantity, so
ORD-4001 is not created until the repeated row is deleted. And once
ORD-4001 exists, importing it again is refused outright:

```text
error: ORD-4001: order reference ORD-4001 already exists
```

Re-running an orders file can never double-book an order. If a file
was half applied, tick **Skip orders that already exist instead of
reporting them as problems** (command: `--skip-duplicates`) and
only the missing orders are created.

Import the corrected file: on **Import orders**, pick
`orders-fixed.csv`, tick **Create the good orders as drafts**, and
press **Check / import orders file**. The command equivalent:

```bash
frostline feed orders examples/workday/orders-fixed.csv
# created 2 order(s): ORD-4001, ORD-4002
```

Imported orders are drafts. Nothing is reserved yet.

## 3. Confirm, pick FEFO, pack, ship

On the screen, open **Orders**, click ORD-4001, and press
**Confirm and reserve earliest-expiry stock (FEFO)** (or run
`frostline order confirm ORD-4001`). The order page then lists the
reserved lots, earliest expiry first. Confirmation reserves stock
first-expired-first-out: the
pick list draws all 80 cases of the March lot (LOT-2603) before
touching the June lot, even though the June lot arrived first in the
file. That is the whole point of expiry-dated lots — the stock that
would expire first leaves first.

```bash
frostline order confirm ORD-4001
frostline order pick-list ORD-4001
```

```text
Alloc  Chamber  Location  SKU         Lot       Expiry      Qty
-----  -------  --------  ----------  --------  ----------  ---
2      FZ-01    A-01-1    SALMON-5KG  LOT-2606  2027-06-30  20
1      FZ-01    A-01-2    SALMON-5KG  LOT-2603  2027-03-31  80
```

The pick list is in warehouse-walk order (location order, so each
aisle is walked once), while the allocation numbers keep the FEFO
reservation order — allocation 2 is picked first here because
A-01-1 comes before A-01-2. Walk the pick list and pick each
allocation in the order shown. On the screen the
order page's **Pick everything reserved** and **Pack** buttons do
the same steps in order, and the **Ship** form asks for the carrier
(already filled in from the order) and the tracking number the
driver gives you — for this day, `CH-5520` — so the shipped order
shows both. From the command line each allocation is picked
separately and shipping takes the same carrier and tracking number:

```bash
frostline order pick ORD-4001 2
frostline order pick ORD-4001 1
frostline order pack ORD-4001
frostline order ship ORD-4001 --carrier ColdHaul --tracking CH-5520
```

The order now shows `shipped`, 100 of 100 units, and the remaining
salmon on the shelf is the June lot. Quarantined, damaged, or
expired lots are never allocated, so a picker is never sent to stock
that must not leave.

## 4. Prove the temperature

At the end of the day, or whenever a customer asks, show the
temperature evidence for the chamber on the **Temperature proof**
page: choose the cold room (or leave **All cold rooms**), set the
from/until times — for this day `2026-12-28` to `2026-12-29`, the
day the morning reading covers; blank means the last seven days up
to now and gives a different coverage figure — enter
the **longest gap between readings that still counts** from your
site's policy — for this day, `60` minutes, so one reading counts
for at most an hour and a silent sensor lowers coverage instead of
looking compliant; Frostline requires this value and never guesses
it — and press **Show temperature proof**. For each room it shows the
allowed range, how much of the window was in band, how much of
the window actually has readings (coverage — unknown minutes are
never counted as compliant), the lowest/average/highest readings,
and the period's temperature alerts. The command equivalent:

```bash
frostline monitor compliance --from 2026-12-28 --to 2026-12-29 --max-gap-minutes 60
```

```text
chamber_code  kind     in_band_percent  coverage_percent  mkt_temp  excursion_count
------------  -------  ---------------  ----------------  --------  ---------------
FZ-01         freezer  100.0            4.17              -20.6C    0
```

Coverage is reported honestly next to compliance: 100% in band on
4.17% coverage means one reading, not a day of proof. A customer
statement or portal bundle carries the same figures, so what you
show the customer is what the system actually recorded.

## 5. Preview the period; invoice tomorrow

Prices are your site's own price list — storage per unit-day plus
receiving, picking, and shipping handling, and the tax percent.
Frostline does not invent prices; enter the rates from the
customer's contract. If the price list was not saved during setup,
add it on the **Billing** page under **Add a price list** (name,
customer, the date prices apply from, each price typed as money
like `0.10`, the minimum charge per invoice — `0` if the contract
has none — and tax percent like `10`); a blank price or tax is
refused with guidance, never guessed as zero. Press **Save price
list**.

Preview first, also on **Billing**: under **Bill a customer for a
period**, pick the customer and the period dates — for this day
`2026-12-01` to `2026-12-29`, through today; the dates start
blank and are never guessed, and the storage charge depends on
them — and press **Preview charges**. Preview writes nothing and
is written as an estimate until today only, because an invoice is
only for a finished period and today is not finished yet: each
line with units, unit price, and amount, plus subtotal, tax at its
rate, and total, reconstructed day by day from the movement
ledger. Billing days are counted in UTC and end at midnight UTC.

For this day the preview shows 160 unit-days of storage (the 160
cases left after picking, stored for today), 260 cases received,
100 picked, 1 order shipped: subtotal USD 181.00, tax USD 18.10,
total **USD 199.10**. If a number looks wrong, the movements
behind it are one click away — the invoice is arithmetic over the
ledger, not a typed-in total. There is no draft button today: the
invoice is made next morning, when the period has finished. A
customer leaving for good today gets their final invoice tomorrow,
once today has finished.

Next morning, preview the same period on **Billing** and press
**Create draft invoice** on the preview. That lands you on the
draft invoice itself: check its lines, then press **Issue
invoice** on that page (the same button also sits next to the
draft under **Draft invoices** on the **Billing** page); issuing
the same invoice twice is refused in plain words.

The command equivalents (tax there is in basis points, 1000 =
10%); the generate, issue, and statement commands are next
morning's, once the period has finished:

```bash
frostline rate add --name "Harbour 2026" --customer HARBOUR --from 2026-12-01 --storage 0.10 --receiving 0.50 --picking 0.30 --shipping 5.00 --tax-bps 1000
frostline invoice preview HARBOUR --start 2026-12-01 --end 2026-12-29
frostline invoice generate HARBOUR --start 2026-12-01 --end 2026-12-29
frostline invoice issue INV-2026-0001
frostline statement show HARBOUR --start 2026-12-01 --end 2026-12-29
```

Issuing lands you back on the invoice itself, which now names the
payment due date — Harbour's 30 days, so an invoice issued on
2026-12-30 is due 2027-01-29 — ready to tell the customer. The
issued invoice also appears on the screen's **Invoices** page;
click its number to see the lines, subtotal, tax, total, due date,
and what has been paid.

## End of day checklist

1. Morning board clear: no open excursions left unacknowledged.
2. Every delivery note imported or its errors corrected; shelf
   totals match the paper.
3. Today's orders confirmed, picked, packed, shipped — or visibly
   still draft on the **Orders** page. On this day only ORD-4001
   is shipped; ORD-4002 ends the day still draft, so check it is
   showing there as a draft before you back up.
4. Temperature evidence checked; coverage gaps noted, not hidden.
5. Invoice preview (estimate until today) matches the contract;
   the invoice itself is made next morning, once the period has
   finished.
6. Back up from the screen: open **Payments**, and under **Backup**
   press **Create backup** (the folder box shows where the verified
   copy goes; **Trial restore** next to a listed backup proves it
   opens, without touching the live warehouse). (Optional
   command-line check before backing up: `frostline movement
   verify` and `frostline doctor` clean.)
