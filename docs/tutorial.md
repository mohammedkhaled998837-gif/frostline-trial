# Tutorial: one customer, end to end

This tutorial walks a small cold store through its first customer:
set up a freezer, receive two lots of salmon (four cases damaged),
ship an order picked first-expired-first-out, count a location,
watch the temperature evidence, preview the period's charges, and
the next morning close the period with an invoice, a credit note,
and a statement.

Every `frostline` command below is executed verbatim, in order,
against a temporary database by `tests/test_tutorial.py`. If a flag
is renamed or a workflow changes, the test fails and this page gets
fixed — the tutorial cannot silently rot. The only substitution the
test makes is the database path.

The tutorial day is 2026-12-20. The billing period is
2026-12-01 to 2026-12-20: previewed on the day itself, while it is
still open, and invoiced the next morning, 2026-12-21, once the
period has finished — an invoice is only for a finished period, so
generating one on 2026-12-20 for a period ending that day is
refused. The test runs the commands before the "Next morning"
heading at the 2026-12-20 clock and the rest with the clock
advanced one day. In production you would bill a real calendar
month the same way, for example previewing
`--start 2026-12-01 --end 2026-12-31` during December and
generating the invoice on 2027-01-01.

## 1. Set up the site

Point Frostline at a database file (created on first use) and name
the operator for the audit log. Then create a freezer chamber held
between −25 °C and −18 °C, one sensor, two pallet locations, and a
quarantine cage for damaged goods. Creating the chamber also asks
for this site's excursion grading policy (how far beyond the band
is minor, how far major, and how long sustained before the grade
escalates); no standard sets those numbers, so the site states its
own.

```bash
export FROSTLINE_DB=warehouse.db
export FROSTLINE_ACTOR=sam

frostline chamber add FZ-01 --name "Freezer 1" --kind freezer --min-temp -25 --max-temp -18 --target-temp -21 --severity-minor-limit 2 --severity-major-limit 5 --severity-sustained-minutes 240
frostline sensor add FZ-01-S1 --chamber FZ-01
frostline reading add FZ-01-S1 --temp -20.6 --at 2026-12-20T08:00:00Z
frostline location add A-01-1 --chamber FZ-01 --aisle A --rack 01 --level 1 --capacity 500
frostline location add A-01-2 --chamber FZ-01 --aisle A --rack 01 --level 2 --capacity 500
frostline location add Q-01 --chamber FZ-01 --kind quarantine --capacity 100
```

## 2. Register the customer and product

Harbour Foods stores frozen salmon. The credit limit is what
`order confirm` checks unpaid invoices against. The product states
its temperature class (`frozen`) and, separately, which chamber
kinds may hold it (`freezer,blast`) — placement enforces the stated
kinds, not a built-in table.

```bash
frostline customer add HARBOUR --name "Harbour Foods" --email ops@harbour.example --terms-days 30 --credit-limit 10000.00
frostline product add HARBOUR SALMON-5KG --name "Salmon fillets 5 kg" --unit case --temp-class frozen --allowed-chamber-kinds freezer,blast --shelf-life-days 270 --weight-grams 5200
```

## 3. Receive two lots, four cases damaged

Book the expected delivery with two lines — note the second lot
expires sooner, which matters at picking time — then arrive, start
unloading, and receive each line. Four cases of the first lot are
crushed: they land in a quarantine sibling lot, never in good
stock.

```bash
frostline receipt create RCV-3001 --customer HARBOUR --dock-door D2 --carrier ColdHaul --line SALMON-5KG:LOT-2606:120:2027-06-30 --line SALMON-5KG:LOT-2603:80:2027-03-31
frostline receipt arrive RCV-3001 --dock-door D2
frostline receipt start RCV-3001
frostline receipt receive RCV-3001 --line 1 --qty 116 --location A-01-1 --damaged 4 --damaged-location Q-01 --damage-reason "Crushed corner cases"
frostline receipt receive RCV-3001 --line 2 --qty 80 --location A-01-2
frostline receipt complete RCV-3001
frostline damage list --status open
frostline stock list --customer HARBOUR
```

## 4. Ship an order, FEFO

Order 100 cases. Confirming reserves stock first-expired-first-out,
so the pick list draws all 80 cases of the March lot before
touching the June lot — allocation 1 is the short-dated lot,
allocation 2 the remainder. Pick both, pack, and ship.

```bash
frostline order create ORD-4001 --customer HARBOUR --line SALMON-5KG:100
frostline order confirm ORD-4001
frostline order pick-list ORD-4001
frostline order pick ORD-4001 1
frostline order pick ORD-4001 2
frostline order pack ORD-4001
frostline order ship ORD-4001 --carrier ColdHaul --tracking CH-5520
frostline stock list --customer HARBOUR
frostline movement verify
```

`movement verify` recomputes every stock position from the signed
movement ledger. It exits non-zero if the ledger and the shelves
ever disagree.

## 5. Count a location

A cycle count snapshots what the system expects, records what the
counter found, and applies the variance as a ledger correction.
Here two cases of the June lot are missing.

