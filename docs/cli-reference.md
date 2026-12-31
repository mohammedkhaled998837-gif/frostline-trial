# CLI reference

Every Frostline command, grouped by area. This reference is
hand-written from the actual `--help` output; when in doubt, the
binary is right and this page is wrong — please fix the page.

## Global options

```
frostline [--version] [--db DB] [--actor ACTOR] [--json]
          [--log-level LEVEL] [--log-format json|human]
          [--log-file PATH] COMMAND ...
```

| Option | Meaning |
|---|---|
| `--db DB` | SQLite database file. Default: `$FROSTLINE_DB`, else `frostline.db` in the working directory. Created and migrated on first use. |
| `--actor ACTOR` | Operator name recorded in the audit log. Default: `$FROSTLINE_ACTOR`, else `operator`. |
| `--json` | Machine-readable JSON instead of tables/records. |
| `--log-level LEVEL` | Enable structured logging at `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`. Logging is off unless a log option or environment variable enables it. |
| `--log-format json\|human` | Log record format (default `human`). |
| `--log-file PATH` | Write log records to this file instead of stderr. |
| `--version` | Print the version and exit. |
| `-h`, `--help` | Help for the program, a group, or a subcommand. |

Logging can also be configured with `FROSTLINE_LOG_LEVEL`,
`FROSTLINE_LOG_FORMAT`, and `FROSTLINE_LOG_FILE`; command-line flags
beat the environment. See [`log`](#log--logging-configuration) and
[`health` / `metrics`](#health--metrics--supervisor-verdict-and-kpis)
under Safety.

Error tracking is environment-only and off by default:
`FROSTLINE_ERROR_WEBHOOK_URL` enables redacted error reports to an
HTTP(S) webhook, `FROSTLINE_ERROR_WEBHOOK_TOKEN` adds a bearer token
header, and `FROSTLINE_ERROR_WEBHOOK_TIMEOUT_SECONDS` bounds the
send (default 3, clamped to 30). Reporting failures never change a
command's output or exit code. See
[error tracking](#error-tracking).

`--db`, `--actor`, and `--json` are accepted before the subcommand;
`--actor` and `--json` are also accepted after it, so
`frostline chamber list --json` works. Running `frostline` with no
command prints help and exits `2`.

Input formats, everywhere:

- **Codes** (chambers, locations, customers, SKUs, references) are
  case-insensitive and stored upper-case. Letters, digits, `.`, `_`,
  `-`, `/`; must start with a letter or digit; max 64 characters.
- **Money** is typed as money: `12`, `12.5`, `12.50`, `$1,250.00`.
  More than two decimal places is rejected, never rounded.
- **Temperatures** are Celsius with up to three decimals: `-18.5`.
- **Timestamps** are UTC ISO 8601 (`2026-12-26T04:30:00Z`, offsets
  accepted and converted) or a bare date `2026-12-26` meaning
  midnight UTC. Naive datetimes are rejected.
- **Lot references** in count/damage/expiry commands accept a lot id,
  an unambiguous lot code, or `CUSTOMER:SKU:LOT`.

Exit codes: `0` success · `1` other/doctor errors · `2` validation ·
`3` not found · `4` conflict · `5` wrong state · `6` insufficient
stock · `7` capacity · `8` database. Errors print one
`error: ...` line to stderr.

List commands accept `--limit`/`--offset` where shown in `--help`.

## Facility

### `chamber` — temperature-controlled rooms

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `chamber add CODE` | Create a chamber | `--name`*, `--kind`* (`chiller`/`freezer`/`blast`/`ambient`), `--min-temp`*, `--max-temp`*, `--target-temp`*, `--severity-minor-limit`*, `--severity-major-limit`*, `--severity-sustained-minutes`* (excursion grading from site policy; no defaults) | `frostline chamber add FZ-01 --name "Freezer 1" --kind freezer --min-temp -25 --max-temp -18 --target-temp -21 --severity-minor-limit 2 --severity-major-limit 5 --severity-sustained-minutes 240` |
| `chamber list` | List chambers | `--kind`, `--status` (`active`/`maintenance`/`decommissioned`) | `frostline chamber list --status active` |
| `chamber show CODE` | Show one chamber | — | `frostline chamber show FZ-01` |
| `chamber update CODE` | Update name, kind, band, grading, or status | `--name`, `--kind`, `--min-temp`, `--max-temp`, `--target-temp`, `--severity-minor-limit`, `--severity-major-limit`, `--severity-sustained-minutes` (grading: all three together), `--status` | `frostline chamber update FZ-01 --status maintenance` |
| `chamber summary CODE` | Sensors, open excursions, latest readings, in-range flag | — | `frostline chamber summary FZ-01` |

Band changes apply to future readings only. Excursion grading
thresholds are the site's own policy, stated per chamber; a chamber
created before grading was stated (or imported without it) records
excursions as `ungraded` until the operator states all three
thresholds with `chamber update` — no grade is invented. Stored
excursions keep the grade (or `ungraded`) they were recorded with.
Decommissioning is refused with active sensors or unresolved
excursions, and is terminal.

### `sensor` — temperature sensors

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `sensor add CODE` | Mount a sensor in a chamber | `--chamber`*, `--name`, `--installed-at`, `--last-calibrated-at`, `--calibration-due-at` | `frostline sensor add FZ-01-S1 --chamber FZ-01` |
| `sensor list` | List sensors | `--chamber`, `--status` (`active`/`faulty`/`retired`) | `frostline sensor list --chamber FZ-01` |
| `sensor show CODE` | Show one sensor | — | `frostline sensor show FZ-01-S1` |
| `sensor status CODE STATUS` | Set status | positional status | `frostline sensor status FZ-01-S1 faulty` |
| `sensor calibrate CODE` | Record a calibration | `--at`, and `--due-at` or `--interval-days`* (from the manufacturer specification / HACCP plan; no default) | `frostline sensor calibrate FZ-01-S1 --interval-days 180` |
| `sensor calibration-due` | Sensors due or overdue, incl. never calibrated | `--within-days` (30), `--as-of` | `frostline sensor calibration-due --within-days 14` |

Only active sensors may report readings. Retiring is refused with
unresolved excursions; marking faulty is always allowed; retired
sensors cannot return to service or be calibrated.

### `reading` — temperature readings

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `reading add SENSOR` | Record a reading; out-of-band opens/extends an excursion | `--temp`*, `--at`, `--source` (`manual`/`import`/`probe`) | `frostline reading add FZ-01-S1 --temp -20.4` |
| `reading list` | Readings, newest first | `--sensor`, `--chamber`, `--since`, `--until`, `--out-of-range` | `frostline reading list --chamber FZ-01 --out-of-range` |
| `reading history` | Min/max/average and out-of-range count for a window | `--sensor`, `--chamber`, `--since`, `--until` | `frostline reading history --chamber FZ-01 --since 2026-12-25` |

An exact duplicate reading (sensor, time, temperature) is
idempotent; the same timestamp with a different temperature is a
conflict. Backdated readings are stored as history and never
rewrite excursion state.

### `excursion` — temperature excursion alerts

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `excursion list` | Excursions, newest first | `--status` (`open`/`acknowledged`/`resolved`), `--chamber`, `--sensor`, `--severity` (`minor`/`major`/`critical`), `--ongoing` | `frostline excursion list --status open --severity critical` |
| `excursion show ID` | One excursion with duration and peak deviation | — | `frostline excursion show 3` |
| `excursion ack ID` | Acknowledge | `--note` | `frostline excursion ack 3 --note "Engineer called"` |
| `excursion resolve ID` | Resolve an ended, acknowledged excursion | `--note`* | `frostline excursion resolve 3 --note "Seal replaced"` |
| `excursion report` | Aggregates by chamber/severity/status | `--chamber`, `--since`, `--until`, `--status` | `frostline excursion report --since 2026-12-01` |

Severity is graded by peak deviation (≤2 °C minor, ≤5 °C major,
above that critical) and escalates one grade when sustained for
four hours or more. Resolution requires the temperature back in
band, acknowledgement first, and a note.

### `location` — storage locations inside chambers

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `location add CODE` | Create one location | `--chamber`*, `--kind` (`pallet`/`shelf`/`bulk`/`quarantine`/`dock`), `--capacity` (0 = uncapacitated), `--aisle`, `--rack`, `--level`, `--position` | `frostline location add A-01-1 --chamber FZ-01 --capacity 500` |
| `location list` | Locations in walk order | `--chamber`, `--kind`, `--status` (`active`/`blocked`/`decommissioned`) | `frostline location list --chamber FZ-01` |
| `location show CODE` | One location with occupancy | — | `frostline location show A-01-1` |
| `location update CODE` | Capacity, address parts, or status | `--capacity`, `--status`, `--aisle`, `--rack`, `--level`, `--position` | `frostline location update A-01-1 --capacity 600` |
| `location occupancy [CODE]` | Occupancy for a location or a whole chamber | `--chamber` | `frostline location occupancy --chamber FZ-01` |
| `location bulk-add` | Lay out a rack range, all-or-nothing | `--chamber`*, `--aisle`*, `--racks`* (e.g. `1-12`), `--levels`* (e.g. `1-4`), `--positions`, `--pattern` over `{aisle} {rack} {level} {position}`, `--kind`, `--capacity` | `frostline location bulk-add --chamber FZ-01 --aisle A --racks 1-12 --levels 1-4 --capacity 40` |
| `location find` | Locations that can take more units, walk order | `--chamber`*, `--units`*, `--kind`, `--limit` | `frostline location find --chamber FZ-01 --units 30` |

Blocking or decommissioning a location holding stock is refused, as
is shrinking capacity below current occupancy. Location code,
chamber, and kind are immutable identity.

### `monitor` — temperature analytics

Read-only analytics over readings and excursions. The window
options are shared: `--from`/`--to` ISO timestamps, or `--hours` /
`--days` looking back from `--to` (or now), `--at` for the
evaluation moment, and `--chamber` to scope to one chamber.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `monitor sensor-health` | Stuck, silent, noisy, and drifting sensor detectors, with the evidence numbers behind each finding | window options, `--stuck-readings`*, `--stuck-minutes`*, `--drift-threshold`* °C, `--drift-min-readings`*, `--silent-minutes`*, `--noisy-min-readings`*, `--noisy-stddev`* °C, `--jump-threshold`* °C (all from the site sensor-health policy; no defaults) | `frostline monitor sensor-health --days 7 --stuck-readings 6 --stuck-minutes 60 --drift-threshold 1.5 --drift-min-readings 4 --silent-minutes 120 --noisy-min-readings 6 --noisy-stddev 2 --jump-threshold 5` |
| `monitor compliance` | Time in band, coverage, excursion summary, and mean kinetic temperature (MKT) per chamber | window options, `--max-gap-minutes`* (carry-forward cap from site policy; no default), `--activation-energy` kJ/mol (83.144) | `frostline monitor compliance --from 2026-12-01 --to 2026-12-31 --max-gap-minutes 60` |
| `monitor excursions` | Duration distribution, acknowledgement and return-to-band times, repeat-offender chambers/sensors, hour/weekday heatmap | window options | `frostline monitor excursions --days 30` |
| `monitor escalations` | Open excursions past their escalation age, with the role to page | `--minor-minutes`*, `--major-minutes`*, `--critical-minutes`* (all minutes, from the site escalation policy; no defaults), `--at` | `frostline monitor escalations --minor-minutes 240 --major-minutes 60 --critical-minutes 15` |
| `monitor alerts` | Evaluate alert rules from a JSON file against current state | `--rules`* (JSON file), `--at` | `frostline monitor alerts --rules alerts.json` |

Compliance carries each reading forward at most
`--max-gap-minutes`; time before the first reading and beyond the
gap cap is reported as unknown coverage, never counted as compliant
or breached. A chamber with no coverage reports no percentage
rather than a fabricated 100%. Drift is judged against the median
of the chamber's sensors and needs at least three eligible sensors.
Escalation levels step up at 1×/2×/4× the age threshold
(shift lead → duty manager → site manager); acknowledged excursions
still out of band enter one level late, and resolved or
back-in-band ones never appear. Alert rules are validated strictly:
unknown keys, wrong types, duplicate names, or a rule naming a
nonexistent chamber are all rejected with exit `2`.

## Catalog

### `customer` — customers who store goods here

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `customer add CODE` | Register a customer | `--name`*, `--email`, `--phone`, `--terms-days`* (from the customer agreement; no default), `--credit-limit` (money; 0/unset = not configured) | `frostline customer add ACME --name "Acme Foods" --terms-days 14 --credit-limit 5000.00` |
| `customer list` | List customers | `--status` (`active`/`suspended`/`closed`), `--search` | `frostline customer list --search acme` |
| `customer show CODE` | Show one customer | — | `frostline customer show ACME` |
| `customer update CODE` | Contact or billing fields | `--name`, `--email`, `--phone`, `--terms-days`, `--credit-limit` | `frostline customer update ACME --terms-days 14` |
| `customer status CODE STATUS` | Activate, suspend, or close (closed is terminal) | positional status | `frostline customer status ACME suspended` |
| `customer summary CODE` | Products, stock, open orders, unpaid balance, credit headroom | — | `frostline customer summary ACME` |

### `product` — products customers store here

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `product add CUSTOMER SKU` | Register a product (SKU unique per customer) | `--name`*, `--unit` (`case`), `--temp-class`* (`frozen`/`chilled`/`ambient`, from the product specification; no default), `--allowed-chamber-kinds`* (comma-separated chamber kinds that may hold it, from the product specification; no default), `--shelf-life-days`, `--weight-grams` | `frostline product add ACME PEAS-1KG --name "Frozen peas 1 kg" --temp-class frozen --allowed-chamber-kinds freezer,blast` |
| `product list` | List products | `--customer`, `--temp-class`, `--status` (`active`/`discontinued`), `--search` | `frostline product list --customer ACME` |
| `product show CUSTOMER SKU` | Show one product, incl. allowed chamber kinds | — | `frostline product show ACME PEAS-1KG` |
| `product update CUSTOMER SKU` | Update fields; temp class locked while stock on hand | `--name`, `--unit`, `--temp-class`, `--allowed-chamber-kinds`, `--shelf-life-days`, `--weight-grams` | `frostline product update ACME PEAS-1KG --weight-grams 12500` |
| `product status CUSTOMER SKU STATUS` | Discontinue or reactivate | positional status | `frostline product status ACME PEAS-1KG discontinued` |
| `product summary CUSTOMER SKU` | On hand / reserved / available, lots, earliest expiry | — | `frostline product summary ACME PEAS-1KG` |

## Inventory

### `lot` — expiry-dated product lots

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `lot add` | Register a lot for a product | `--customer`*, `--sku`*, `--lot-code`*, `--expiry`, `--received-at`, `--status` (`available`/`quarantine`) | `frostline lot add --customer ACME --sku PEAS-1KG --lot-code LOT-2601 --expiry 2027-06-30` |
| `lot list` | Lots, earliest expiry first | `--customer`, `--sku`, `--status`, `--expiring-within DAYS`, `--expired`, `--today` | `frostline lot list --customer ACME --expiring-within 30` |
| `lot show [ID]` | A lot and its stock by location | or `--customer` + `--sku` + `--lot-code` | `frostline lot show --customer ACME --sku PEAS-1KG --lot-code LOT-2601` |
| `lot status ID STATUS` | Guarded status change | `--reason`; statuses `available`/`quarantine`/`damaged`/`expired`/`depleted` | `frostline lot status 4 quarantine --reason "QA hold"` |
| `lot expiring` | Lots expiring soon or already expired, with units at risk | `--within-days` (30), `--today`, `--customer` | `frostline lot expiring --within-days 14` |

Damaged and expired lots never return to available; depleted
requires zero on hand; status cannot change away from
available/quarantine while units are reserved.

### `stock` — stock positions and movements

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `stock list` | Stock positions | `--customer`, `--sku`, `--lot-id`, `--location`, `--chamber`, `--include-empty` | `frostline stock list --customer ACME` |
| `stock show` | Availability or position detail | `--customer`, `--sku`, `--location`, `--lot-id` | `frostline stock show --customer ACME --sku PEAS-1KG` |
| `stock add` | Add units at a location (capacity and temperature-class checked) | `--lot-id`*, `--location`*, `--qty`*, `--kind`* (`receive`/`opening`/`putaway`/`return`), `--reference` (authorization number, required for `receive`), `--charge-receiving` (opening only), `--note` | `frostline stock add --lot-id 1 --location A-01-1 --qty 100 --kind receive --reference AUTH-1001` |
| `stock move` | Move unreserved units between locations | `--lot-id`*, `--from`*, `--to`*, `--qty`*, `--reference`, `--note` | `frostline stock move --lot-id 1 --from A-01-1 --to A-02-1 --qty 20` |
| `stock adjust` | Correct a counted quantity | `--lot-id`*, `--location`*, `--qty` (counted) or `--delta` (signed), `--reason`*, `--kind` (`adjust`/`count`) | `frostline stock adjust --lot-id 1 --location A-01-1 --qty 58 --reason "Cycle count"` |
| `stock remove` | Remove units from a location | `--lot-id`*, `--location`*, `--qty`*, `--kind` (`pick`/`ship`/`damage`/`dispose`), `--allow-reserved`, `--reference`, `--note` | `frostline stock remove --lot-id 1 --location A-01-1 --qty 5 --kind dispose --note "Expired"` |
| `stock reserve` | Reserve available units | `--lot-id`*, `--location`*, `--qty`*, `--reference` | `frostline stock reserve --lot-id 1 --location A-01-1 --qty 10` |
| `stock release` | Release reserved units | `--lot-id`*, `--location`*, `--qty`*, `--reference` | `frostline stock release --lot-id 1 --location A-01-1 --qty 10` |
| `stock plan-fefo` | Plan a first-expired-first-out draw (pure, no writes) | `--customer`*, `--sku`*, `--qty`*, `--today`, `--allow-partial` | `frostline stock plan-fefo --customer ACME --sku PEAS-1KG --qty 40` |

Available is always `qty - reserved`. Blocked locations and
maintenance/decommissioned chambers reject stock writes. Reserved
units cannot be moved, adjusted away, or removed without
`--allow-reserved` (the allocated-pick path).

### `movement` — the stock movement ledger

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `movement list` | Ledger entries, newest first | `--lot-id`, `--customer`, `--sku`, `--location` (either leg), `--kind`, `--from`, `--to` | `frostline movement list --customer ACME --kind pick` |
| `movement verify` | Recompute stock from the ledger; exit 1 on drift | `--lot-id` (default: all lots) | `frostline movement verify` |

Movement kinds: `receive`, `opening`, `putaway`, `move`, `pick`,
`ship`, `adjust`, `damage`, `dispose`, `return`, `count`. Opening
balance is its own kind, never a receiving, and is charged receiving
fees only when `--charge-receiving` was chosen at entry. The sign
convention is documented in the [data model](data-model.md).

## Flow

### `receipt` — inbound receipts

Lifecycle: `expected` → `arrived` → `receiving` → `completed`, or
`cancelled` before any unit lands.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `receipt create REFERENCE` | Book an expected delivery under its authorization number (duplicate refused) | `--customer`*, `--expected-at`, `--dock-door`, `--carrier`, `--note`, `--line SKU:LOT:QTY[:EXPIRY]` (repeatable), `--allow-expired` | `frostline receipt create AUTH-1001 --customer ACME --line PEAS-1KG:LOT-2601:100:2027-06-30` |
| `receipt add-line REFERENCE` | Add an expected line (while expected/arrived) | `--sku`*, `--lot`*, `--qty`*, `--expiry`, `--allow-expired` | `frostline receipt add-line RCV-1001 --sku PEAS-1KG --lot LOT-2602 --qty 50 --expiry 2027-03-31` |
| `receipt arrive REFERENCE` | Mark the truck arrived | `--at`, `--dock-door` | `frostline receipt arrive RCV-1001 --dock-door D3` |
| `receipt start REFERENCE` | Start unloading | — | `frostline receipt start RCV-1001` |
| `receipt receive REFERENCE` | Receive good/damaged units against a line | `--line`* (line id), `--qty`, `--location`, `--damaged`, `--damaged-location`, `--damage-reason`, `--allow-over`, `--allow-expired` | `frostline receipt receive RCV-1001 --line 1 --qty 97 --location A-01-1 --damaged 3 --damaged-location Q-01` |
| `receipt complete REFERENCE` | Complete; short-close needs a note | `--short-close`, `--note` | `frostline receipt complete RCV-1001 --short-close --note "12 short; driver signed"` |
| `receipt cancel REFERENCE` | Cancel before any units land | `--reason` | `frostline receipt cancel RCV-1002 --reason "Customer withdrew ASN"` |
| `receipt list` | Receipts with totals | `--customer`, `--status`, `--from`, `--to` | `frostline receipt list --status expected` |
| `receipt show REFERENCE` | One receipt with lines and progress | — | `frostline receipt show RCV-1001` |
| `receipt schedule` | Dock schedule: today, arrived, overdue, unscheduled | `--date` | `frostline receipt schedule --date 2026-12-26` |
| `receipt discrepancies` | Short/over/damaged over completed receipts | `--from`*, `--to`* | `frostline receipt discrepancies --from 2026-12-01 --to 2026-12-31` |
| `receipt suggest-putaway REFERENCE` | Rank putaway locations for a line | `--line`*, `--qty`, `--limit` (5) | `frostline receipt suggest-putaway RCV-1001 --line 1 --qty 100` |

Damaged units land in a sibling lot `<lot>-DMG` with status
quarantine, stock only in a quarantine location, plus an open damage
event. Damaged units reported without a quarantine location are
counted on the line only. Good units are refused at quarantine/dock
locations and in temperature-incompatible chambers.

### `order` — outbound orders and fulfilment

Lifecycle: `draft` → `confirmed` → `picking` → `packed` → `shipped`
→ `delivered`; `cancelled` from draft/confirmed/picking.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `order create REFERENCE` | Create a draft order | `--customer`*, `--ship-at`, `--carrier`, `--priority`, `--note`, `--line SKU:QTY` (repeatable; duplicates merge) | `frostline order create ORD-2001 --customer ACME --line PEAS-1KG:40` |
| `order add-line REFERENCE SKU QTY` | Add units to a draft | positional | `frostline order add-line ORD-2001 PEAS-1KG 10` |
| `order update REFERENCE` | Adjust scheduling fields | `--ship-at`, `--carrier`, `--priority`, `--note` | `frostline order update ORD-2001 --priority 9` |
| `order list` | Orders by priority, then ship time | `--customer`, `--status`, `--ship-from`, `--ship-to` | `frostline order list --status confirmed` |
| `order show REFERENCE` | Lines, allocations, progress | — | `frostline order show ORD-2001` |
| `order confirm REFERENCE` | Allocate FEFO, all-or-nothing | `--partial`, `--override-credit`, `--as-of` | `frostline order confirm ORD-2001` |
| `order start-picking REFERENCE` | Confirmed → picking (first pick does this too) | — | `frostline order start-picking ORD-2001` |
| `order pick-list REFERENCE` | Allocations in warehouse-walk order | — | `frostline order pick-list ORD-2001` |
| `order pick REFERENCE ALLOCATION_ID` | Pick a reserved allocation (partial splits it) | `--qty` | `frostline order pick ORD-2001 1 --qty 10` |
| `order short-pick REFERENCE ALLOCATION_ID PICKED_QTY` | Slot held less than reserved; write off the rest | `--reason`* | `frostline order short-pick ORD-2001 3 7 --reason "2 cases water-damaged"` |
| `order pack REFERENCE` | Pack a fully picked order | `--allow-short`, `--note` (required when short-closing) | `frostline order pack ORD-2001` |
| `order ship REFERENCE` | Ship a packed order | `--carrier`, `--tracking`, `--shipped-at` | `frostline order ship ORD-2001 --carrier ColdHaul --tracking CH-8841` |
| `order deliver REFERENCE` | Mark delivered | — | `frostline order deliver ORD-2001` |
| `order cancel REFERENCE` | Cancel; release reservations, return picked units | `--reason` | `frostline order cancel ORD-2002 --reason "Customer cancelled"` |
| `order overdue` | Confirmed/picking past requested ship time | `--as-of`, `--customer` | `frostline order overdue` |
| `order fill-rate` | Ordered vs shipped per customer | `--customer`, `--from`, `--to` | `frostline order fill-rate --from 2026-12-01 --to 2026-12-31` |

Only active customers confirm; drafts are allowed for suspended
customers, closed customers get no new orders. Confirming over the
credit limit (unpaid issued/overdue invoices) needs
`--override-credit`, recorded in the audit log.

### `count` — cycle counts

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `count start LOCATION` | Open a count, snapshot expected quantities (one open per location) | `--by`, `--note` | `frostline count start A-01-1 --by sam` |
| `count record ID` | Record a counted quantity (unexpected lots start at expected 0) | `--lot`* (id, code, or `CUSTOMER:SKU:LOT`), `--qty`* | `frostline count record 1 --lot ACME:PEAS-1KG:LOT-2601 --qty 58` |
| `count show ID` | Count and variances | `--blind` hides expected | `frostline count show 1` |
| `count blind ID` | Blind count sheet for the counter | — | `frostline count blind 1` |
| `count complete ID` | Apply variances as ledger corrections and close | `--allow-uncounted`, `--note` | `frostline count complete 1` |
| `count cancel ID` | Cancel without applying | `--note` | `frostline count cancel 1 --note "Forklift down"` |
| `count list` | List counts | `--status` (`open`/`completed`/`cancelled`), `--location` | `frostline count list --status open` |
| `count due` | Locations not counted within the interval, oldest first | `--days` (90), `--as-of` | `frostline count due --days 90` |
| `count accuracy` | Exact-match rate and net variance for a period | `--from`*, `--to`* | `frostline count accuracy --from 2026-12-01 --to 2026-12-31` |

Variances apply as deltas on the current balance, preserving
legitimate movements during the count. A result below the reserved
quantity refuses the whole completion.

### `count-policies` — ABC cycle-count programme

A policy turns the movement ledger into a counting programme:
velocity is the gross movement units touching a location (or a
product's lots) inside a trailing window, excluding `count`
adjustments themselves so yesterday's variance cannot promote a
location into a faster class. Thresholds split velocity into
A/B/C, each class carries its own count frequency, and a location
falls due when its last completed count is older than its class
frequency allows. Never-counted locations are due immediately.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `count-policies create CODE` | Create a draft policy | `--name`*, `--a-min-units`*, `--b-min-units`*, `--a-days`*, `--b-days`*, `--c-days`*, `--window-days` (90), `--tolerance-bps`, `--count-minutes`, `--note` | `frostline count-policies create ABC-2027 --name "ABC programme" --a-min-units 5000 --b-min-units 1000 --a-days 30 --b-days 90 --c-days 180` |
| `count-policies list` | List policies | `--status` (`draft`/`active`/`retired`), `--limit` (100), `--offset` | `frostline count-policies list --status active` |
| `count-policies show CODE` | One policy | — | `frostline count-policies show ABC-2027` |
| `count-policies amend CODE` | Amend a draft policy | same fields as `create`, all optional | `frostline count-policies amend ABC-2027 --a-days 21` |
| `count-policies activate CODE` | Activate a draft policy | — | `frostline count-policies activate ABC-2027` |
| `count-policies retire CODE` | Retire a policy, cancelling open items | — | `frostline count-policies retire ABC-2027` |
| `count-policies classify-products` | ABC classes by product velocity | `--policy` (default: active), `--as-of`, `--limit` (200), `--offset` | `frostline count-policies classify-products` |
| `count-policies classify-locations` | ABC classes and due dates by location | `--policy`, `--as-of` | `frostline count-policies classify-locations` |
| `count-policies due` | Locations due for counting | `--policy`, `--as-of`, `--horizon-days` (0) | `frostline count-policies due --horizon-days 7` |
| `count-policies generate` | Schedule due locations | `--policy`, `--as-of`, `--horizon-days` (0) | `frostline count-policies generate --horizon-days 7` |
| `count-policies schedule` | List schedule items | `--policy`, `--status` (`scheduled`/`task_created`/`completed`/`cancelled`), `--limit` (200), `--offset` | `frostline count-policies schedule --status scheduled` |
| `count-policies cancel-item ITEM_ID` | Cancel one open schedule item | — | `frostline count-policies cancel-item 12` |
| `count-policies tasks` | Raise labour tasks for scheduled counts | `--policy`, `--as-of`, `--limit` (100), `--offset` | `frostline count-policies tasks` |
| `count-policies report variance` | Accuracy, tolerance, and shrinkage for a period | `--from`*, `--to`*, `--policy` | `frostline count-policies report variance --from 2026-12-01 --to 2026-12-31` |
| `count-policies report compliance` | Counted-on-schedule compliance | `--policy`, `--as-of`, `--limit`, `--offset` | `frostline count-policies report compliance` |

Exactly one policy is active at a time: activating a second is a
conflict until the first retires, and retiring cancels its open
schedule items (labour tasks already raised stay with the
dispatcher). Drafts can be classified and previewed before
activation, but only the active policy generates schedule items
and tasks. Thresholds must satisfy A > B and frequencies
A ≤ B ≤ C. Generating is idempotent — a location with an open
count or an open schedule item is skipped with its reason named,
and an open item whose location has since been counted closes
against that count. `tasks` raises labour tasks (kind `count`,
reference the location, priority from class and lateness, planned
minutes from the policy); on a database without labour tables it
reports `labour_available: false` and leaves items scheduled
instead of failing. Variance analytics report accuracy and
within-tolerance rates in exact basis points (`None` when nothing
was counted), with shrinkage and surplus kept separate so they
never net each other away.

### `damage` — damage events and quarantine

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `damage report` | Report damaged units; unavailable immediately | `--lot`*, `--location`*, `--qty`*, `--reason`*, `--disposition` (`quarantine`/`dispose`/`return`), `--quarantine-location` | `frostline damage report --lot LOT-2601 --location A-01-1 --qty 3 --reason "Crushed"` |
| `damage list` | Damage events | `--status` (`open`/`resolved`), `--customer`, `--disposition`, `--since`, `--until` | `frostline damage list --status open` |
| `damage show ID` | One damage event | — | `frostline damage show 1` |
| `damage resolve ID` | Resolve with a note | `--note` | `frostline damage resolve 1 --note "Destruction cert filed"` |
| `damage summary` | Totals by period/customer/reason | `--since`, `--until` | `frostline damage summary --since 2026-12-01` |
| `damage quarantine` | Stock sitting in quarantine locations | — | `frostline damage quarantine` |

Quarantine is a place; lot status becomes `quarantine` only when all
of the lot's stock sits there. Reserved units are never taken.

### `expiry` — expiry warnings, sweeps, disposal

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `expiry sweep` | Mark expired lots, quarantine unreserved stock, red-flag reserved | `--as-of`, `--no-move` (mark/report only) | `frostline expiry sweep` |
| `expiry near` | Lots expiring soon, units at risk | `--days` (30), `--as-of`, `--customer` | `frostline expiry near --days 14 --customer ACME` |
| `expiry release LOT` | Release a lot from quarantine (no open damage events) | `--reason`*, `--to` working location | `frostline expiry release LOT-2601 --reason "QA cleared" --to A-02-1` |
| `expiry dispose-expired` | Dispose of expired stock (reserved units left alone) | `--yes`*, `--customer` | `frostline expiry dispose-expired --yes` |
| `expiry stock` | Stock still held on expired lots | — | `frostline expiry stock` |

A lot expires when its date is strictly before the reference date;
goods dated today can still ship today.

### `returns` — customer returns (RMA)

Lifecycle: `authorized` → `received` → `inspected` → `closed`, or
`cancelled` before anything is received. Returned units never come
back into sellable stock on trust: receiving lands them in a
quarantine location under a dedicated lot (`<RMA number>-L<line id>`,
status `quarantine`), and inspection dispositions them per line.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `returns authorize CUSTOMER` | Raise a return authorization, one line per product | `--reason`*, `--line SKU:QTY[:UNIT_VALUE]`* (repeatable; unit value like `12.50`), `--order` shipped order to return against, `--restock-fee-percent` e.g. `10` or `7.5`, `--note` | `frostline returns authorize ACME --reason "Wrong item" --order ORD-2001 --line PEAS-1KG:10:12.50` |
| `returns list` | Authorizations with progress | `--customer`, `--status`, `--limit` | `frostline returns list --status authorized` |
| `returns show NUMBER` | One RMA with lines, dispositions, suggested credit | — | `frostline returns show RMA-2026-0001` |
| `returns receive NUMBER SKU QTY` | Receive returned units into quarantine (partial allowed) | `--location`* quarantine location code | `frostline returns receive RMA-2026-0001 PEAS-1KG 8 --location Q-01` |
| `returns inspect NUMBER SKU DISPOSITION QTY` | Disposition received units: `restock`, `quarantine`, or `dispose` | `--expiry` and `--to` putaway location (restock only), `--reason` (required for quarantine/dispose) | `frostline returns inspect RMA-2026-0001 PEAS-1KG restock 6 --expiry 2027-06-30 --to A-01-1` |
| `returns close NUMBER` | Close once every received unit is dispositioned | `--credit-note` issued billing credit note, `--note` | `frostline returns close RMA-2026-0001 --credit-note CN-2026-0003` |
| `returns cancel NUMBER` | Cancel before any units are received | `--reason` | `frostline returns cancel RMA-2026-0002 --reason "Customer kept the goods"` |
| `returns credit-note NUMBER CREDIT_NOTE` | Record the issued credit note after closing | — | `frostline returns credit-note RMA-2026-0001 CN-2026-0003` |
| `returns report` | Disposition summary for a period, or open-RMA aging | `--from`, `--to` (default today), `--customer`, `--aging`, `--as-of` | `frostline returns report --aging` |

Guards: a linked order must belong to the same customer and be
shipped or delivered, and the cumulative quantity authorized across
non-cancelled RMAs never exceeds what actually shipped. Receiving
more than authorized is refused. `restock` moves units to a sibling
`-RST` lot with status `available` and requires a future expiry
date — a returned case with no date must not re-enter FEFO
allocation; the optional putaway location must be
temperature-compatible with capacity. `dispose` writes a `dispose`
ledger row plus a resolved damage event, mirroring damaged-goods
handling. Closing with units still outstanding is allowed and keeps
the shortfall visible as `outstanding_qty`; cancelling after any
receiving is refused.

Order lines carry no goods price (billing charges storage and
handling), so the declared unit value is captured on the return line
at authorization, from the customer's paperwork. The suggested
credit is the restocked value less the restocking fee (basis
points, rounded half-up); quarantined and disposed units earn no
credit. Issuing the credit stays with billing — the RMA only
records the credit note number, once, after checking it exists and
belongs to the same customer. Every stock change writes a signed
movement row, so `movement verify` reconciles return lots like any
other.

### `crossdock` — staging lanes and direct dispatch

Goods that never enter storage: a receipt line is flagged for
cross-dock, unloaded into a staging lane (a `dock` location with a
dwell SLA, default 240 minutes), allocated straight to an outbound
order, and dispatched — or diverted into storage if the plan
changes. Flows are numbered `XD-YYYY-NNNN`, one open flow per
receipt line.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `crossdock lane add LOCATION` | Register a dock location as a lane | `--sla-minutes`, `--note` | `frostline crossdock lane add DOCK-1 --sla-minutes 180` |
| `crossdock lane list` | Lanes with staging load | `--status` (`active`/`maintenance`/`retired`) | `frostline crossdock lane list` |
| `crossdock lane show LOCATION` | One lane | — | `frostline crossdock lane show DOCK-1` |
| `crossdock lane status LOCATION STATUS` | Set lane `active`/`maintenance`/`retired` | — | `frostline crossdock lane status DOCK-1 maintenance` |
| `crossdock plan RECEIPT LINE_ID LANE` | Flag a receipt line for cross-dock | `--order` (target outbound order), `--expected-qty`, `--note` | `frostline crossdock plan RCV-1001 3 DOCK-1 --order ORD-1001` |
| `crossdock stage NUMBER` | Unload units into the lane | `--qty`, `--damaged-qty`, `--quarantine`, `--damage-reason`, `--allow-over`, `--allow-expired`, `--at` | `frostline crossdock stage XD-2026-0001 --qty 40` |
| `crossdock allocate NUMBER` | Reserve staged units for an order | `--order` (default: flow target), `--qty`, `--override-credit` | `frostline crossdock allocate XD-2026-0001` |
| `crossdock dispatch NUMBER` | Pick allocated units out of the lane | `--qty` (default: all reserved), `--at` | `frostline crossdock dispatch XD-2026-0001` |
| `crossdock divert NUMBER LOCATION` | Move unallocated units into storage | `--qty` (default: all unallocated) | `frostline crossdock divert XD-2026-0001 A-01-1` |
| `crossdock exception NUMBER KIND` | Put a flow on exception hold | `KIND` is `short`/`damaged`/`other`, `--note`* | `frostline crossdock exception XD-2026-0001 short --note "12 short"` |
| `crossdock resolve NUMBER` | Clear an exception hold | `--note` | `frostline crossdock resolve XD-2026-0001` |
| `crossdock cancel NUMBER` | Cancel an unstaged planned flow | `--reason` | `frostline crossdock cancel XD-2026-0002 --reason "Customer withdrew"` |
| `crossdock list` | List flows | `--status` (`planned`/`staged`/`exception`/`dispatched`/`diverted`/`cancelled`), `--lane`, `--order`, `--limit`, `--offset` | `frostline crossdock list --status exception` |
| `crossdock show NUMBER` | One flow with its allocations | — | `frostline crossdock show XD-2026-0001` |
| `crossdock report board` | Per-lane load and SLA breaches | `--as-of` | `frostline crossdock report board` |
| `crossdock report dwell` | Open flows by dwell, breaching first | `--as-of` | `frostline crossdock report dwell` |
| `crossdock report exceptions` | Open exception flows by kind | — | `frostline crossdock report exceptions` |
| `crossdock report throughput` | Staged/dispatched units and SLA compliance | `--since`*, `--until`* | `frostline crossdock report throughput --since 2026-12-01 --until 2026-12-31` |

Staging composes with ordinary stock: good units land as the
receipt line's lot at the lane location with a `receive` movement,
so capacity, over-receipt, and expiry guards apply as in putaway.
Damaged units take the quarantine sibling-lot path and put the
flow on exception hold — allocation may continue, dispatch waits
for resolution; a `short` exception does not block dispatching
what arrived. Allocation writes ordinary allocation rows against
the staged stock (FEFO never touches dock locations, so this is
the only promise path); allocating to a draft order confirms it
partially under the credit guard. Diverted units become normal
FEFO-visible storage stock; reserved units never divert. A lane
holding staged units cannot leave service, and `retired` is
terminal.

## Pallets and value-added work

### `pallets` — exchangeable pallet pools

Pallets belong to a pool (EUR, CHEP, a customer exchange scheme)
and are worth real money, so every pallet crossing the dock is a
ledger movement. Warehouse stock and customer balances are always
computed from the ledger, never stored as counters that can drift.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `pallets type add CODE NAME` | Register a pallet type | `--deposit` per pallet e.g. `12.50`, `--non-exchangeable` one-way stock only, `--note` | `frostline pallets type add EUR "Euro pallet" --deposit 12.50` |
| `pallets type list` | Types with warehouse stock | `--status` (`active`/`retired`), `--limit` | `frostline pallets type list` |
| `pallets type show CODE` | One type with stock and balances | — | `frostline pallets type show EUR` |
| `pallets type update CODE` | Rename a type or change its deposit | `--name`, `--deposit`, `--note` | `frostline pallets type update EUR --deposit 15.00` |
| `pallets type retire CODE` | Retire a type; balances and liability stay in reports | — | `frostline pallets type retire EUR` |
| `pallets move TYPE KIND QTY` | Record a movement: `received_in`, `shipped_out`, `returned`, `damaged`, `lost`, `repaired` | `--customer`, `--reference-kind` (`receipt`/`order`/`transfer`/`manual`) with `--reference-code`, `--reason` (required for damaged/lost), `--note`, `--at` backdate timestamp | `frostline pallets move EUR shipped_out 26 --customer ACME --reference-kind order --reference-code ORD-2001` |
| `pallets movements` | Ledger movements, newest first | `--type`, `--customer`, `--kind`, `--limit` | `frostline pallets movements --customer ACME` |
| `pallets stock [TYPE]` | Warehouse stock per type | — | `frostline pallets stock EUR` |
| `pallets balance [CUSTOMER]` | Customer exchange balances (positive: customer owes pallets) | `--type` | `frostline pallets balance ACME` |
| `pallets liability` | Deposit liability, gross in both directions plus net | — | `frostline pallets liability` |
| `pallets aging` | Age of pallets still out, FIFO-matched, with buckets | `--customer`, `--as-of` (default today) | `frostline pallets aging --customer ACME` |
| `pallets verify` | Replay the ledger chronologically; exits `1` on invariant breaks | — | `frostline pallets verify` |

The balance model: warehouse stock is `received_in + returned -
shipped_out - damaged - lost + repaired` (damaged/lost counting
only movements with no customer) and can never go negative —
shipping or writing off more than is on site is refused. A customer
balance is `shipped_out - returned - received_in - damaged - lost`
over that customer's movements; negative means the warehouse holds
pallets the customer supplied and owes pallets back, a normal state
in exchange pools, so returns are never capped at the outstanding
balance. Damage or loss at a customer writes pallets off the
customer's balance (never more than they owe, reason mandatory)
without touching warehouse stock; warehouse damage goes to a repair
pool, and repairing more than the pool holds is refused — a lost
pallet that turns up is recorded as `received_in`, never repaired
back. Non-exchangeable types never name a customer, take no
`returned` movements, and accrue no balance or deposit. Closed
customers are refused all movements, suspended customers only
shipping; retired types refuse new movements. The ledger is
append-only: mistakes are corrected with a compensating movement.
Movements may be backdated (paper exchange notes arrive late);
`pallets verify` replays history and reports where a backdated
entry broke an invariant at the time. Changing a deposit revalues
outstanding liability immediately and is audited.

### `tempering` — blast-freeze and tempering jobs

A job moves one customer's lots through a chamber to a target core
temperature: `blast_freeze` drives core temperature to or below the
target in a blast cell, `temper` conditions product to a target
within a tolerance band in a chiller or ambient room. Lifecycle:
`scheduled` → `running` → `completed`/`failed`, or `scheduled` →
`cancelled`; a running job must complete or fail so the product
outcome is always recorded. There is no reschedule — cancel and
re-schedule.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `tempering schedule` | Schedule a job, committing lot units | `--kind`* (`blast_freeze`/`temper`), `--chamber`*, `--target` Celsius e.g. `-18.5` or `--target-milli` (exactly one), `--planned-minutes`*, `--start-at`* ISO 8601 UTC, `--rate-cents-per-unit-hour`, `--tolerance-milli` temper band half-width, `--line CUSTOMER:SKU:LOT-CODE:UNITS`* (repeatable), `--note` | `frostline tempering schedule --kind blast_freeze --chamber BLAST-1 --target -18.5 --planned-minutes 240 --start-at 2026-12-27T06:00:00Z --line ACME:PEAS-1KG:LOT-2601:100` |
| `tempering list` | Jobs with filters | `--status`, `--kind`, `--chamber`, `--customer`, `--open-only`, `--limit` | `frostline tempering list --open-only` |
| `tempering show NUMBER` | One job with its lines and charge | — | `frostline tempering show JOB-2026-0001` |
| `tempering start NUMBER` | Start a scheduled job | `--at` start timestamp | `frostline tempering start JOB-2026-0001` |
| `tempering complete NUMBER` | Complete with measured core temperature | `--achieved` Celsius or `--achieved-milli` (exactly one), `--at` | `frostline tempering complete JOB-2026-0001 --achieved -19.2` |
| `tempering fail NUMBER` | Fail a running job, holding its lots | `--reason`*, `--at` | `frostline tempering fail JOB-2026-0001 --reason "Compressor trip"` |
| `tempering cancel NUMBER` | Cancel a scheduled job, releasing committed units | `--reason` | `frostline tempering cancel JOB-2026-0002` |
| `tempering limit CHAMBER` | Show or set a chamber's concurrent running-job limit | `--max-jobs` | `frostline tempering limit BLAST-1 --max-jobs 2` |
| `tempering report` | Outcomes, chamber utilization, overdue running jobs | `--from`*, `--to`* | `frostline tempering report --from 2026-12-01 --to 2026-12-31` |
| `tempering bill-preview CUSTOMER` | Completed jobs the next invoice for the period would charge | `--from`*, `--to`* | `frostline tempering bill-preview ACME --from 2026-12-01 --to 2026-12-31` |
| `tempering unbilled` | Completed charged jobs not yet invoiced, aged in buckets | `--customer`, `--as-of` date (default today UTC) | `frostline tempering unbilled --customer ACME` |
| `tempering billed` | Jobs claimed by invoices | `--invoice`, `--customer`, `--include-released` also show released (void) claims | `frostline tempering billed --invoice INV-2026-0001` |
| `tempering release INVOICE` | Release a void invoice's jobs for rebilling | `--reason` | `frostline tempering release INV-2026-0001 --reason "invoice voided"` |

Chamber suitability is by kind and capability: blast jobs run only
in `blast` chambers whose band reaches a below-zero target, temper
jobs only in `chiller`/`ambient` rooms containing the target;
freezers run neither, and the chamber must be active at scheduling
and again at start. Concurrent running jobs per chamber are capped
(default one load at a time, `configured: false` when unset);
exceeding the cap is a capacity error (exit `7`). Starting more
than 30 minutes before the scheduled window is refused, and
explicit start/finish timestamps may backfill paper records but
never lie in the future. Units are committed at scheduling —
available stock minus units already promised to open jobs — so the
same units cannot be promised twice, and stock shipped out from
under a scheduled job blocks its start.

Recording completion with an achieved temperature that misses
(blast: above target; temper: outside target ± tolerance, default
±2.0 °C) fails the job with the miss as the reason rather than
completing it. Failed jobs set a quality hold on every line and
quarantine each lot whole through the inventory transition when
allowed; when that transition is refused (for example reserved
units), the hold flag remains and the output reports
`lot_quarantined: false` per line. The charge is exact integer
arithmetic — units × rate cents per unit-hour × started hours,
minimum one hour — stored on the job; failed jobs charge zero.

Completed charges are invoiced through the normal billing run, not
a side path: a job that finished in the period joins the invoice
preview as a `tempering` line before the minimum charge and tax, so
a job-only period still bills. Claiming happens inside invoice
generation, exactly once per job — a draft already holds the claim,
and a stale preview whose job was claimed meanwhile rolls the whole
draft back. Voiding the invoice makes its jobs billable again
automatically on the next covering run; `tempering release` does the
same cleanup explicitly and is refused for a live invoice, which
would enable double-charging. Zero-charge completions are counted in
previews but never linked or aged. `tempering unbilled` is the
safety net for a job that finished in a period already invoiced: it
ages until a covering period prices it.

## Workforce, dock, and yard

### `labour` — workers, shifts, and tasks

A small roster: workers with an hourly rate, the shifts they work,
and the tasks assigned against those shifts. Pay is exact — a shift
snapshots the worker's rate when created, so a later pay rise never
rewrites shifts already worked; paid minutes are duration minus the
unpaid break; the first standard minutes pay plain time and the
rest overtime at basis points of the rate (never below 10000),
rounded once, half-up, to whole cents. The standard minutes and
the overtime multiplier are site labour policy — working time and
overtime premia are set by law and contract, which differ by
country and site — so both must be stated on every `shift add`
(`--standard-minutes` and `--overtime-bps` are required, with no
default); the stated values are stored on the shift.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `labour worker add CODE NAME` | Register a worker | `--role` e.g. `picker`, `--rate` hourly like `18.50`, `--note` | `frostline labour worker add W-01 "Ana Ruiz" --role picker --rate 18.50` |
| `labour worker list` | Workers | `--status` (`active`/`suspended`/`left`), `--limit` | `frostline labour worker list --status active` |
| `labour worker show CODE` | One worker | — | `frostline labour worker show W-01` |
| `labour worker update CODE` | Update details; a new rate applies to future shifts only | `--name`, `--role`, `--rate`, `--note` | `frostline labour worker update W-01 --rate 19.25` |
| `labour worker status CODE STATUS` | Set `active`/`suspended`/`left` (`left` is terminal) | — | `frostline labour worker status W-01 suspended` |
| `labour shift add WORKER STARTS_AT ENDS_AT` | Roster a shift (UTC ISO timestamps) | `--break-minutes`, `--standard-minutes`* (site labour policy, no default), `--overtime-bps`* (site labour policy, no default), `--note` | `frostline labour shift add W-01 2026-12-27T06:00:00Z 2026-12-27T15:30:00Z --break-minutes 30 --standard-minutes 480 --overtime-bps 15000` |
| `labour shift list` | Shifts | `--worker`, `--since`, `--until` (by start), `--limit` | `frostline labour shift list --worker W-01` |
| `labour shift show SHIFT_ID` | One shift with its pay | — | `frostline labour shift show 12` |
| `labour task add KIND TITLE` | Raise a task: `receive`/`pick`/`count`/`inspect`/`temper`/`other` | `--planned-minutes`*, `--priority` (`low`/`normal`/`high`/`urgent`), `--reference-kind` (`receipt`/`order`/`count`/`transfer`/`manual`) with `--reference-code`, `--window-start`, `--window-end`, `--note` | `frostline labour task add pick "Pick ORD-2001" --planned-minutes 45 --reference-kind order --reference-code ORD-2001` |
| `labour task list` | Tasks | `--status` (`open`/`assigned`/`in_progress`/`done`/`cancelled`), `--worker`, `--kind`, `--limit` | `frostline labour task list --status open` |
| `labour task show TASK_ID` | One task (`TASK-YYYY-NNNN`) | — | `frostline labour task show TASK-2026-0001` |
| `labour task assign TASK_ID WORKER` | Assign to a worker, optionally against a covering shift | `--shift` shift id | `frostline labour task assign TASK-2026-0001 W-01 --shift 12` |
| `labour task unassign TASK_ID` | Return a task to the open pool | — | `frostline labour task unassign TASK-2026-0001` |
| `labour task start TASK_ID` | Start an assigned task | `--at` (default now) | `frostline labour task start TASK-2026-0001` |
| `labour task complete TASK_ID` | Complete an in-progress task | `--actual-minutes`, `--at` | `frostline labour task complete TASK-2026-0001 --actual-minutes 50` |
| `labour task cancel TASK_ID` | Cancel an open or assigned task | — | `frostline labour task cancel TASK-2026-0001` |
| `labour report cost` | Shift labour cost by worker for a period | `--since`*, `--until`* dates | `frostline labour report cost --since 2026-12-01 --until 2026-12-31` |
| `labour report throughput` | Completed tasks, planned vs actual | `--since`*, `--until`* | `frostline labour report throughput --since 2026-12-01 --until 2026-12-31` |
| `labour report aging` | Open unassigned tasks by age bucket | `--as-of` timestamp | `frostline labour report aging` |

Guards: a worker cannot hold two overlapping shifts (adjacent is
fine), the break cannot swallow the shift, a shift is at most 24
hours, and suspended or departed workers take no new shifts or
tasks — `left` is terminal, a returning worker gets a new code so
history stays honest. A task with a time window needs a named shift
of the same worker covering the whole window, a worker's assigned
windowed tasks cannot overlap, and one task in progress per worker
is the double-booking guard: starting a second is a conflict.
Lifecycle is `open` → `assigned` → `in_progress` → `done`, with
cancel from `open`/`assigned` only; completion records actual
minutes (given, or derived from start/completion stamps; future
stamps refused, backfill accepted). Cost reports sum each shift's
rounded pay, so they always reconcile with the shift list, and a
night shift counts wholly on its start date. Shifts are immutable
once created — there is no edit or delete.

### `dock` — carrier dock appointments

Doors and carriers are registries; an appointment books one door
for one carrier over a UTC window: `booked` → `checked_in` →
`loading` → `completed`, with `cancelled` and `no_show` as exits
that never put a truck on the door. A checked-in truck may complete
directly; a loading truck must complete so departure and detention
are always recorded.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `dock door add CODE` | Register a dock door | `--name`, `--site` site code, `--kind` (`inbound`/`outbound`/`both`), `--note` | `frostline dock door add DOOR-1 --kind both --site NORTH` |
| `dock door list` | Doors | `--status` (`active`/`maintenance`/`retired`), `--limit` | `frostline dock door list` |
| `dock door show CODE` | One door | — | `frostline dock door show DOOR-1` |
| `dock door status CODE STATUS` | Set `active`/`maintenance`/`retired` | — | `frostline dock door status DOOR-1 maintenance` |
| `dock carrier add CODE NAME` | Register a carrier | `--contact-name`, `--contact-email`, `--contact-phone`, `--note` | `frostline dock carrier add COLDHAUL "ColdHaul Logistics"` |
| `dock carrier list` | Carriers | `--status` (`active`/`suspended`/`closed`), `--limit` | `frostline dock carrier list` |
| `dock carrier show CODE` | One carrier | — | `frostline dock carrier show COLDHAUL` |
| `dock carrier status CODE STATUS` | Set `active`/`suspended`/`closed` | — | `frostline dock carrier status COLDHAUL suspended` |
| `dock appointment book DOOR CARRIER KIND START END` | Book a window: `receive` or `ship`, UTC ISO window | `--reference-kind` (`receipt`/`order`) with `--reference-code`, `--detention-rate` per minute past window end e.g. `0.85`, `--note` | `frostline dock appointment book DOOR-1 COLDHAUL receive 2026-12-27T08:00:00Z 2026-12-27T10:00:00Z --detention-rate 0.85` |
| `dock appointment list` | Appointments in window order | `--status`, `--door`, `--carrier`, `--date` (windows starting that UTC date), `--limit` | `frostline dock appointment list --date 2026-12-27` |
| `dock appointment show NUMBER` | One appointment (`APT-YYYY-NNNN`) | — | `frostline dock appointment show APT-2026-0001` |
| `dock appointment check-in NUMBER` | Record actual arrival | `--at` (default now) | `frostline dock appointment check-in APT-2026-0001` |
| `dock appointment loading NUMBER` | Mark loading/unloading started | `--at` | `frostline dock appointment loading APT-2026-0001` |
| `dock appointment complete NUMBER` | Record departure, settle detention | `--at` | `frostline dock appointment complete APT-2026-0001` |
| `dock appointment cancel NUMBER` | Cancel a booking that has not checked in | `--reason` | `frostline dock appointment cancel APT-2026-0001 --reason "carrier rescheduled"` |
| `dock appointment no-show NUMBER` | Declare a no-show after window end plus grace | `--at` evaluate as of | `frostline dock appointment no-show APT-2026-0001` |
| `dock report utilization` | Booked vs occupied minutes per door | `--since`*, `--until`* inclusive dates | `frostline dock report utilization --since 2026-12-01 --until 2026-12-31` |
| `dock report punctuality` | Carrier arrival punctuality, exact basis points | `--since`*, `--until`* | `frostline dock report punctuality --since 2026-12-01 --until 2026-12-31` |
| `dock report detention` | Detention minutes and charges per carrier | `--since`*, `--until`* | `frostline dock report detention --since 2026-12-01 --until 2026-12-31` |
| `dock bill-assign NUMBER CUSTOMER` | Name the customer who pays an appointment's detention | `--note` | `frostline dock bill-assign APT-2026-0001 ACME` |
| `dock bill-preview CUSTOMER` | Detention the next invoice would charge this customer | `--from`, `--to` period dates | `frostline dock bill-preview ACME --from 2026-12-01 --to 2026-12-31` |
| `dock unbilled` | Settled detention not yet invoiced, with aging | `--customer`, `--as-of` | `frostline dock unbilled` |
| `dock billed` | Detention claimed by invoices | `--invoice`, `--customer`, `--include-released` | `frostline dock billed --customer ACME` |
| `dock release INVOICE` | Release a void invoice's detention for rebilling | `--reason` | `frostline dock release INV-2026-0002` |

Appointments in `booked`/`checked_in`/`loading` hold the door:
windows may touch (one ends exactly when the next starts) but never
overlap, checked inside the booking transaction so two operators
cannot both win a slot; cancelled, no-show, and completed free the
door. Door kind must suit the appointment (inbound receives,
outbound ships, both either); maintenance or retired doors, doors
at closed sites, and suspended or closed carriers take no new
bookings, and retiring a door or closing a carrier is refused
while appointments hold them. Event stamps accept explicit
timestamps for backfill but never the future, and ordering is
enforced (loading at or after arrival, departure at or after both).
Arrival variance against the window start is derived, never edited.
A no-show needs the window end plus 30 minutes' grace. Detention is
minutes past the booked window end at departure × the rate stored
on the appointment, exact cents, no grace beyond the booked
window; a zero rate still reports the minutes honestly. Booking a
window entirely in the past is allowed, consistent with backfill
elsewhere.

Detention joins the normal billing run as `detention` invoice
lines (quantity = minutes, unit price = the stored rate), claimed
exactly once per appointment the same way tempering jobs are: a
void invoice releases the charge for rebilling, and `dock release`
cleans up the stale link explicitly. Who pays is resolved in a
fixed order: an operator assignment (`dock bill-assign`) wins,
then the customer behind the appointment's receipt/order
reference, and otherwise the charge stays unassigned — visible and
aging in `dock unbilled`, never silently billed to anyone until
assigned. Reassigning the payer is refused while a live invoice
holds the charge, and period membership follows the departure
date.

### `yard` — yard spots, vehicles, and reefer checks

The yard is where trailers and containers wait between dock
appointments. Spots and vehicles are registries; a stay parks one
vehicle on one spot from check-in to check-out, with every move
kept in an append-only ledger. Reefer equipment carries a setpoint
and tolerance in exact milli-degrees, and temperature checks
snapshot both, so a later setpoint change never rewrites history.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `yard spot add CODE` | Register a yard spot | `--name`, `--site` site code, `--kind` (`trailer`/`container`/`reefer_plug`), `--note` | `frostline yard spot add Y-01 --kind reefer_plug --site NORTH` |
| `yard spot list` | Spots | `--status` (`active`/`maintenance`/`retired`), `--kind`, `--search`, `--limit` | `frostline yard spot list --kind reefer_plug` |
| `yard spot show CODE` | One spot | — | `frostline yard spot show Y-01` |
| `yard spot status CODE STATUS` | Set `active`/`maintenance`/`retired` | — | `frostline yard spot status Y-01 maintenance` |
| `yard vehicle add PLATE` | Register a trailer or container | `--kind` (`trailer`/`container`/`reefer_trailer`/`reefer_container`), `--carrier` carrier code, `--setpoint` °C (reefers), `--tolerance` °C (default 2), `--note` | `frostline yard vehicle add TRL-441 --kind reefer_trailer --carrier COLDHAUL --setpoint -18.5` |
| `yard vehicle list` | Vehicles | `--status`, `--kind`, `--carrier`, `--parked`, `--search`, `--limit` | `frostline yard vehicle list --parked` |
| `yard vehicle show PLATE` | One vehicle | — | `frostline yard vehicle show TRL-441` |
| `yard vehicle status PLATE STATUS` | Set `active`/`maintenance`/`retired` | — | `frostline yard vehicle status TRL-441 maintenance` |
| `yard vehicle setpoint PLATE SETPOINT` | Change a reefer setpoint (°C) | `--tolerance` °C | `frostline yard vehicle setpoint TRL-441 -20` |
| `yard check-in PLATE SPOT` | Park a vehicle on a spot | `--at` (default now), `--appointment` dock appointment number, `--note` | `frostline yard check-in TRL-441 Y-01 --appointment APT-2026-0001` |
| `yard move PLATE SPOT` | Move a parked vehicle to another spot | `--at`, `--note` | `frostline yard move TRL-441 Y-02` |
| `yard check-out PLATE` | Check a vehicle out of the yard | `--at`, `--note` | `frostline yard check-out TRL-441` |
| `yard link PLATE [APPOINTMENT]` | Link a parked stay to a dock appointment | `--unlink` clears the link | `frostline yard link TRL-441 APT-2026-0001` |
| `yard temp-check PLATE TEMP` | Record a reefer temperature check (°C) | `--at`, `--note` | `frostline yard temp-check TRL-441 -17.9` |
| `yard stays` | Yard stays | `--status` (`parked`/`departed`), `--plate`, `--limit` | `frostline yard stays --status parked` |
| `yard report occupancy` | Spot and reefer-plug occupancy | — | `frostline yard report occupancy` |
| `yard report dwell` | Parked ageing and completed-stay dwell | `--since`, `--until`, `--as-of` timestamps | `frostline yard report dwell` |
| `yard report reefer` | Reefer checks, excursions, stale checks | `--since`, `--until`, `--as-of`, `--stale-minutes` (default 240) | `frostline yard report reefer` |

Guards: one parked vehicle per spot and one spot per vehicle,
enforced inside the write transaction and by partial unique
indexes. Reefer-plug spots accept only reefer equipment (plugs
are the scarce resource); trailer and container spots accept
matching equipment including reefer variants, and a reefer parked
on a plain spot is reported unplugged rather than assumed cold.
A setpoint is required for reefer kinds and forbidden for dry
kinds. Maintenance or retiring a spot or vehicle is refused
while it is occupied or parked, `retired` is terminal, and a
vehicle in maintenance cannot check in. A stay may link to a
dock appointment that exists and has not completed, no-showed, or
cancelled; when the vehicle names a carrier it must agree with
the appointment's. Event stamps accept backfill but never the
future, and a stay's clock only moves forward. A temperature
check needs a parked reefer; deviation is signed, an excursion is
`|deviation| > tolerance` (exactly at tolerance passes, too cold
counts), and the setpoint and tolerance are snapshotted per
check. Occupancy reports plug use in exact basis points and
counts reefers parked unplugged; the reefer report flags parked
reefers whose latest check is stale.

### `scheduling` — rota patterns, roster, swaps, and time off

Patterns are immutable cycles of work and rest days; workers are
assigned to a pattern from an anchor date (day 0 of the cycle, so
workers on one pattern can be out of phase), and roster
generation expands the pattern into explicit entries. Swaps
(`SWP-YYYY-NNNN`) exchange two entries after approval re-judges
both sides; leave (`LVE-YYYY-NNNN`) debits a signed balance
ledger in whole minutes. Scheduling never writes `labour`
shifts — the roster is the plan, shifts are what was worked.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `scheduling pattern create CODE NAME` | Create a rota pattern | `--day`* (repeatable: `rest` or `work:HH:MM:DURATION[:BREAK[:ROLE]]`), `--note` | `frostline scheduling pattern create DAYS4 "4 on 4 off" --day work:06:00:480:30:picker --day rest` |
| `scheduling pattern list` | List patterns | `--status` (`active`/`retired`), `--limit` | `frostline scheduling pattern list` |
| `scheduling pattern show CODE` | One pattern and its cycle days | — | `frostline scheduling pattern show DAYS4` |
| `scheduling pattern retire CODE` | Retire a pattern (terminal) | — | `frostline scheduling pattern retire DAYS4` |
| `scheduling assign create WORKER PATTERN` | Assign a worker to a pattern | `--from`* (anchor date), `--to`, `--note` | `frostline scheduling assign create W-101 DAYS4 --from 2026-12-28` |
| `scheduling assign list` | List assignments | `--worker`, `--status` (`active`/`ended`), `--limit` | `frostline scheduling assign list --worker W-101` |
| `scheduling assign end ASSIGNMENT_ID` | End an assignment (published entries stand) | `--reason` | `frostline scheduling assign end 3 --reason "Moved to nights"` |
| `scheduling roster generate ASSIGNMENT_ID` | Expand a pattern into roster entries | `--from`*, `--to`* (dates) | `frostline scheduling roster generate 3 --from 2026-12-28 --to 2027-01-31` |
| `scheduling roster add WORKER` | Add one ad-hoc entry | `--date`*, `--start`* (`HH:MM` UTC), `--duration`* (minutes), `--break-minutes`, `--role`, `--note` | `frostline scheduling roster add W-101 --date 2026-12-29 --start 06:00 --duration 480 --role picker` |
| `scheduling roster list` | List roster entries | `--worker`, `--status` (`scheduled`/`leave`/`cancelled`), `--since`, `--until`, `--limit` | `frostline scheduling roster list --since 2026-12-28 --until 2027-01-03` |
| `scheduling roster show ENTRY_ID` | One roster entry | — | `frostline scheduling roster show 42` |
| `scheduling roster cancel ENTRY_ID` | Cancel one entry | `--reason` | `frostline scheduling roster cancel 42 --reason "Chamber closed"` |
| `scheduling swap request ENTRY_ID OTHER_ENTRY_ID` | Request a swap of two entries | `--reason` | `frostline scheduling swap request 42 57` |
| `scheduling swap list` | List swap requests | `--status` (`pending`/`approved`/`rejected`/`cancelled`), `--limit` | `frostline scheduling swap list --status pending` |
| `scheduling swap show NUMBER` | One swap request | — | `frostline scheduling swap show SWP-2026-0001` |
| `scheduling swap approve NUMBER` | Approve: workers exchange entries | `--by`, `--reason` | `frostline scheduling swap approve SWP-2026-0001 --by lead` |
| `scheduling swap reject NUMBER` | Reject a swap | `--by`, `--reason` | `frostline scheduling swap reject SWP-2026-0001 --by lead` |
| `scheduling swap cancel NUMBER` | Withdraw a pending swap | `--reason` | `frostline scheduling swap cancel SWP-2026-0001` |
| `scheduling leave request WORKER` | Request time off | `--kind` (`annual`/`sick`/`unpaid`/`other`), `--from`*, `--to`*, `--minutes`*, `--reason` | `frostline scheduling leave request W-101 --from 2027-01-11 --to 2027-01-15 --minutes 2400` |
| `scheduling leave list` | List leave requests | `--worker`, `--status`, `--kind`, `--limit` | `frostline scheduling leave list --status pending` |
| `scheduling leave show NUMBER` | One leave request, with roster conflicts | — | `frostline scheduling leave show LVE-2026-0001` |
| `scheduling leave approve NUMBER` | Approve: debit balance, mark entries as leave | `--by`, `--reason` | `frostline scheduling leave approve LVE-2026-0001 --by lead` |
| `scheduling leave reject NUMBER` | Reject leave | `--by`, `--reason` | `frostline scheduling leave reject LVE-2026-0001 --by lead` |
| `scheduling leave cancel NUMBER` | Cancel pending or approved leave (reverses the debit) | `--reason` | `frostline scheduling leave cancel LVE-2026-0001` |
| `scheduling leave balance WORKER` | One worker's balance | `--kind` | `frostline scheduling leave balance W-101` |
| `scheduling leave balances` | List balances | `--kind`, `--limit` | `frostline scheduling leave balances` |
| `scheduling leave adjust WORKER` | Adjust a balance by signed minutes | `--kind`, `--minutes`*, `--note` | `frostline scheduling leave adjust W-101 --minutes 480 --note "Carry-over"` |
| `scheduling leave policy WORKER` | Set an accrual policy | `--kind`, `--minutes-per-month`, `--cap-minutes` (0 = uncapped), `--enforce`/`--no-enforce`, `--inactive` | `frostline scheduling leave policy W-101 --minutes-per-month 840 --cap-minutes 10080 --enforce` |
| `scheduling leave accrue` | Run one month's accrual (idempotent) | `--period` (`YYYY-MM`) | `frostline scheduling leave accrue --period 2026-12` |
| `scheduling coverage set` | Set a required headcount (set-replaces) | `--weekday`* (name), `--start`* (`HH:MM` UTC), `--required`*, `--role` (empty = any), `--inactive` | `frostline scheduling coverage set --weekday monday --start 06:00 --required 4 --role picker` |
| `scheduling coverage list` | List coverage requirements | `--status` (`active`/`inactive`), `--limit` | `frostline scheduling coverage list` |
| `scheduling coverage report` | Coverage against requirements | `--from`*, `--to`*, `--only-shortfalls` | `frostline scheduling coverage report --from 2026-12-28 --to 2027-01-03 --only-shortfalls` |
| `scheduling coverage conflicts` | Pending requests clashing with the roster | — | `frostline scheduling coverage conflicts` |

Generation is idempotent per assignment and date: rest days and
already-generated dates are skipped and counted, overlaps are
skipped and named as conflicts rather than failing the range,
and days under approved leave are created as `leave` entries
linked to the request. Night shifts end the next day; the work
date is the start date. Ad-hoc entries refuse clashes and leave
outright. Swap approval re-judges in the write transaction —
both entries still scheduled, both workers active, no overlap
created, neither landing in their own approved leave. Leave
minutes are operator-stated, not derived from roster entries;
approval refuses overlapping approved leave and, where the
policy enforces it (annual by default), an insufficient
balance. Balances are a signed ledger (accrual, usage,
adjustment, reversal), never a stored total; accrual is
idempotent per worker, kind, and period, with cap truncation
reported. Coverage counts only `scheduled` entries matching
date, exact start minute, and role — leave and cancelled
entries never count, so holes show as shortfall.

## Picking, recall, and spoilage claims

### `waves` — picking waves over FEFO allocation

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `waves create` | Open a planned picking wave | `--zone`, `--chamber`, `--note` | `frostline waves create --zone freezer` |
| `waves list` | List picking waves | `--status`, `--limit` | `frostline waves list --status released` |
| `waves show NUMBER` | Show one wave and its orders | | `frostline waves show WAVE-2026-0001` |
| `waves add NUMBER ORDER` | Add a draft or confirmed order | | `frostline waves add WAVE-2026-0001 ORD-2026-0102` |
| `waves remove NUMBER ORDER` | Remove an order from a wave | `--reason` | `frostline waves remove WAVE-2026-0001 ORD-2026-0102` |
| `waves release NUMBER` | Reserve every member order | `--planned-minutes`, `--override-credit` | `frostline waves release WAVE-2026-0001` |
| `waves pick-list NUMBER` | Merged pick list in walk order | | `frostline waves pick-list WAVE-2026-0001` |
| `waves pick NUMBER ALLOCATION_ID` | Pick one reserved allocation | `--qty` (partial) | `frostline waves pick WAVE-2026-0001 57` |
| `waves short-pick NUMBER ALLOCATION_ID` | Record a short pick | `--picked-qty`, `--reason` (both required) | `frostline waves short-pick WAVE-2026-0001 57 --picked-qty 38 --reason "two cases crushed"` |
| `waves complete NUMBER` | Complete a finished wave | | `frostline waves complete WAVE-2026-0001` |
| `waves cancel NUMBER` | Cancel a wave, orders untouched | `--reason` | `frostline waves cancel WAVE-2026-0001` |
| `waves report progress` | Open waves with unit progress | | `frostline waves report progress` |
| `waves report locations [NUMBER]` | Picks per location, one wave or all open | | `frostline waves report locations` |
| `waves report aging` | Orders waiting in open waves by age | `--as-of` | `frostline waves report aging` |

A wave owns no stock: it groups orders and delegates to the same
FEFO confirmation, reservation, and pick logic as plain orders.
Release confirms each draft member in its own transaction —
all-or-nothing per order — so one short order is recorded failed
with its reason and stays draft while the rest reserve; releasing
again retries the failed members. An order sits in at most one
open wave. The pick list merges every member's reserved
allocations into location stops in walk order (chamber, aisle,
rack, level, position), so a picker visits each slot once.
Removing a member or cancelling a wave never touches orders or
reservations, and either is refused once units are picked. On
release, when labour tables exist, one open pick task is raised
for the walk. Zone and chamber are planning tags; allocation stays
FEFO warehouse-wide, exactly as plain confirmation.

### `recall` — lot recall containment and recovery

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `recall open CUSTOMER SKU` | Open a recall over a product scope | `--reason` (required), `--severity`, `--lot` (repeatable), `--expiry-from/to`, `--received-from/to`, `--note` | `frostline recall open ACME PEAS-1KG --reason "supplier notice" --lot LOT-2601` |
| `recall list` | List recalls | `--status`, `--customer`, `--limit` | `frostline recall list --status open` |
| `recall show NUMBER` | Show one recall with lots and exposures | | `frostline recall show REC-2026-0001` |
| `recall contain NUMBER` | Quarantine every affected lot | | `frostline recall contain REC-2026-0001` |
| `recall notify NUMBER` | Mark customer exposures as notified | `--customer` (default all) | `frostline recall notify REC-2026-0001` |
| `recall recover NUMBER CUSTOMER ORDER LOT KIND QTY` | Record recovered shipped units | `--reference`, `--reason` | `frostline recall recover REC-2026-0001 ACME ORD-2026-0090 LOT-2601 returned 40 --reference RMA-2026-0007` |
| `recall close NUMBER` | Close a contained, accounted recall | `--write-off-reason` | `frostline recall close REC-2026-0001` |
| `recall cancel NUMBER` | Cancel an untouched open recall | `--reason` (required) | `frostline recall cancel REC-2026-0001 --reason "wrong SKU"` |
| `recall report [NUMBER]` | Summary, exposure, notifications, or aging | `--exposure`, `--notifications`, `--unnotified`, `--aging`, `--as-of`, `--customer`, `--status` | `frostline recall report REC-2026-0001 --exposure` |

Opening snapshots the scope: affected lots with units on hand and
shipped, and per-customer exposure from shipped allocations.
Later receipts or shipments never rewrite the snapshot. Contain
quarantines every affected lot through the guarded lot-status
transition, so FEFO stops allocating them; a partly reserved lot
reports blocked with its reason and the recall stays open until a
re-run succeeds. Recovery kinds are `returned` (an RMA number is
required and checked), `destroyed`, and `written_off` (both need a
reason); recovered units never exceed the outstanding exposure.
Close requires containment and every shipped unit accounted, or a
write-off reason covering the remainder in the same transaction.
Lots stay quarantined after closure — releasing them is a separate
quality decision.

### `claims` — spoilage insurance policies and claims

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `claims policy add CODE INSURER KIND` | Register a spoilage policy | `--deductible`, `--limit` (required), `--valid-from/to` (required), `--note` | `frostline claims policy add POL-26 "North Mutual" excursion --deductible 500.00 --limit 250000.00 --valid-from 2026-01-01 --valid-to 2026-12-31` |
| `claims policy list` | List insurance policies | `--status`, `--limit` | `frostline claims policy list` |
| `claims policy show CODE` | Show an insurance policy | | `frostline claims policy show POL-26` |
| `claims policy update CODE` | Amend insurer, deductible, or limit | `--insurer`, `--deductible`, `--limit`, `--note` | `frostline claims policy update POL-26 --limit 300000.00` |
| `claims policy cancel CODE` | Cancel a policy for new claims | | `frostline claims policy cancel POL-26` |
| `claims claim create POLICY CAUSE START END` | Open a draft claim for one incident | `--description` | `frostline claims claim create POL-26 excursion 2026-12-20T02:00:00Z 2026-12-20T09:30:00Z` |
| `claims claim list` | List claims, newest incident first | `--status`, `--cause`, `--policy`, `--since`, `--until`, `--limit` | `frostline claims claim list --status submitted` |
| `claims claim show NUMBER` | Show a claim with lines and evidence | | `frostline claims claim show CLM-2026-0001` |
| `claims claim submit NUMBER` | Submit a draft claim to the insurer | | `frostline claims claim submit CLM-2026-0001` |
| `claims claim review NUMBER` | Mark a submitted claim under review | | `frostline claims claim review CLM-2026-0001` |
| `claims claim approve NUMBER` | Approve in full or in part | `--amount`, `--note` | `frostline claims claim approve CLM-2026-0001 --amount 4200.00` |
| `claims claim deny NUMBER` | Deny a claim, freeing its damage events | `--reason` (required) | `frostline claims claim deny CLM-2026-0001 --reason "below deductible"` |
| `claims claim payout NUMBER AMOUNT` | Record insurer money received | `--date`, `--reference` | `frostline claims claim payout CLM-2026-0001 4200.00 --reference WIRE-881` |
| `claims claim close NUMBER` | Close a fully paid claim | | `frostline claims claim close CLM-2026-0001` |
| `claims line add NUMBER` | Declare spoiled units at an exact unit value | `--qty`, `--unit-value` (required), `--damage-event`, `--lot`, `--note` | `frostline claims line add CLM-2026-0001 --qty 120 --unit-value 18.50 --damage-event 44` |
| `claims line remove NUMBER LINE_ID` | Drop a line from a draft claim | | `frostline claims line remove CLM-2026-0001 3` |
| `claims evidence add NUMBER KIND REFERENCE` | Cite evidence on a claim | `--note` | `frostline claims evidence add CLM-2026-0001 excursion 17` |
| `claims report status` | Claims and money by lifecycle status | | `frostline claims report status` |
| `claims report cause` | Claims and money by spoilage cause | | `frostline claims report cause` |
| `claims report recovery` | Portfolio claimed/approved/paid summary | | `frostline claims report recovery` |
| `claims report utilization` | Aggregate limit consumption per policy | | `frostline claims report utilization` |

Coverage kinds are `excursion`, `equipment`, `power`, and `other`;
a claim's cause must match its policy and its incident window must
fall inside the policy validity. The deductible is snapshotted at
filing. Net claimed is `max(0, min(claimed, limit) − deductible)`
in exact cents, approvals held by other claims count against the
aggregate limit, and a claim netting to zero cannot be approved —
deny it. A damage event on any non-denied claim is refused on
another claim, so the same loss cannot be recovered twice; denial
frees the event. Lines are draft-only and capped at the linked
damage event's recorded units. Payouts accumulate in parts, never
past the approved amount; `paid` means fully settled, and the
recovery rate is reported in floored basis points.

## Sites and transfers

A database can hold several physical cold stores. Chambers belong
to at most one site; unassigned chambers keep working and appear in
an `(unassigned)` bucket in site reports. Stock moves between sites
as transfers with explicit in-transit accounting.

### `site` — physical cold stores

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `site add CODE` | Register a site | `--name`*, `--timezone` (IANA name, label only), `--city`, `--country` | `frostline site add EAST --name "East depot" --timezone Africa/Cairo --city "Port Said"` |
| `site list` | List sites | `--status` (`active`/`inactive`/`closed`), `--search`, `--limit`, `--offset` | `frostline site list --status active` |
| `site show CODE` | One site with chamber count | — | `frostline site show EAST` |
| `site update CODE` | Edit name, timezone, city, country | `--name`, `--timezone`, `--city`, `--country` | `frostline site update EAST --city Ismailia` |
| `site status CODE STATUS` | Activate, deactivate, or close (closed is terminal) | positional status | `frostline site status EAST inactive` |
| `site assign CHAMBER` | Assign a chamber to a site, or unassign it | `--site`, `--clear` | `frostline site assign FZ-01 --site EAST` |
| `site summary CODE` | Occupancy, open/critical excursions, open and in-transit transfers | — | `frostline site summary EAST` |
| `site occupancy` | Capacity use per site, incl. the unassigned bucket | `--site` | `frostline site occupancy` |
| `site stock CODE` | On-hand stock positions at a site | `--customer`, `--limit` | `frostline site stock EAST --customer ACME` |

Closing a site is refused while it still has active chambers or
open transfers. Inactive sites block new transfers and dispatch,
but goods already on the road may still arrive; arrival into a
closed site is refused. Timestamps stay UTC everywhere — the
timezone is a display label, never a conversion.

### `transfer` — inter-site transfers

Lifecycle: `draft` → `dispatched` → `partially_received` →
`received`, or `cancelled` from draft. Drafts reserve nothing;
dispatch re-checks every guard and refuses the loser of a race.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `transfer create` | Create a draft transfer | `--from`*, `--to`*, `--line CUSTOMER:SKU:LOT:FROM:TO:QTY`* (repeatable; duplicates merge), `--reference` (default `TRF-YYYY-NNNN`), `--carrier`, `--note` | `frostline transfer create --from EAST --to WEST --line ACME:PEAS-1KG:LOT-2601:A-01-1:B-02-1:40` |
| `transfer list` | List transfers | `--status` (`draft`/`dispatched`/`partially_received`/`received`/`cancelled`), `--from`, `--to`, `--limit`, `--offset` | `frostline transfer list --status dispatched` |
| `transfer show REFERENCE` | One transfer with lines and totals | — | `frostline transfer show TRF-2026-0001` |
| `transfer dispatch REFERENCE` | Send a draft; stock leaves the source locations | — | `frostline transfer dispatch TRF-2026-0001` |
| `transfer cancel REFERENCE` | Cancel a draft (only state that can cancel) | — | `frostline transfer cancel TRF-2026-0002` |
| `transfer arrive REFERENCE` | Record an arrival, possibly partial | `--line LINE_ID:RECEIVED:DAMAGED[:QUARANTINE]` (repeatable), `--close` (book what is still in transit as short), `--damage-reason` | `frostline transfer arrive TRF-2026-0001 --line 1:38:2:Q-09` |
| `transfer in-transit` | Units on the road, per line | `--site` (only transfers touching it) | `frostline transfer in-transit --site WEST` |

Guards at create, dispatch, and arrival (state changes in between):
both sites active to create/dispatch; source and destination
locations must belong to the named sites through their chambers;
only available, unexpired lots move, and reserved units never do;
quarantine and dock stock cannot be a source; destination
temperature compatibility and capacity are checked cumulatively
across lines. Dispatch writes a signed `move` movement out of the
source; arrival writes units into the destination and damaged units
into the named quarantine location (with a damage event), or
disposes of them when no quarantine location is named. Short and
disposed units never re-enter stock but stay on the line and in
the audit log, so `movement verify` reconciles at every step. A
lot that expired or was condemned in transit is refused as ordinary
arrival stock.

## Quality

HACCP-style quality management: checklist templates, scheduled
inspections, nonconformance records (NCRs), and corrective actions
that must be verified by someone other than the person who did the
work.

### `quality checklist` — checklist templates

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `quality checklist create CODE NAME` | Create a template | `--description` | `frostline quality checklist create DAILY-PROBE "Daily probe checks"` |
| `quality checklist add-item CODE` | Append an item | `--prompt`*, `--type` (`boolean`/`numeric`), `--min`, `--max`, `--unit`, `--severity`* site-defined (`minor`/`major`/`critical`; no default), `--optional` (may be marked `na`) | `frostline quality checklist add-item DAILY-PROBE --prompt "Freezer air temperature" --type numeric --min -25 --max -18 --unit C --severity critical` |
| `quality checklist show CODE` | Template with its items | — | `frostline quality checklist show DAILY-PROBE` |
| `quality checklist list` | List templates | `--status` (`active`/`retired`), `--limit`, `--offset` | `frostline quality checklist list --status active` |
| `quality checklist retire CODE` | Retire a template | — | `frostline quality checklist retire DAILY-PROBE` |

Numeric items carry an optional min/max band and unit; measured
values are stored as exact integer milli-units (`-18.5` C, `250`
ppm), and pass/fail is derived from the measurement — an outcome
that contradicts the measured value is rejected rather than stored.
Items cannot be appended while an inspection using the checklist
is scheduled or in progress, so evidence requirements never change
retroactively.

### `quality inspection` — scheduled inspections

Lifecycle: `scheduled` → `in_progress` → `completed` or
`cancelled`. Recording the first result starts the inspection.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `quality inspection schedule CHECKLIST` | Schedule on a chamber or a named area (not both) | `--date`* (`YYYY-MM-DD`), `--chamber`, `--area`, `--assigned`, `--every-days` + `--occurrences` (recurring, capped at 52) | `frostline quality inspection schedule DAILY-PROBE --date 2026-12-27 --chamber FZ-01 --assigned sam --every-days 1 --occurrences 7` |
| `quality inspection list` | List inspections | `--status` (`scheduled`/`in_progress`/`completed`/`cancelled`), `--checklist`, `--chamber`, `--overdue-as-of`, `--limit`, `--offset` | `frostline quality inspection list --status scheduled` |
| `quality inspection due` | Due soon or overdue | `--within-days`, `--as-of` | `frostline quality inspection due --within-days 7` |
| `quality inspection show ID` | Inspection with recorded results | — | `frostline quality inspection show 12` |
| `quality inspection start ID` | Mark started | — | `frostline quality inspection start 12` |
| `quality inspection record ID` | Record one item outcome (correctable before completion, audited) | `--item`* (position), `--outcome` (`pass`/`fail`/`na`), `--measured`, `--observed`, `--lot`, `--excursion`, `--note` | `frostline quality inspection record 12 --item 1 --measured -19.5` |
| `quality inspection complete ID` | Complete; raises one NCR per failed item | `--note` | `frostline quality inspection complete 12` |
| `quality inspection cancel ID` | Cancel without completing | `--note` | `frostline quality inspection cancel 13 --note "Chamber decommissioned"` |

Completion refuses while required items are unrecorded; `na` is
refused on required items, and a numeric pass/fail requires the
measured value. Failed items raise NCRs (`NCR-YYYY-NNNN`) at the
item's severity, linked to the lot or excursion recorded with the
result. Decommissioned chambers cannot be inspected.

### `quality ncr` — nonconformance records

Lifecycle: `open` → `contained` → `closed`, or `void` before any
corrective action exists.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `quality ncr raise` | Raise one by hand, optionally linked | `--title`*, `--severity`* site-defined (`minor`/`major`/`critical`; no default), `--description`, `--chamber`, `--lot`, `--excursion` (chamber inferred from the excursion) | `frostline quality ncr raise --title "Door seal torn" --severity major --chamber FZ-01` |
| `quality ncr list` | List NCRs | `--status` (`open`/`contained`/`closed`/`void`), `--severity`, `--chamber`, `--limit`, `--offset` | `frostline quality ncr list --status open --severity critical` |
| `quality ncr show ID` | One NCR with its corrective actions | — | `frostline quality ncr show 4` |
| `quality ncr contain ID` | Record immediate containment | `--note`* | `frostline quality ncr contain 4 --note "Stock moved to FZ-02"` |
| `quality ncr close ID` | Close once no action is still open | `--note`* | `frostline quality ncr close 4 --note "Verified on re-inspection"` |
| `quality ncr void ID` | Void one raised in error (no actions yet) | `--reason`* | `frostline quality ncr void 5 --reason "Duplicate of NCR 4"` |

### `quality action` — corrective actions

Lifecycle: `open` → `in_progress` → `awaiting_verification` →
`closed` (verified) or back to `in_progress` (rejected);
`cancelled` from open states.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `quality action add NCR_ID` | Assign a corrective action | `--title`*, `--owner`*, `--due`* (`YYYY-MM-DD`) | `frostline quality action add 4 --title "Replace door seal" --owner lee --due 2026-12-30` |
| `quality action list` | List actions | `--status` (`open`/`in_progress`/`awaiting_verification`/`closed`/`cancelled`), `--owner`, `--overdue-as-of`, `--limit`, `--offset` | `frostline quality action list --owner lee` |
| `quality action start ID` | Start work | — | `frostline quality action start 7` |
| `quality action complete ID` | Mark work done, awaiting verification | `--note`* | `frostline quality action complete 7 --note "Seal replaced, photos filed"` |
| `quality action verify ID` | Verify and close (verifier must differ from completer) | `--note`* | `frostline quality action verify 7 --note "Core temps stable for 24h"` |
| `quality action reject ID` | Verification failed; back to in progress | `--note`* | `frostline quality action reject 7 --note "Frost line still forming"` |
| `quality action cancel ID` | Cancel an action | `--reason`* | `frostline quality action cancel 8 --reason "Superseded by action 9"` |

Self-verification is refused, with identity compared
case-insensitively and ignoring extra whitespace — use real actor
names (`--actor`) when completing and verifying, since the default
`operator` completing and verifying is the same person as far as
the guard can tell.

### `quality summary` — quality overview

```
frostline quality summary [--as-of YYYY-MM-DD]
```

Open NCRs by severity and age bucket (0–7, 8–30, over 30 days),
overdue inspections and actions, pass rate per checklist, and item
outcome counts.

## Maintenance

Plant maintenance: an equipment registry, preventive plans, work
orders, a downtime log, and sensor calibration tracking.

### `maintenance equipment` — equipment registry

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance equipment add CODE NAME` | Register equipment | `--kind`* (`compressor`/`evaporator`/`door`/`forklift`/`generator`/`sensor`/`other`), `--chamber`, `--site`, `--manufacturer`, `--model`, `--serial`, `--installed-on`, `--warranty-until`, `--note` | `frostline maintenance equipment add COMP-1 "Main compressor" --kind compressor --chamber FZ-01 --warranty-until 2028-06-30` |
| `maintenance equipment list` | List equipment | `--kind`, `--status` (`active`/`maintenance`/`out_of_service`/`retired`), `--chamber`, `--site`, `--limit` | `frostline maintenance equipment list --status out_of_service` |
| `maintenance equipment show CODE` | One item: links, open work, next plan due, warranty flag | — | `frostline maintenance equipment show COMP-1` |
| `maintenance equipment status CODE STATUS` | Change status (retired is terminal) | positional status | `frostline maintenance equipment status COMP-1 maintenance` |

Linking to a decommissioned chamber or a closed site is refused.
Retiring is refused while work orders are open or plans are active.

### `maintenance plan` — preventive maintenance plans

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance plan add CODE EQUIPMENT TITLE` | Create a plan | `--interval-days`*, `--checklist` (text), `--first-due`, `--last-done` | `frostline maintenance plan add COMP-1-SVC COMP-1 "Quarterly service" --interval-days 90` |
| `maintenance plan list` | List plans with next due dates | `--equipment`, `--status` (`active`/`paused`/`retired`), `--as-of`, `--limit` | `frostline maintenance plan list --equipment COMP-1` |
| `maintenance plan show CODE` | One plan | `--as-of` | `frostline maintenance plan show COMP-1-SVC` |
| `maintenance plan due` | Plans due soon or overdue, soonest first | `--within-days`, `--as-of` | `frostline maintenance plan due --within-days 14` |
| `maintenance plan status CODE STATUS` | Pause, resume, or retire | positional status (`active`/`paused`/`retired`) | `frostline maintenance plan status COMP-1-SVC paused` |
| `maintenance plan complete CODE` | Record done; next due rolls from the done date | `--done-on` | `frostline maintenance plan complete COMP-1-SVC --done-on 2026-12-26` |

Next due comes from `--first-due`, else last-done (or today) plus
the interval. Completion rolls forward from the actual done date,
so finishing late does not leave the plan permanently overdue;
future completion dates are refused. Paused and retired plans
never appear in the due list. A completion must be strictly after
the recorded last-done date: completing the same plan twice on the
same day (for example a second work order with `--complete-plan`)
is refused rather than rolling the due date forward twice —
complete that work order without the flag.

### `maintenance work` — work orders

Lifecycle: `open` → `in_progress` → `done`, or `cancelled`.
Numbers are `WO-YYYY-NNNN`.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance work create TITLE` | Raise a work order | `--equipment`, `--plan` (pins the equipment), `--chamber`, `--description`, `--priority` (`low`/`normal`/`high`/`urgent`), `--assignee`, `--scheduled-for` | `frostline maintenance work create "Replace door seal" --equipment DOOR-3 --priority high --assignee lee` |
| `maintenance work list` | List, priority-ordered with age | `--status` (`open`/`in_progress`/`done`/`cancelled`), `--equipment`, `--open`, `--as-of`, `--limit` | `frostline maintenance work list --open` |
| `maintenance work show NUMBER` | One work order | `--as-of` | `frostline maintenance work show WO-2026-0001` |
| `maintenance work start NUMBER` | Start work | `--assignee` | `frostline maintenance work start WO-2026-0001 --assignee lee` |
| `maintenance work complete NUMBER` | Complete with cost and downtime | `--cost-cents`, `--downtime-minutes`, `--note`, `--completed-at`, `--complete-plan` (also complete the linked plan, same date, same transaction) | `frostline maintenance work complete WO-2026-0001 --cost-cents 45000 --downtime-minutes 90` |
| `maintenance work cancel NUMBER` | Cancel | `--reason` | `frostline maintenance work cancel WO-2026-0002 --reason "Duplicate"` |

A plan-linked work order inherits the plan's equipment (naming a
different one is refused) and the equipment's chamber when no
chamber is given. Cost is exact integer cents.

### `maintenance downtime` — downtime log

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance downtime log` | Log an outage (open-ended unless `--ended-at`) | `--reason`*, `--equipment`, `--chamber`, `--work-order`, `--started-at`, `--ended-at` | `frostline maintenance downtime log --equipment COMP-1 --reason "Compressor trip"` |
| `maintenance downtime end ID` | Close an open outage | `--ended-at` | `frostline maintenance downtime end 3` |
| `maintenance downtime list` | List outages with derived minutes | `--chamber`, `--equipment`, `--open`, `--limit` | `frostline maintenance downtime list --open` |

Chamber is inherited from the equipment when omitted; a linked
work order must belong to the same equipment. Future start times
are refused.

### `maintenance calibration` — sensor calibration

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance calibration due` | Sensors due or overdue, incl. never calibrated, with certificate counts | `--within-days`, `--as-of` | `frostline maintenance calibration due --within-days 30` |
| `maintenance calibration record SENSOR` | Record a calibration with certificate history | `--calibrated-at`, `--due-at` or `--interval-days`* (manufacturer / HACCP plan; no default), `--certificate`, `--note` | `frostline maintenance calibration record FZ-01-S1 --certificate CERT-2026-118 --interval-days 180` |

Recording goes through the same guards as `sensor calibrate`
(retired sensors refused) and writes a certificate history row in
the same transaction.

### `maintenance report` — plant reports

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `maintenance report summary` | Equipment by status, overdue/due-soon plans, open work by priority and age, calibration overdue/due-soon, open downtime | `--as-of`, `--within-days` | `frostline maintenance report summary` |
| `maintenance report downtime` | Downtime minutes and incidents by chamber | `--since`, `--until` | `frostline maintenance report downtime --since 2026-12-01` |
| `maintenance report cost` | Completed work-order cost by equipment | `--since`, `--until` | `frostline maintenance report cost --since 2026-01-01` |

### `mapping` — temperature mapping studies and calibration

A mapping study proves a chamber holds its band everywhere, not
just at the fixed sensors: loggers are placed around the room,
their readings imported as evidence, and the study passes only if
every placement's mean sits inside the chamber band and the spread
between placement means is within tolerance. Studies are numbered
`MAP-YYYY-NNNN`. The same group runs the sensor calibration
programme: plans, certificates, overdue and drift reports.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `mapping study create CHAMBER` | Open a draft study | `--from`*, `--to`* (UTC ISO window), `--protocol`, `--tolerance` (max placement-mean spread, °C), `--min-readings`, `--note` | `frostline mapping study create FZ-01 --from 2026-12-01T00:00:00Z --to 2026-12-08T00:00:00Z --tolerance 2.0` |
| `mapping study list` | List studies | `--chamber`, `--status` (`draft`/`running`/`completed`/`cancelled`), `--limit` | `frostline mapping study list --status running` |
| `mapping study show NUMBER` | One study | — | `frostline mapping study show MAP-2026-0001` |
| `mapping study start NUMBER` | Start a draft study (needs ≥1 placement) | — | `frostline mapping study start MAP-2026-0001` |
| `mapping study complete NUMBER` | Complete and stamp the pass/fail verdict | — | `frostline mapping study complete MAP-2026-0001` |
| `mapping study cancel NUMBER` | Cancel a draft or running study | — | `frostline mapping study cancel MAP-2026-0002` |
| `mapping placement add NUMBER LABEL` | Place a logger in a study | `--sensor` (registered sensor), `--logger` (temporary logger code), `--zone`, `--level`, `--height-mm`, `--note` | `frostline mapping placement add MAP-2026-0001 DOOR-TOP --logger LOG-7 --zone door --level top` |
| `mapping placement list NUMBER` | Placements in a study | — | `frostline mapping placement list MAP-2026-0001` |
| `mapping readings import NUMBER FILE` | Import readings from CSV (`label,recorded_at,temp`) | — | `frostline mapping readings import MAP-2026-0001 loggers.csv` |
| `mapping readings add NUMBER LABEL TEMP` | Record one manual reading (°C) | `--at`* (UTC ISO) | `frostline mapping readings add MAP-2026-0001 DOOR-TOP -19.2 --at 2026-12-03T06:00:00Z` |
| `mapping analysis NUMBER` | Uniformity analysis: per-placement mean/min/max, hot/cold spots, spread | — | `frostline mapping analysis MAP-2026-0001` |
| `mapping calibration plan SENSOR` | Set a sensor's calibration plan | `--interval-days`*, `--tolerance`* (°C) (both from the manufacturer specification / HACCP plan; no defaults), `--provider`, `--inactive`, `--note` | `frostline mapping calibration plan FZ-01-S1 --interval-days 180 --tolerance 0.5 --provider CALCO` |
| `mapping calibration record SENSOR` | Record a certificate | `--certificate`*, `--as-found`* / `--as-left`* (signed error, °C), `--at`, `--tolerance`, `--interval-days` (required when no active plan states them), `--provider`, `--note` | `frostline mapping calibration record FZ-01-S1 --certificate CERT-118 --as-found 0.8 --as-left 0.1` |
| `mapping calibration list` | Certificates | `--sensor`, `--limit` | `frostline mapping calibration list --sensor FZ-01-S1` |
| `mapping report uniformity` | Latest completed study per chamber | `--chamber` | `frostline mapping report uniformity` |
| `mapping report overdue` | Sensors due for calibration | `--within-days`, `--as-of` | `frostline mapping report overdue --within-days 30` |
| `mapping report drift` | Drift between certificates per sensor | `--sensor` | `frostline mapping report drift` |

Readings import is atomic: a row outside the study window or
naming an unknown placement rejects the whole file, while
re-importing the same `(placement, recorded_at)` rows counts them
as duplicates and skips them. Completion refuses missing coverage
(a placement below `--min-readings`) rather than failing the
study; a genuine spread or band failure stamps `fail`. Study
readings are evidence only — they never open chamber excursions.
A calibration certificate's result is derived from its signed
errors (`pass`/`adjusted`/`fail`); recording one refreshes the
sensor's calibration dates in the same transaction, and a `fail`
marks an active sensor faulty immediately. Retired sensors refuse
plans and certificates.

## Planning

### `plan` — operations planning

All planning commands are read-only: they propose moves, door
assignments, and task order with their reasons, but never move
stock, reserve anything, or change state.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `plan replenishment` | Refill pick faces (shelf locations) from pallet/bulk reserve, FEFO, with exact from/to/lot moves | `--threshold` % of target (required, operator/site planning policy, no default), `--par-level` target units (default: location capacity), `--window-days` pick-rate window (required, operator/site planning policy, no default), `--chamber`, `--as-of`, `--limit` | `frostline plan replenishment --threshold 30 --window-days 28` |
| `plan slotting` | A/B/C velocity classes (Pareto 80/15/5 on picked units) and relocation suggestions | `--window-days` velocity window (required, operator/site planning policy, no default), `--prime-aisles` (required, operator/site planning policy, no default), `--as-of`, `--limit` | `frostline plan slotting --window-days 90 --prime-aisles 2` |
| `plan dock` | Assign a day's expected/arrived receipts and due orders to dock doors | `--day`, `--doors`* count or codes like `D1,D2`, `--inbound-minutes`*, `--outbound-minutes`*, `--day-start`*, `--day-end`* (operator/site planning policy; no defaults) | `frostline plan dock --doors D1,D2,D3 --inbound-minutes 70 --outbound-minutes 35 --day-start 07:00 --day-end 17:00` |
| `plan tasks` | Today's labour queue derived from live state, highest priority first | `--as-of`, `--count-due-days`*, `--expiry-within-days`*, `--excursion-minutes`*, `--receipt-minutes`*, `--order-pick-minutes`*, `--order-ship-minutes`*, `--count-minutes`*, `--expiry-sweep-minutes`*, `--near-expiry-minutes`*, `--invoice-overdue-minutes`* (operator/site planning policy; no defaults), `--limit` | `frostline plan tasks --count-due-days 9 --expiry-within-days 6 --excursion-minutes 11 --receipt-minutes 22 --order-pick-minutes 33 --order-ship-minutes 44 --count-minutes 55 --expiry-sweep-minutes 66 --near-expiry-minutes 77 --invoice-overdue-minutes 88` |
| `plan capacity` | Project chamber utilization over the coming days | `--days`* horizon (operator/site planning policy; no default), `--as-of`, `--chamber` | `frostline plan capacity --days 30` |

The replenishment threshold and pick-rate window, and the slotting
velocity window and prime-aisle count, are operator/site planning
policy: both commands refuse to run until the operator states them,
and the report echoes the values used. Replenishment reports
`uncovered_units` explicitly when reserve stock cannot refill a
face, and orders faces by days of cover at
the recent pick rate. Slotting only suggests moving A-class stock
into prime aisles and C-class stock out of them, always to a named
destination with free capacity — or says plainly that none exists.
Dock planning delays rather than overlaps appointments, flags
appointments that cannot finish before day end as conflicts, and
counts unscheduled work separately. Task priority is a documented
points table (unacknowledged excursions first, then expired stock,
arrived receipts, packed shipments, picking, near-expiry, overdue
invoices, due counts) with estimated minutes per task. Capacity
projection combines current occupancy, inbound not yet received,
and reserved allocations leaving on their ship dates; assumptions
are stated in the output. Inbound is assigned only to chambers of a
kind the operator stated for that product
(`--allowed-chamber-kinds`); a product whose kinds were never
stated, or whose stated kinds match no chamber in the forecast, is
excluded from every chamber and listed under `excluded_inbound`
with its units and the reason (also counted as
`excluded_inbound_units`), never placed by a temperature-class
table.

### `forecast` — demand forecasting

Read-only, like `plan`. History is units shipped per UTC day over
a trailing window ending on the as-of date, zero-filled so quiet
days count. Level and trend come from a least-squares line over
that series (the level is the line's value on the last history
day, so a growing product forecasts from where it is now), scaled
by a multiplicative day-of-week factor. There is no holiday
calendar and no price/promotion effect; `forecast backtest`
measures how much that matters on your own history.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `forecast demand` | Forecast shipped demand per product over the horizon, with level, trend, 7/28-day averages, and weekday factors | `--horizon-days` (14), `--history-days` (84), `--customer`, `--sku`, `--as-of`, `--limit` (100) | `frostline forecast demand --horizon-days 28` |
| `forecast stockout` | Products at stock-out risk: days of cover and stock-out date from a FEFO simulation | `--horizon-days` (30), `--history-days` (84), `--customer`, `--sku`, `--as-of`, `--limit` | `frostline forecast stockout --customer ACME` |
| `forecast replenishment` | Suggested units to reach a target days-of-cover | `--target-cover-days` (21), `--history-days` (84), `--customer`, `--sku`, `--as-of`, `--limit` | `frostline forecast replenishment --target-cover-days 30` |
| `forecast backtest` | Score the model on held-out recent days against a naive daily-mean baseline (MAE and MAPE) | `--holdout-days` (14), `--history-days` (98), `--customer`, `--sku`, `--as-of`, `--limit` | `frostline forecast backtest --holdout-days 28` |

Cover is simulated day by day, consuming forecast demand from the
earliest-expiring usable lots first; units left in a lot the
morning after its expiry date are wasted, so short-dated stock
cannot flatter the cover figure. Usable stock mirrors allocation
rules: available lots, unreserved units, no quarantine or dock
locations, active chambers, not yet expired. Risk is graded by
days of cover (a week or less is the top grade). A named
`--customer`/`--sku` that does not exist is a not-found error, not
an empty report; `--sku` alone is fine unless the SKU is ambiguous
across customers. Horizons cap at 366 days and history at 1096.

## Money

### `rate` — billing rate cards

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `rate add` | Create a card (customer-specific, or site default without `--customer`) | `--name`*, `--customer`, `--from`*, `--to`, `--storage` per unit-day, `--receiving` per unit, `--picking` per unit, `--shipping` per order, `--min-charge`, `--tax-bps` | `frostline rate add --name "Acme 2026" --customer ACME --from 2026-01-01 --storage 0.10 --receiving 0.50 --picking 0.30 --shipping 5.00 --tax-bps 1000` |
| `rate list` | List rate cards | `--customer`, `--default`, `--active` | `frostline rate list --active` |
| `rate show ID` | Show one card | — | `frostline rate show 1` |
| `rate deactivate ID` | Retire a card | — | `frostline rate deactivate 1` |
| `rate resolve CUSTOMER` | The card pricing a customer on a date | `--on` | `frostline rate resolve ACME --on 2026-12-31` |

Resolution: customer card beats default, then latest effective-from,
then most recently created. Invoicing resolves as of the period
start, so the terms in force when a period began price the whole
period.

### `invoice` — invoices, balances, and revenue

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `invoice preview CUSTOMER` | Price a period without invoicing | `--start`*, `--end`*, `--rate-card` | `frostline invoice preview ACME --start 2026-12-01 --end 2026-12-31` |
| `invoice generate CUSTOMER` | Build a draft invoice (`INV-YYYY-NNNN`) for a finished period | `--start`*, `--end`*, `--rate-card`, `--force` (overlap an existing invoice) | `frostline invoice generate ACME --start 2026-11-01 --end 2026-11-30` |
| `invoice list` | List invoices | `--customer`, `--status` (`draft`/`issued`/`paid`/`overdue`/`void`) | `frostline invoice list --status issued` |
| `invoice show NUMBER` | Invoice with lines | — | `frostline invoice show INV-2026-0001` |
| `invoice issue NUMBER` | Issue a draft; due date from customer terms | `--at` | `frostline invoice issue INV-2026-0001` |
| `invoice void NUMBER` | Void an unpaid invoice; the reversal lands in the void period, not the issue period | `--at` void date (default now), `--yes` confirm a void dated in a closed month | `frostline invoice void INV-2026-0002 --at 2026-04-15 --yes` |
| `invoice adjust NUMBER AMOUNT` | Adjustment line on a draft (negative credits; tax recomputed). On a draft at its minimum charge floor a negative amount must state `--choice correction` (floor still applies, total stays floored) or `--choice discount` (comes off the floored total). `--choice settlement` corrects an invoice of another month, up or down, and stays outside this month's floor | `--description`*, `--choice correction\|discount\|settlement` | `frostline invoice adjust INV-2026-0001 -60.00 --description "Loyalty discount" --choice discount` |
| `invoice overdue` | Issued invoices past due | `--as-of` | `frostline invoice overdue` |
| `invoice overdue-sweep` | Mark past-due invoices overdue | `--as-of` | `frostline invoice overdue-sweep` |
| `invoice balance [CUSTOMER]` | Open balances (all customers if omitted) | — | `frostline invoice balance ACME` |
| `invoice aging` | Current / 1–30 / 31–60 / 61–90 / 90+ day buckets | `--as-of` | `frostline invoice aging` |
| `invoice revenue` | Issued revenue by month and charge kind, tax separate | `--from-month`, `--to-month` (`YYYY-MM`) | `frostline invoice revenue --from-month 2026-01` |

Storage accrual reconstructs daily on-hand from the movement ledger
(end-of-day snapshot: received today is charged today, picked today
is not). The minimum charge tops up only when there was billable
activity; an idle period prices at zero and generation refuses it
without `--force`.

### `payment` — payments against invoices

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `payment add NUMBER AMOUNT` | Record a payment (partial allowed, overpayment rejected) | `--method` (`bank`/`card`/`cash`/`check`/`credit`), `--reference`, `--at` | `frostline payment add INV-2026-0001 250.00 --method bank --reference TXN-8841` |
| `payment list` | List payments | `--invoice`, `--customer`, `--limit` | `frostline payment list --customer ACME` |

### `credit` — credit notes against invoices

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `credit issue INVOICE` | Issue a credit note (`CN-YYYY-NNNN`), flat or per invoice line | `--amount` or repeatable `--line LINE_ID:AMOUNT`, `--reason`*, `--at` | `frostline credit issue INV-2026-0001 --amount 25.00 --reason "Damaged cases credited"` |
| `credit list` | List credit notes | `--customer`, `--status` (`open`/`partially_applied`/`applied`/`refunded`/`void`), `--limit` (100), `--offset` | `frostline credit list --customer ACME --status open` |
| `credit show NUMBER` | One credit note in full, with applications and refunds | — | `frostline credit show CN-2026-0001` |
| `credit apply NUMBER INVOICE` | Apply unapplied credit to an open invoice | `--amount` (default: as much as possible), `--at` | `frostline credit apply CN-2026-0001 INV-2026-0002` |
| `credit refund NUMBER` | Refund unapplied credit in cash | `--amount` (default: all remaining), `--method` (`bank`/`card`/`cash`/`check`), `--reference`, `--at` | `frostline credit refund CN-2026-0001 --method bank --reference TXN-9902` |
| `credit void NUMBER` | Void an untouched credit note; the reversal lands in the void period, not the issue period | `--at` void date (default now) | `frostline credit void CN-2026-0002 --at 2026-04-15` |
| `credit balance CUSTOMER` | Customer position: open invoices, unapplied credit, net owed | — | `frostline credit balance ACME` |
| `credit aging` | Aging buckets net of unapplied credit | `--as-of` | `frostline credit aging` |

The source invoice must be issued, overdue, or paid; a line can
never be credited beyond its amount across live notes, nor an
invoice beyond its total. Applying credit posts a `credit` payment
against the target invoice in the same transaction, so balances and
aging move immediately. Voiding is allowed only while the note is
untouched; a note settled by mixed apply + refund ends `applied`,
a pure refund ends `refunded`.

When the source invoice carries a currency snapshot, issuing the
note freezes its own: the invoice's currency and the exact FX
rate the invoice itself snapshotted at issue, so a credit reverses
the original charge at the original rate even after that rate's
window closes. `credit show` and `credit list` carry the snapshot
as `currency` (with the base equivalent), and statement memo
entries show it signed negative; notes against invoices with no
currency record keep `currency: null` and their old shape. If the
invoice was never snapshotted but a rate covers the credit's issue
date, that rate prices it; with no covering rate the issue refuses
and rolls back rather than inventing a conversion.

### `statement` — customer period statements

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `statement show CUSTOMER` | Period statement with running balance; plain output is email-ready text | `--start`*, `--end`* | `frostline statement show ACME --start 2026-12-01 --end 2026-12-31` |

The running balance follows receivables exactly (invoices add,
payments including credit applications subtract), so the closing
balance equals the open balance at period end. Credit notes issued
and refunds appear as memo entries, and unapplied credit and net
owed close the statement.

### `dunning` — overdue escalation and notices

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `dunning list` | Who needs chasing today, by escalation level | `--reminder-days`*, `--warning-days`*, `--final-days`*, `--cooldown`* (all days, from the site collections policy; no defaults), `--as-of`, `--include-suppressed` | `frostline dunning list --reminder-days 1 --warning-days 14 --final-days 30 --cooldown 7` |
| `dunning record CUSTOMER` | Record a notice as sent, with level and invoice snapshot | `--reminder-days`*, `--warning-days`*, `--final-days`*, `--cooldown`* (all days, from the site collections policy; no defaults), `--as-of`, `--channel`, `--note`, `--force` | `frostline dunning record ACME --reminder-days 1 --warning-days 14 --final-days 30 --cooldown 7 --channel email` |
| `dunning history` | Past dunning notices | `--customer`, `--limit` | `frostline dunning history --customer ACME` |

The escalation policy is the site's own collections policy, so it
is stated on every `list` and `record` rather than built in: levels
come from the oldest overdue invoice's age against the stated
`--reminder-days`, `--warning-days`, and `--final-days` thresholds
(the examples above state a reminder at 1 day overdue, a warning
at 14, and a final notice at 30). Customers notified within the
stated `--cooldown` are suppressed from the list unless
`--include-suppressed` is given, and recording inside the cooldown
needs `--force`. A customer whose unapplied credit covers the
overdue total is flagged `covered_by_credit` instead of being
chased blindly.

### `billing` — prorated pricing and the recurring run

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `billing prorate-preview CUSTOMER` | Price a period across mid-period rate-card changes, per segment | `--start`*, `--end`* | `frostline billing prorate-preview ACME --start 2026-12-01 --end 2026-12-31` |
| `billing prorate-generate CUSTOMER` | Draft an invoice priced across rate-card changes, for a finished period | `--start`*, `--end`*, `--force` (overlap an existing invoice) | `frostline billing prorate-generate ACME --start 2026-11-01 --end 2026-11-30` |
| `billing run` | Invoice every active customer for a finished period, one outcome per customer | `--start`*, `--end`*, `--dry-run`, `--prorated`, `--issue` | `frostline billing run --start 2026-11-01 --end 2026-11-30 --dry-run` |

Plain `invoice generate` prices the whole period at the card in
force at the period start; the prorated commands split the period
at every date the resolved card can change and price storage and
handling per segment (minimum charge once, tax per segment). With
no card change, prorated totals match the plain preview exactly.
The run never aborts on the first problem: each customer reports
`generated`, `would_generate`, `skipped_no_activity`,
`skipped_overlap`, `skipped_inactive`, or `error`.

An invoice is only for a finished period, whose last day is before
today: `invoice generate`, `billing prorate-generate`, and
`billing run` (including `--dry-run`) refuse a period ending today
or later, naming the last day that can be billed (yesterday), and
`--force` does not override this. Issuing an old draft created
before its period had finished is also refused, saying to cancel
(void) it and recreate it for the finished period. Previewing an
open period stays available as an estimate stored until today only:
the preview reports `estimate`, `estimate_through`,
`requested_period_end`, and `last_billable_day`, and its
`period_end` is the priced end. The billing screen shows the same
"until today" estimate wording and offers no draft button until the
period has finished. Billing days are counted in UTC and end at
midnight UTC.

### `contracts` — customer contracts and volume rate tiers

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `contracts create CUSTOMER` | Draft a contract (`CTR-YYYY-NNNN`) | `--valid-from`*, `--valid-to`*, `--committed-units` per month, `--shortfall-fee-bps`, `--sla-reference`, `--note` | `frostline contracts create ACME --valid-from 2026-01-01 --valid-to 2026-12-31 --committed-units 500` |
| `contracts list` | Contracts, newest window first | `--customer`, `--status` (`draft`/`active`/`expired`/`cancelled`) | `frostline contracts list --status active` |
| `contracts show NUMBER` | One contract with its tiers | — | `frostline contracts show CTR-2026-0001` |
| `contracts update NUMBER` | Amend a draft contract | `--valid-from`, `--valid-to`, `--committed-units`, `--shortfall-fee-bps`, `--sla-reference`, `--note` | `frostline contracts update CTR-2026-0001 --committed-units 600` |
| `contracts tier add NUMBER` | Add a volume tier overriding card rates | `--min-unit-days`*, `--storage`, `--receiving`, `--picking`, `--shipping` | `frostline contracts tier add CTR-2026-0001 --min-unit-days 10000 --storage 0.08` |
| `contracts tier remove NUMBER` | Drop a tier by threshold | `--min-unit-days`* | `frostline contracts tier remove CTR-2026-0001 --min-unit-days 10000` |
| `contracts activate NUMBER` | Activate a draft | — | `frostline contracts activate CTR-2026-0001` |
| `contracts terminate NUMBER` | Cancel a draft or active contract | `--reason` | `frostline contracts terminate CTR-2026-0001 --reason "customer left"` |
| `contracts expire NUMBER` | Mark an active contract past its window expired | `--on-date` | `frostline contracts expire CTR-2026-0001` |
| `contracts renew NUMBER` | Draft the successor, copying terms and tiers | `--valid-from`*, `--valid-to`* | `frostline contracts renew CTR-2026-0001 --valid-from 2027-01-01 --valid-to 2027-12-31` |
| `contracts report shortfall NUMBER` | Committed vs actual unit-days for a month | `--month`* (`YYYY-MM`) | `frostline contracts report shortfall CTR-2026-0001 --month 2026-12` |
| `contracts report summary` | Counts by status and contracts ending soon | `--on-date` | `frostline contracts report summary` |
| `contracts bill-preview CUSTOMER` | Settled shortfall the next invoice would charge | `--from`*, `--to`* period dates | `frostline contracts bill-preview ACME --from 2026-12-01 --to 2026-12-31` |
| `contracts unbilled` | Settled shortfall not yet invoiced, with aging | `--customer`, `--as-of` date | `frostline contracts unbilled` |
| `contracts billed` | Shortfall claimed by invoices | `--invoice`, `--customer`, `--include-released` | `frostline contracts billed --customer ACME` |
| `contracts release INVOICE` | Release a void invoice's shortfall for rebilling | `--reason` | `frostline contracts release INV-2026-0002` |

Draft and active windows for one customer may not overlap
(adjacent windows are fine; cancelling frees the window), checked
at create, amend, activate, and renew. Terms and tiers change only
while draft; an active contract is immutable. In billing previews
an active contract covering the whole period overrides rate-card
prices field by field from the highest tier the period's unit-days
reach — a tier field left unset keeps the card price, and the
preview names the contract and tier applied. Below the lowest
threshold, partial-period coverage, a draft contract, or an
explicitly named rate card all price from the card exactly as
before; minimum charge and tax still come from the card (or the
tax rules below). The shortfall report prorates the commitment
over covered days and prices the gap at the applicable storage
rate.

Settled shortfall fees invoice through the normal billing run as
`shortfall` lines (quantity one, unit price the fee), claimed
exactly once per contract and month the same way tempering jobs
and detention are: a void invoice releases the charge for
rebilling, and `contracts release` cleans up the stale link
explicitly. A month settles only when its covered window — the
contract window intersected with the calendar month — has fully
elapsed, so a running month never prices on partial actuals, and
period membership follows the covered window's end date. A
fulfilled or zero-fee month is counted in the preview but never
linked; a fee no rate can price (no reached tier and no card)
shows as `unpriced` in preview and unbilled and is never invoiced
to anyone until it can be priced. Draft and cancelled contracts
never settle; an expired contract settles at the card rate. The
claim re-derives the fee under the write lock, so a fee that
moved since the preview refuses and rolls the draft back rather
than invoicing a stale number. `shortfall` is its own tax charge
kind: under a tax profile a `shortfall` rule prices it ahead of
the `all` rule, and with neither it takes the recorded rate-card
fallback like any other kind.

### `tax` — jurisdiction tax rules

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `tax jurisdiction add CODE NAME` | Register a tax jurisdiction | `--note` | `frostline tax jurisdiction add CA-ON "Ontario"` |
| `tax jurisdiction list` | Jurisdictions | `--status` (`active`/`retired`) | `frostline tax jurisdiction list` |
| `tax jurisdiction show CODE` | One jurisdiction | — | `frostline tax jurisdiction show CA-ON` |
| `tax jurisdiction retire CODE` | Retire for new rules and profiles | — | `frostline tax jurisdiction retire CA-ON` |
| `tax rule add JURISDICTION KIND RATE_BPS` | Add a rate rule (`all`, `storage`, `receiving`, `picking`, `shipping`, `minimum`, `adjustment`, `tempering`, `detention`, `shortfall`) | `--valid-from`*, `--valid-to` (omit for open-ended), `--note` | `frostline tax rule add CA-ON all 1300 --valid-from 2026-01-01` |
| `tax rule list` | Rate rules | `--jurisdiction`, `--charge-kind`, `--status`, `--on-date` | `frostline tax rule list --jurisdiction CA-ON` |
| `tax rule retire RULE_ID` | Retire a rule, freeing its window | — | `frostline tax rule retire 3` |
| `tax profile set CUSTOMER JURISDICTION` | Point a customer at a jurisdiction | `--exempt` with `--certificate` and `--expires`, `--note` | `frostline tax profile set ACME CA-ON` |
| `tax profile show CUSTOMER` | One customer's tax profile | — | `frostline tax profile show ACME` |
| `tax profile list` | Customer tax profiles | `--jurisdiction` | `frostline tax profile list` |
| `tax profile clear CUSTOMER` | Remove a profile; rate-card tax resumes | — | `frostline tax profile clear ACME` |
| `tax report START END` | Issued-invoice tax by jurisdiction and kind | `--jurisdiction` | `frostline tax report 2026-12-01 2026-12-31` |

Without a profile, invoicing uses the rate card's tax basis points
exactly as before. With a profile, tax is computed per charge
kind — the kind's rule beats the `all` rule, each group rounded
half-up once — and the per-kind breakdown is snapshotted on the
invoice, so later rule changes never rewrite issued tax. A kind
with no covering rule falls back to the card rate and is recorded
as such in the breakdown rather than hidden. Exemption needs a
certificate reference and an expiry date together; an exemption
that expired before the period end refuses preview and generation
instead of quietly taxing. Two active rules for the same
jurisdiction and kind may not overlap in time. The report reads
the snapshotted breakdowns of issued invoices; tax from
card-priced invoices appears as `unassigned` so the total still
reconciles.

### `currency` — multi-currency rate cards and FX

Rate cards price in the base currency unless assigned another.
Currencies carry their minor-unit exponent (2 for cents, 0 for
yen, up to 4), exactly one currency is the base, and FX rates are
exact rationals — numerator over denominator, converting major
units — so conversion is integer arithmetic rounded half-up once,
never a float.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `currency add CODE NAME` | Register a currency (three-letter ISO code) | `--minor-units`* (exponent for this currency; no default), `--base` designate the base, `--note` | `frostline currency add EUR Euro --minor-units 2` |
| `currency list` | Currencies | `--status` (`active`/`retired`) | `frostline currency list` |
| `currency show CODE` | One currency | — | `frostline currency show EUR` |
| `currency retire CODE` | Retire a currency for new use | — | `frostline currency retire EUR` |
| `currency set-base CODE` | Designate the base currency | — | `frostline currency set-base USD` |
| `currency fx add FROM TO NUMERATOR DENOMINATOR` | Record an exact FX rate | `--valid-from`* date, `--valid-to` (omit for open-ended), `--source` where the rate came from | `frostline currency fx add EUR USD 108 100 --valid-from 2026-12-01 --source "treasury sheet"` |
| `currency fx list` | FX rates | `--from-code`, `--to-code`, `--status`, `--on-date` covering date | `frostline currency fx list --from-code EUR` |
| `currency fx retire RATE_ID` | Retire an FX rate, freeing its window | — | `frostline currency fx retire 3` |
| `currency rate-card assign RATE_CARD_ID CODE` | Price a rate card in a currency | — | `frostline currency rate-card assign 2 EUR` |
| `currency rate-card show RATE_CARD_ID` | Show a rate card's currency | — | `frostline currency rate-card show 2` |
| `currency rate-card clear RATE_CARD_ID` | Return a rate card to base pricing | — | `frostline currency rate-card clear 2` |
| `currency convert AMOUNT_CENTS FROM TO` | Convert minor units at the FX rate | `--on-date` rate date (default today) | `frostline currency convert 10000 EUR USD` |
| `currency report revaluation` | Restate open receivables at current FX | `--as-of` rate date (default today) | `frostline currency report revaluation` |
| `currency report exposure` | Open receivables by currency | — | `frostline currency report exposure` |

Guards: active FX rates for the same ordered pair may not overlap
in time (retiring frees the window), resolution prefers a direct
rate and otherwise reciprocates the inverse pair exactly, and the
base currency cannot retire, nor can a currency pricing an active
rate card. With no currency assignment — or no currency tables
at all — previews and invoices price in the implicit base exactly
as before. An assigned non-base card previews in its currency
with the base equivalent at the rate covering the period end; no
covering rate (or no base designated) refuses with a typed error
instead of inventing a rate, and a prorated invoice never mixes
currencies across segments. The draft records its currency at
generation and the base equivalent freezes inside the issue
transaction at the issue-date rate, so draft adjustments never
leave a stale equivalent and a missing issue-date rate refuses
the issue. Subtotal and tax convert separately and the base total
is their sum, so base figures always reconcile. Revaluation
restates open issued and overdue non-base invoices at the
`as-of` rate against their snapshot rate, reporting unrealised
gain or loss in base minor units; invoices with no current rate
are listed and counted but excluded from totals. Payments settle
in the invoice currency.

### `purchasing` — suppliers, purchase orders, and payables

The buying side: consumables ordered from suppliers, deliveries
recorded against the order, supplier invoices matched three ways
(ordered vs received vs invoiced), and payables aged by due date.
Purchase orders are numbered `PO-YYYY-NNNN`. Line items are
consumable codes held as data — purchasing never touches lots or
storage locations.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `purchasing supplier add CODE NAME` | Register a supplier | `--email`, `--terms` (payment terms, days), `--note` | `frostline purchasing supplier add PACKCO "Packaging Co" --terms 30` |
| `purchasing supplier list` | List suppliers | `--status` (`active`/`closed`), `--search`, `--limit` | `frostline purchasing supplier list` |
| `purchasing supplier show CODE` | One supplier | — | `frostline purchasing supplier show PACKCO` |
| `purchasing supplier status CODE STATUS` | Close or reopen (`active`/`closed`) | — | `frostline purchasing supplier status PACKCO closed` |
| `purchasing po create SUPPLIER` | Draft a purchase order | `--line ITEM:QTY:UNIT_CENTS` (repeatable), `--expected` (date), `--note` | `frostline purchasing po create PACKCO --line FILM-500:20:1450 --expected 2026-12-20` |
| `purchasing po list` | List purchase orders | `--status` (`draft`/`approved`/`partially_received`/`received`/`cancelled`), `--supplier`, `--limit` | `frostline purchasing po list --status approved` |
| `purchasing po show NUMBER` | One purchase order | — | `frostline purchasing po show PO-2026-0001` |
| `purchasing po add-line NUMBER ITEM QTY UNIT_CENTS` | Append a line to a draft | `--description` | `frostline purchasing po add-line PO-2026-0001 TAPE-48 100 320` |
| `purchasing po remove-line NUMBER LINE_NO` | Remove a draft line | — | `frostline purchasing po remove-line PO-2026-0001 2` |
| `purchasing po approve NUMBER` | Approve for receiving (lines freeze) | — | `frostline purchasing po approve PO-2026-0001` |
| `purchasing po cancel NUMBER` | Cancel an order nothing arrived against | `--reason` | `frostline purchasing po cancel PO-2026-0002 --reason "Duplicate"` |
| `purchasing po receive NUMBER` | Record a delivery | `--line LINE_NO:RECEIVED[:REJECTED]`* (repeatable), `--at`, `--reference`, `--note` | `frostline purchasing po receive PO-2026-0001 --line 1:18:2 --reference DN-991` |
| `purchasing invoice record SUPPLIER INVOICE_NUMBER PO` | Record a supplier invoice | `--issued`* (date), `--due` (default: supplier terms), `--line LINE_NO:QTY:UNIT_CENTS`* (repeatable; line `0` = unmatched charges), `--note` | `frostline purchasing invoice record PACKCO INV-881 PO-2026-0001 --issued 2026-12-21 --line 1:20:1450` |
| `purchasing invoice list` | List supplier invoices | `--supplier`, `--purchase-order`, `--outstanding`, `--limit` | `frostline purchasing invoice list --outstanding` |
| `purchasing invoice show SUPPLIER INVOICE_NUMBER` | One supplier invoice | — | `frostline purchasing invoice show PACKCO INV-881` |
| `purchasing invoice void SUPPLIER INVOICE_NUMBER` | Void an unpaid invoice | `--reason` | `frostline purchasing invoice void PACKCO INV-881 --reason "Wrong PO"` |
| `purchasing invoice pay SUPPLIER INVOICE_NUMBER AMOUNT_CENTS` | Pay part or all | `--paid-at` (date), `--reference`, `--note` | `frostline purchasing invoice pay PACKCO INV-881 29000 --reference PAY-104` |
| `purchasing report match` | Three-way match per order line | `--purchase-order`, `--supplier`, `--variances-only` | `frostline purchasing report match --variances-only` |
| `purchasing report aging` | Outstanding payables by days past due | `--as-of` (date) | `frostline purchasing report aging` |

A closed supplier takes no new orders. Draft lines are editable
(line numbers are never reused); approval freezes them and needs
at least one line. Over-receipt is recorded as variance, not
refused, and rejected units never fulfil the order. A supplier
invoice number is unique per supplier; invoicing before the goods
arrive is allowed (suppliers invoice at shipment) and the match
report shows the progress — line statuses are `matched`,
`short_received`, `over_received`, `invoiced_over_received`,
`price_variance`, and `awaiting_invoice`, with unmatched charges
(freight, fees) reported separately. Payments accumulate up to
the invoice total and no further; void is refused after any
payment. Invoice state (`open`/`partially_paid`/`paid`/`void`)
and the outstanding balance are always derived, never stored.
Aging buckets are current, 1–30, 31–60, 61–90, and 90+ days past
due, grouped by supplier. Amounts are base-currency cents; there
is no input-tax handling.

### `assets` — fixed-asset register and depreciation

Capitalised assets (compressors, forklifts, racking, vehicles)
with exact-cent cost and salvage, a useful life in months, and
straight-line or declining-balance depreciation. Nothing derived
is stored except the frozen disposal gain/loss: schedule, book
value, and journal all recompute from the asset row plus the
revaluation ledger, so they cannot disagree.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `assets add CODE NAME CATEGORY` | Register an asset (`refrigeration`/`handling`/`vehicles`/`building`/`it`/`furniture`/`other`) | `--acquired`* (date), `--cost-cents`*, `--salvage-cents`, `--life-months`* (1–600), `--method` (`straight_line`/`declining_balance`), `--rate-bp`, `--site`, `--equipment`, `--note` | `frostline assets add COMP-01 "Compressor 1" refrigeration --acquired 2026-01-15 --cost-cents 4500000 --life-months 120 --site MAIN` |
| `assets list` | List assets with book values | `--status` (`active`/`disposed`), `--category`, `--site`, `--as-of` (date) | `frostline assets list --category refrigeration` |
| `assets show CODE` | One asset and its revaluations | `--as-of` | `frostline assets show COMP-01` |
| `assets schedule CODE` | Full depreciation schedule | — | `frostline assets schedule COMP-01` |
| `assets transfer CODE` | Move an asset to another site | `--site`, `--clear-site` | `frostline assets transfer COMP-01 --site NORTH` |
| `assets revalue CODE` | Restate book value from a month | `--on`* (date), `--new-book-cents`*, `--reason`*, `--remaining-life-months` | `frostline assets revalue COMP-01 --on 2027-01-01 --new-book-cents 3000000 --reason "Valuation"` |
| `assets dispose CODE` | Dispose of an asset (terminal) | `--on`* (date), `--kind` (`sale`/`scrap`/`write_off`), `--proceeds-cents`, `--note` | `frostline assets dispose COMP-01 --on 2030-06-30 --kind sale --proceeds-cents 200000` |
| `assets report book` | Book value of the register as of a date | `--as-of`, `--category`, `--site`, `--include-disposed` | `frostline assets report book --as-of 2026-12-31` |
| `assets report journal` | Depreciation journal export rows | `--from`* , `--to`* (`YYYY-MM`) | `frostline assets report journal --from 2026-01 --to 2026-12` |

The convention is monthly periods with the acquisition month as
the first charge month (full-month, no pro-rating); the disposal
month carries no charge. Straight-line spreads book minus
salvage with cumulative half-up rounding, so charges sum to the
depreciable amount to the cent and land exactly on salvage.
Declining-balance charges book × rate monthly, floored at
salvage, with the final month plugging the remainder; the rate
defaults to double-declining and an explicit `--rate-bp` is
refused for straight-line. A revaluation takes effect at the
start of its month, one per asset per month, and revaluing a
fully depreciated asset needs `--remaining-life-months` to
restart depreciation. Disposal gain/loss is proceeds minus book
at the start of the disposal month, frozen on the row. The
journal debits Depreciation expense against Accumulated
depreciation, with revaluation rows against Revaluation reserve,
so period book movement reconciles from the journal alone.
`--equipment` names the maintenance record for the same machine
as text, deliberately not a foreign key.

### `budgets` — cost centres, annual budgets, and actuals

One budget per calendar year, planned as monthly exact-cent
lines per cost centre and category, moving `draft` → `approved`
→ `locked` (terminal). Draft edits are free; once approved,
every line change needs a `--reason` and lands in the revision
ledger, so the approved plan stays reconstructible. Actuals
post only against an approved, unlocked budget.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `budgets centre add CODE NAME` | Create a cost centre | `--kind` (`operations`/`warehouse`/`transport`/`maintenance`/`admin`/`sales`/`other`), `--site`, `--manager`, `--note` | `frostline budgets centre add WH-OPS "Warehouse operations" --site MAIN --manager sam` |
| `budgets centre list` | List cost centres | `--status` (`active`/`closed`), `--kind` | `frostline budgets centre list --status active` |
| `budgets centre show CODE` | One cost centre | — | `frostline budgets centre show WH-OPS` |
| `budgets centre close CODE` | Close a centre to new lines and actuals | — | `frostline budgets centre close OLD-YARD` |
| `budgets centre reopen CODE` | Reopen a closed centre | — | `frostline budgets centre reopen WH-OPS` |
| `budgets create YEAR` | Open a draft budget for a year | `--note` | `frostline budgets create 2027` |
| `budgets list` | List budget years | `--status` (`draft`/`approved`/`locked`) | `frostline budgets list` |
| `budgets show YEAR` | One budget and its lines | — | `frostline budgets show 2027` |
| `budgets line-set YEAR CENTRE CATEGORY` | Plan one month | `--month`* (1–12), `--amount-cents`*, `--reason` (required once approved) | `frostline budgets line-set 2027 WH-OPS ENERGY --month 1 --amount-cents 450000` |
| `budgets line-annual YEAR CENTRE CATEGORY` | Spread an annual amount over twelve months | `--annual-cents`*, `--reason` | `frostline budgets line-annual 2027 WH-OPS LABOUR --annual-cents 12000000` |
| `budgets line-remove YEAR CENTRE CATEGORY` | Remove one monthly line | `--month`*, `--reason` | `frostline budgets line-remove 2027 WH-OPS ENERGY --month 1` |
| `budgets approve YEAR` | Approve a draft budget (needs at least one line) | — | `frostline budgets approve 2027` |
| `budgets lock YEAR` | Lock an approved budget (terminal) | — | `frostline budgets lock 2026` |
| `budgets actual YEAR CENTRE CATEGORY` | Post one actual (signed cents; credits negative) | `--month`*, `--amount-cents`*, `--reference` (unique per year), `--note` | `frostline budgets actual 2027 WH-OPS ENERGY --month 1 --amount-cents 438210 --reference INV-881` |
| `budgets import YEAR PATH` | Import actuals from CSV (`centre,category,month,amount_cents,reference,note`) | — | `frostline budgets import 2027 actuals-jan.csv` |
| `budgets actuals YEAR` | List actual postings | `--centre`, `--category`, `--month`, `--limit` (default 1000) | `frostline budgets actuals 2027 --centre WH-OPS` |
| `budgets revisions YEAR` | Revision ledger for a budget year | — | `frostline budgets revisions 2027` |
| `budgets report variance YEAR` | Budget vs actual year-to-date | `--through-month`, `--centre`, `--category` | `frostline budgets report variance 2027 --through-month 6` |
| `budgets report forecast YEAR` | Run-rate forecast to year end | `--through-month`, `--centre`, `--category` | `frostline budgets report forecast 2027` |

`line-annual` puts remainder cents on the earliest months and
sums back to the annual figure exactly. No-op line changes
write no revision. Actuals are append-only; a non-empty
`--reference` is unique per year, so a manual double-posting
conflicts and re-running `import` skips known references
(counted, not duplicated). Import validates every row before
posting — one bad row rejects the file with its line number.
Closed centres refuse new lines and actuals; their history
stays readable. Variance is budget minus actual in cents and
basis points over the union of planned and actual keys, so
unbudgeted spend appears as its own row (`variance_bp` is
`None` where the budget is zero); `--through-month` defaults
to the current month for the current year, December otherwise.
Forecast scales year-to-date actuals to twelve months, rounded
half-up once; at month 12 the forecast is the actual. One
budget per year with no versioning: a mid-year re-forecast is
expressed as revisions, not a second budget, and categories
are free codes — a typo creates a separate report row, which
the unbudgeted-row surfacing makes visible.

## Operations

### `incidents` — incident management and CAPA

Incidents are numbered `INC-YYYY-NNNN` and move
`open` → `investigating` → `awaiting_verification` → `closed`
(or `cancelled` from open/investigating). Closure is gated: root
cause recorded, no open actions, at least one completed
corrective or preventive action, and a passed effectiveness
check. A failed check returns the incident to investigating.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `incidents create CATEGORY TITLE` | Report an incident (`temperature`/`equipment`/`safety`/`quality`/`security`) | `--severity` (`low`/`medium`/`high`/`critical`), `--description`, `--site`, `--chamber`, `--reported-by`, `--occurred-at`, `--reported-at`, `--containment`, `--excursion-ref`, `--claim-ref`, `--work-order-ref` | `frostline incidents create temperature "Freezer warming" --severity high --chamber FZ-01` |
| `incidents list` | List incidents | `--status`, `--category`, `--severity`, `--site`, `--chamber`, `--search`, `--limit` | `frostline incidents list --status open` |
| `incidents show NUMBER` | One incident with timeline and actions | — | `frostline incidents show INC-2026-0001` |
| `incidents investigate NUMBER` | Start investigating | — | `frostline incidents investigate INC-2026-0001` |
| `incidents containment NUMBER` | Record the containment measure | `--text`* | `frostline incidents containment INC-2026-0001 --text "Moved stock to FZ-02"` |
| `incidents root-cause NUMBER` | Record the root cause | `--text`* | `frostline incidents root-cause INC-2026-0001 --text "Compressor belt failed"` |
| `incidents link NUMBER` | Link excursion/claim/work-order references (text; empty clears) | `--excursion-ref`, `--claim-ref`, `--work-order-ref` | `frostline incidents link INC-2026-0001 --claim-ref CLM-2026-0003` |
| `incidents timeline add NUMBER BODY` | Append a timeline note | `--author`, `--at` | `frostline incidents timeline add INC-2026-0001 "Engineer on site"` |
| `incidents action add NUMBER KIND DESCRIPTION` | Add a CAPA action (`corrective`/`preventive`) | `--owner`*, `--due`* (date) | `frostline incidents action add INC-2026-0001 corrective "Replace belt" --owner sam --due 2026-12-28` |
| `incidents action list NUMBER` | List an incident's actions | `--status` (`open`/`in_progress`/`completed`/`cancelled`) | `frostline incidents action list INC-2026-0001` |
| `incidents action start ACTION_ID` | Start an open action | — | `frostline incidents action start 4` |
| `incidents action complete ACTION_ID` | Complete an action | `--note`, `--at` | `frostline incidents action complete 4 --note "Belt replaced"` |
| `incidents action cancel ACTION_ID` | Cancel an action | `--reason`* | `frostline incidents action cancel 5 --reason "Superseded"` |
| `incidents verify NUMBER` | Mark actions settled, awaiting effectiveness verification | — | `frostline incidents verify INC-2026-0001` |
| `incidents effectiveness NUMBER RESULT` | Record the effectiveness check (`pass`/`fail`) | `--note`, `--by`, `--at` | `frostline incidents effectiveness INC-2026-0001 pass --by qa-lead` |
| `incidents close NUMBER` | Close after a passed check | `--note` | `frostline incidents close INC-2026-0001` |
| `incidents cancel NUMBER` | Cancel an open/investigating incident | `--reason`* | `frostline incidents cancel INC-2026-0002 --reason "Duplicate report"` |
| `incidents report overdue` | CAPA actions past their due date | `--as-of` (date), `--owner` | `frostline incidents report overdue` |
| `incidents report stats` | Counts by category/severity/status | `--from`* , `--to`* (dates) | `frostline incidents report stats --from 2026-12-01 --to 2026-12-31` |

Site is derived from the chamber when unnamed; a mismatched
site/chamber pair is refused. Excursion, claim, and work-order
references are plain text, so an incident stays readable if the
target record is archived — a mistyped reference is not caught.
The timeline is append-only and accepts late-evidence notes
even after closure, never before the incident occurred.
Cancelling cascades to open actions with the reason prefixed.

### `onboarding` — customer compliance cases and documents

Checklist templates snapshot into a case (`ONB-YYYY-NNNN`) when
it opens, so template changes never rewrite a case in flight.
Cases move `draft` → `in_review` → `approved`/`rejected`, with
approved ⇄ `suspended`. One live (non-rejected) case per
customer. The block flag is report-only: order flow is
untouched, but `onboarding check` names exactly why a customer
is blocked.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `onboarding template add CODE NAME` | Create a checklist template | `--item CODE:KIND[:required\|optional][:expiry]` (repeatable; kind `licence`/`insurance`/`food_safety`/`tax_id`/`other`), `--review-days` (default 365), `--note` | `frostline onboarding template add STANDARD "Standard depositor" --item TRADE-LICENCE:licence:required:expiry --item TAX-ID:tax_id:required` |
| `onboarding template list` | List templates | `--status` (`active`/`retired`), `--search` | `frostline onboarding template list` |
| `onboarding template show CODE` | One template and its items | — | `frostline onboarding template show STANDARD` |
| `onboarding template status CODE STATUS` | Retire or reactivate | — | `frostline onboarding template status STANDARD retired` |
| `onboarding case open CUSTOMER TEMPLATE` | Open a case, snapshotting the checklist | `--note` | `frostline onboarding case open ACME STANDARD` |
| `onboarding case list` | List cases | `--status` (`draft`/`in_review`/`approved`/`rejected`/`suspended`), `--customer` | `frostline onboarding case list --status in_review` |
| `onboarding case show NUMBER` | One case and its documents | — | `frostline onboarding case show ONB-2026-0001` |
| `onboarding case add-doc NUMBER ITEM_CODE LABEL` | Add an ad-hoc document (draft/in_review) | `--kind`, `--optional`, `--expiry` | `frostline onboarding case add-doc ONB-2026-0001 HALAL "Halal certificate" --expiry` |
| `onboarding case record NUMBER ITEM_CODE` | Record a received copy (or a renewal) | `--reference`, `--issued`, `--expires` (dates), `--note` | `frostline onboarding case record ONB-2026-0001 TRADE-LICENCE --reference LIC-881 --expires 2027-06-30` |
| `onboarding case verify NUMBER ITEM_CODE` | Verify a received document | `--on` (date) | `frostline onboarding case verify ONB-2026-0001 TRADE-LICENCE` |
| `onboarding case reject-doc NUMBER ITEM_CODE` | Reject a copy, back for a corrected one | `--reason`* | `frostline onboarding case reject-doc ONB-2026-0001 INSURANCE --reason "Expired copy"` |
| `onboarding case waive NUMBER ITEM_CODE` | Waive a requirement (audited decision) | `--reason`* | `frostline onboarding case waive ONB-2026-0001 TAX-ID --reason "Exempt depositor"` |
| `onboarding case risk NUMBER RATING` | Set the risk rating (`low`/`medium`/`high`) | — | `frostline onboarding case risk ONB-2026-0001 medium` |
| `onboarding case submit NUMBER` | Submit for review (paper in hand) | — | `frostline onboarding case submit ONB-2026-0001` |
| `onboarding case approve NUMBER` | Approve (risk set, required paper verified/waived and unexpired) | `--on` (date) | `frostline onboarding case approve ONB-2026-0001` |
| `onboarding case reject NUMBER` | Reject a draft/in-review case (terminal) | `--reason`* | `frostline onboarding case reject ONB-2026-0002 --reason "No food-safety cert"` |
| `onboarding case suspend NUMBER` | Suspend an approved case | `--reason`* | `frostline onboarding case suspend ONB-2026-0001 --reason "Insurance lapsed"` |
| `onboarding case reinstate NUMBER` | Reinstate, re-running the approval gate | `--on` (date) | `frostline onboarding case reinstate ONB-2026-0001` |
| `onboarding case review NUMBER` | Complete the periodic review (same gate) | `--on` (date) | `frostline onboarding case review ONB-2026-0001` |
| `onboarding check CUSTOMER` | One customer's compliance flag with named reasons | `--as-of` (date) | `frostline onboarding check ACME` |
| `onboarding report compliance` | Blocked flag per customer, blocked first | `--as-of` (date) | `frostline onboarding report compliance` |
| `onboarding report expiry` | Documents expired or expiring soon | `--as-of`, `--within-days` (default 30) | `frostline onboarding report expiry --within-days 60` |
| `onboarding report reviews` | Periodic reviews due soon, overdue first | `--as-of`, `--within-days` (default 30) | `frostline onboarding report reviews` |

Templates are immutable — retire and create a new one instead of
editing. Documents move `pending` → `received` → `verified`,
plus `rejected` and `waived`; recording a renewal on an approved
case returns the document to `received` until re-verified, and
the flag says so. Verify refuses a missing expiry where one is
required, a future issue date, and already-expired paper. The
next review date is the earlier of the review interval and the
first required expiry. Document files themselves are not stored
— reference and dates only.

### `transport` — delivery routes and proof of delivery

Routes are numbered `RTE-YYYY-NNNN`, one vehicle plate and
driver per route, stops linked to outbound orders by sequence.
Proof of delivery records what arrived; it never mutates order
fulfilment — a short delivery shows in the exceptions report
for the office to reconcile.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `transport route create` | Plan a route | `--date`*, `--plate`*, `--driver`*, `--planned-depart`, `--temp-min`, `--temp-max` (°C), `--note` | `frostline transport route create --date 2026-12-27 --plate TRL-441 --driver "Sam Reyes" --temp-max -18` |
| `transport route list` | List routes | `--status` (`planned`/`in_progress`/`completed`/`cancelled`), `--since`, `--until` (dates) | `frostline transport route list --status planned` |
| `transport route show NUMBER` | One route with its stops | — | `frostline transport route show RTE-2026-0001` |
| `transport stop add NUMBER ORDER` | Add an order as a stop (planned only) | `--sequence`, `--planned-at`, `--note` | `frostline transport stop add RTE-2026-0001 ORD-2001 --planned-at 2026-12-27T09:00:00Z` |
| `transport stop remove NUMBER SEQUENCE` | Remove a stop (sequence not renumbered) | — | `frostline transport stop remove RTE-2026-0001 2` |
| `transport depart NUMBER` | Mark departed (needs at least one stop) | `--at` | `frostline transport depart RTE-2026-0001` |
| `transport arrive NUMBER SEQUENCE` | Record arrival at a stop | `--at` | `frostline transport arrive RTE-2026-0001 1` |
| `transport pod NUMBER SEQUENCE` | Proof of delivery | `--received`* (units), `--signature`, `--exception` (`short`/`damaged`/`refused`/`late`/`other`), `--note`, `--at` | `frostline transport pod RTE-2026-0001 1 --received 40 --signature "J. Park"` |
| `transport fail NUMBER SEQUENCE` | Fail a stop outright | `--exception`* , `--note`, `--at` | `frostline transport fail RTE-2026-0001 2 --exception refused` |
| `transport costs NUMBER` | Record exact route costs | `--fuel-cents`, `--tolls-cents`, `--driver-cents` | `frostline transport costs RTE-2026-0001 --fuel-cents 8200 --driver-cents 15000` |
| `transport complete NUMBER` | Complete with all stops closed | `--at`, `--fuel-cents`, `--tolls-cents`, `--driver-cents` | `frostline transport complete RTE-2026-0001` |
| `transport cancel NUMBER` | Cancel a planned route, freeing its orders | `--reason` | `frostline transport cancel RTE-2026-0002 --reason "Vehicle down"` |
| `transport temp-check NUMBER` | Manual temperature reading on a live route | `--temp`* (°C), `--at`, `--note` | `frostline transport temp-check RTE-2026-0001 --temp -21.5` |
| `transport report cost` | Cost per stop, delivered order, and unit | `--since`, `--until` (dates) | `frostline transport report cost` |
| `transport report on-time` | Arrival punctuality against plan | `--since`, `--until`, `--grace-minutes` (default 15) | `frostline transport report on-time` |
| `transport report exceptions` | Delivery exceptions by kind | `--since`, `--until` | `frostline transport report exceptions` |
| `transport report temp` | Temperature checks and excursions | `--since`, `--until`, `--number` | `frostline transport report temp --number RTE-2026-0001` |

An order sits on at most one open route; draft, delivered, and
cancelled orders are refused as stops, and the expected quantity
is snapshotted from the order lines when the stop is added. A
full delivery needs a signature, a short one needs a named
exception, over-delivery is refused, and zero received is a
failed stop, not a delivery. The route clock never runs
backwards: depart, arrive, POD, and complete cannot precede the
previous event. POD may be recorded without a prior arrival
(late driver paper) — arrival then fills with the delivery
time, so on-time measures delivery, not arrival. Costs are
exact cents; per-stop and per-unit figures round half-up once
from the exact total and say so. The plate is text — hired
transport need not be in the yard registry.

### `servicedesk` — customer support tickets

Tickets are numbered `TKT-YYYY-NNNN` and move `open` →
`in_progress` → `waiting` → `resolved` → `closed`, with reopen
from resolved or closed. Response and resolution deadlines are
snapshotted on the ticket from the priority's SLA policy at
creation, so policy edits never rewrite promises in flight.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `servicedesk create CUSTOMER SUBJECT` | Open a ticket | `--category` (`billing`/`delivery`/`stock`/`quality`/`temperature`/`access`/`other`), `--priority` (`low`/`normal`/`high`/`urgent`), `--description`, `--channel` (`email`/`phone`/`portal`/`internal`), `--requester-name`, `--requester-email`, `--assignee` (assigning starts the ticket), `--opened-at` | `frostline servicedesk create ACME "Short delivery" --category delivery --priority high` |
| `servicedesk list` | List tickets | `--status`, `--category`, `--priority`, `--customer`, `--assignee`, `--search`, `--limit` | `frostline servicedesk list --status open` |
| `servicedesk show NUMBER` | One ticket with its thread | — | `frostline servicedesk show TKT-2026-0001` |
| `servicedesk assign NUMBER ASSIGNEE` | Assign or unassign (empty string unassigns) | — | `frostline servicedesk assign TKT-2026-0001 sam` |
| `servicedesk priority NUMBER PRIORITY` | Change priority, recompute deadlines from opening | — | `frostline servicedesk priority TKT-2026-0001 urgent` |
| `servicedesk reply NUMBER BODY` | Add a public message | `--author`, `--role` (`agent`/`customer`), `--at` | `frostline servicedesk reply TKT-2026-0001 "Checking the pick list"` |
| `servicedesk note NUMBER BODY` | Add an internal agent note | `--author`, `--at` | `frostline servicedesk note TKT-2026-0001 "Wave 12 short-picked"` |
| `servicedesk start NUMBER` | Start work on an open or waiting ticket | — | `frostline servicedesk start TKT-2026-0001` |
| `servicedesk wait NUMBER` | Park a ticket waiting on the customer | — | `frostline servicedesk wait TKT-2026-0001` |
| `servicedesk resolve NUMBER` | Resolve an active ticket | `--note`, `--at` | `frostline servicedesk resolve TKT-2026-0001 --note "Credit issued"` |
| `servicedesk close NUMBER` | Close a resolved ticket | — | `frostline servicedesk close TKT-2026-0001` |
| `servicedesk reopen NUMBER` | Reopen a resolved or closed ticket | `--reason` | `frostline servicedesk reopen TKT-2026-0001 --reason "Customer replied"` |
| `servicedesk csat NUMBER SCORE` | Record the customer's 1–5 score (once only) | `--comment` | `frostline servicedesk csat TKT-2026-0001 5` |
| `servicedesk sla list` | SLA target for every priority | — | `frostline servicedesk sla list` |
| `servicedesk sla set PRIORITY` | Change one priority's targets | `--response-minutes`*, `--resolution-minutes`* | `frostline servicedesk sla set urgent --response-minutes 30 --resolution-minutes 240` |
| `servicedesk report breaches` | Tickets past an SLA deadline, most overdue first | `--as-of` | `frostline servicedesk report breaches` |
| `servicedesk report stats` | Volumes, response/resolution, CSAT | `--from`* , `--to`* (dates) | `frostline servicedesk report stats --from 2026-12-01 --to 2026-12-31` |

Seeded targets (response/resolution minutes): urgent 30/240,
high 120/480, normal 480/1440, low 1440/4320. The clock is
elapsed time — no business-hour calendar, and it keeps running
while a ticket waits on the customer. The first public agent
message stamps first response; internal notes and customer
messages do not. A customer reply on a resolved ticket
auto-reopens it; closed tickets refuse messages until
explicitly reopened. CSAT is once-only and only after
resolution. Breaches list active tickets past a deadline, with
resolved-late counted separately; statistics report empty
populations as `None`, never a flattering zero.

### `training` — courses, sessions, and competencies

Courses carry a validity window and the worker roles they are
mandatory for; sessions (`TRN-YYYY-NNNN`) enrol workers, mark
attendance and assessment, and completion mints competency
records for those who passed. Competency history accumulates —
a renewal is a new record and the latest is the one in force.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `training course add CODE TITLE` | Define a course | `--category` (`safety`/`equipment`/`food_safety`/`quality`/`compliance`/`other`), `--validity-months` (default 12; 0 never expires), `--duration-minutes` (default 60), `--no-assessment`, `--role` (repeatable), `--description` | `frostline training course add FORKLIFT "Forklift operation" --category equipment --validity-months 36 --role picker --role loader` |
| `training course list` | List courses | `--status` (`active`/`retired`), `--search` | `frostline training course list` |
| `training course show CODE` | One course and its required roles | — | `frostline training course show FORKLIFT` |
| `training course retire CODE` | Retire a course (refused with sessions scheduled) | — | `frostline training course retire OLD-INDUCTION` |
| `training course roles CODE` | Replace the roles a course is mandatory for | `--role` (repeatable; omit all to make it optional) | `frostline training course roles FORKLIFT --role picker` |
| `training session schedule COURSE` | Schedule a session | `--on`* (date), `--trainer`, `--location`, `--capacity` (default 12) | `frostline training session schedule FORKLIFT --on 2027-01-15 --trainer "Sam Reyes" --capacity 8` |
| `training session list` | List sessions | `--status` (`scheduled`/`completed`/`cancelled`), `--course` | `frostline training session list --status scheduled` |
| `training session show NUMBER` | One session and its enrolments | — | `frostline training session show TRN-2027-0001` |
| `training session enrol NUMBER WORKER` | Book a worker onto a session | — | `frostline training session enrol TRN-2027-0001 W-101` |
| `training session unenrol NUMBER WORKER` | Take a worker off a session | — | `frostline training session unenrol TRN-2027-0001 W-101` |
| `training session mark NUMBER WORKER` | Mark attendance and assessment | `--attended` / `--absent`*, `--assessment` (`pass`/`fail`), `--score` (0–100) | `frostline training session mark TRN-2027-0001 W-101 --attended --assessment pass --score 92` |
| `training session complete NUMBER` | Complete a session and mint competencies | `--on` (completion date; default session date) | `frostline training session complete TRN-2027-0001` |
| `training session cancel NUMBER` | Cancel a scheduled session | `--reason`* | `frostline training session cancel TRN-2027-0002 --reason "Trainer ill"` |
| `training competency record WORKER COURSE` | Record an external certificate | `--achieved`* (date), `--expires` (date; default from course validity), `--certificate`, `--note` | `frostline training competency record W-101 FORKLIFT --achieved 2026-11-02 --certificate CERT-441` |
| `training competency list WORKER` | Latest competency per course for a worker | `--as-of` (date) | `frostline training competency list W-101` |
| `training report compliance` | Required-course cover per worker | `--as-of` (date), `--role` | `frostline training report compliance --role picker` |
| `training report expiry` | Competencies expired or expiring soon | `--as-of`, `--within-days` (default 30) | `frostline training report expiry --within-days 60` |
| `training report hours` | Attended training time in a period | `--from`* , `--to`* (dates) | `frostline training report hours --from 2026-12-01 --to 2026-12-31` |

A course with no required roles is optional and never appears
in the compliance matrix; roles match the worker's role
case-insensitively, so a worker with no role — or a misspelt
one — shows no required courses. `--no-assessment` means
attendance alone certifies; otherwise completion refuses while
any enrolment is unmarked or an attendee has no result, and
only passes mint a competency, expiring at completion plus the
validity months (clamped to month end). Enrolment is for
active workers only, capacity is strict, and re-enrolling
after unenrolling revives the same row. Competency status is
derived: `current`, `expiring_soon` (within 30 days), or
`expired`, with days left. The compliance matrix counts
current/expiring/expired/missing per active worker and
required course with a `compliance_bp`; hours count attended
minutes in completed sessions only — external certificates
carry no hours. There is no waitlist for full sessions.

### `visitors` — visitor and contractor management

Outside companies are approved before their people come on
site; visits (`VIS-YYYY-NNNN`) are pre-registered or walked in
at the gate, checked in against a badge, and checked out.
Contractors need insurance on file and unexpired on the
check-in date — the expiry day itself passes.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `visitors company add CODE NAME` | Register a company (starts `pending`) | `--kind` (`contractor`/`supplier`/`other`, default `contractor`), `--insurance-expiry` (date), `--insurance-ref`, `--contact-name`, `--contact-email`, `--contact-phone` | `frostline visitors company add COOLFIX "CoolFix Refrigeration" --insurance-expiry 2027-06-30 --insurance-ref POL-881` |
| `visitors company list` | List companies | `--status` (`pending`/`approved`/`suspended`), `--kind`, `--search`, `--limit` (default 100) | `frostline visitors company list --status approved` |
| `visitors company show CODE` | One company | — | `frostline visitors company show COOLFIX` |
| `visitors company approve CODE` | Approve a company for site access | — | `frostline visitors company approve COOLFIX` |
| `visitors company suspend CODE` | Suspend a company; check-ins refused | — | `frostline visitors company suspend COOLFIX` |
| `visitors company insurance CODE` | Record renewed insurance | `--expiry`* (date), `--insurance-ref` | `frostline visitors company insurance COOLFIX --expiry 2028-06-30` |
| `visitors visit add NAME` | Pre-register a visitor | `--host`*, `--purpose`*, `--company`, `--site`, `--escort`, `--vehicle`, `--from` (expected arrival, UTC ISO), `--until` (expected departure; default +12h) | `frostline visitors visit add "Jo Park" --host sam --purpose "Compressor service" --company COOLFIX --site MAIN` |
| `visitors walk-in NAME` | Register and check in an unannounced visitor | `--host`*, `--purpose`*, `--company`, `--site`, `--escort`, `--vehicle`, `--badge`*, `--until`, `--at`, `--induction` | `frostline visitors walk-in "Jo Park" --host sam --purpose "Emergency repair" --company COOLFIX --badge B-12 --induction` |
| `visitors visit list` | List visits | `--status` (`expected`/`checked_in`/`checked_out`/`cancelled`/`no_show`), `--company`, `--site`, `--search`, `--limit` (default 100) | `frostline visitors visit list --status checked_in` |
| `visitors visit show NUMBER` | One visit | — | `frostline visitors visit show VIS-2027-0001` |
| `visitors visit induction NUMBER` | Record induction acknowledgement | `--at` | `frostline visitors visit induction VIS-2027-0001` |
| `visitors visit check-in NUMBER` | Check a visitor in against a badge | `--badge`*, `--at`, `--induction` | `frostline visitors visit check-in VIS-2027-0001 --badge B-12` |
| `visitors visit check-out NUMBER` | Check a visitor out | `--at` | `frostline visitors visit check-out VIS-2027-0001` |
| `visitors visit cancel NUMBER` | Cancel an expected visit | `--reason` | `frostline visitors visit cancel VIS-2027-0002 --reason "Rescheduled"` |
| `visitors visit no-show NUMBER` | Mark an expected visit as a no-show | `--reason` | `frostline visitors visit no-show VIS-2027-0003` |
| `visitors report on-site` | Visitors currently checked in, longest first | `--site`, `--as-of` | `frostline visitors report on-site` |
| `visitors report overstays` | Checked-in visits past expected departure | `--site`, `--as-of`, `--grace-minutes` (default 0) | `frostline visitors report overstays --grace-minutes 30` |
| `visitors report history` | Visits expected in a period | `--from`* , `--to`* (dates), `--company`, `--site`, `--limit` (default 500) | `frostline visitors report history --from 2026-12-01 --to 2026-12-31` |
| `visitors report compliance` | Which companies may send people on site | `--as-of` (date), `--within-days` (default 30) | `frostline visitors report compliance` |

The check-in gate runs in the write transaction: induction
must be acknowledged (beforehand or with `--induction` at the
gate), the company must be approved, contractors need
unexpired insurance, and recorded-but-expired insurance blocks
any kind; suppliers need approval only. A badge is unique
among checked-in visits — one badge pool across sites — and
stays on the record after check-out, then becomes reusable;
the same person from the same company cannot be on site twice.
`walk-in` registers and checks in atomically, so a gate
refusal leaves no phantom expected visit. Check-in and
check-out cannot be future-dated, and check-out before
check-in is refused. Exactly at the expected departure is not
an overstay. There are no recurring passes: each visit is its
own record.

### `permits` — permits to work

Hazardous work runs under a permit (`PTW-YYYY-NNNN`): hazards
and controls are named on the draft, issuing holds the chamber
against overlapping live permits, and the acceptor starts work
only once every isolation point is applied. Expiry is derived
from the validity window, never a stored status.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `permits create` | Draft a permit to work | `--type`* (`hot_work`/`confined_space`/`electrical`/`working_at_height`/`cold_room_entry`/`other`), `--work`*, `--issuer`*, `--acceptor`*, `--from`*, `--until`* (UTC ISO), `--site`, `--chamber`, `--location` | `frostline permits create --type hot_work --chamber FZ-01 --work "Weld evaporator bracket" --issuer jo --acceptor sam --from 2026-12-27T08:00:00Z --until 2026-12-27T16:00:00Z` |
| `permits list` | List permits | `--status` (`draft`/`issued`/`active`/`suspended`/`closed`/`cancelled`), `--type`, `--site`, `--chamber`, `--search`, `--limit` (default 100) | `frostline permits list --status active` |
| `permits show NUMBER` | One permit with checklist and timeline | — | `frostline permits show PTW-2026-0001` |
| `permits hazard add NUMBER DESCRIPTION` | Name one hazard (draft only) | `--risk` (`low`/`medium`/`high`, default `medium`) | `frostline permits hazard add PTW-2026-0001 "Sparks near packaging" --risk high` |
| `permits control add NUMBER DESCRIPTION` | Add one control (draft only) | — | `frostline permits control add PTW-2026-0001 "Fire watch posted"` |
| `permits control confirm NUMBER ID` | Confirm one control is in place | `--by`*, `--at` | `frostline permits control confirm PTW-2026-0001 1 --by jo` |
| `permits isolation add NUMBER POINT` | Name one isolation point | `--method` (`lockout`/`tagout`/`valve_closed`/`blanked`/`other`, default `lockout`), `--lock` | `frostline permits isolation add PTW-2026-0001 "Evaporator fan breaker" --lock L-44` |
| `permits isolation apply NUMBER ID` | Record an isolation point made safe | `--by`*, `--at` | `frostline permits isolation apply PTW-2026-0001 1 --by sam` |
| `permits isolation restore NUMBER ID` | Record an isolation point restored | `--by`*, `--at` | `frostline permits isolation restore PTW-2026-0001 1 --by sam` |
| `permits issue NUMBER` | Issue a draft permit; holds the chamber | `--at` | `frostline permits issue PTW-2026-0001` |
| `permits accept NUMBER` | Acceptor accepts; work may start | `--by` (default: the named acceptor), `--at` | `frostline permits accept PTW-2026-0001` |
| `permits suspend NUMBER` | Suspend an active permit | `--reason`*, `--at` | `frostline permits suspend PTW-2026-0001 --reason "Alarm test"` |
| `permits resume NUMBER` | Resume a suspended permit | `--at` | `frostline permits resume PTW-2026-0001` |
| `permits extend NUMBER` | Extend a live permit's validity | `--until`*, `--reason`* | `frostline permits extend PTW-2026-0001 --until 2026-12-27T18:00:00Z --reason "Weld ran long"` |
| `permits close NUMBER` | Close with the handback | `--handback`*, `--by`, `--restore-isolations`, `--at` | `frostline permits close PTW-2026-0001 --handback "Area clear, fan running" --restore-isolations` |
| `permits cancel NUMBER` | Cancel a draft or issued permit | `--reason`* | `frostline permits cancel PTW-2026-0002 --reason "Job postponed"` |
| `permits report board` | Live permits judged against the clock | `--site`, `--chamber`, `--as-of` | `frostline permits report board` |
| `permits report alerts` | Expired and soon-expiring live permits | `--within-hours` (default 4), `--site`, `--chamber`, `--as-of` | `frostline permits report alerts --within-hours 2` |
| `permits report history` | Permits starting in a period | `--from`*, `--to`* (dates), `--site`, `--chamber`, `--limit` (default 500) | `frostline permits report history --from 2026-12-01 --to 2026-12-31` |

Issuer and acceptor must differ, and the validity window is
capped at fourteen days. A chamber's site is derived — naming
a different site conflicts — and decommissioned chambers and
closed sites are refused. Issue requires at least one hazard,
at least one control, and every control confirmed, and passes
the chamber conflict check: half-open windows, so a permit
starting exactly when another ends is allowed, drafts hold
nothing, and site-only permits never conflict. Accept
requires the named acceptor, a moment inside the window, and
every isolation point applied; restoring an isolation while
active is refused, and resume is refused if isolations were
restored while suspended or the window has expired. Close
requires a handback note and every applied isolation restored
— or `--restore-isolations` stamps the restoration as part of
the handback. Cancel is refused with isolations still
applied. Extension re-judges the conflict check and the
fourteen-day cap. The board reports each live permit's
`window_state` (`not_yet_valid`/`live`/`expired`) and minutes
remaining. There is no permit-holder crew list or gas-test
record; the acceptor is one named person.

### `documents` — document register and retention

Controlled documents (`DOC-YYYY-NNNN`) move through review to
approval; retention is policy per category, and the
disposition due date is derived from the obsolete date, so
tightening a policy re-judges the whole register. A legal
hold blocks disposition whatever the dates say.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `documents policy set CATEGORY` | Set a category retention policy | `--years`* (1–100), `--action`* (`destroy`/`archive`/`review`, from the retention policy; no default), `--description` | `frostline documents policy set PROCEDURE --years 7 --action archive` |
| `documents policy list` | List retention policies | — | `frostline documents policy list` |
| `documents create TITLE` | Register a new document | `--category`*, `--owner`*, `--site`, `--review-months` (1–120, default 12), `--summary` | `frostline documents create "Chamber defrost procedure" --category PROCEDURE --owner qa.lead --site NORTH` |
| `documents list` | List documents | `--status` (`draft`/`in_review`/`approved`/`obsolete`), `--category`, `--site`, `--owner`, `--limit` (default 200) | `frostline documents list --status approved` |
| `documents show NUMBER` | One document and its versions | — | `frostline documents show DOC-2026-0001` |
| `documents update NUMBER` | Edit a draft or in-review document | `--title`, `--category`, `--owner`, `--site`, `--clear-site`, `--review-months` | `frostline documents update DOC-2026-0001 --owner qa.deputy` |
| `documents version add NUMBER` | Add a new version | `--summary`*, `--author` | `frostline documents version add DOC-2026-0001 --summary "Revised defrost interval"` |
| `documents version list NUMBER` | List a document's versions | — | `frostline documents version list DOC-2026-0001` |
| `documents submit NUMBER` | Submit a draft for review | — | `frostline documents submit DOC-2026-0001` |
| `documents return NUMBER` | Return a document to draft | `--reason` | `frostline documents return DOC-2026-0001 --reason "Needs the new interval"` |
| `documents approve NUMBER` | Approve an in-review document | `--by`*, `--effective` (date; default today) | `frostline documents approve DOC-2026-0001 --by ops.manager` |
| `documents obsolete NUMBER` | Retire a document | `--reason`*, `--on` (date; default today) | `frostline documents obsolete DOC-2026-0001 --reason "Replaced"` |
| `documents hold NUMBER` | Place a legal hold | `--reason`* | `frostline documents hold DOC-2026-0001 --reason "Claim CLM-2026-0004"` |
| `documents release-hold NUMBER` | Release a legal hold | `--reason`* | `frostline documents release-hold DOC-2026-0001 --reason "Claim settled"` |
| `documents dispose NUMBER` | Record final disposition | `--method`* (`destroy`/`archive`), `--by`*, `--on` (date; default today) | `frostline documents dispose DOC-2026-0001 --method destroy --by qa.lead` |
| `documents ack-require NUMBER WORKER...` | Require workers to acknowledge | — | `frostline documents ack-require DOC-2026-0001 W-101 W-102` |
| `documents ack NUMBER WORKER` | Acknowledge the current version | — | `frostline documents ack DOC-2026-0001 W-101` |
| `documents report review-due` | Reviews overdue or upcoming | `--as-of` (date), `--within-days` (default 30) | `frostline documents report review-due --within-days 60` |
| `documents report disposition` | Disposition due, held, or without policy | `--as-of` (date), `--within-days` (default 0) | `frostline documents report disposition` |
| `documents report acknowledgements` | Acknowledgement compliance | `--number`, `--outstanding` | `frostline documents report acknowledgements --outstanding` |
| `documents report summary` | Register counts by status and category | — | `frostline documents report summary` |

Approval stamps the effective date and the next review date
(effective plus the review period, clamped to month end).
Adding a version to an approved document returns it to draft
for a fresh review cycle and clears the approval stamp;
acknowledgements of the old version stay as history, not
current compliance. An obsolete document cannot be revised.
Disposition is refused when the document is not obsolete,
held, in a category with no retention policy, or before its
due date (obsolete date plus the policy years, 29 February
clamped to the 28th); a category with no policy is never
disposable and surfaces in the disposition report as
`no_retention_policy` rather than disappearing.
Acknowledgements apply to approved documents only, one
requirement per active worker per version; requiring again is
idempotent and counted as skipped, and a repeat
acknowledgement conflicts. The register stores metadata
only — the document files themselves live elsewhere.

### `risks` — risk register and assessments

Risks (`RSK-YYYY-NNNN`) are scored likelihood × impact on a
5×5 matrix: the inherent score at identification, then a
residual score crediting the controls in place. The effective
score — residual once assessed, inherent before — drives
ordering, band filters, and the heat map.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `risks create CATEGORY TITLE` | Register a new risk | `--likelihood`* (1–5), `--impact`* (1–5), `--owner`*, `--description`, `--cause`, `--consequence`, `--site`, `--chamber`, `--identified-by`, `--identified-on` (date), `--review-interval-days` (default 90) | `frostline risks create temperature "Compressor failure in FZ-01" --likelihood 3 --impact 5 --owner maintenance --chamber FZ-01` |
| `risks list` | List risks, highest effective score first | `--status` (`identified`/`assessed`/`treating`/`monitoring`/`accepted`/`closed`), `--category`, `--owner`, `--site`, `--chamber`, `--band` (`low`/`medium`/`high`/`extreme`), `--min-score` (1–25), `--search`, `--limit` (default 100) | `frostline risks list --band extreme` |
| `risks show NUMBER` | One risk with controls, actions, reviews | — | `frostline risks show RSK-2026-0001` |
| `risks assess NUMBER` | First residual assessment, crediting controls | `--likelihood`*, `--impact`*, `--by`, `--note`, `--on` (date) | `frostline risks assess RSK-2026-0001 --likelihood 2 --impact 5 --by qa-lead --note "Standby covers single failure"` |
| `risks review NUMBER` | Periodic review: re-judge residual factors | `--likelihood`*, `--impact`*, `--by`, `--note`, `--on` (date) | `frostline risks review RSK-2026-0001 --likelihood 2 --impact 4` |
| `risks control add NUMBER DESCRIPTION` | Record a control | `--kind` (`preventive`/`detective`/`corrective`, default `preventive`), `--effectiveness` (`effective`/`partial`/`ineffective`/`untested`, default `untested`), `--status` (`active`/`planned`/`retired`, default `active`), `--owner` | `frostline risks control add RSK-2026-0001 "Standby compressor auto-start" --effectiveness partial` |
| `risks control list NUMBER` | List a risk's controls | `--status` | `frostline risks control list RSK-2026-0001` |
| `risks control retire ID` | Retire a control | — | `frostline risks control retire 3` |
| `risks action add NUMBER DESCRIPTION` | Add a treatment action | `--owner`*, `--due`* (date), `--target-likelihood` (1–5), `--target-impact` (1–5) | `frostline risks action add RSK-2026-0001 "Second standby unit" --owner engineering --due 2027-03-31 --target-likelihood 1 --target-impact 5` |
| `risks action list NUMBER` | List a risk's treatment actions | `--status` (`open`/`in_progress`/`completed`/`cancelled`) | `frostline risks action list RSK-2026-0001` |
| `risks action start ID` | Start an open action | — | `frostline risks action start 2` |
| `risks action complete ID` | Complete an action | `--note`, `--at` | `frostline risks action complete 2 --note "Commissioned"` |
| `risks action cancel ID` | Cancel an action with a reason | `--reason`* | `frostline risks action cancel 2 --reason "Superseded"` |
| `risks treat NUMBER` | Start treatment (needs an open action) | — | `frostline risks treat RSK-2026-0001` |
| `risks monitor NUMBER` | Start monitoring settled treatment | — | `frostline risks monitor RSK-2026-0001` |
| `risks accept NUMBER` | Accept the residual score deliberately | `--by`*, `--note`* | `frostline risks accept RSK-2026-0001 --by ops.manager --note "Residual within appetite"` |
| `risks close NUMBER` | Close a monitored or accepted risk | `--note` | `frostline risks close RSK-2026-0001` |
| `risks reopen NUMBER` | Reopen a closed or accepted risk | `--reason`* | `frostline risks reopen RSK-2026-0001 --reason "Standby unit decommissioned"` |
| `risks owner NUMBER OWNER` | Reassign the risk owner | — | `frostline risks owner RSK-2026-0001 engineering` |
| `risks review-interval NUMBER DAYS` | Change the review cadence in days | — | `frostline risks review-interval RSK-2026-0001 30` |
| `risks report heat-map` | 5×5 matrix counts by effective score | `--site`, `--chamber`, `--category`, `--include-closed` | `frostline risks report heat-map` |
| `risks report overdue-reviews` | Risks past their review date | `--as-of` (date), `--owner` | `frostline risks report overdue-reviews` |
| `risks report overdue-actions` | Treatment actions past their due date | `--as-of` (date), `--owner` | `frostline risks report overdue-actions` |
| `risks report top` | Highest effective scores still carried | `--limit` (default 10) | `frostline risks report top --limit 5` |

Categories are `temperature`, `equipment`, `safety`,
`quality`, `security`, `operational`, `compliance`,
`environmental`, `financial`, and `people`. Bands run low
(1–4), medium (5–9), high (10–14), and extreme (15–25). The
workflow is `identified` → `assessed` → `treating` (needs at
least one open action) → `monitoring` (actions settled, at
least one completed) → `closed`; `accepted` from assessed,
treating, or monitoring needs a named accepter and a reason
with no actions open, and stays on the review cycle, so
accepted risks still appear in overdue reviews. Reopening a
closed or accepted risk returns it to treating and
reschedules the next review one interval out. Each assessment
and review appends a history row and reschedules the next
review from its date; backdating before identification or the
previous review, and future dates, are refused. The first
review falls due one interval after identification, even
before assessment. The residual score is operator-judged, not
derived from control effectiveness — controls inform the
judgement, and there is no appetite policy gating who may
accept an extreme risk.

## Service levels

One service-level row per customer: dispatch lead time in whole
hours, an OTIF (on-time-in-full) target, and an excursion-exposure
tolerance in whole minutes. Targets are exact integers — OTIF is
stored in basis points (9500 = 95.00%) and compared with integer
arithmetic, so rounding never hides a breach. Targets come from
the customer agreement; there are no defaults. A customer with no
configured row has no targets, is flagged `configured: false`, and
is never judged: evaluation reports `status: not_configured` with
`met` empty, and breach reports count such customers separately
(`customers_not_configured`) instead of scoring them against a
contract nobody signed.

### `sla` — customer service levels and breaches

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `sla set CUSTOMER` | Create or update a service level (first set must state all three targets from the agreement, no defaults; later partial updates keep stored values) | `--lead-hours`, `--otif-target` percent e.g. `97.5`, `--excursion-tolerance-minutes`, `--effective-from`, `--note` | `frostline sla set ACME --lead-hours 12 --otif-target 97.5 --excursion-tolerance-minutes 60` |
| `sla show CUSTOMER` | One customer's targets, empty until set | — | `frostline sla show ACME` |
| `sla list` | Configured service levels only | `--limit` (200) | `frostline sla list` |
| `sla clear CUSTOMER` | Delete the row, leaving no targets (not judged) | — | `frostline sla clear ACME` |
| `sla evaluate CUSTOMER` | Evaluate one customer over a period (unconfigured: `not_configured`, not judged) | `--from`, `--to` (inclusive; default last 30 days ending today) | `frostline sla evaluate ACME --from 2026-12-01 --to 2026-12-31` |
| `sla breaches` | Breaches across configured customers, worst severity first; unconfigured counted separately | `--from`, `--to`, `--all` (full evaluations in JSON) | `frostline sla breaches --from 2026-12-01` |

Setting a level for a closed customer is refused. `--otif-target`
accepts at most two decimals (`97.5`, `97.55`) and is rejected,
never rounded, beyond that. Every set/clear is audited
(`sla.set` / `sla.clear`).

Evaluation is computed from operational records, never stored:
dispatch punctuality against the promised time
(`requested_ship_at`, or order creation plus the contracted lead
hours when no promise was recorded), lead-time compliance, fill
rate, OTIF against target, open orders already past their promise,
and excursion exposure — excursion minutes overlapping the period
(clipped at its bounds, open excursions counted to now) in
chambers where the customer *currently* holds stock. That
placement basis is stated in the output (`placement_basis`); stock
moved after an excursion does not reconstruct historical exposure.
Severity: an OTIF gap over 10 points is `critical`, over 5
`major`; exposure beyond twice the tolerance is `critical`.

### `portal` — customer portal bundles and statement packs

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `portal export CUSTOMER DIRECTORY` | Write a send-as-is SLA bundle for one customer | `--from`, `--to` (SLA period, default last 30 days), `--overwrite` | `frostline portal export ACME bundles/acme-2026-12` |
| `portal verify DIRECTORY` | Re-check every bundle file against the manifest; exits `1` on tampering or missing files | — | `frostline portal verify bundles/acme-2026-12` |
| `portal pack CUSTOMER DIRECTORY` | Export a monthly statement pack | `--month YYYY-MM` or `--from`/`--to` (default: previous calendar month), `--overwrite` | `frostline portal pack ACME packs/acme-2026-12 --month 2026-12` |
| `portal verify-pack DIRECTORY` | Verify a statement pack against its manifest | — | `frostline portal verify-pack packs/acme-2026-12` |
| `portal summary CUSTOMER` | Customer period summary without writing a pack | `--month` or `--from`/`--to` | `frostline portal summary ACME --month 2026-12` |
| `portal packs` | List registered statement packs | `--customer`, `--limit` (200), `--offset` | `frostline portal packs --customer ACME` |
| `portal show-pack NUMBER` | One registered statement pack | — | `frostline portal show-pack PACK-2026-0001` |
| `portal coverage` | Statement-pack coverage by customer | `--month` or `--from`/`--to` | `frostline portal coverage --month 2026-12` |

The SLA bundle is a directory holding `portal.json` (customer,
contract, SLA evaluation, stock, open orders, invoices),
`stock.csv`, `open_orders.csv`, `invoices.csv` (with outstanding
balance in cents), `sla_summary.csv`, and `manifest.json` with the
SHA-256 and size of every file. CSV cells are protected against
formula injection. Exporting into a non-empty directory is
refused without `--overwrite`, and the export itself is audited
(`portal.export`).

A statement pack is everything a customer needs to reconcile one
period: the statement (opening balance, entries, closing and net
owed), invoices issued in the period with their lines, invoices
still open at period end with balances as of period end (later
payments do not rewrite them), credit notes, payments, a storage
summary (unit-days and handling, lot by lot), and the SLA
summary — as `statement.json`, `statement.txt`, CSV extracts, and
a `manifest.json` checksumming every file. The pack is
deterministic: no file carries a generation timestamp or the pack
number, so regenerating over unchanged data is byte-identical and
reuses the registered `PACK-YYYY-NNNN` number; only contents that
actually moved register a new pack, leaving the older one as
history. Balances come from the statement, the single source —
the pack never recomputes them. If SLA tables are absent the
summary says `available: false` instead of inventing targets.
`--month` and `--from`/`--to` cannot be combined, and a partial
`--from` without `--to` is refused. `coverage` is the month-end
checklist: every non-closed customer with whether a pack exists
for the period, and the missing list.

Access to whatever serves those bundles is gated by per-customer
tokens under `portal token`:

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `portal token create CUSTOMER` | Issue a token, shown exactly once | `--label`, repeatable `--scope` (`statements`/`invoices`/`sla`, default all), `--expires` or `--valid-days` (admin-chosen, 1–3650), `--daily-limit`* (granted requests per UTC day, stated by the issuing admin for this customer; no default) | `frostline portal token create ACME --label "AP system" --scope statements --valid-days 90 --daily-limit 250` |
| `portal token list` | List tokens (metadata only) | `--customer`, `--status` (`active`/`revoked`), `--limit` (200), `--offset` | `frostline portal token list --customer ACME` |
| `portal token show ID` | One token's metadata | — | `frostline portal token show 3` |
| `portal token revoke ID` | Revoke a token (idempotent) | `--reason` | `frostline portal token revoke 3 --reason "staff change"` |
| `portal token verify TOKEN` | Judge a presented token; exits `0` granted, `1` denied | `--scope`* , `--resource` (what is being fetched, for the log) | `frostline portal token verify flp_… --scope statements --resource PACK-2026-0001` |
| `portal token log` | Access attempts, newest first | `--token`, `--customer`, `--outcome` (`granted`/`denied`), `--limit` (200), `--offset` | `frostline portal token log --outcome denied` |
| `portal token usage` | Daily usage against limits | `--customer`, `--date` (UTC day, default today) | `frostline portal token usage --customer ACME` |
| `portal token expiring` | Active tokens expired or expiring soon | `--within-days` (30) | `frostline portal token expiring --within-days 14` |

Only the token's SHA-256 hash is stored, with a short non-secret
prefix for identification; listings and reports never show the
hash, so a token lost at creation is revoked and reissued, never
recovered. Closed customers cannot be issued tokens, and their
existing tokens stop verifying; suspended customers' tokens still
verify. `verify` never raises for a bad token — it answers
`ok: false` with a reason (`unknown_token`, `revoked`, `expired`,
`customer_closed`, `scope_not_granted`, `rate_limited`) — and
every attempt, granted or denied, lands in the append-only access
log. Granted requests spend the token's per-UTC-day limit;
denied ones spend nothing. Rotation is revoke plus create.

## Energy

Meters, cumulative readings, flat tariffs, and cost allocation.
Readings are the cumulative dial value in exact integer milli-kWh,
so period consumption is integer subtraction, never a float
estimate. A tariff is a flat cents-per-kWh price with an effective
window; time-of-use bands are deliberately not modelled, because
cumulative dial readings cannot say how much energy fell in a peak
band and pricing bands from them would invent data.

### `energy meter` — meter registry

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `energy meter add CODE NAME` | Register a meter against exactly one chamber or one site | `--chamber` xor `--site`, `--serial`, `--installed-on`, `--note` | `frostline energy meter add M-FZ01 "Freezer 1 meter" --chamber FZ-01` |
| `energy meter list` | List meters with reading count and last reading | `--status` (`active`/`retired`), `--chamber`, `--site`, `--limit` | `frostline energy meter list --status active` |
| `energy meter show CODE` | One meter | — | `frostline energy meter show M-FZ01` |
| `energy meter retire CODE` | Retire a meter (terminal) | `--on` retirement date | `frostline energy meter retire M-FZ01 --on 2026-12-31` |

Linking to a decommissioned chamber or a closed site is refused.
Record the final reading before retiring: readings on a retired
meter are refused, so register the replacement as a new meter.

### `energy reading` — cumulative meter readings

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `energy reading add METER` | Record a cumulative dial reading | `--kwh` e.g. `1234.567` (max 3 decimals, rejected not rounded) or `--milli-kwh`, `--at` timestamp, `--kind` (`normal`/`reset`/`replacement`), `--note` | `frostline energy reading add M-FZ01 --kwh 48210.500 --at 2026-12-01T00:00:00Z` |
| `energy reading list METER` | Readings, newest first | `--limit` | `frostline energy reading list M-FZ01` |

A `normal` dial only moves forward: a value below the previous
reading (or above the next one, when backdating) is rejected
instead of silently going negative, future readings are refused,
and re-recording the identical value at the same timestamp is
idempotent while a different value at that timestamp conflicts.
`reset`/`replacement` establishes a new baseline and contributes
no consumption itself: record the old dial's final value as
`normal` first, then the new dial's starting value as
`reset`/`replacement`. Consumption between the last old reading
and an unrecorded reset is unmetered and is never invented.

### `energy tariff` — flat energy tariffs

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `energy tariff add CODE NAME` | Register a tariff | `--cents-per-kwh`*, `--from`*, `--to`, `--note` | `frostline energy tariff add STD-2026 "Standard 2026" --cents-per-kwh 18 --from 2026-01-01` |
| `energy tariff list` | List tariffs | — | `frostline energy tariff list` |

### `energy consumption` / `allocate` / `efficiency` — period reports

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `energy consumption METER` | One meter's consumption for a period, with coverage honesty | `--from`*, `--to`* | `frostline energy consumption M-FZ01 --from 2026-12-01 --to 2026-12-31` |
| `energy allocate` | Allocate each meter's period cost to customers by stored unit-days | `--from`*, `--to`*, `--tariff` (default: resolved at period start), `--meter` (one meter only) | `frostline energy allocate --from 2026-12-01 --to 2026-12-31` |
| `energy efficiency` | Milli-kWh per unit-day by chamber, chamber kind, and site meter, vs the preceding equal-length period | `--from`*, `--to`* | `frostline energy efficiency --from 2026-12-01 --to 2026-12-31` |

Consumption uses the last reading at or before the period start
as its baseline and sums every segment up to the last in-period
reading (a reading exactly at the midnight after the period end
counts as the closing boundary). With no baseline, the first
in-period reading becomes the baseline and the result is flagged
`complete: false` with its real coverage window instead of
pretending the whole period was metered; `complete` means a
baseline at or before the start plus a reading on the end date or
at the closing midnight.

Allocation reconstructs unit-days lot by lot from the movement
ledger — the same end-of-day snapshot and per-lot zero clamp
storage billing uses — so a move between chambers shifts later
unit-days to the destination. Site meters pool all chambers
currently assigned to the site. Shares are whole cents by the
largest-remainder method (ties by customer code), so allocated
cents sum to the meter cost exactly; cost with no unit-days
behind it is reported as `unallocated_cents`, never spread over
nobody, and each meter row carries its coverage flags. Efficiency
ratios are half-up whole milli-kWh per unit-day with the
underlying consumption and unit-days beside them; zero unit-days
yields a null ratio, not a fabricated number.

## Insight

### `report` — operational reports

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `report dashboard` | Site summary: chambers, excursions, occupancy, stock, orders, receipts, unpaid | `--date` | `frostline report dashboard` |
| `report occupancy` | Capacity and utilization per chamber (uncapacitated kept separate) | — | `frostline report occupancy` |
| `report compliance` | Readings in range and excursion minutes per chamber | `--from`, `--to` (inclusive) | `frostline report compliance --from 2026-12-01 --to 2026-12-31` |
| `report throughput` | Units received/picked/shipped per day | `--from`, `--to` (inclusive) | `frostline report throughput --from 2026-12-01 --to 2026-12-31` |
| `report statement [CUSTOMER]` | Customer stock statement (all customers if omitted) | — | `frostline report statement ACME` |
| `report valuation` | Units and weight by customer, temperature class, chamber | — | `frostline report valuation` |

### `report-subscriptions` — scheduled report subscriptions

Frostline schedules and ledgers recurring reports; it does not
send mail. An operator script polls `due`, produces each report
with the `report` commands above, sends it, and calls `mark-run`
so the ledger records the period covered. Times are UTC.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `report-subscriptions create NAME` | Register a subscription | `--report` (required: `dashboard`/`occupancy`/`compliance`/`throughput`/`statement`/`valuation`), `--cadence` (required: `daily`/`weekly`/`monthly`), `--recipient EMAIL` (required, repeatable), `--format` (`json`/`csv`, default `json`), `--weekday` (weekly: `monday`..`sunday` or `0`-`6`), `--day-of-month` (monthly: 1-31, clamped), `--send-time` (UTC `HH:MM`, default `06:00`), `--start-on` (earliest due date), `--at` | `frostline report-subscriptions create "morning occupancy" --report occupancy --cadence daily --recipient ops@example.com` |
| `report-subscriptions list` | List subscriptions | `--status` (`active`/`paused`), `--report`, `--cadence`, `--limit` (200), `--offset` | `frostline report-subscriptions list --status active` |
| `report-subscriptions show ID` | Show one subscription | — | `frostline report-subscriptions show 1` |
| `report-subscriptions pause ID` / `resume ID` | Pause or resume scheduling | `--at` | `frostline report-subscriptions pause 1` |
| `report-subscriptions due` | Subscriptions due now, with the period each run covers | `--at`, `--limit` (200) | `frostline report-subscriptions due` |
| `report-subscriptions mark-run ID` | Ledger a completed run and advance the schedule | `--at`, `--note` | `frostline report-subscriptions mark-run 1 --note "sent to ops"` |
| `report-subscriptions runs` | Run ledger, newest first | `--subscription ID`, `--limit` (200), `--offset` | `frostline report-subscriptions runs --subscription 1` |

Names are unique case-insensitively, and recipients (1-20) are
validated, lower-cased, and de-duplicated. A weekly subscription
carries a weekday and a monthly one a day of month (the 31st
clamps to February 28/29); a daily one carries neither. The next
due moment is maintained on the row: `due` lists active
subscriptions whose moment has arrived, oldest first, each with
the exact period a run marked now would cover. Periods tile with
no gaps — a late mark stretches back to where the previous run
stopped, so one catch-up run settles every missed period, and
the next due lands strictly after the mark. Paused periods are
skipped, not caught up, and resuming never reschedules a period
the ledger already covers. `mark-run` refuses while paused,
before the due moment, or for an already-covered period, and
double-marking is race-safe: exactly one caller wins.

### `api-keys` — integration API keys

Operator-issued credentials for integrations (a WMS sync, a
reporting job), not customer-scoped like portal tokens. A key is
shown exactly once at creation; only its SHA-256 hash is kept.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `api-keys create NAME` | Issue a key (shown once) | `--scope` (repeatable: `read`/`write`/`admin`, default `read` only — least privilege; the admin states any wider scope), `--expires` (admin-chosen, UTC ISO), `--valid-days` (admin-chosen, 1-3650; maximum is site security policy) | `frostline api-keys create wms-sync --scope read --scope write --valid-days 180` |
| `api-keys list` | List keys (metadata only, never the hash) | `--status` (`active`/`revoked`), `--limit` (200), `--offset` | `frostline api-keys list --status active` |
| `api-keys show ID` | Show one key | — | `frostline api-keys show 3` |
| `api-keys revoke ID` | Revoke a key (idempotent; first stamp stands) | `--reason` | `frostline api-keys revoke 3 --reason "vendor rotated"` |
| `api-keys verify KEY` | Verify a presented key; exits 0 granted, 1 denied | `--scope` (`read`/`write`/`admin`, default `read`) | `frostline api-keys verify flk_... --scope write` |
| `api-keys expiring` | Active keys expired or expiring soon, soonest first | `--within-days` (30) | `frostline api-keys expiring --within-days 14` |

Names are unique case-insensitively and never recycled, even
after revocation — rotation is revoke plus create under a new
name. Scopes form a hierarchy at verification: `admin` implies
`write` implies `read`, so an admin-only key reads and a read key
never writes. `--expires` and `--valid-days` are mutually
exclusive, a key born expired is refused, and the expiry moment
itself is out. Verification never raises for a bad key: it
reports `unknown_key`, `not_yet_valid`, `revoked`, `expired`, or
`scope_not_granted`, judged inside the write transaction with a
constant-time hash comparison. A granted verification increments
the usage counter and stamps last use (never rewinding it);
denied presentations change neither. There is no per-key rate
limit or access log — the counter and last-used stamp are the
evidence, deliberately lighter than portal tokens.

### `retention` — data-retention policies for operational logs

Retention sweeps delete old rows from a fixed allowlist of
operational logs — `portal_access_log`,
`webhook_delivery_attempts`, and `readings` — and nothing else.
The audit log and every financial table are unreachable here by
construction, not by configuration.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `retention list` | Every sweepable target with its policy and counts | `--at` | `frostline retention list` |
| `retention show TARGET` | Show one target's policy | — | `frostline retention show portal_access_log` |
| `retention set TARGET` | Create or update a policy (new policies start active; updating keeps status) | `--days` (required, 1-36500), `--note`, `--at` | `frostline retention set portal_access_log --days 90` |
| `retention pause TARGET` / `resume TARGET` | Pause or resume a policy; sweeps skip paused targets | `--at` | `frostline retention pause portal_access_log` |
| `retention preview [TARGET]` | Dry run: counts a sweep would act on | `--days` (size an unconfigured horizon for the named target), `--at` | `frostline retention preview readings --days 730` |
| `retention sweep [TARGET]` | Delete rows past each active policy's horizon | `--batch-size` (1000, 1-10000), `--max-batches`, `--note`, `--at` (never future) | `frostline retention sweep --batch-size 500` |
| `retention sweeps` | Sweep ledger, newest first | `--target`, `--limit` (200), `--offset` | `frostline retention sweeps --target portal_access_log` |

Always preview before the first sweep of a new policy. A row
exactly `retain_days` old is kept; only strictly older rows go,
in bounded batches, each its own transaction, so the write lock
is never held throughout — a `truncated` flag says the batch cap
stopped the sweep early. Webhook attempts go only once their
delivery is terminal (`delivered`/`failed`); attempts under a
pending delivery are retry evidence and stay however old. Sensor
`readings` are archive-counts only: preview sizes how many rows
an archive would cover and sweep skips them (`archive_only`),
because readings are the cold-chain evidence behind excursion
verdicts. Each swept target lands a ledger row and an audit entry
— a zero-delete sweep still ledgers — and naming an unconfigured
target is a typed error, not a silent no-op. Nothing runs
automatically: an operator script or cron calls `retention sweep`.

### `operators` — operator accounts and login sessions

Named human accounts with roles (`admin` over `operator` over
`viewer`). Passwords are stored only as PBKDF2-HMAC-SHA256 digests;
a successful login issues a session token (`fls_...`) shown exactly
once, of which only the SHA-256 hash is kept.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `operators create USERNAME` | Create an account | `--password`* (at least 10 characters), `--role`* (`viewer`/`operator`/`admin`; no default), `--display-name` | `frostline operators create sam.reed --password '...' --role admin` |
| `operators list` | List operators | `--status` (`active`/`disabled`), `--role`, `--limit` (200), `--offset` | `frostline operators list --status active` |
| `operators show USERNAME` | Show one operator | — | `frostline operators show sam.reed` |
| `operators disable USERNAME` | Disable and revoke all their sessions | `--reason` | `frostline operators disable sam.reed --reason "left the company"` |
| `operators enable USERNAME` | Re-enable a disabled operator | — | `frostline operators enable sam.reed` |
| `operators set-role USERNAME ROLE` | Change an operator's role | — | `frostline operators set-role sam.reed admin` |
| `operators unlock USERNAME` | Clear a login lockout | — | `frostline operators unlock sam.reed` |
| `operators reset-password USERNAME` | Admin password reset (revokes sessions) | `--password` (required) | `frostline operators reset-password sam.reed --password '...'` |
| `operators change-password USERNAME` | Change a password, proving the current one | `--current-password`, `--new-password` (both required) | `frostline operators change-password sam.reed --current-password '...' --new-password '...'` |
| `operators login USERNAME` | Log in; prints the session token once; exits 0 accepted, 1 denied | `--password` (required), `--valid-hours`* (session lifetime stated by the operator per site security policy; no default, maximum 720) | `frostline operators login sam.reed --password '...' --valid-hours 8` |
| `operators verify-session TOKEN` | Verify a session token; exits 0 granted, 1 denied | `--role` (minimum role required) | `frostline operators verify-session fls_... --role operator` |
| `operators logout TOKEN` | Revoke the presented session (idempotent) | — | `frostline operators logout fls_...` |
| `operators sessions` | List sessions | `--username`, `--status` (`active`/`revoked`), `--limit` (200), `--offset` | `frostline operators sessions --username sam.reed` |
| `operators revoke-session ID` | Admin-revoke one session by id | `--reason` | `frostline operators revoke-session 7 --reason "lost laptop"` |
| `operators history` | Login audit, newest first | `--username`, `--outcome` (`success`/`denied`), `--limit` (200), `--offset` | `frostline operators history --username sam.reed` |

Usernames are 3-64 characters of lower-case letters, digits, `.`,
`_`, or `-`, unique case-insensitively, and never recycled, even
after disabling. Login never raises for bad credentials: it reports
`unknown_user`, `bad_password`, `disabled`, or `locked`, and an
unknown username still pays one PBKDF2 verification so timing does
not reveal which names exist. Passwords of at least 10 characters
and a lockout after five consecutive failures for fifteen minutes
are site security policy — no law or standard sets these numbers,
and they are not adjustable at runtime. Attempts during the lock
are logged but neither extend it nor count, and a success, an
expired lock, or
`unlock` resets the count. Every login presentation — including
unknown usernames — lands in the append-only login audit behind
`history`. Session verification judges the operator's current
status and role (the hierarchy applies, so an admin session passes
an `operator` check) and reports `unknown_session`,
`not_yet_valid`, `revoked`, `expired`, `operator_disabled`, or
`role_not_granted`; a granted check stamps last-seen, never
rewinding it. Disabling an account and changing or resetting its
password revoke all its live sessions. Passwords passed as
arguments are visible in shell history and process listings —
prefer a secrets manager or an interactive wrapper in production.
There is no MFA and no per-address throttling; the lockout is
per-account.

### `flags` — feature flags

Switches for behaviour being introduced gradually, with a
percentage rollout and per-site/customer overrides. Flags are
created off at 0% unless told otherwise.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `flags create KEY` | Create a flag | `--description`, `--enabled` (start with the switch on), `--rollout` (0-100, default 0) | `frostline flags create new-picking-flow --description "Wave picking v2"` |
| `flags list` | List flags | `--enabled` / `--disabled`, `--limit` (200), `--offset` | `frostline flags list --enabled` |
| `flags show KEY` | Show one flag with its overrides | — | `frostline flags show new-picking-flow` |
| `flags update KEY` | Change description, switch, or rollout (only passed fields) | `--description`, `--enable` / `--disable`, `--rollout` | `frostline flags update new-picking-flow --enable --rollout 25` |
| `flags override KEY TYPE CODE` | Force one site or customer on or off | `TYPE` is `site`/`customer`; `--on` / `--off` (one required) | `frostline flags override new-picking-flow customer ACME --on` |
| `flags override-remove KEY TYPE CODE` | Drop an override (idempotent) | — | `frostline flags override-remove new-picking-flow customer ACME` |
| `flags overrides KEY` | List a flag's overrides | — | `frostline flags overrides new-picking-flow` |
| `flags evaluate KEY` | Judge a flag for a subject; exits 0 on, 1 off | `--subject`, `--site`, `--customer` | `frostline flags evaluate new-picking-flow --customer ACME` |
| `flags evaluate-all` | Judge every flag for a subject | `--subject`, `--site`, `--customer` | `frostline flags evaluate-all --site NORTH` |
| `flags history KEY` | A flag's change history, newest first | `--limit` (200), `--offset` | `frostline flags history new-picking-flow` |

Keys are canonical lower-case (for example `new-picking-flow`, at
most 80 characters) and unique case-insensitively. Evaluation
precedence is total: a customer override decides outright, then a
site override, then the master switch (`flag_disabled` means off
for everyone whatever the percent says), then the rollout — the
subject's deterministic hash bucket (0-99) must fall below the
percent. The bucket is stable across calls and restarts, and
raising the percent only ever adds subjects. The subject defaults
to the customer code, then the site code; below 100% with no
subject the answer is off (`rollout_no_subject`), and at 100% the
reason is `enabled`. Reasons are machine-readable
(`customer_override_on`/`_off`, `site_override_on`/`_off`,
`flag_disabled`, `enabled`, `rollout_in`, `rollout_out`,
`rollout_no_subject`, `unknown_flag`) — an unknown flag evaluates
off rather than raising, so a flag check never crashes the
operation it gates. Overrides name a site or customer that must
exist, force on or off regardless of switch and rollout, and
re-setting the same value is a no-op. Every mutation appends a
history row and an audit entry in the same transaction; a no-op
update writes neither. There is no flag deletion — disable is the
path, and the history stays answerable.

### `templates` — notification message templates

Versioned wording for outbound messages, one template per key and
channel (`email`, `sms`, or `webhook`). Frostline renders wording;
it does not send it, so delivery and any HTML escaping at the
sender's layer stay with operator tooling.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `templates create KEY CHANNEL` | Create a template at version 1 | `--subject` (required for email, forbidden for SMS, optional for webhook), `--body` (required), `--description` | `frostline templates create excursion-alert email --subject "Chamber {chamber} is warm" --body "Chamber {chamber} is at {temperature} C."` |
| `templates list` | List templates | `--channel`, `--status` (`active`/`archived`), `--limit` (200), `--offset` | `frostline templates list --channel email --status active` |
| `templates show KEY CHANNEL` | Show one template and its versions | `--version` (show that version's wording) | `frostline templates show excursion-alert email --version 1` |
| `templates revise KEY CHANNEL` | Save new wording as the next version | `--subject`, `--body`, `--description`, `--note` | `frostline templates revise excursion-alert email --body "Chamber {chamber} is now {temperature} C." --note "shorter alert"` |
| `templates versions KEY CHANNEL` | Every saved wording, oldest first | `--limit` (200), `--offset` | `frostline templates versions excursion-alert email` |
| `templates rollback KEY CHANNEL VERSION` | Point the template back at an older version | — | `frostline templates rollback excursion-alert email 1` |
| `templates archive KEY CHANNEL` | Retire a template; history kept, rendering refused | — | `frostline templates archive excursion-alert email` |
| `templates reactivate KEY CHANNEL` | Bring an archived template back | — | `frostline templates reactivate excursion-alert email` |
| `templates render KEY CHANNEL` | Render strictly with placeholder values | `--var NAME=VALUE` (repeatable), `--version` | `frostline templates render excursion-alert email --var chamber=FZ-01 --var temperature=-8.5` |
| `templates preview KEY CHANNEL` | Render with `<name>` markers for missing variables | `--var NAME=VALUE` (repeatable), `--version` | `frostline templates preview excursion-alert email --var chamber=FZ-01` |

Keys are canonical lower-case, start with a letter, and are unique
per channel case-insensitively. Placeholders are `{name}` with a
lower-case name; `{{` and `}}` are literal braces, which is how a
JSON webhook body escapes its own braces. Format specs, attribute
access, empty or positional placeholders, and stray braces are
refused when wording is saved, never discovered at send time. A
version stores its placeholder list beside its subject and body.
Email requires a subject, SMS forbids one and caps the body at
1,600 characters (rendered SMS results also report character and
segment counts), and a webhook subject is an optional event name.

Versions are immutable. `revise` appends the next version and
moves the current pointer; fields left out keep their current
values, identical wording saves no version, and a description-only
change updates the register alone. `rollback` moves only the
pointer, so the versions rolled away from stay saved and the next
revision still numbers past every version ever saved. Archived
templates refuse revise, rollback, and render, but may be
previewed while an operator decides whether to reactivate them;
archive and reactivate are idempotent.

`render` is strict in both directions: missing variables and extra
variables are both refused by name, because a half-filled alert is
worse than no alert and an extra variable means caller and wording
have drifted apart. Repeated or malformed `--var` pairs are also
refused. `preview` fills missing variables with `<name>` markers
and reports them, while still refusing extras. Either command can
name an older `--version`.

### `jobs` — scheduled jobs registry

A registry and run ledger for recurring operator work. Frostline
never executes a job's command label: an external scheduler polls
`due`, runs the work however the site runs things, and calls
`mark-run` with the outcome. Times are UTC.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `jobs create NAME` | Register a job | `--command` (required label), `--interval` (required, minutes 1-525600), `--description`, `--disabled`, `--start-at`, `--at` | `frostline jobs create "nightly backup" --command "backup --full" --interval 1440` |
| `jobs list` | List jobs | `--enabled` / `--disabled`, `--limit` (200), `--offset` | `frostline jobs list --enabled` |
| `jobs show NAME` | Show one job | — | `frostline jobs show "nightly backup"` |
| `jobs update NAME` | Change label, interval, or description | `--command`, `--interval`, `--description`, `--at` | `frostline jobs update "nightly backup" --interval 720` |
| `jobs enable NAME` / `jobs disable NAME` | Enable or disable a job | `--at` | `frostline jobs disable "nightly backup"` |
| `jobs due` | Enabled jobs whose moment has arrived, most overdue first | `--at`, `--limit` (200) | `frostline jobs due` |
| `jobs mark-run NAME` | Ledger a run and advance the schedule | `--success` / `--failure`, `--started-at`, `--finished-at`, `--duration` (seconds), `--manual`, `--note`, `--at` | `frostline jobs mark-run "nightly backup" --duration 312` |
| `jobs runs` | Run ledger, newest first | `--name`, `--status` (`success`/`failure`), `--limit` (200), `--offset` | `frostline jobs runs --status failure` |

Names are whitespace-collapsed, unique case-insensitively, and
never recycled; there is no delete, so disabling is how a job
retires while its ledger stays answerable. The first run is one
interval after creation unless `--start-at` stages it — a past
`--start-at` is due immediately, for adopting a job mid-flight.
`due` reports `overdue_seconds` and whole `missed_intervals` for
each enabled job whose moment has arrived; the exact moment is due
with zero overdue.

`mark-run` ledgers status, start, finish, duration, manual flag,
note, and actor, then advances `next_run_at` by whole intervals to
the first scheduled moment strictly after the finish. The cadence
keeps its phase — a daily 02:00 job stays at 02:00 — and one late
catch-up run settles every missed interval instead of bursting.
Any two of start, finish, and duration determine the third; all
three must agree, and duration is capped at seven days. A run is
refused while the job is disabled, before its scheduled moment
unless `--manual` marks an early operator run (which resets the
cadence from its finish), or when its window starts before the job
existed or before the previous run finished. Two pollers racing
the same due job cannot both ledger it: the second finds the
moment already advanced. Counters track total runs, total
failures, last status, and the consecutive-failure streak, which a
success resets. `mark-run` exits 0 once either outcome is
ledgered; failure is ledger data, not the command's own verdict.

Enable and disable are idempotent. Re-enabling after the moment
passed recomputes the next run one interval out, so disabled
periods are skipped rather than caught up. Updating only the label
or description keeps the phase; changing the interval rephases
from the last run, or from the judgement moment if the job has
never run. A no-op update writes no audit entry. There is no run
claim or lease, so execution idempotence stays with the operator
script even though the ledger mark is race-safe.

### `contacts` — address book

People worth reaching, kept independently of the commercial
registers: a contact is a person, not a billing account, and the
organisation is free text rather than a link to a customer or
supplier code.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `contacts create NAME KIND` | Add a contact with a reachable channel | `--organisation`, `--email` / `--phone` / `--tag` (repeatable), `--notes` | `frostline contacts create "Sam Reed" carrier --phone "+20 100 123 4567" --tag night-shift` |
| `contacts list` | List contacts, active unless asked otherwise | `--kind`, `--tag`, `--archived` / `--all`, `--limit` (200), `--offset` | `frostline contacts list --kind carrier --tag night-shift` |
| `contacts search QUERY` | Literal search across name, organisation, channels, tags, notes | `--kind`, `--include-archived`, `--limit` (200), `--offset` | `frostline contacts search 4567` |
| `contacts show NAME KIND` | Show one contact with every channel | — | `frostline contacts show "Sam Reed" carrier` |
| `contacts update NAME KIND` | Edit a contact; lists replace wholesale | `--new-name`, `--new-kind`, `--organisation`, `--email` / `--phone` / `--tag` (repeatable), `--clear-tags`, `--notes` | `frostline contacts update "Sam Reed" carrier --email sam@example.com` |
| `contacts archive NAME KIND` / `contacts reactivate NAME KIND` | Retire a contact, or bring an archived one back | — | `frostline contacts archive "Sam Reed" carrier` |

Kinds are `customer`, `supplier`, `carrier`, and `other`. Identity
is the name within its kind: names are whitespace-collapsed and
unique case-insensitively per kind, so the same name under another
kind is a different contact, and archiving never frees a name —
creating over an archived contact conflicts with a reactivate hint
instead of shadowing it.

Every contact keeps at least one channel: creation requires an
email or a phone, and an update that would edit the last channel
away is refused, though swapping email for phone in one update
works. Channels are ordered, the first of each type is primary
(`primary_email` / `primary_phone` in every presentation), at most
ten of each type are kept, and a shared switchboard or inbox may
sit on several contacts. Phones are stored as an optional `+` plus
7-15 digits, so formatting variants are one number and searching
the last digits finds it; emails are lower-cased, and a pasted
comma-joined pair is refused rather than stored as one address.
Tags are canonical lower-case labels, at most twenty, stored
sorted.

Search is a literal substring match — wildcards are escaped, not
patterns — across name, organisation, notes, channel values, and
tags. Archived contacts are excluded from list and search unless
asked for, and refuse edits until reactivated; archive and
reactivate are idempotent. Updates replace channel and tag lists
wholesale (an empty list clears), rename or move kind with the
clash check inside the transaction, report which fields changed,
and write no audit entry for a no-op.

### `views` — saved searches

Named list filters, saved per owner and entity so the filters an
operator re-runs all shift — lots expiring this week, open claims
for one customer — have a name instead of being retyped. Frostline
stores and returns the filter; applying it to a list stays with the
caller.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `views create NAME ENTITY` | Save a named filter for an entity | `--filter` (JSON object), `--owner` (default: the actor), `--shared`, `--default` | `frostline views create "Expiring soon" lots --filter '{"status": "available", "days": 7}' --default` |
| `views list` | List views, default first | `--entity`, `--owner` (own plus shared), `--shared-only`, `--limit` (200), `--offset` | `frostline views list --entity lots` |
| `views show NAME ENTITY` | Show one view with its filter | `--owner` | `frostline views show "Expiring soon" lots` |
| `views update NAME ENTITY` | Edit a view; only given fields change | `--owner`, `--new-name`, `--filter`, `--shared` / `--private`, `--default` / `--no-default` | `frostline views update "Expiring soon" lots --filter '{"status": "available", "days": 3}'` |
| `views set-default NAME ENTITY` | Make a view the owner's default for its entity | `--owner` | `frostline views set-default "Expiring soon" lots` |
| `views default ENTITY` | Show the owner's default view for an entity | `--owner` | `frostline views default lots` |
| `views delete NAME ENTITY` | Delete a view outright | `--owner` | `frostline views delete "Expiring soon" lots` |

Entities are a fixed allowlist: `assets`, `chambers`, `claims`,
`contacts`, `customers`, `documents`, `invoices`, `locations`,
`lots`, `orders`, `pallets`, `returns`, and `suppliers`. Identity
is the name within its owner and entity — names are
whitespace-collapsed and unique case-insensitively there, so two
operators may each keep an "Expiring soon" lots view, and the owner
defaults to the actor unless `--owner` names another. A shared view
is visible to everyone (`views list --owner NAME` shows that
owner's own views plus shared ones; plain `list` shows every view),
but mutations address a view by owner, so only its owner edits it.

The filter is one JSON object of scalar or scalar-list values,
validated before it is stored: identifier-shaped keys (at most 32),
text values of at most 500 characters, lists of at most 50 values,
no nested objects, no non-finite numbers, no duplicate keys, and
the canonical stored form (sorted keys, compact separators) fits
in 4000 characters — so two spellings of the same filter compare
equal and a no-op update writes no audit entry. An empty filter is
a legitimate view: the whole list, named.

Each owner has at most one default per entity: creating or
updating with `--default`, or `set-default`, clears the previous
default in the same transaction; `--no-default` clears the flag,
deleting the default simply leaves none, and `views default`
prints `{}` when none is set. Views are convenience, not evidence,
so they delete outright; every create, update, default change, and
deletion is audited in the same transaction as the change.

### `units` — units of measure

Exact conversions between the units stock is counted, weighed, and
measured in, so a case, a pound, and a gallon never pass through a
rounded decimal or a float.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `units create CODE NAME DIMENSION` | Register a unit with an exact base factor | `--factor` (fraction `1/1000` or decimal), or `--factor-num` with `--factor-den`; `--description` | `frostline units create case24 "case of 24" count --factor 24` |
| `units list` | List units, smallest factor first | `--dimension`, `--include-retired`, `--limit` (200), `--offset` | `frostline units list --dimension mass` |
| `units show CODE` | Show one unit with its exact factor | — | `frostline units show lb` |
| `units update CODE` | Edit a unit's name or description | `--name`, `--description` | `frostline units update case24 --description "supplier case"` |
| `units retire CODE` | Retire a unit; refused for new conversions | `--reason` | `frostline units retire case24 --reason "supplier changed pack size"` |
| `units reactivate CODE` | Bring a retired unit back into use | — | `frostline units reactivate case24` |
| `units seed` | Install the standard metric/imperial units | — | `frostline units seed` |
| `units convert QTY FROM TO` | Convert a quantity between units | `--places` (0–12, default 6) | `frostline units convert 2.5 lb kg` |

Dimensions are `mass` (base `kg`), `volume` (base `L`), and
`count` (base `ea`). Each unit carries an exact rational factor —
its size in the base unit, stored reduced — so one pound is
45359237/100000000 kg, never 0.45359237 rounded or a float.
Conversion is exact fraction arithmetic: the result is presented
as a decimal rounded half-up to `--places` beside the unrounded
`result_exact` fraction, so the rounding is visible rather than
silent. Quantities are exact decimals only (floats are refused),
converting across dimensions is refused, and a retired unit
refuses new conversions.

A unit's code, dimension, and factor never change after creation —
redefining `lb` would rewrite every conversion already made with
it — so only the name and description update, and a no-op update
writes no audit entry. Units retire and reactivate instead of
deleting, codes are never recycled (creating over a retired code
conflicts, with a reactivate hint), and a dimension's base unit
cannot be retired. `units seed` installs fifteen standard units
(mg/g/kg/t/oz/lb, ml/cl/L/floz/gal, ea/pair/dz/gross)
idempotently; a code already registered with a different
definition aborts the whole seed with nothing inserted.

### `holidays` — holiday calendar and business days

The days the warehouse does not work, global or per site, and the
business-day arithmetic built on them — delivery promises and
count schedules judged against the calendar instead of guessed.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `holidays create DATE NAME` | Add a holiday | `--site` (default: global, every site), `--recurring`, `--note` | `frostline holidays create 2026-12-25 "Christmas Day" --recurring` |
| `holidays list` | List holidays; a site list includes global ones | `--year`, `--site`, `--limit` (500), `--offset` | `frostline holidays list --year 2027 --site north` |
| `holidays show DATE NAME` | Show one stored holiday | `--site` | `frostline holidays show 2026-12-25 "Christmas Day"` |
| `holidays update DATE NAME` | Edit a holiday; only given fields change | `--site`, `--new-date`, `--new-name`, `--new-site` / `--global`, `--recurring` / `--once`, `--note` | `frostline holidays update 2026-12-25 "Christmas Day" --note "closed from 24th noon"` |
| `holidays delete DATE NAME` | Delete a holiday outright | `--site` | `frostline holidays delete 2026-12-25 "Christmas Day"` |
| `holidays check DATE` | Is a date a business day? Exit 0 yes, 1 weekend/holiday | `--site`, `--weekend-days` | `frostline holidays check 2026-12-28 --site north` |
| `holidays add DATE DAYS` | Date N business days from a date (may be negative) | `--site`, `--weekend-days` | `frostline holidays add 2026-12-23 3` |
| `holidays count START END` | Count business days in a period, inclusive | `--site`, `--weekend-days` | `frostline holidays count 2026-12-01 2026-12-31` |
| `holidays next DATE` | Next business day after a date | `--site`, `--weekend-days`, `--inclusive` | `frostline holidays next 2026-12-25` |

Identity is the stored date, name (whitespace-collapsed, unique
case-insensitively), and site: no site means a global holiday
applying everywhere, and a site's calendar is the global entries
plus its own. A named site must exist in the sites register, so a
typo cannot create an invisible holiday. A recurring holiday's
stored date is its first occurrence and it repeats yearly on the
same month and day — 29 February is observed on 28 February in
non-leap years — and `list --year` expands recurring holidays to
that year's occurrence beside the stored date.

Business days are days outside the weekend pattern that are not
holidays for the site. The weekend pattern is the operator's to
state with `--weekend-days` (for example `fri,sat`, or `none` for
a seven-day site); unstated, the named assumption is Saturday and
Sunday, and every result echoes the pattern used as
`weekend_pattern` so the judgement can be traced. `check` reports
the weekday/weekend/holiday breakdown and
exits 1 on a non-business day, for scripting; `count` separates
weekend days from weekday holidays so a holiday landing on a
weekend never double-counts; `add` never counts the start date,
a zero shift returns it unchanged, and negative shifts walk
backwards; `next --inclusive` returns the date itself when it is
already a business day. Updates distinguish "leave the site
alone" from `--global`, which moves a holiday to every site, and
a no-op update writes no audit entry. Holidays delete outright —
a calendar entry is a plan, not evidence.

### `fx-history` — FX reference-rate history

The published daily reference rates behind a conversion, kept as
evidence: what one base-currency unit bought in the quote currency
on a date, and where the figure came from.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `fx-history record BASE QUOTE DATE RATE` | Record one published reference rate | `--source`, `--note` | `frostline fx-history record EUR USD 2026-12-24 1.0850 --source ECB` |
| `fx-history list` | List recorded rates, newest first per pair | `--base`, `--quote`, `--source`, `--from`, `--to`, `--limit` (500), `--offset` | `frostline fx-history list --base EUR --quote USD` |
| `fx-history show BASE QUOTE DATE` | Show the rate recorded for one pair and date | — | `frostline fx-history show EUR USD 2026-12-24` |
| `fx-history pairs` | Recorded pairs with span and latest rate | — | `frostline fx-history pairs` |
| `fx-history correct BASE QUOTE DATE` | Correct a recorded rate in place | `--rate`, `--source`, `--note` | `frostline fx-history correct EUR USD 2026-12-24 --rate 1.0860 --source ECB` |
| `fx-history delete BASE QUOTE DATE` | Delete one recorded rate | — | `frostline fx-history delete EUR USD 2026-12-24` |
| `fx-history lookup BASE QUOTE DATE` | Rate in force on a date (nearest prior) | `--max-age-days` | `frostline fx-history lookup EUR USD 2026-12-27` |
| `fx-history convert AMOUNT BASE QUOTE DATE` | Convert an amount at the rate in force | `--places` (0–12, default 2), `--max-age-days` | `frostline fx-history convert 1250.00 EUR USD 2026-12-27 --places 2` |

A rate reads base-to-quote: `EUR USD 1.0850` means one euro bought
1.0850 dollars on that date. Rates are exact decimals end to end —
stored as canonical decimal text (`1.0850` becomes `1.085`), never
through a float — plain decimal spelling only, greater than zero,
at most twelve decimal places. One rate per ordered pair per date
keeps lookup deterministic: recording a second rate for the same
pair and date conflicts, with a correct-it hint, and a correction
replaces rate, source, and note together, audited with the old and
new values; a no-op correction writes no audit entry. The inverse
pair is a separate series — record the direction you use, since a
reciprocal is generally not an exact decimal. Currency codes are
three-letter ISO codes and the two sides must differ.

Lookup is nearest-prior: the rate in force on a date is the most
recent one published on or before it, so a weekend or holiday date
resolves to the last publication day, and a future rate is never
used for a past date. The result carries `requested_date`,
`age_days`, and `exact_match`; `--max-age-days` refuses a rate
older than the bound instead of silently converting at a stale
figure, and no prior rate at all is a typed not-found. `convert`
multiplies exactly and presents `result` rounded half-up to
`--places` beside the unrounded `result_exact`, with the rate,
its date, source, and age carried through; negative amounts are
credits. This history is evidence and reporting input — the
operational rates billing converts at live in the currency
register (`currency`), and recording a reference rate reprices
nothing.

### `site-hours` — site time zones and opening hours

When is a warehouse open? Each site that publishes hours has a
profile pinning its site code to an IANA time zone and one
opening window per weekday it trades.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `site-hours set-timezone SITE [TZ]` | Create a site hours profile or move its time zone | `--note` | `frostline site-hours set-timezone NORTH Africa/Cairo` |
| `site-hours show SITE` | Show a site's time zone and weekly hours | — | `frostline site-hours show NORTH` |
| `site-hours list` | List published site hours profiles | `--limit` (500), `--offset` | `frostline site-hours list` |
| `site-hours set-day SITE WEEKDAY OPENS CLOSES` | Publish one weekday's opening window | — | `frostline site-hours set-day NORTH monday 08:00 17:00` |
| `site-hours close-day SITE WEEKDAY` | Close one weekday outright | — | `frostline site-hours close-day NORTH sunday` |
| `site-hours check SITE` | Is the site open at an instant? (exit 1 if closed) | `--at` (UTC ISO instant, default now) | `frostline site-hours check NORTH --at 2026-12-28T06:30:00Z` |
| `site-hours delete SITE` | Delete a site's hours profile and pattern | — | `frostline site-hours delete NORTH` |

Windows are local wall-clock times in the site's zone, read
half-open: open at the opening minute, closed again at the
closing minute. A close earlier than the open runs overnight
into the next local day, so a `22:00`–`06:00` night shift
belongs to the weekday it starts on and covers the small hours
of the next; `24:00` is accepted as a close only, and
`00:00`–`24:00` is a full day, while equal open and close is
refused as empty. A weekday with no window is closed, and
`show` lists all seven days, closed ones included. Weekdays
accept a name, an abbreviation, or `0`–`6` with Monday first;
times canonicalise to `HH:MM`.

The profile zone is authoritative for these checks. It defaults
from the site register when the profile is created (UTC if
there is no register), and the two are independent afterwards —
neither silently moves the other. When the register is present
a profile can only be made for a site that exists, and
`set-day` requires the profile first, so the zone a window is
read in is never a silent default. `check` converts the instant
into the site zone, daylight-saving included, judges today's
window plus yesterday's overnight spill, and reports the local
time, the covering window, and when the answer next flips
(`next_change_utc` / `next_change_local` / `next_change_to`; a
pattern that never flips reports none). It exits `0` while the
site is open and `1` while closed, so scripts can gate work on
it. This is the weekly pattern only — holiday closures stay in
the holiday calendar (`holidays`), and composing the two is
the caller's job.

### `holiday-packs` — public-holiday import packs

A published holiday list recorded once, then applied to a
calendar when it is ready. A pack is only a list until it is
applied: defining, editing, or deleting one changes no
calendar, and holidays already applied live on after the pack
is deleted.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `holiday-packs create CODE NAME` | Define an empty holiday pack | `--description`, `--source` | `frostline holiday-packs create EG-2027 "Egypt public holidays 2027" --source "Official gazette"` |
| `holiday-packs list` | List holiday packs | `--limit` (200), `--offset` | `frostline holiday-packs list` |
| `holiday-packs show CODE` | Show a pack and its entries | — | `frostline holiday-packs show EG-2027` |
| `holiday-packs update CODE` | Edit pack wording (only given fields change) | `--name`, `--description`, `--source` | `frostline holiday-packs update EG-2027 --source "Official gazette, revised"` |
| `holiday-packs delete CODE` | Delete a pack (applied holidays stay) | — | `frostline holiday-packs delete EG-2027` |
| `holiday-packs add-entry CODE DATE NAME` | Add a dated entry to a pack | `--recurring`, `--note` | `frostline holiday-packs add-entry EG-2027 2027-01-07 "Coptic Christmas" --recurring` |
| `holiday-packs remove-entry CODE DATE NAME` | Remove an entry from a pack | — | `frostline holiday-packs remove-entry EG-2027 2027-01-07 "Coptic Christmas"` |
| `holiday-packs entries CODE` | List a pack's entries | `--limit` (500), `--offset` | `frostline holiday-packs entries EG-2027` |
| `holiday-packs apply CODE` | Copy a pack into the holiday calendar | `--site` (default global), `--dry-run` | `frostline holiday-packs apply EG-2027 --site NORTH` |

Entries are judged by the holiday calendar's own rules, so a
one-off entry landing on a recurring entry's occurrence is
refused inside the pack exactly as it would be in the calendar.
`apply` copies entries into the global calendar, or one site's
with `--site` (the site must exist when the register is
present), in one transaction. Entries already there identical
are skipped, so re-applying is safe; clashes — the same date
and name with a different recurring flag or note, or an
occurrence collision — are reported under `conflicts` and never
overwrite what is stored. The result lists `created`,
`skipped`, and `conflicts` with counts; `--dry-run` reports the
same outcome and writes nothing. An empty pack refuses to
apply. There is no un-apply: removing an applied holiday is a
calendar edit (`holidays delete`).

### `blackouts` — dock door blackout windows

A window when a door must not be booked — seal replacement,
inspection, a broken leveller. Windows are UTC, half-open
(the end instant is free again), at most 366 days, and two
active blackouts on the same door may touch but never
overlap. When the door register is present the door must
exist, and a retired door takes no new blackouts.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `blackouts create DOOR START END REASON` | Record a blackout window on a door | `--allow-booked` | `frostline blackouts create DOCK-1 2026-12-28T06:00:00Z 2026-12-28T18:00:00Z "Seal replacement"` |
| `blackouts list` | List blackout windows | `--door`, `--status`, `--since`, `--until`, `--limit` (200), `--offset` | `frostline blackouts list --door DOCK-1` |
| `blackouts show ID` | Show one blackout window | — | `frostline blackouts show 1` |
| `blackouts update ID` | Move or reword an active blackout | `--starts-at`, `--ends-at`, `--reason`, `--allow-booked` | `frostline blackouts update 1 --ends-at 2026-12-28T20:00:00Z` |
| `blackouts check DOOR` | Is the door blacked out? (exit 1 if so) | `--at` (UTC ISO instant, default now) | `frostline blackouts check DOCK-1 --at 2026-12-28T09:00:00Z` |
| `blackouts window DOOR START END` | Would a window fit the door? (exit 1 if not) | — | `frostline blackouts window DOCK-1 2026-12-29T06:00:00Z 2026-12-29T10:00:00Z` |
| `blackouts cancel ID` | Cancel a blackout, keeping its history | — | `frostline blackouts cancel 1` |

Recording a blackout over appointments that still hold the
door (`booked`, `checked_in`, `loading`) is refused — those
trucks need rescheduling first. `--allow-booked` records it
anyway and reports them under `appointment_conflicts`, left
untouched; the same judgement applies when `update` moves a
window, while rewording only the reason never re-judges
bookings. `check` answers for one instant and `window` for a
proposed span, naming the clashing blackouts and
appointments; both exit 0 when the door is usable and 1 when
it is not, so scripts can gate work on them. `cancel` keeps
the row and its reason for history and frees the slot — a
cancelled window never blocks, and the same span can be
recorded again. There is no delete and no recurring
blackout. Booking an appointment consults blackouts too: a
booking that overlaps an active window is refused, naming
the window and its reason, while a booking that merely
touches it, names another door, or meets only a cancelled
window books cleanly.

### `defrost` — chamber defrost schedules

One weekly run per schedule: a chamber, a weekday, a UTC
start time, and a duration of 1–720 minutes while the coils
stay hot. Times are UTC only — chambers carry no time zone
in the register. Two enabled runs on one chamber may touch
but never overlap anywhere in the week, including a run
that spills past midnight and a Sunday run spilling into
Monday. A disabled schedule is parked: it never runs and
never blocks an enabled one, and enabling it into an
overlap is refused. When the chamber register is present
the chamber must exist, and a decommissioned chamber takes
no new or re-enabled runs.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `defrost create CHAMBER WEEKDAY START DURATION` | Record a weekly defrost run | `--note`, `--disabled` | `frostline defrost create FZ-01 monday 02:30 45 --note "Coil A"` |
| `defrost list` | List defrost schedules | `--chamber`, `--weekday`, `--enabled`/`--disabled`, `--limit` (200), `--offset` | `frostline defrost list --chamber FZ-01` |
| `defrost show ID` | Show one defrost schedule | — | `frostline defrost show 1` |
| `defrost update ID` | Move, resize, reword, enable, or disable | `--weekday`, `--starts-at`, `--duration`, `--note`, `--enabled`/`--disabled` | `frostline defrost update 1 --starts-at 03:00 --duration 60` |
| `defrost next [CHAMBER]` | Next defrost run(s), soonest first | `--after` (UTC ISO instant, default now), `--limit` (20) | `frostline defrost next FZ-01 --after 2026-12-28T00:00:00Z` |
| `defrost check CHAMBER` | Is the chamber defrosting? (exit 1 if so) | `--at` (UTC ISO instant, default now) | `frostline defrost check FZ-01 --at 2026-12-28T02:45:00Z` |
| `defrost delete ID` | Delete a defrost schedule | — | `frostline defrost delete 1` |

`next` with a chamber shows its first enabled run starting
at or after the moment — an exact start counts — and
without one it lists every enabled schedule's next run
across chambers, soonest first. `check` answers for one
instant, previous-weekday spillover included, and exits 0
while the chamber is cooling and 1 while it is defrosting,
so scripts can gate work on it. `update` changes only the
fields given; an empty `--note` clears the note, and a
no-op update writes no audit entry. Rewording, disabling,
and deleting a decommissioned chamber's recorded pattern
still work. There are no per-date exceptions (skip one
run) and no automatic excursion suppression during a
defrost window.

### `calibration-reminders` — sensor calibration reminder rules

One rule per sensor type: an interval of 1–3650 days
between calibrations and a warning window of 0–365 days
(default 30) before the due moment, never longer than the
interval. Sensors carry no type of their own, so an
assignment says which type one sensor code is; assigning
needs the rule to exist and, when the sensor register is
present, the sensor to be real. A disabled rule reminds
nobody. Deleting a rule with assigned sensors is refused
— unassign them first.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `calibration-reminders create TYPE INTERVAL` | Record a rule for one sensor type | `--warn-before` (30), `--note`, `--disabled` | `frostline calibration-reminders create TEMPERATURE 180 --warn-before 30` |
| `calibration-reminders list` | List reminder rules | `--enabled`/`--disabled`, `--limit` (200), `--offset` | `frostline calibration-reminders list --enabled` |
| `calibration-reminders show TYPE` | Show one reminder rule | — | `frostline calibration-reminders show TEMPERATURE` |
| `calibration-reminders update TYPE` | Change interval, warning window, note, or state | `--interval`, `--warn-before`, `--note`, `--enabled`/`--disabled` | `frostline calibration-reminders update TEMPERATURE --interval 365` |
| `calibration-reminders delete TYPE` | Delete a rule (unassign its sensors first) | — | `frostline calibration-reminders delete HUMIDITY` |
| `calibration-reminders assign SENSOR TYPE` | Say which type one sensor is | — | `frostline calibration-reminders assign TEMP-01 TEMPERATURE` |
| `calibration-reminders unassign SENSOR` | Remove a sensor's assignment | — | `frostline calibration-reminders unassign TEMP-01` |
| `calibration-reminders assignments` | List sensor assignments | `--sensor-type`, `--limit` (200), `--offset` | `frostline calibration-reminders assignments --sensor-type TEMPERATURE` |
| `calibration-reminders due` | Sensors due or in their warning window (exit 1 if overdue) | `--at` (UTC ISO instant, default now), `--horizon` (days ahead; default each rule's window), `--limit` (200) | `frostline calibration-reminders due --at 2026-12-28T00:00:00Z` |

`due` reads each assigned sensor's last calibration from
the register: the rule due moment is last calibration plus
the interval, the sensor's own recorded due date counts
too, and whichever is earlier is the effective due moment
(both are reported). A sensor is listed when it falls
inside its rule's warning window — `--horizon` overrides
that window for every rule — and never-calibrated sensors
are due now and sort first, then by days until due.
Retired sensors are skipped. `due` exits 0 while nothing
is overdue and 1 while any listed sensor is, so scripts
can gate on it. Reassigning a sensor moves it to the new
type; assigning the same type again is a no-op. `update`
changes only the fields given, an empty `--note` clears
the note, shrinking an interval below its stored warning
window is refused, and a no-op update writes no audit
entry. Recording a calibration does not consult the rule
for its interval — rules drive reminders only.

### `chamber-budgets` — monthly chamber energy budgets

One budget per chamber per calendar month (`YYYY-MM`): a
ceiling in exact kWh (at most three decimals, stored as
integer milli-kWh) and an alert share of 1–200 percent
(default 90) at which the month starts counting as tight.
A duplicate chamber and month is refused. When the chamber
register is present the chamber must exist, and a
decommissioned chamber takes no new budget, ceiling or
alert change, or re-enable. A disabled budget is parked:
it stays off the variance report.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `chamber-budgets create CHAMBER MONTH KWH` | Record one chamber's ceiling for one month | `--alert-percent` (90), `--note`, `--disabled` | `frostline chamber-budgets create FZ-01 2026-12 12500 --alert-percent 90` |
| `chamber-budgets list` | List chamber energy budgets | `--chamber`, `--month`, `--enabled`/`--disabled`, `--limit` (200), `--offset` | `frostline chamber-budgets list --month 2026-12` |
| `chamber-budgets show CHAMBER MONTH` | Show one chamber energy budget | — | `frostline chamber-budgets show FZ-01 2026-12` |
| `chamber-budgets update CHAMBER MONTH` | Change ceiling, alert share, note, or state | `--kwh`, `--alert-percent`, `--note`, `--enabled`/`--disabled` | `frostline chamber-budgets update FZ-01 2026-12 --kwh 13000` |
| `chamber-budgets delete CHAMBER MONTH` | Delete a budget outright | — | `frostline chamber-budgets delete FZ-01 2026-12` |
| `chamber-budgets variance MONTH` | Budgets against metered use, worst first (exit 1 if over) | `--chamber`, `--limit` (200) | `frostline chamber-budgets variance 2026-12` |

`variance` joins the month's enabled budgets against the
consumption summed over each chamber's meters, worst
first: `over` past the ceiling, `tight` past the alert
share, `within`, then `unmetered` — a chamber nothing
meters reports unmetered with no actual, never as zero
consumption. Each row carries the exact percent used in
basis points, the signed variance, the meter count, and a
`complete` flag for whether every meter has a baseline
before the month and a closing reading at its end.
`variance` exits 0 while nothing is over and 1 while any
listed chamber is, so scripts can gate on it. `update`
changes only the fields given, an empty `--note` clears
the note, and a no-op update writes no audit entry.
Rewording, parking, and deleting a decommissioned
chamber's recorded budget still work. Site-level meters
do not feed chamber variance.

### `door-maintenance` — planned dock door maintenance windows

Planned work on one dock door — a leveller overhaul, a
door-curtain refit, a sensor swap — recorded as a
half-open UTC window (at most 92 days) with the work
described and the contractor and work-order reference
kept when known. A scheduled window blocks bookings on
its door, like a blackout, and two scheduled windows on
one door may not overlap; touching windows and other
doors share cleanly. Scheduling over appointments that
still hold the door is refused unless `--allow-booked`
is given, in which case they are reported and left
alone. When the door register is present the door must
exist, and a retired door takes no new or rescheduled
maintenance. A scheduled window may overlap a blackout
on the same door — planned work during a yard closure
is legitimate, and both block.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `door-maintenance create DOOR START END WORK` | Schedule maintenance on a door | `--contractor`, `--work-order`, `--allow-booked` | `frostline door-maintenance create DOCK-1 2026-12-28T06:00:00Z 2026-12-28T18:00:00Z "Leveller overhaul" --contractor "Doorworks Ltd" --work-order WO-1042` |
| `door-maintenance list` | List maintenance windows | `--door`, `--status`, `--since`, `--until`, `--limit` (200), `--offset` | `frostline door-maintenance list --door DOCK-1 --status scheduled` |
| `door-maintenance show ID` | Show one maintenance window | — | `frostline door-maintenance show 1` |
| `door-maintenance update ID` | Reschedule or reword a scheduled window | `--starts-at`, `--ends-at`, `--work`, `--contractor`, `--work-order`, `--allow-booked` | `frostline door-maintenance update 1 --ends-at 2026-12-28T20:00:00Z` |
| `door-maintenance check DOOR` | Is the door under maintenance? (exit 1 if so) | `--at` | `frostline door-maintenance check DOCK-1 --at 2026-12-28T09:00:00Z` |
| `door-maintenance complete ID` | Mark the work done, freeing the door | — | `frostline door-maintenance complete 1` |
| `door-maintenance cancel ID` | Call the work off, keeping its history | — | `frostline door-maintenance cancel 1` |

`check` exits 0 while the door is usable and 1 while it
is under maintenance, so scripts can gate work on it.
Completing the work early frees the rest of the window;
cancelling calls it off. Both endings keep the row for
history and stop blocking, closing the same way again
is a no-op, and closing the other way is refused.
`update` changes only the fields given, an empty
`--contractor` or `--work-order` clears it, and a no-op
update writes no audit entry. Rewording, completing,
and cancelling a retired door's recorded windows still
work.

### `credit-holds` — customer credit-hold register

One active hold per customer: the reason new work on
credit must wait — overdue invoices, a bounced payment,
a limit review — with an optional note and the amount at
risk kept on the record. Placing a second hold while one
is active is refused, naming the hold already in force.
When the customer register is present the customer must
exist, and a closed customer takes no new hold. The
exposure is an exact amount stored in integer cents;
omitting it records none.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `credit-holds place CUSTOMER REASON` | Place a credit hold on a customer | `--note`, `--exposure` | `frostline credit-holds place ACME "Invoices 60 days overdue" --note "Chased twice" --exposure 12500.00` |
| `credit-holds list` | List credit holds, newest first | `--customer`, `--status`, `--limit` (200), `--offset` | `frostline credit-holds list --status active` |
| `credit-holds show ID` | Show one credit hold | — | `frostline credit-holds show 1` |
| `credit-holds update ID` | Reword an active credit hold | `--reason`, `--note`, `--exposure` | `frostline credit-holds update 1 --exposure 9000` |
| `credit-holds check CUSTOMER` | Is the customer on credit hold? (exit 1 if so) | — | `frostline credit-holds check ACME` |
| `credit-holds release ID` | Release a credit hold, keeping its history | `--note` | `frostline credit-holds release 1 --note "Paid in full"` |

`check` exits 0 while the customer may order on credit
and 1 while a hold is active, so scripts can gate work
on it. Releasing keeps the row for history with its
release stamp and note, releasing again is a no-op, and
a released hold cannot change; after release a new hold
can be placed. `update` changes only the fields given,
an empty `--note` clears the note, and a no-op update
writes no audit entry. Rewording and releasing a closed
customer's recorded hold still work. A hold is a register
other work consults: placing one does not itself suspend
the customer or change their credit limit.

### `quarantine` — location quarantine-zone register

One active hold per location: the reason a storage
location is fenced off — a pest sighting, a temperature
excursion, damaged racking, a quality investigation —
with the kind of zone (`quality`, `pest`, `temperature`,
`damage`, or `other`; `quality` by default), an optional
note, and an optional review date kept on the record.
Placing a second hold while one is active is refused,
naming the hold already in force. When the location
register is present the location must exist, and a
decommissioned location takes no new hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `quarantine place LOCATION REASON` | Place a quarantine hold on a location | `--kind`, `--note`, `--review-by` | `frostline quarantine place A-01-2 "Pest droppings found" --kind pest --review-by 2027-01-15` |
| `quarantine list` | List quarantine holds, newest first | `--location`, `--status`, `--kind`, `--limit` (200), `--offset` | `frostline quarantine list --status active` |
| `quarantine show ID` | Show one quarantine hold | — | `frostline quarantine show 1` |
| `quarantine update ID` | Reword an active quarantine hold | `--reason`, `--note`, `--kind`, `--review-by` | `frostline quarantine update 1 --review-by 2027-01-20` |
| `quarantine check LOCATION` | Is the location quarantined? (exit 1 if so) | — | `frostline quarantine check A-01-2` |
| `quarantine release ID` | Release a quarantine hold, keeping its history | `--note` | `frostline quarantine release 1 --note "Deep cleaned and cleared"` |

`check` exits 0 while the location is clear and 1 while
a hold is active, so scripts can gate stock movement on
it. Releasing keeps the row for history with its release
stamp and note, releasing again is a no-op, and a
released hold cannot change; after release a new hold
can be placed. `update` changes only the fields given,
an empty `--note` or `--review-by` clears it, and a
no-op update writes no audit entry. Rewording and
releasing a decommissioned location's recorded hold
still work. A hold is a register movement work consults:
placing one does not itself block the location row or
move stock out.

### `supplier-holds` — supplier quality-hold register

One active hold per supplier: the reason new orders
must wait — a contamination finding, a broken cold
chain, missing certificates, a failed audit — with the
category (`quality`, `contamination`, `temperature`,
`documentation`, `audit`, or `other`; `quality` by
default), the severity (`minor`, `major`, or
`critical`; stated by the operator, no default), an
optional note, and an optional review date kept on the
record. Placing a
second hold while one is active is refused, naming the
hold already in force. When the supplier register is
present the supplier must exist, and a closed supplier
takes no new hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `supplier-holds place SUPPLIER REASON` | Place a quality hold on a supplier | `--category`, `--severity`, `--note`, `--review-by` | `frostline supplier-holds place GLOVE-CO "Nitrile gloves split on arrival" --category contamination --severity critical --review-by 2027-01-15` |
| `supplier-holds list` | List supplier quality holds, newest first | `--supplier`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline supplier-holds list --status active` |
| `supplier-holds show ID` | Show one supplier quality hold | — | `frostline supplier-holds show 1` |
| `supplier-holds update ID` | Reword an active supplier quality hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline supplier-holds update 1 --review-by 2027-01-20` |
| `supplier-holds check SUPPLIER` | Is the supplier on quality hold? (exit 1 if so) | — | `frostline supplier-holds check GLOVE-CO` |
| `supplier-holds release ID` | Release a quality hold, keeping its history | `--note` | `frostline supplier-holds release 1 --note "Replacement batch passed inspection"` |

`check` exits 0 while the supplier is clear and 1 while
a hold is active, so scripts can gate ordering on it.
Releasing keeps the row for history with its release
stamp and note, releasing again is a no-op, and a
released hold cannot change; after release a new hold
can be placed. `update` changes only the fields given,
an empty `--note` or `--review-by` clears it, and a
no-op update writes no audit entry. Rewording and
releasing a closed supplier's recorded hold still
work. A hold is a register purchasing work consults:
placing one does not itself close the supplier or
cancel open orders.

### `chamber-holds` — chamber access-hold register

One active hold per chamber: the reason entry and
stock movement must wait — a safety finding, a
refrigerant leak, contamination, a security incident,
overdue calibration — with the category (`safety`,
`maintenance`, `contamination`, `security`,
`calibration`, or `other`; `safety` by default), the
severity (`minor`, `major`, or `critical`; stated by
the operator, no default), an optional note, and an
optional review
date kept on the record. Placing a second hold while
one is active is refused, naming the hold already in
force. When the chamber register is present the
chamber must exist, and a decommissioned chamber
takes no new hold; a chamber already in maintenance
may still be held, which is exactly when the fence
matters.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `chamber-holds place CHAMBER REASON` | Place an access hold on a chamber | `--category`, `--severity`, `--note`, `--review-by` | `frostline chamber-holds place FZ-01 "Refrigerant leak at evaporator" --category safety --severity critical --review-by 2027-01-15` |
| `chamber-holds list` | List chamber access holds, newest first | `--chamber`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline chamber-holds list --status active` |
| `chamber-holds show ID` | Show one chamber access hold | — | `frostline chamber-holds show 1` |
| `chamber-holds update ID` | Reword an active chamber access hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline chamber-holds update 1 --review-by 2027-01-20` |
| `chamber-holds check CHAMBER` | Is the chamber on access hold? (exit 1 if so) | — | `frostline chamber-holds check FZ-01` |
| `chamber-holds release ID` | Release an access hold, keeping its history | `--note` | `frostline chamber-holds release 1 --note "Leak repaired and chamber aired"` |

`check` exits 0 while the chamber is clear and 1 while
a hold is active, so scripts can gate entry and stock
movement on it. Releasing keeps the row for history
with its release stamp and note, releasing again is a
no-op, and a released hold cannot change; after
release a new hold can be placed. `update` changes
only the fields given, an empty `--note` or
`--review-by` clears it, and a no-op update writes no
audit entry. Rewording and releasing a decommissioned
chamber's recorded hold still work. A hold is a
register movement work consults: placing one does not
itself change the chamber's status or move stock out.

### `door-holds` — dock door access-hold register

One active hold per dock door: the reason bookings
and truck movements must wait — a damaged leveller, a
torn seal, a security incident, a spill on the apron —
with the category (`safety`, `maintenance`, `damage`,
`security`, `contamination`, or `other`; `safety` by
default), the severity (`minor`, `major`, or
`critical`; stated by the operator, no default), an
optional note, and an optional review date kept on the
record. Placing a
second hold while one is active is refused, naming the
hold already in force. When the door register is
present the door must exist, and a retired door takes
no new hold; a door already in maintenance may still
be held, which is exactly when the fence matters.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `door-holds place DOOR REASON` | Place an access hold on a dock door | `--category`, `--severity`, `--note`, `--review-by` | `frostline door-holds place DOCK-1 "Leveller plate cracked" --category damage --severity critical --review-by 2027-01-15` |
| `door-holds list` | List dock door access holds, newest first | `--door`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline door-holds list --status active` |
| `door-holds show ID` | Show one dock door access hold | — | `frostline door-holds show 1` |
| `door-holds update ID` | Reword an active dock door access hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline door-holds update 1 --review-by 2027-01-20` |
| `door-holds check DOOR` | Is the door on access hold? (exit 1 if so) | — | `frostline door-holds check DOCK-1` |
| `door-holds release ID` | Release an access hold, keeping its history | `--note` | `frostline door-holds release 1 --note "Leveller replaced and load-tested"` |

`check` exits 0 while the door is clear and 1 while a
hold is active, so scripts can gate bookings on it.
Releasing keeps the row for history with its release
stamp and note, releasing again is a no-op, and a
released hold cannot change; after release a new hold
can be placed. `update` changes only the fields given,
an empty `--note` or `--review-by` clears it, and a
no-op update writes no audit entry. Rewording and
releasing a retired door's recorded hold still work. A
hold is a register booking work consults: placing one
does not itself change the door's status or cancel
booked appointments.

### `sensor-holds` — sensor hold register

One active hold per sensor: the reason its readings
must not be trusted — calibration overdue, drifting
high, a damaged probe, lost communication, a power
fault — with the category (`calibration`, `drift`,
`damage`, `communication`, `power`, or `other`;
`calibration` by default), the severity (`minor`,
`major`, or `critical`; stated by the operator, no
default), an optional note, and an optional review
date kept on
the record. Placing a second hold while one is
active is refused, naming the hold already in force.
When the sensor register is present the sensor must
exist, and a retired sensor takes no new hold; a
sensor already marked faulty may still be held,
which is exactly when the fence matters.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `sensor-holds place SENSOR REASON` | Place a hold on a sensor | `--category`, `--severity`, `--note`, `--review-by` | `frostline sensor-holds place FZ-01-S1 "Drifting 2 degrees high" --category drift --severity critical --review-by 2027-01-15` |
| `sensor-holds list` | List sensor holds, newest first | `--sensor`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline sensor-holds list --status active` |
| `sensor-holds show ID` | Show one sensor hold | — | `frostline sensor-holds show 1` |
| `sensor-holds update ID` | Reword an active sensor hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline sensor-holds update 1 --review-by 2027-01-20` |
| `sensor-holds check SENSOR` | Is the sensor on hold? (exit 1 if so) | — | `frostline sensor-holds check FZ-01-S1` |
| `sensor-holds release ID` | Release a hold, keeping its history | `--note` | `frostline sensor-holds release 1 --note "Recalibrated against reference"` |

`check` exits 0 while the sensor is clear and 1
while a hold is active, so scripts can gate reading
trust on it. Releasing keeps the row for history
with its release stamp and note, releasing again is
a no-op, and a released hold cannot change; after
release a new hold can be placed. `update` changes
only the fields given, an empty `--note` or
`--review-by` clears it, and a no-op update writes
no audit entry. Rewording and releasing a retired
sensor's recorded hold still work. A hold is a
register reading work consults: placing one does
not itself change the sensor's status or resolve
open excursions.

### `customer-holds` — customer hold register

One active hold per customer: the reason the
customer must not be served — a compliance review,
missing paperwork, an open dispute, a quality
investigation, a safety concern — with the category
(`compliance`, `documentation`, `dispute`,
`quality`, `safety`, or `other`; `compliance` by
default), the severity (`minor`, `major`, or
`critical`; stated by the operator, no default), an
optional note, and an optional review date kept on
the record.
This is the operational fence, distinct from the
credit hold, which fences on money owed; either
can be in force without the other. Placing a
second hold while one is active is refused, naming
the hold already in force. When the customer
register is present the customer must exist, and a
closed customer takes no new hold; a customer
already suspended may still be held, which is
exactly when the fence matters.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `customer-holds place CUSTOMER REASON` | Place a hold on a customer | `--category`, `--severity`, `--note`, `--review-by` | `frostline customer-holds place ACME "Export licence under review" --category compliance --severity critical --review-by 2027-01-15` |
| `customer-holds list` | List customer holds, newest first | `--customer`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline customer-holds list --status active` |
| `customer-holds show ID` | Show one customer hold | — | `frostline customer-holds show 1` |
| `customer-holds update ID` | Reword an active customer hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline customer-holds update 1 --review-by 2027-01-20` |
| `customer-holds check CUSTOMER` | Is the customer on hold? (exit 1 if so) | — | `frostline customer-holds check ACME` |
| `customer-holds release ID` | Release a hold, keeping its history | `--note` | `frostline customer-holds release 1 --note "Licence confirmed in date"` |

`check` exits 0 while the customer is clear and 1
while a hold is active, so scripts can gate serving
on it. Releasing keeps the row for history with
its release stamp and note, releasing again is a
no-op, and a released hold cannot change; after
release a new hold can be placed. `update` changes
only the fields given, an empty `--note` or
`--review-by` clears it, and a no-op update writes
no audit entry. Rewording and releasing a closed
customer's recorded hold still work. A hold is a
register serving work consults: placing one does
not itself change the customer's status or cancel
open orders.

### `location-holds` — location hold register

One active hold per location: the reason the
storage slot must not be used — a bent rack
upright, a safety concern, maintenance, structural
damage, a security issue, contamination — with
the category (`safety`, `maintenance`,
`structural`, `security`, `contamination`, or
`other`; `safety` by default), the severity
(`minor`, `major`, or `critical`; stated by the
operator, no default), an optional note, and an
optional
review date kept on the record. This is the
access fence, distinct from the location
quarantine zone, which fences stock isolation;
either can be in force without the other. Placing
a second hold while one is active is refused,
naming the hold already in force. When the
location register is present the location must
exist, and a decommissioned location takes no new
hold; a location already blocked may still be
held, which is exactly when the fence matters.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `location-holds place LOCATION REASON` | Place a hold on a location | `--category`, `--severity`, `--note`, `--review-by` | `frostline location-holds place A-01-2 "Rack upright bent" --category structural --severity critical --review-by 2027-01-15` |
| `location-holds list` | List location holds, newest first | `--location`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline location-holds list --status active` |
| `location-holds show ID` | Show one location hold | — | `frostline location-holds show 1` |
| `location-holds update ID` | Reword an active location hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline location-holds update 1 --review-by 2027-01-20` |
| `location-holds check LOCATION` | Is the location on hold? (exit 1 if so) | — | `frostline location-holds check A-01-2` |
| `location-holds release ID` | Release a hold, keeping its history | `--note` | `frostline location-holds release 1 --note "Upright replaced and inspected"` |

`check` exits 0 while the location is clear and 1
while a hold is active, so scripts can gate
putaway and picking on it. Releasing keeps the
row for history with its release stamp and note,
releasing again is a no-op, and a released hold
cannot change; after release a new hold can be
placed. `update` changes only the fields given,
an empty `--note` or `--review-by` clears it, and
a no-op update writes no audit entry. Rewording
and releasing a decommissioned location's
recorded hold still work. A hold is a register
movement work consults: placing one does not
itself change the location's status or move stock
out.

### `asset-holds` — asset hold register

One active hold per asset: the reason the
compressor, forklift, or vehicle must not be
operated, moved, or relied on — a safety concern,
maintenance, damage, a security issue, an
inspection finding — with the category
(`safety`, `maintenance`, `damage`, `security`,
`inspection`, or `other`; `safety` by default),
the severity (`minor`, `major`, or `critical`;
stated by the operator, no default), an optional
note, and an optional review date kept on the
record. This is
the service fence, distinct from disposal, which
is the end-of-life state; a hold never disposes
of, transfers, or revalues anything by itself.
Placing a second hold while one is active is
refused, naming the hold already in force. When
the fixed-asset register is present the asset
must exist, and a disposed asset takes no new
hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `asset-holds place ASSET REASON` | Place a hold on an asset | `--category`, `--severity`, `--note`, `--review-by` | `frostline asset-holds place FORK-1 "Mast chain cracked" --category damage --severity critical --review-by 2027-01-15` |
| `asset-holds list` | List asset holds, newest first | `--asset`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline asset-holds list --status active` |
| `asset-holds show ID` | Show one asset hold | — | `frostline asset-holds show 1` |
| `asset-holds update ID` | Reword an active asset hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline asset-holds update 1 --review-by 2027-01-20` |
| `asset-holds check ASSET` | Is the asset on hold? (exit 1 if so) | — | `frostline asset-holds check FORK-1` |
| `asset-holds release ID` | Release a hold, keeping its history | `--note` | `frostline asset-holds release 1 --note "Chain replaced and load-tested"` |

`check` exits 0 while the asset is clear and 1
while a hold is active, so scripts can gate
operating and transfer work on it. Releasing
keeps the row for history with its release stamp
and note, releasing again is a no-op, and a
released hold cannot change; after release a new
hold can be placed. `update` changes only the
fields given, an empty `--note` or `--review-by`
clears it, and a no-op update writes no audit
entry. Rewording and releasing a disposed
asset's recorded hold still work. A hold is a
register operating work consults: placing one
does not itself change the asset's status,
dispose of it, or cancel maintenance.

### `vehicle-holds` — vehicle hold register

One active hold per vehicle: the reason the
trailer or container must not be dispatched,
loaded, or moved — a safety concern,
maintenance, damage, a documentation problem,
an inspection finding — with the category
(`safety`, `maintenance`, `damage`,
`documentation`, `inspection`, or `other`;
`safety` by default), the severity (`minor`,
`major`, or `critical`; stated by the operator, no
default), an optional note, and an optional review
date kept
on the record. This is the roadworthiness
fence, distinct from retirement, which is the
end-of-life state; a hold never retires, moves,
or reassigns anything by itself. Placing a
second hold while one is active is refused,
naming the hold already in force. When the
yard vehicle register is present the vehicle
must exist, and a retired vehicle takes no new
hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `vehicle-holds place VEHICLE REASON` | Place a hold on a vehicle | `--category`, `--severity`, `--note`, `--review-by` | `frostline vehicle-holds place TRL-204 "Landing leg cracked" --category damage --severity critical --review-by 2027-01-15` |
| `vehicle-holds list` | List vehicle holds, newest first | `--vehicle`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline vehicle-holds list --status active` |
| `vehicle-holds show ID` | Show one vehicle hold | — | `frostline vehicle-holds show 1` |
| `vehicle-holds update ID` | Reword an active vehicle hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline vehicle-holds update 1 --review-by 2027-01-20` |
| `vehicle-holds check VEHICLE` | Is the vehicle on hold? (exit 1 if so) | — | `frostline vehicle-holds check TRL-204` |
| `vehicle-holds release ID` | Release a hold, keeping its history | `--note` | `frostline vehicle-holds release 1 --note "Leg replaced and inspected"` |

`check` exits 0 while the vehicle is clear and
1 while a hold is active, so scripts can gate
dispatch and loading work on it. Releasing
keeps the row for history with its release
stamp and note, releasing again is a no-op, and
a released hold cannot change; after release a
new hold can be placed. `update` changes only
the fields given, an empty `--note` or
`--review-by` clears it, and a no-op update
writes no audit entry. Rewording and releasing
a retired vehicle's recorded hold still work. A
hold is a register dispatch work consults:
placing one does not itself change the
vehicle's status, retire it, or cancel a stay
or route.

### `pallet-holds` — pallet hold register

One active hold per pallet type: the reason
pallets of this type must not be issued,
exchanged, or loaded — a safety concern,
damage, contamination, an inspection finding,
a documentation problem — with the category
(`safety`, `damage`, `contamination`,
`inspection`, `documentation`, or `other`;
`safety` by default), the severity (`minor`,
`major`, or `critical`; stated by the operator, no
default), an optional note, and an optional review
date kept
on the record. This is the pool fence, distinct
from retiring the pallet type, which is the
end-of-life state that freezes its deposit
terms; a hold never retires a type, writes
pallets off, moves stock, or forgives a
customer balance by itself. Placing a second
hold while one is active is refused, naming the
hold already in force. When the pallet-type
register is present the type must exist, and a
retired type takes no new hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `pallet-holds place PALLET REASON` | Place a hold on a pallet pool | `--category`, `--severity`, `--note`, `--review-by` | `frostline pallet-holds place EUR-1 "Deck boards cracked" --category damage --severity critical --review-by 2027-01-15` |
| `pallet-holds list` | List pallet holds, newest first | `--pallet`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline pallet-holds list --status active` |
| `pallet-holds show ID` | Show one pallet hold | — | `frostline pallet-holds show 1` |
| `pallet-holds update ID` | Reword an active pallet hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline pallet-holds update 1 --review-by 2027-01-20` |
| `pallet-holds check PALLET` | Is the pallet pool on hold? (exit 1 if so) | — | `frostline pallet-holds check EUR-1` |
| `pallet-holds release ID` | Release a hold, keeping its history | `--note` | `frostline pallet-holds release 1 --note "Pool inspected and sorted"` |

`check` exits 0 while the pool is clear and 1
while a hold is active, so scripts can gate
issue and exchange work on it. Releasing keeps
the row for history with its release stamp and
note, releasing again is a no-op, and a
released hold cannot change; after release a
new hold can be placed. `update` changes only
the fields given, an empty `--note` or
`--review-by` clears it, and a no-op update
writes no audit entry. Rewording and releasing
a retired type's recorded hold still work. A
hold is a register issue and exchange work
consults: placing one does not itself change
the type's status, retire it, or cancel
movements.

### `container-holds` — container hold register

One active hold per container: the reason the
box must not be stuffed, stripped, sealed, or
released for loading — a safety concern,
damage, contamination, a customs examination,
an inspection finding, a documentation
problem — with the category (`safety`,
`damage`, `contamination`, `customs`,
`inspection`, `documentation`, or `other`;
`safety` by default), the severity (`minor`,
`major`, or `critical`; stated by the operator, no
default), an optional note, and an optional review
date kept
on the record. This is the cargo fence,
distinct from the vehicle hold's
roadworthiness fence on dispatch and from
retirement, which is the end-of-life state; a
hold never retires, dispatches, moves, or
reassigns anything by itself. Placing a second
hold while one is active is refused, naming the
hold already in force. When the yard register
is present the plate must name a container or
reefer container — a plate registered as a
trailer or reefer trailer is refused rather
than fenced — and a retired container takes no
new hold.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `container-holds place CONTAINER REASON` | Place a hold on a container | `--category`, `--severity`, `--note`, `--review-by` | `frostline container-holds place MSKU-204 "Door seal torn" --category damage --severity critical --review-by 2027-01-15` |
| `container-holds list` | List container holds, newest first | `--container`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline container-holds list --status active` |
| `container-holds show ID` | Show one container hold | — | `frostline container-holds show 1` |
| `container-holds update ID` | Reword an active container hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline container-holds update 1 --review-by 2027-01-20` |
| `container-holds check CONTAINER` | Is the container on hold? (exit 1 if so) | — | `frostline container-holds check MSKU-204` |
| `container-holds release ID` | Release a hold, keeping its history | `--note` | `frostline container-holds release 1 --note "Customs cleared the box"` |

`check` exits 0 while the container is clear
and 1 while a hold is active, so scripts can
gate stuffing, stripping, sealing, and release
work on it. Releasing keeps the row for
history with its release stamp and note,
releasing again is a no-op, and a released
hold cannot change; after release a new hold
can be placed. `update` changes only the
fields given, an empty `--note` or
`--review-by` clears it, and a no-op update
writes no audit entry. Rewording and releasing
a retired container's recorded hold still
work. A hold is a register handling work
consults: placing one does not itself change
the container's status, retire it, or cancel a
stay or dispatch.

### `site-holds` — site hold register

One active hold per site: the reason the site
must not operate — a safety concern, a
maintenance problem, contamination, a security
incident, a regulatory order — with the
category (`safety`, `maintenance`,
`contamination`, `security`, `regulatory`, or
`other`; `safety` by default), the severity
(`minor`, `major`, or `critical`; stated by the
operator, no default), an optional note, and an
optional
review date kept on the record. This is the
operations fence, distinct from closing the
site, which is the end-of-life state; a hold
never closes a site, cancels a transfer, moves
stock, or changes a chamber assignment by
itself. Placing a second hold while one is
active is refused, naming the hold already in
force. When the site register is present the
site must be real, and a closed site takes no
new hold; an inactive site may still be held,
so the fence is in force when it returns to
service.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `site-holds place SITE REASON` | Place a hold on a site | `--category`, `--severity`, `--note`, `--review-by` | `frostline site-holds place NORTH "Roof leak over chamber row" --category maintenance --severity critical --review-by 2027-01-15` |
| `site-holds list` | List site holds, newest first | `--site`, `--status`, `--category`, `--severity`, `--limit` (200), `--offset` | `frostline site-holds list --status active` |
| `site-holds show ID` | Show one site hold | — | `frostline site-holds show 1` |
| `site-holds update ID` | Reword an active site hold | `--reason`, `--note`, `--category`, `--severity`, `--review-by` | `frostline site-holds update 1 --review-by 2027-01-20` |
| `site-holds check SITE` | Is the site on hold? (exit 1 if so) | — | `frostline site-holds check NORTH` |
| `site-holds release ID` | Release a hold, keeping its history | `--note` | `frostline site-holds release 1 --note "Roof repaired and inspected"` |

`check` exits 0 while the site is clear and 1
while a hold is active, so scripts can gate
receiving and dispatch work on it. Releasing
keeps the row for history with its release
stamp and note, releasing again is a no-op,
and a released hold cannot change; after
release a new hold can be placed. `update`
changes only the fields given, an empty
`--note` or `--review-by` clears it, and a
no-op update writes no audit entry. Rewording
and releasing a closed site's recorded hold
still work. A hold is a register operating
work consults: placing one does not itself
change the site's status, close it, or cancel
a transfer.

### `export` / `import` — CSV interchange

```
frostline export ENTITY [--out PATH]
frostline import ENTITY PATH [--dry-run] [--skip-errors]
```

Export entities: `sites`, `chambers`, `locations`, `customers`,
`products`, `lots`, `stock`, `movements`, `orders`, `invoices`,
`equipment`, `energy_meters`, `service_levels`, `returns`,
`pallets`, `tempering_jobs`, `audit`, `labour_workers`,
`labour_shifts`, `labour_tasks`, `dock_doors`, `dock_carriers`,
`dock_appointments`, `tempering_billing`, `insurance_policies`,
`insurance_claims`, `insurance_claim_lines`,
`insurance_claim_evidence`, `picking_waves`, `wave_orders`,
`recalls`, `recall_lots`, `recall_exposures`, `recall_recoveries`,
`customer_contracts`, `contract_tiers`,
`dock_detention_assignments`, `dock_detention_billing`,
`tax_jurisdictions`, `tax_rules`, `customer_tax_profiles`,
`invoice_tax_lines`, `count_policies`, `count_schedule_items`,
`portal_packs`, `edi_interchanges`, `edi_staged_orders`,
`edi_staged_lines`, `edi_segment_errors`,
`edi_acknowledgements`, `yard_spots`, `yard_vehicles`,
`yard_stays`, `yard_moves`, `yard_temp_checks`, `currencies`,
`fx_rates`, `rate_card_currencies`, `invoice_currencies`,
`contract_shortfall_billing`, `mapping_studies`,
`mapping_placements`, `mapping_readings`,
`sensor_calibration_plans`, `sensor_calibrations`, `suppliers`,
`purchase_orders`, `purchase_order_lines`, `purchase_receipts`,
`purchase_receipt_lines`, `supplier_invoices`,
`supplier_invoice_lines`, `supplier_payments`,
`crossdock_lanes`, `crossdock_flows`,
`crossdock_flow_allocations`, `incidents`, `incident_timeline`,
`incident_actions`, `onboarding_templates`,
`onboarding_template_items`, `onboarding_cases`,
`onboarding_documents`, `transport_routes`, `transport_stops`,
`transport_temp_checks`, `scheduling_patterns`,
`scheduling_pattern_days`, `scheduling_assignments`,
`scheduling_leave_requests`, `scheduling_roster_entries`,
`scheduling_swap_requests`, `scheduling_leave_policies`,
`scheduling_leave_ledger`, `scheduling_coverage_requirements`,
`fixed_assets`, `asset_revaluations`, `service_sla_policies`,
`service_tickets`, `service_ticket_messages`, `cost_centres`,
`budgets`, `budget_lines`, `budget_actuals`,
`budget_revisions`, `training_courses`,
`training_course_roles`, `training_sessions`,
`training_enrolments`, `training_competencies`,
`visitor_companies`, `visits`, `permits`, `permit_hazards`,
`permit_controls`, `permit_isolations`, `permit_events`,
`document_retention_policies`, `documents`, `document_versions`,
`document_acknowledgements`, `risks`, `risk_controls`,
`risk_actions`, `risk_reviews`, `portal_tokens`,
`portal_access_log`, `portal_token_usage`,
`credit_note_currencies`, `webhook_subscriptions`,
`webhook_deliveries`, `webhook_delivery_attempts`,
`report_subscriptions`, `report_subscription_runs`, `api_keys`,
`retention_policies`, `retention_sweeps`, `operators`,
`operator_sessions`, `login_attempts`, `feature_flags`,
`feature_flag_overrides`, `feature_flag_history`,
`message_templates`, `message_template_versions`,
`scheduled_jobs`, `scheduled_job_runs`, `contacts`,
`contact_methods`, `contact_tags`, `saved_views`,
`units_of_measure`, `holidays`, `fx_reference_rates`,
`site_hours_profiles`, `site_opening_hours`, `holiday_packs`,
`holiday_pack_entries`, `dock_door_blackouts`,
`chamber_defrost_schedules`, `calibration_reminder_rules`,
`calibration_reminder_assignments`, `chamber_energy_budgets`,
`dock_door_maintenance_windows`, `customer_credit_holds`,
`location_quarantine_holds`, `supplier_quality_holds`,
`chamber_access_holds`, `dock_door_holds`, `sensor_holds`,
`customer_holds`, `location_holds`, `asset_holds`,
`vehicle_holds`, `pallet_holds`, `container_holds`, `site_holds`.
Portal token,
webhook, API key, operator, and operator-session export is
metadata only — no password or token hash column exists to export.
Output
goes to stdout unless `--out` names a file. Exporting an entity
whose table a pre-domain database does not have yet is a typed
error naming the missing table, not a raw database failure.

Import entities and columns (required first; headers are strict —
unknown or missing columns are rejected with the expected list):

| Entity | Required columns | Optional columns |
|---|---|---|
| `customers` | `code`, `name` | `email`, `phone`, `billing_terms_days`, `credit_limit_cents`, `status`, `created_at` |
| `products` | `customer_code`, `sku`, `name` | `unit`, `temp_class`, `shelf_life_days`, `weight_grams`, `status`, `created_at` |
| `locations` | `code`, `chamber_code` | `aisle`, `rack`, `level`, `position`, `kind`, `capacity_units`, `status`, `created_at` |
| `readings` | `sensor_code`, `recorded_at` | `temp_c`, `temp_milli` (one of them, per row) |
| `stock` | `customer_code`, `sku`, `lot_code`, `location_code`, `qty_units` | `expiry_date` |

Imports upsert customers/products/locations by natural key, report
every bad row by line number, and are all-or-nothing unless
`--skip-errors`. `--dry-run` validates and counts without applying.
Imported readings never open or close excursions. A stock file
states what it is with `--entry-kind`: `receiving` for a delivery,
which must carry `--authorization-number` from its paperwork (spent
once; importing the same authorization again is refused), or
`opening` for opening balance, which writes an `opening` movement
per row and is charged receiving fees only with
`--charge-receiving`. Stock entry is additive, capacity- and
expiry-checked.

```bash
frostline export stock --out stock.csv
frostline import customers customers.csv --dry-run
frostline import stock delivery.csv --entry-kind receiving --authorization-number AUTH-1001
frostline import stock opening-stock.csv --entry-kind opening --skip-errors
```

Exported cells that would read as spreadsheet formulas (starting
with `=`, `+`, `-`, `@`, tab, or carriage return) are
apostrophe-escaped, so a customer named `=2+2` cannot execute in a
spreadsheet. Imports enforce the same guards as the service layer:
a closed customer cannot be resurrected, a product's temperature
class cannot change under stock on hand, locations cannot move
between chambers or shrink below occupancy, and opening stock
obeys temperature compatibility, chamber status, and expiry rules.

### `snapshot` — whole catalog + inventory as JSON

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `snapshot export` | Versioned, code-keyed JSON snapshot of catalog and inventory | `--out` (default: stdout) | `frostline snapshot export --out snapshot.json` |
| `snapshot import PATH` | Import a snapshot; stock lands ledger-explained (`opening`/`adjust` movements, never charged as receiving) | `--on-conflict` (`skip`/`update`/`fail`, default `skip`), `--dry-run` | `frostline snapshot import snapshot.json --dry-run` |

Export → import → export is byte-equal, so a snapshot can seed a
second site or prove two databases agree. Import validates before
applying and reports what it created, updated, and skipped. The
current format is v44 — sites, sensors, excursions, transfers,
quality, maintenance, energy, service levels, returns, pallets,
tempering (including billing links), labour, dock appointments,
insurance claims, picking waves, recalls, customer contracts and
tiers, detention assignments and billing links, tax
jurisdictions, rules, profiles, and invoice tax lines, count
policies and schedule items, statement pack registry rows,
EDI interchanges with staged orders, lines, segment errors, and
acknowledgements, yard spots, vehicles, stays, moves, and
temperature checks, currencies, FX rates, rate-card and invoice
currency records, shortfall billing links, mapping studies,
placements, readings, calibration plans and certificates,
suppliers, purchase orders, lines, receipts, supplier invoices,
lines, and payments, cross-dock lanes, flows, and flow
allocations, incidents with timeline and CAPA actions,
onboarding templates, items, cases, and documents, transport
routes, stops, and temperature checks, scheduling patterns,
days, assignments, leave requests, roster entries, swaps, leave
policies and ledger, and coverage requirements, fixed assets
and revaluations, service-desk SLA policies, tickets, and
messages, cost centres, budgets with lines, actuals, and
revisions, training courses, roles, sessions, enrolments, and
competencies, visitor companies and visits, permits with
hazards, controls, isolations, and events, document retention
policies, documents with versions and acknowledgements, and
risks with controls, treatment actions, and reviews, portal
tokens with their access log and daily usage, credit-note
currency snapshots, webhook subscriptions with deliveries
and attempts, report subscriptions with their run ledger, API
keys (metadata only), retention policies with their sweep
ledger, operators and their sessions (metadata only), login
attempts, feature flags with overrides and change history,
message templates with their immutable versions, scheduled
jobs with their run ledger, address book contacts with
their ordered channels and tags, saved views, units of
measure, holidays, FX reference rates, site hours profiles
with their opening windows, holiday packs with their
entries, dock door blackouts, chamber defrost schedules,
calibration reminder rules with their sensor assignments,
chamber energy budgets, dock door maintenance windows,
customer credit holds, location quarantine holds, supplier
quality holds, chamber access holds, dock door access
holds, sensor holds, customer holds, location holds, asset
holds, vehicle holds, pallet holds, and container holds
round-trip alongside
catalog and inventory — and import still accepts v1–v42
documents, reading sections they predate as empty. Unknown
sections and declared counts that do not
match the rows are refused as corrupt rather than silently
dropped, and terminal records (a retired meter, a closed RMA, a
completed job) re-import only identically. Portal token hashes
never export: a restored token keeps its record, scopes, expiry,
and revoked state, but its credential does not verify — the
operator reissues it, and `doctor` warns while an active restored
token waits. Reconciling into the origin database never touches a
live token's stored hash. Webhook signing secrets follow the same
rule: a restored subscription arrives paused with an unusable
marker secret, and the operator rotates the secret, then resumes
it; `doctor` warns until then. API key hashes follow the same
rule: a restored key keeps its name, scopes, expiry, usage, and
revoked state, but its credential does not verify — the operator
reissues it under a new name, and `doctor` warns while an active
restored key waits. Reconciling into the origin database never
touches a live key's stored hash. Operator password hashes and
session token hashes follow the same rule: a restored operator
arrives disabled with an unusable marker password, an active
session restores revoked, and recovery is reset-password plus
enable followed by a fresh login; `doctor` warns while a restored
operator still carries the marker. Already-disabled operators and
already-revoked sessions restore exactly, login attempts round-trip
as history, and reconciling into the origin database never touches
a live password or session. Feature flags reconcile normally,
their overrides must name an existing site or customer, and their
change history is append-only. Template versions are immutable:
meeting a saved version number with different wording is refused
even under `update`, version numbers stay contiguous from 1, and
the current-version pointer must name a saved version. Job runs
are append-only and reconcile with the job's counters, last-run
stamps, and failure streak as one story — appending runs without
the advanced counters, or counters without their runs, is refused,
since marking a run moves both together. Contacts reconcile by
name within kind, channels by their ordered position slots — an
edit or reorder converges slot by slot under `update`, while a
channel the snapshot no longer carries stays, per the additive
pattern — and every named contact is re-judged after import: at
least one channel, at most ten per type with contiguous positions
from zero, and at most twenty tags. Saved views reconcile by
owner, entity, and name with their filter in canonical form; a
document carrying two defaults for one owner and entity is
refused, and a default arriving over a different stored default
clears the stored one, while `skip` and `fail` leave it
untouched. A unit's definition is immutable across restore too:
a document whose dimension or factor for an existing code differs
from the stored one is refused under every conflict policy, since
restoring must never rewrite what a recorded quantity means,
while name, description, and retired lifecycle reconcile normally
and a base unit can never arrive retired. Holidays reconcile by
stored date, site, and name, and a holiday naming a site must
find that site already restored, so a typo cannot create a
holiday no calendar shows. FX reference rates reconcile by
ordered pair and date as canonical decimal text only — a
trailing-zero, exponent, or float spelling is refused rather
than quietly rewritten — and corrections replace outright,
since nothing about a published figure is terminal. Site hours
profiles reconcile by site code and opening windows by site and
weekday; a profile naming a site must find that site already
restored, and a window needs its profile — restored in the same
document or already present — so its times never read in a silent
default zone. Republishing replaces, and closing a day deletes
its window. Holiday packs reconcile by code and their entries
by pack, stored date, and name; an entry needs its pack —
restored in the same document or already present — and its
occurrences must not collide with a same-named entry already
in the pack. Restoring a pack changes no calendar: applied
holidays restore with the holidays section, and republishing
replaces wording while removing an entry deletes it. Dock
door blackouts reconcile by door, window, and the moment
they were recorded, so a cancelled window and the
replacement recorded over its freed slot both restore as
history. A cancelled blackout is terminal: it re-imports
only identically, and rewriting or reopening it is refused
under every conflict policy, while an incoming cancellation
claims the active row it ends under `update` and an incoming
active window beside a cancelled twin creates new history
instead of resurrecting it. An incoming active window that
overlaps another active blackout on the door is refused,
and a blackout naming a door must find that door already
restored when the door register is present, though a
retired door still restores its history. Chamber defrost
schedules reconcile by chamber, weekday, and start time; a
schedule naming a chamber must find that chamber already
restored when the chamber register is present, though a
decommissioned chamber still restores its recorded pattern.
An incoming enabled run that overlaps another enabled run
on the chamber — Sunday spill into Monday included — is
refused, while disabled rows land first so a parked run
frees its slot for an enabled replacement in the same
document, and a parked pattern restores parked. Calibration
reminder rules reconcile by sensor type and assignments by
sensor code, rules landing first; an assignment must name an
existing rule — restored in the same document or already
present — and, when the sensor register is present, a sensor
that register holds, though a retired sensor still restores
its recorded assignment and the due list leaves it off.
Nothing here is terminal: deleting is outright and disabling
only parks, so a parked rule restores parked and reminds
nobody until it is enabled again. Chamber energy budgets
reconcile by chamber and period month; a budget naming a
chamber must find that chamber already restored when the
chamber register is present, though a decommissioned chamber
still restores its recorded budgets. Nothing here is terminal
either: deleting is outright and disabling only parks, so a
parked budget restores parked and stays off the variance
report until it is enabled again. Dock door maintenance
windows reconcile by door, window, and the moment they were
recorded, so a completed or cancelled window and the
replacement planned over its freed slot both restore as
history. A completed or cancelled window is terminal: it
re-imports only identically, and rewriting or reopening it
is refused under every conflict policy, while an incoming
closing claims the scheduled row it ends under `update` and
an incoming scheduled window beside its own closed twin in
the same document creates new history instead of
resurrecting it; a scheduled row claiming a closed identity
the document itself does not carry is refused. Closed rows
land first, freeing the slot for a replacement. An incoming
scheduled window that overlaps another scheduled window on
the door is refused, and a window naming a door must find
that door already restored when the door register is
present, though a retired door still restores its history.
Customer credit holds reconcile by customer and the moment
they were recorded, so a released hold and the replacement
placed after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the customer
for a replacement, and an incoming active hold is refused
while another active hold already stands on the customer.
A hold naming a customer must find that customer already
restored when the customer register is present, though a
closed customer still restores its history. Location
quarantine holds reconcile by location and the moment
they were recorded, so a released hold and the replacement
placed after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the location
for a replacement, and an incoming active hold is refused
while another active hold already stands on the location.
A hold naming a location must find that location already
restored when the location register is present, though a
decommissioned location still restores its history. Supplier
quality holds reconcile by supplier and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the supplier
for a replacement, and an incoming active hold is refused
while another active hold already stands on the supplier.
A hold naming a supplier must find that supplier already
restored when the supplier register is present, though a
closed supplier still restores its history. Chamber access
holds reconcile by chamber and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the chamber
for a replacement, and an incoming active hold is refused
while another active hold already stands on the chamber.
A hold naming a chamber must find that chamber already
restored when the chamber register is present, though a
decommissioned chamber still restores its history. Dock door
access holds reconcile by door and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the door
for a replacement, and an incoming active hold is refused
while another active hold already stands on the door.
A hold naming a door must find that door already
restored when the door register is present, though a
retired door still restores its history. Sensor
holds reconcile by sensor and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the sensor
for a replacement, and an incoming active hold is refused
while another active hold already stands on the sensor.
A hold naming a sensor must find that sensor already
restored when the sensor register is present, though a
retired sensor still restores its history. Customer
holds reconcile by customer and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the customer
for a replacement, and an incoming active hold is refused
while another active hold already stands on the customer.
A hold naming a customer must find that customer already
restored when the customer register is present, though a
closed customer still restores its history. Location
holds reconcile by location and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the location
for a replacement, and an incoming active hold is refused
while another active hold already stands on the location.
A hold naming a location must find that location already
restored when the location register is present, though a
decommissioned location still restores its history. Asset
holds reconcile by asset and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the asset
for a replacement, and an incoming active hold is refused
while another active hold already stands on the asset.
A hold naming an asset must find that asset already
restored when the fixed-asset register is present, though a
disposed asset still restores its history. Vehicle
holds reconcile by vehicle plate and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the vehicle
for a replacement, and an incoming active hold is refused
while another active hold already stands on the vehicle.
A hold naming a vehicle must find that vehicle already
restored when the yard-vehicle register is present, though a
retired vehicle still restores its history. Pallet
holds reconcile by pallet type and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the pallet
type for a replacement, and an incoming active hold is
refused while another active hold already stands on the
pallet type. A hold naming a pallet type must find that
type already restored when the pallet-type register is
present, though a retired type still restores its history.
Container
holds reconcile by container plate and the moment they were
recorded, so a released hold and the replacement placed
after it both restore as history. A released hold is
terminal: it re-imports only identically, and rewriting or
reopening it is refused under every conflict policy, while
an incoming release claims the active hold it ends under
`update` and an incoming active hold beside its own
released twin in the same document creates new history
instead of resurrecting it; an active row claiming a
released identity the document itself does not carry is
refused. Released rows land first, freeing the container
for a replacement, and an incoming active hold is refused
while another active hold already stands on the container.
A hold naming a container must find that container already
restored as a container or reefer container when the
yard-vehicle register is present — a plate registered as a
trailer or reefer trailer is refused rather than fenced —
though a retired container still restores its history.

### `label` — printable lot and location labels

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `label lot CUSTOMER SKU LOT` | Label for one lot, with Code 39 barcode and checksum | `--location` (quantity at this location only) | `frostline label lot ACME PEAS-1KG LOT-2601` |
| `label location CODE` | Label for one location | — | `frostline label location A-01-1` |
| `label sheet` | Batch label sheet, paged | `--receipt` (one lot label per receipt line), `--location-prefix`, `--chamber`, `--columns` (2), `--rows-per-page` (4), `--out` | `frostline label sheet --receipt RCV-1001 --out labels.txt` |

### `feed` — system-to-system feeds

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `feed orders PATH` | Bulk-import draft orders from a CSV or JSON file, atomic per order | `--format` (`csv`/`json`, default: file suffix), `--skip-duplicates`, `--dry-run` | `frostline feed orders orders.csv --dry-run` |
| `feed audit` | Audit trail as JSON Lines, chronological | `--since`, `--until`, `--entity`, `--actor-filter`, `--limit`, `--out` | `frostline feed audit --since 2026-12-01 --out audit.jsonl` |
| `feed stock-changes SINCE` | Stock deltas aggregated from a timestamp or date (inclusive) | — | `frostline feed stock-changes 2026-12-26` |
| `feed shipments` | Export the fixed-width shipment file (Frostline layout) with trailer totals | `--from`, `--to` (inclusive), `--out` | `frostline feed shipments --from 2026-12-01 --to 2026-12-31 --out shipments.txt` |
| `feed shipments-parse PATH` | Validate and parse a fixed-width shipment file (Frostline layout) | — | `frostline feed shipments-parse shipments.txt` |

Imported orders are drafts only — confirmation, with its FEFO
allocation and credit guard, stays an explicit operator step.
`feed shipments-parse` round-trips what `feed shipments` writes, so
a partner can validate a file before consuming it. The shipment file
is Frostline's own 104-character HD/SH/TR layout: it is not EDIFACT,
X12, or any other standard EDI format. Standard EDI 940/945 is the
separate `edi` command group below. With `--json` and no `--out`,
`feed shipments` returns the file text under the
`fixed_width_shipments` key.

### `edi` — EDI 940 inbound orders and 945 shipping advice

Depositors that run an ERP drop a 940 file instead of typing
orders. Frostline stages exactly what the file asked for, with a
per-segment error report, and only then maps clean staged orders
to draft orders through the normal orders service.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `edi stage PATH` | Stage a 940 file (creates no orders) | — | `frostline edi stage inbox/940-0001.edi` |
| `edi list` | List staged interchanges | `--status` (`staged`/`partial`/`applied`/`rejected`), `--search` (sender, control number, or source name), `--limit`, `--offset` | `frostline edi list --status staged` |
| `edi show INTERCHANGE_ID` | One interchange with its segment errors | — | `frostline edi show 3` |
| `edi apply INTERCHANGE_ID` | Create draft orders from clean staged orders | — | `frostline edi apply 3` |
| `edi ack REFERENCE` | Generate a 945 shipping advice for a shipped order | `--sender` (default `FROSTLINE`), `--receiver` (default: the 940 sender, else the customer), `--out` (default: stdout) | `frostline edi ack ORD-1001 --out advice-1001.edi` |
| `edi acks` | List generated 945 advices | `--reference`, `--limit`, `--offset` | `frostline edi acks --reference ORD-1001` |
| `edi report` | EDI traffic summary | — | `frostline edi report` |

The accepted profile is X12-style (`*` separates elements, `~`
terminates a segment, newlines ignored), one functional group
(`GS` id `OW`) of 940 transactions: `W05*N*<reference>` starts an
order, `N1*DE*<name>*92*<code>` names the depositor by Frostline
customer code and is required, `N1*ST` ship-to, `G62*10`
requested ship date, `N9*PO` and `NTE` text join the order note,
`W27*M*<carrier>` sets the carrier, and each `LX` line carries
one `W01*<qty>*<uom>*SK|VN*<sku>` in whole units. Segment counts
and control numbers in `SE`/`GE`/`IEA` must agree with `ST`/`GS`/
`ISA`.

Staging never creates orders. The pair (sender, interchange
control number) may be staged only once — re-sending the same
file is a conflict, never a silent double-booking. Unknown
segments, malformed elements, unknown customers or SKUs, closed
customers, inactive products, and references that already exist
are recorded as per-segment errors against that order: an order
with errors is staged but never applied, while clean orders in
the same file apply independently. Envelope disagreements stage
the file as `rejected` for inspection and it cannot be applied;
only an unusable `ISA` refuses at parse time. Apply is
idempotent and crash-safe — applied orders skip, and an order
that failed only because the catalog moved after staging stays
retryable once the catalog is fixed. Applied orders are drafts:
confirmation, FEFO allocation, and the credit guard stay operator
decisions. `edi ack` works on shipped or delivered orders only,
records each advice with an outbound control number that is never
reused, and reports per-SKU/lot shipped quantities from the
allocations.

### `webhooks` — outbound webhook subscriptions

Other systems hear about Frostline events by subscribing to
audit-action prefixes: a subscription to `invoice` hears
`invoice.issued`, and `*` hears everything. Events queue in an
outbox and `dispatch` — meant for cron or a timer — attempts
every due delivery, so a slow or dead receiver never blocks the
operation that produced the event.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `webhooks create NAME URL` | Register a subscription; the signing secret prints once | `--event PREFIX` (repeatable, default `*`), `--secret` (default: generated) | `frostline webhooks create "billing sync" https://example.com/hook --event invoice` |
| `webhooks list` | List subscriptions | `--status` (`active`/`paused`), `--limit` (200), `--offset` | `frostline webhooks list --status active` |
| `webhooks show ID` | Show one subscription | — | `frostline webhooks show 1` |
| `webhooks pause ID` / `resume ID` | Pause or resume dispatch; queued deliveries wait | — | `frostline webhooks pause 1` |
| `webhooks rotate-secret ID` | Replace the signing secret, shown once | `--secret` (default: generated) | `frostline webhooks rotate-secret 1` |
| `webhooks ping ID` | Send a signed test ping; exits `0` on a 2xx answer, `1` otherwise | `--dry-run` (print payload and signature, send nothing) | `frostline webhooks ping 1 --dry-run` |
| `webhooks dispatch` | Attempt every due delivery | `--limit` (50) | `frostline webhooks dispatch --limit 100` |
| `webhooks deliveries` | Delivery log, newest first | `--subscription ID`, `--status` (`pending`/`delivered`/`failed`), `--limit` (200), `--offset` | `frostline webhooks deliveries --status failed` |
| `webhooks attempts ID` | Attempts recorded for one delivery | — | `frostline webhooks attempts 42` |
| `webhooks requeue ID` | Give a failed delivery a fresh attempt budget | — | `frostline webhooks requeue 42` |
| `webhooks stats` | Subscription/delivery counts and due work | — | `frostline webhooks stats` |

Names are unique case-insensitively. URLs must be HTTP(S) with a
host and no embedded credentials or fragment. The secret is
shown exactly once at creation and rotation — only its SHA-256
hash is kept, with a short fingerprint for listings. Deliveries
POST canonical JSON with `X-Frostline-Event`,
`X-Frostline-Delivery`, and `X-Frostline-Signature`
(`sha256=<hex>`, HMAC-SHA256 over the body keyed by the secret's
digest) headers; retries resend identical bytes. A 2xx answer
delivers; anything else retries after 1m, 5m, 15m, 1h, and 6h,
and the delivery is `failed` after 6 attempts until requeued
(attempt numbering and history continue). Paused subscriptions
queue nothing new — events during a pause are skipped, not held
— while a test ping still sends, as an explicit operator action.

## Safety

### `backup` — verified database backups

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `backup create` | Online-backup copy, integrity-verified, with SHA-256 manifest sidecar | `--dir` (`backups`), `--label`, `--no-manifest` | `frostline backup create --dir backups --label month-end` |
| `backup list` | Backups in a directory, tamper-checked against manifests | `--dir` | `frostline backup list --dir backups` |
| `backup restore SOURCE` | Restore a verified backup; keeps a safety copy of the replaced database | `--target` (default: the `--db` database) | `frostline backup restore backups/frostline-20261226.db` |

Restore refuses a corrupt backup, a schema newer than this
Frostline supports, and downgrading the target's schema. The restore
itself is recorded in the restored database's audit log.

### `doctor` — database and operational health

```
frostline doctor [--now TIMESTAMP]
```

Integrity and consistency errors (corruption, reserved above
on-hand, locations over capacity, invoice totals that do not add
up, overpayment, unresolved critical excursions, newer schema) exit
`1`. Operational warnings (expired stock still available, excursions
open over 24 hours, silent or faulty sensors, overdue calibration,
unmarked overdue invoices, orders stuck in picking, stock in blocked
locations, open orders for suspended customers, late receipts) are
reported without failing. `--now` evaluates as of a past or future
timestamp, for audits and tests. Every finding is explained in
[troubleshooting](troubleshooting.md#doctor-findings).

### `audit` — audit trail inspection

Read-only answers about the append-only audit log: filtered
queries, exports for auditors, activity summaries, retention
reporting, and integrity checks. Nothing here updates or deletes a
row, and retention is reported, never enforced. Detail payloads are
decoded from JSON and secret-looking keys redacted with the logging
layer's rules before anything leaves the building.

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `audit list` | Filtered entries, newest first, with `total_matching` for paging | `--actor-filter` exact actor, `--actor-prefix`, `--action-prefix` e.g. `order.`, `--entity`, `--entity-id`, `--since`, `--until` (bare date covers the whole day), `--limit` (100, max 1000), `--offset`, `--oldest-first` | `frostline audit list --action-prefix order. --since 2026-12-01` |
| `audit show ENTRY_ID` | One entry by id, detail decoded and redacted | — | `frostline audit show 42` |
| `audit export PATH` | Filtered entries to a file, oldest first | `--format` (`csv`/`json`), `--overwrite`, `--limit` (10000, max 100000), same filters as `list` | `frostline audit export audit.csv --since 2026-12-01` |
| `audit summary` | Counts by action and day, busiest actors, action taxonomy | `--since`, `--until`, `--top` (10) | `frostline audit summary --since 2026-12-01 --top 5` |
| `audit retention` | Age profile against a retention horizon (report only) | `--retention-days` (365), `--now` | `frostline audit retention --retention-days 730` |
| `audit integrity` | Check id gaps, timestamp ordering, blank fields; exits `1` on problems | `--now` | `frostline audit integrity` |
| `audit chain export PATH` | Filtered entries as a tamper-evident hash-chained JSONL file, oldest first | `--overwrite`, `--limit` (10000), same filters as `list` | `frostline audit chain export audit.jsonl --since 2026-12-01` |
| `audit chain verify PATH` | Verify a hash-chained export; exits `0` intact, `1` broken | `--against-db` (also compare each record to the live row) | `frostline audit chain verify audit.jsonl --against-db` |
| `audit chain summary` | Filtered counts by action, entity, and actor | same filters as `list` | `frostline audit chain summary --actor-prefix ops-` |

Prefix filters match literally — `%` and `_` in a prefix are
escaped, not wildcards — and `--actor-filter` and `--actor-prefix`
cannot be combined. Export refuses to overwrite an existing file
without `--overwrite`, CSV cells are formula-injection safe, and
`truncated` reports whether `--limit` cut the result short. The
retention report counts rows beyond the horizon and buckets ages
(0–30/31–90/91–180/181–365/over 365 days) with
`deletion: not_performed` in the output: there is no delete path.
Integrity counts id-gap ranges, timestamps running backwards
against id order, blank actor/action/entity fields, and malformed
or future timestamps beyond clock skew, with capped samples of
each. Exports, imports, backups, and restores are audited too, so
the trail covers its own inspection exports.

The chain export is the auditor-grade form: a manifest line
recording the filters, one record per entry carrying the previous
record's SHA-256 hash, and a trailer with the record count and
head hash, so altering, deleting, reordering, or truncating
records breaks verification at a named line. Details are redacted
before hashing, so the chain covers exactly what the file shows.
`verify` never raises on a tampered file — it lists line-numbered
problems — and `--against-db` additionally catches database rows
edited after export. A wholesale rewrite that recomputes every
hash is caught only if the head hash from the export result was
anchored outside the file; record it somewhere the file cannot
reach.

### `health` / `metrics` — supervisor verdict and KPIs

```
frostline health [--exit-on degraded|down]
frostline metrics [--format table|json|prometheus]
```

`health` prints one verdict — `ok`, `degraded`, or `down` — with a
per-check table, and exits `0`, `1`, or `2` respectively. Checks
cover database reachability, schema version, integrity
(`quick_check` and foreign keys), free disk space on the database
volume, critical excursions, overdue invoices, orders stuck in
picking over 48 hours, and the `doctor` findings folded in.
Critical excursions degrade rather than down the verdict (page a
human); `down` is reserved for data-integrity failures.
`--exit-on down` makes only `down` fail the command, which is what
container healthchecks usually want.

`metrics` computes warehouse KPIs on demand (there is no daemon):
on-hand/reserved/available units, rated capacity and occupancy,
open excursions by severity, chambers and orders by status,
receipts expected/arrived today, unpaid and overdue invoice totals
in cents, lots expiring within 7/30 days, and movements in the
last 24 hours by kind. `--format prometheus` renders the same
numbers as Prometheus text exposition; `--json` selects JSON.

### `log` — logging configuration

| Command | Purpose | Key options | Example |
|---|---|---|---|
| `log config` | Show the effective logging configuration (flags, environment, defaults) | — | `frostline log config` |
| `log emit` | Emit one test log record to verify the setup | `--level` (`DEBUG`…`CRITICAL`, default `INFO`), `--message` | `frostline --log-level INFO --log-format json log emit` |

Logging is opt-in: with no `--log-*` flag and no `FROSTLINE_LOG_*`
variable, Frostline installs a null handler and command output is
unchanged. When enabled, each invocation logs start (debug),
finish with exit code and duration (info), and failure with the
typed error name (error) — never the error message text. Records
carry actor, command, and database basename as context, and values
under secret-looking keys are redacted before any handler sees
them.

### Error tracking

There is no `error` command; tracking is configured by environment
and hooks the CLI error path:

| Variable | Meaning |
|---|---|
| `FROSTLINE_ERROR_WEBHOOK_URL` | HTTP(S) endpoint for error reports. Unset or blank disables tracking entirely — no network activity. |
| `FROSTLINE_ERROR_WEBHOOK_TOKEN` | Optional bearer token, sent only as an `Authorization` header, never in the payload. |
| `FROSTLINE_ERROR_WEBHOOK_TIMEOUT_SECONDS` | Send timeout in seconds (default 3, clamped to 30). |
| `FROSTLINE_SENTRY_DSN` | Sentry project DSN (hosted or self-hosted). Unset or blank disables the Sentry sink; malformed DSNs are ignored. |

When enabled, a failed command posts one JSON report (error type,
truncated message, exit code, actor/command/database context,
version) after passing it through the same secret redaction as log
records. With a DSN set, the same redacted failure also goes to
Sentry as a standard envelope — exception type and message, level,
and release, with no stacktrace frames — using only the standard
library, so there is no SDK dependency. Both sinks may be
configured together; one failing never blocks the other.
Non-HTTP(S) URLs are ignored, and every reporting failure
is swallowed: tracking can never change a command's output, exit
code, or traceback behavior. Several sites can point at one small
collector to see failures across the estate.

## See also

- [Operator guide](operator-guide.md) — these commands in workflow
  order.
- [Data model](data-model.md) — what the commands act on.
- [Troubleshooting](troubleshooting.md) — when a command refuses.