```bash
frostline count start A-01-1 --by sam
frostline count record 1 --lot HARBOUR:SALMON-5KG:LOT-2606 --qty 94
frostline count complete 1
frostline count accuracy --from 2026-12-01 --to 2026-12-20
```

## 6. Temperature evidence and the day's plan

A warm reading opens an excursion; returning to band stamps its
end, but a human still acknowledges and resolves it with a note.
Then look at the analytics and planning views an operator checks
each morning.

```bash
frostline reading add FZ-01-S1 --temp -12.0 --at 2026-12-20T09:00:00Z
frostline excursion list --status open
frostline reading add FZ-01-S1 --temp -20.9 --at 2026-12-20T09:20:00Z
frostline excursion ack 1 --note "Door seal checked, engineer called"
frostline excursion resolve 1 --note "Seal reseated, temperature stable"
frostline monitor compliance --from 2026-12-20 --to 2026-12-21 --max-gap-minutes 60
frostline monitor sensor-health --from 2026-12-20 --to 2026-12-21 --stuck-readings 6 --stuck-minutes 60 --drift-threshold 1.5 --drift-min-readings 4 --silent-minutes 120 --noisy-min-readings 6 --noisy-stddev 2 --jump-threshold 5
frostline plan tasks --count-due-days 9 --expiry-within-days 6 --excursion-minutes 11 --receipt-minutes 22 --order-pick-minutes 33 --order-ship-minutes 44 --count-minutes 55 --expiry-sweep-minutes 66 --near-expiry-minutes 77 --invoice-overdue-minutes 88
frostline health --exit-on down
frostline metrics
```

## 7. Preview the period

Price storage per unit-day plus receiving, picking, and shipping
handling. Today, 2026-12-20, the period 2026-12-01 to 2026-12-20
is still open, so preview is all there is: it writes nothing and
is written as an estimate until today only. There is no invoice
today; the invoice is made next morning, when the period has
finished.

Check the preview by hand. The stock arrived today, so storage is
one day of what is left tonight: 94 good cases plus the 4 damaged
cases in quarantine, 98 unit-days at USD 0.10 = USD 9.80.
Receiving is the 196 good cases (116 + 80; the 4 crushed cases are
not charged) at USD 0.50 = USD 98.00. Picking is 100 cases at
USD 0.30 = USD 30.00, and shipping is 1 order at USD 5.00.
Subtotal USD 142.80, tax at 10% USD 14.28, total **USD 157.08**.

```bash
frostline rate add --name "Harbour 2026" --customer HARBOUR --from 2026-12-01 --storage 0.10 --receiving 0.50 --picking 0.30 --shipping 5.00 --tax-bps 1000
frostline invoice preview HARBOUR --start 2026-12-01 --end 2026-12-20
```

## 8. Next morning: invoice, credit, statement

It is now the morning of 2026-12-21 and the period
2026-12-01 to 2026-12-20 has finished, so generate the invoice
for exactly the period previewed yesterday, issue it, and look at
it. The total is the previewed USD 157.08, now final. Harbour's
terms are 30 days, so an invoice issued on 2026-12-21 is due
2027-01-20.

The four crushed cases earn Harbour a credit note of USD 20.00,
applied straight back to the same invoice, leaving
USD 157.08 − USD 20.00 = **USD 137.08** open. The statement runs
to this morning, 2026-12-21, so the invoice and the credit both
appear on it and its closing balance is the same USD 137.08. The
last command checks who needs chasing under Harbour's stated
collections policy — a reminder at 1 day overdue, a warning at
14, a final notice at 30, and no repeat notice inside 7 days;
Frostline builds in no policy of its own, so the four numbers are
given every time. Nobody is chased: the invoice is not due until
2027-01-20.

```bash
frostline invoice generate HARBOUR --start 2026-12-01 --end 2026-12-20
frostline invoice issue INV-2026-0001
frostline invoice show INV-2026-0001
frostline credit issue INV-2026-0001 --amount 20.00 --reason "Four crushed cases credited"
frostline credit apply CN-2026-0001 INV-2026-0001
frostline credit balance HARBOUR
frostline statement show HARBOUR --start 2026-12-01 --end 2026-12-21
frostline dunning list --reminder-days 1 --warning-days 14 --final-days 30 --cooldown 7
```

## 9. Labels, feeds, and the audit trail

Finally, the things other systems and people consume: a lot label
for the cage, a stock-changes feed, and proof of who did what.

```bash
frostline label lot HARBOUR SALMON-5KG LOT-2606
frostline feed stock-changes 2026-12-01
frostline report dashboard
frostline audit list --entity order --entity-id ORD-4001
frostline doctor
```

## Where to go next

- [Operator guide](operator-guide.md) — the full workflows behind
  these commands, including month-end and backups.
- [CLI reference](cli-reference.md) — every command and option,
  including `monitor`, `plan`, `credit`, `statement`, `dunning`,
  `billing`, `snapshot`, `label`, `feed`, `health`, and `metrics`.
- [Troubleshooting](troubleshooting.md) — what to do when a command
  refuses, and the excursion response playbook.
