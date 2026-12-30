# Rules and sources

Every rule, price, and file format in Frostline must trace to one of
three origins, and this document is the register:

1. **A real source** — a law, standard, or published specification,
   cited with a link.
2. **A named country setting** — a value that only makes sense inside
   one jurisdiction, labelled with that jurisdiction.
3. **A user-chosen value** — the operator or customer decides; the
   software stores and applies it but never invents it.

Values that fitted none of the three were flagged **INVENTED** in an
earlier revision of this register. That work is done, and none remain
operating silently: every such value below now either traces to a
source, is a named country setting, is stated by the
operator/customer/admin at the point of use, or is honestly labelled
site policy or a Frostline heuristic. Anything labelled Frostline's
own label or heuristic is shown to the user as such, never as a rule;
the user sets or overrides it where it affects their work, and it
must never be presented as law, standard, or compliance, or silently
decide for the operator. Where a former silent value is mentioned, it
is history explaining what changed, not a value still operating.
Guard rails that only reject nonsense input (for example a temperature
of 500 °C or a tax rate above 100%) are not rules about the business;
they are listed separately at the end.

## Temperature limits and bands

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| A chamber's permitted band (min, max, target) is entered by the operator; no band is built in | User-chosen | Correct by design. The law sets limits per product, not per room, so the operator sets the room to meet them. |
| Cold holding of time/temperature-control-for-safety food at 5 °C (41 °F) or below | Named country setting: United States | FDA Food Code 2022, section 3-501.16: <https://www.fda.gov/food/fda-food-code/food-code-2022>. A model code adopted by US jurisdictions, not a worldwide law. Offer it as a named preset ("US FDA Food Code chilled: max 5 °C"), never as a silent default. |
| Frozen food kept frozen; freezer practice at -18 °C (0 °F) or below | Named country setting: United States / EU practice | The FDA Food Code requires stored frozen food to be maintained frozen without giving a number (section 3-501.11, same link). -18 °C is the widely used quality figure in EU national rules and guidance under Regulation (EC) No 852/2004, which itself sets no number: <https://eur-lex.europa.eu/eli/reg/2004/852/2009-04-20/eng>. Offer as named presets, not defaults. |
| Cold chain must not be interrupted; food kept at temperatures that do not risk health | Real source: EU law | Regulation (EC) No 852/2004, Article 1 and Annex II Chapter IX: <https://eur-lex.europa.eu/eli/reg/2004/852/2009-04-20/eng>. Outcome-based; numeric limits come from product rules and national law. |
| Product temperature classes: frozen, chilled, ambient | User-chosen model | The three classes are a simplification, not a standard. Real limits are per product (for example fresh poultry 4 °C, minced meat 2 °C in EU practice), and the chamber band the operator enters is the binding limit. **Done (w8-sources):** there is no class default — service, CLI (`--temp-class` required), CSV import, snapshot import, and the screen setup form all refuse a product whose class was not stated by the user, naming the choice to make; the screen asks, never pre-fills. |
| Which chamber kinds may hold a product (`allowed_chamber_kinds`) | User-chosen, per product | **Done (w8-sources):** placement enforces only the kinds the operator stated for that product from its specification. The CLI requires `--allowed-chamber-kinds` at `product add`; the service and both imports accept omission only as honestly unstated (stored NULL, `allowed_chamber_kinds_stated: false`, existing stored kinds kept on update), and an unstated product is refused at putaway and putaway suggestion, naming the choice, instead of being judged by a table. The operator may state any kinds, including ones the class suggestion would not pick, and that stated list wins everywhere, including capacity projection (unstated or unplaceable inbound is excluded and listed under `excluded_inbound`, never placed). The old class compatibility table (frozen → freezer/blast, chilled → chiller, ambient → ambient/chiller) survives in one place only, `catalog_temperature.TEMP_CLASS_CHAMBERS`, labelled as Frostline's own coarse starting suggestion for the operator's choice, not a standard; it is not enforced, and the duplicate planning copy was removed so no second table can drift. Dock/quarantine locations remain exempt (transit/isolation). |
| Temperatures stored as integer milli-degrees Celsius | Engineering choice | Exactness device, no external meaning. Celsius is the SI-derived unit in general use; Fahrenheit entry, if offered, must convert exactly and say so. |

## Excursion grading and escalation

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| An out-of-band reading opens an excursion; it stays open until acknowledged and resolved with a note | Real source (principle) | Monitoring plus corrective action plus records are HACCP principles 4, 5, and 7 in Codex Alimentarius CXC 1-1969 and Article 5 of Regulation (EC) No 852/2004 (links above and below). |
| Excursion severity grading: minor/major deviation limits and a sustained duration that escalates one grade, per chamber | User-chosen (site policy per chamber) | No law or standard grades excursions this way; food safety depends on the product, the absolute temperature, and time, not on deviation alone. **Done (w8-sources):** the former built-in 2 °C / 5 °C / 4-hour grading is removed. The operator states all three thresholds together (`severity_minor_limit_milli`, `severity_major_limit_milli`, `severity_sustained_minutes`; CLI `chamber add` requires `--severity-minor-limit`, `--severity-major-limit`, and `--severity-sustained-minutes`, and `chamber update` states them all together or not at all; partial or reversed limits are refused). The service and snapshot import accept omission only as honestly unconfigured: such a chamber's excursions are recorded as `ungraded` (`severity_grading_configured: false`), never silently graded, and stating thresholds later grades new breaches only — stored excursions keep the grade or `ungraded` they were recorded with. Deviation up to the stated minor limit is minor, up to the major limit major, beyond it critical, escalating one grade at the stated sustained minutes; those words are the site's triage labels for its own thresholds, not a compliance scale: the grade only sorts the operator's attention on the Today screen, and the binding values are the chamber band the operator entered and the escalation ages the site states. |
| Escalation ages per severity, doubling thereafter | User-chosen (site escalation policy) | Operational policy, not a standard, so none is built in. **Done (w8-sources):** the former silent 15/60/240-minute defaults are removed — service and CLI (`--minor-minutes`, `--major-minutes`, `--critical-minutes`, all required) refuse a check that does not state the site's ages, and the report echoes the policy used so a page traces to the ages the site chose. An `ungraded` excursion has no per-severity age to judge it by, so it is named separately (`ungraded_excursion_ids`) rather than aged by an invented grade or dropped silently; alert evaluation likewise still fires on the breach, labelled `ungraded`, and a severity floor is not judged against invented limits. Never present as compliance. |
| Sensor-health detectors: stuck, silent, drift, noisy, jump, and compliance carry-forward thresholds | User-chosen (site sensor-health policy) | Plausible engineering heuristics with no external source, so none is built in. **Done (w8-sources):** the former silent values (6 readings / 60 min stuck, 120 min silent, 1.5 °C drift, 2 °C noisy stddev, 5 °C jump, 60 min carry-forward) are removed — service and CLI require every threshold to be stated from the site policy, and reports echo the thresholds used. A detector firing is a prompt to check, not proof of failure. |
| Mean kinetic temperature with activation energy 83.144 kJ/mol and gas constant 8.314462618 J/(mol·K) | Real source | USP General Chapter <1079.2>: delta-H of 83.144 kJ/mol "unless more accurate information is available from experimental studies": <https://www.usp.org/sites/default/files/usp/document/supply-chain/apec-toolkit/USP%20GC1079.2.pdf>. Note the scope: pharmaceutical storage and transport. For food, MKT is an indicator, not a legal limit; the screen must say which value was used and let the operator enter a product-specific one. |
| Sensor calibration interval and error tolerance | User-chosen (manufacturer specification / site HACCP plan) | Calibration frequency and acceptable error come from the sensor manufacturer and the site's HACCP plan, so neither is built in. **Done (w8-sources):** the former silent 180-day interval and 0.5 °C tolerance are removed — recording a calibration requires a stated due date or interval, a calibration plan requires both values, snapshot import refuses rows that omit them, and a certificate may only fall back to values on a stored active plan. Existing stored plans keep their values. |

## FEFO, expiry, and stock rotation

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| Picking reserves shortest-dated available stock first (FEFO); quarantined, damaged, or expired lots are never picked | Real source (practice) | Lot identification and stock rotation are in Codex CXC 1-1969 (lot identification "helps effective stock rotation"): <https://www.fao.org/4/w0124e/W0124E03.htm>. FEFO itself is established warehouse practice for dated goods, not a legal formula; no numbers are invented. |
| Expiry date comes from the lot as received; expiry sweep quarantines expired stock | User-chosen / label data | The date is the manufacturer's. Frostline must never compute or extend it. Shelf-life days on a product defaulting to 0 is a data-entry field, not a rule. |
| Cycle-count variance applied as a ledger correction; blind counts | Practice | No external numbers. Count frequency and tolerance, where configured, are site policy and must stay operator-entered. |

## Billing, prices, and tax

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| Rate-card prices: storage per unit-day, receiving/picking per unit, shipping per order, minimum charge | User-chosen | All entered by the operator per customer or as a site default card. No price is built in; an unset price is 0, which the screen must show as "not priced", never silently bill. |
| Tax rate in basis points on the rate card, capped at 10000 bps (100%) | User-chosen; cap is a guard rail | The rate itself is jurisdiction- and contract-specific. Frostline ships no tax rate. Named country presets (for example an EU member state's VAT rate) may be offered only with the country named and a link to the official rate page; none exist today, which is correct. |
| Money as integer minor units (cents); percentages as basis points; no floats | Engineering choice | Exactness device. Currency minor-unit exponents differ by currency ([ISO 4217](https://www.iso.org/iso-4217-currency-codes.html): 2 for EUR/USD, 0 for JPY, 3 for BHD/KWD), so none is assumed: `currency add --minor-units` is required and snapshot import refuses a currency row that omits `minor_units`, naming the field. The multi-currency code scales by the stated exponent difference and refuses to invent an FX rate. |
| Billing terms when adding a customer | User-chosen | Payment terms are contractual and jurisdiction-specific (some countries cap them by law). **Done (w8-sources):** the former silent 30-day default is removed — service, CLI (`--terms-days` required), CSV import, and snapshot import all refuse a customer whose terms were not stated, naming the agreement as the source. Existing stored terms are untouched. |
| Dunning stages: reminder, warning, and final ages plus the notice cooldown | User-chosen (site collections policy) | Collections policy, not law, so no stage age or cooldown is built in. **Done (w8-sources):** the former silent 1/14/30-day stages and 7-day cooldown are removed — the service requires `reminder_days`, `warning_days`, `final_days`, and `cooldown_days` explicitly, and the CLI requires `--reminder-days`, `--warning-days`, `--final-days`, and `--cooldown` on `dunning list` and `dunning record`, so an unstated policy is refused instead of invented. Late-payment interest, if ever added, is jurisdiction-specific and needs a named country setting with a source. |
| SLA targets: dispatch lead, OTIF target, excursion tolerance | User-chosen (customer contract) | Targets come from the signed customer agreement, so none is built in. **Done (w8-sources):** the former silent 24 h / 95.00% / 120 min defaults are removed — an unconfigured customer has no targets (`configured: false`, targets empty), is never judged in evaluation or breach reports (counted separately as not configured, `met` empty), and the first service level must state all three targets explicitly in service, CLI, and snapshot import; partial updates keep stored values. |
| Labour: standard day minutes and overtime multiplier | User-chosen (site labour policy) | Working time and overtime premia are set by law and contract per country, so neither is built in. **Done (w8-sources):** the former silent 480-minute day and 1.5x (15000 bps) premium are removed — shift creation requires `standard_minutes` and `overtime_multiplier_bps` in the service and `--standard-minutes` / `--overtime-bps` on the CLI, stated from the site's labour policy; stored shifts keep the values stated when rostered. |
| FX rates entered by the operator; conversion rounded half-up once | User-chosen | Correct: no rate is fetched or invented. Rounding mode is an accounting convention; state it on the invoice screen. |

## File formats and interchange

| Format in Frostline | Origin | Source / note |
| --- | --- | --- |
| Dates `YYYY-MM-DD`, timestamps ISO 8601 UTC with `Z` | Real source | ISO 8601-1:2019. The standard text is paywalled; the profile in use matches RFC 3339. Storing UTC and converting at the edge is the right call for excursion evidence. Import must accept the operator's local format only by explicit mapping, never by guessing day/month order. |
| Order import CSV columns `reference, customer_code, sku, qty` plus optional fields; JSON `{"orders": [...]}` | Frostline's own format | No external standard defines this layout. It must be documented as Frostline's format with a downloadable template and per-row errors; never presented as an industry standard. |
| Whole-site JSON snapshot, format name `frostline-snapshot`, versioned | Frostline's own format | Same as above: own format, versioned, documented. |
| Fixed-width shipment file (Frostline layout), 104-character records (HD/SH/TR) | Frostline's own format | This is not EDIFACT, X12, or any published EDI standard. **Done (w8-sources):** CLI help, JSON output, API primary names (`export_shipments_fixed_width` / `parse_shipments_fixed_width`), README, and docs call it the "fixed-width shipment file (Frostline layout)" so nobody promises a partner standard EDI; the former `*_edi` function names remain only as compatibility aliases and the 104-character HD/SH/TR layout is unchanged. Standard EDI 940/945 is the separate `edi` command group. If another real EDI format is needed, implement a named standard (for example UN/EDIFACT DESADV) as a separate format. |
| Audit feed as JSON Lines; stock-changes JSON | Frostline's own format | JSON Lines is a published convention; the field layout is Frostline's. Document fields; no invented claim. |
| Labels with Code 39 barcodes | Real source (symbology) | Code 39 is a published symbology (ISO/IEC 16388). But the encoded content is Frostline's own customer-SKU-lot string, not a GS1 key. If a customer needs GS1, GTIN and SSCC follow the GS1 General Specifications, including the modulo-10 check digit: <https://ref.gs1.org/standards/genspecs/gscn/2025/GSCN-25-043-AND-061-Clarifications.pdf>. Do not label Frostline codes as GTIN/SSCC unless they are allocated GS1 keys with valid check digits. |
| CSV import/export generally | Real source (convention) | Comma-separated values with a header row follow RFC 4180 practice. Column names are Frostline's; document them per file. |
| Portal bundle JSON + CSV with SHA-256 manifest | Engineering choice | SHA-256 is FIPS 180-4. The bundle layout is Frostline's. |

## HACCP and quality

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| Checklist templates, scheduled inspections, nonconformances on failure, corrective actions verified by someone other than the completer | Real source (framework) | HACCP principles in Codex Alimentarius CXC 1-1969, General Principles of Food Hygiene: <https://www.fao.org/4/w0124e/W0124E03.htm>, and Article 5 of Regulation (EC) No 852/2004 (link above). The framework is real; every limit inside a checklist is the site's own HACCP plan and must be entered by the operator. |
| Severity words minor/major/critical for nonconformances and checklist items | User-chosen (site-defined vocabulary) | Common audit language, but no standard defines these grades for this use, and Frostline does not define them either: they are site-chosen labels the site defines in its HACCP plan and the operator picks per record, for example when raising a nonconformance. **Done (w8-sources):** the former silent `major` default is removed everywhere — `raise_nonconformance` requires `severity`, `add_checklist_item` and every checklist item in `create_checklist` require `severity_on_fail`, CLI `quality ncr raise --severity` and `quality checklist add-item --severity` are required, and snapshot import refuses a new checklist item or nonconformance that omits its severity, naming the missing field (a row updating a stored record may omit it and keeps the stored label). A failed checklist item raises its nonconformance at the severity stated on that item. (The columns keep a legacy DDL default for old databases, but no service, CLI, or import write path omits the severity, so it never supplies one.) Do not present the words as a Codex scale. |
| Recurring inspection cap of 52 occurrences | Guard rail | Prevents runaway generation; not a business rule. |

## Planning and forecasting

| Rule in Frostline | Origin | Source / note |
| --- | --- | --- |
| Replenishment threshold, pick-rate window, velocity window, and prime-aisle count | User-chosen (operator/site planning policy) | Planning heuristics with no external source, so none is built in. **Done (w8-sources):** the former silent 25% threshold, 28-day pick-rate window, 90-day velocity window, and 2 prime aisles are removed — `replenishment_plan` requires `threshold_percent` and `window_days`, `slotting_analysis` requires `window_days` and `prime_aisles`, and the CLI requires `--threshold`/`--window-days` and `--window-days`/`--prime-aisles` respectively, with help naming them operator/site planning policy with no default. The operator sets these user-set planning inputs per run, and every report echoes the values used, so a suggestion always traces to the inputs chosen; a suggestion is not a rule. |
| Labour task queue: minutes per task type, count-due window, near-expiry window | User-chosen (operator/site planning policy) | **Done (w8-sources):** the former built-in minutes table and 30-day/14-day windows are removed. `task_queue` requires `count_due_days`, `expiry_within_days`, and `minutes` for every task type (`excursion`, `receipt`, `order_pick`, `order_ship`, `count`, `expiry_sweep`, `near_expiry`, `invoice_overdue`; incomplete or unknown types are refused naming them), and CLI `plan tasks` requires the matching flags. Minutes are scaled by line count for receipts and orders. The priority points that order the queue remain Frostline's documented heuristic (stated in the `task_queue` docstring), not a standard; they order work, they do not invent its duration. |
| Dock-door assignment: doors, inbound/outbound minutes, working-day bounds | User-chosen (operator/site planning policy) | **Done (w8-sources):** the former silent 2 doors, 60/45 minutes, and 06:00–18:00 day are removed. `dock_schedule` requires `doors`, `inbound_minutes`, `outbound_minutes`, `day_start`, and `day_end`, and CLI `plan dock` requires the matching flags. Assignment itself is a greedy heuristic in requested-time order (preferred door first, then any free door; appointments that cannot finish by the stated day end are conflicts, unscheduled work counted separately) — a proposal to challenge, never applied automatically. |
| Capacity projection: horizon and inbound placement | User-chosen (operator/site planning policy) | **Done (w8-sources):** `capacity_forecast` requires `days` and CLI `plan capacity` requires `--days`; the former 14-day horizon is gone. Inbound is assigned only to chambers of a kind the operator stated for that product (see allowed chamber kinds above), choosing the most rated free capacity today; unstated or unplaceable inbound is excluded from every chamber and listed under `excluded_inbound` with units, stated kinds, and reason. The 90%/100% utilization warnings are Frostline's labelled warning thresholds, not a standard or a capacity rule. |

## Guard rails (not business rules)

These only reject input that cannot be real; they need no external
source but must produce a clear message, never a silent clamp:

- Temperature sanity range -80 °C to +80 °C for entered readings.
- Tax rate at most 10000 bps; percentages at most 100%.
- Period caps (for example billing period at most 3662 days) that catch
  a typo'd year.
- Row, length, and quantity caps that keep imports and arithmetic
  inside SQLite integer range.
- Session lifetime is stated by the operator at each login
  (`valid_hours` / `--valid-hours`, required). **Done
  (w8-sources):** the former silent 12-hour default is removed from
  service and CLI. The 720-hour maximum is site security policy.
- Portal-token daily cap is stated by the issuing admin for that
  customer (`daily_limit` / `--daily-limit`, required). **Done
  (w8-sources):** the former silent 1000/day default is removed from
  service and CLI. The 1,000,000/day ceiling is a site-policy
  guardrail against implausible caps. Token scopes still default to
  every scope (`statements`/`invoices`/`sla`) unless the admin
  narrows them with repeatable `--scope`; that default is stated in
  CLI help and the CLI reference, and narrowing it is the admin's
  choice at issue.
- API-key scope defaults to `read` only (least privilege); any wider
  scope is stated by the admin. Key and portal-token expiry is
  admin-chosen (`--expires` or `--valid-days`) or none — no expiry
  is invented — with a 3650-day maximum validity as site security
  policy.
- Password length (at least 10, at most 256 characters), lockout
  (5 consecutive failures lock for 15 minutes), and the maxima above
  are site security policy: no law or standard sets these numbers,
  they are labelled as such in CLI help, `SECURITY.md`, and the
  operator guide, rather than as any external standard. The
  administrator owns changing them for the site, but they are not
  adjustable at runtime — changing one is a deliberate code change
  under review, never a silent weakening at the point of use.
  PBKDF2-HMAC-SHA256 at 600,000
  iterations and SHA-256 token hashing are engineering choices, not
  business rules.

## Action list

1. ~~Excursion severity thresholds become per-chamber operator
   settings~~ Done (w8-sources): the operator states the minor/major
   deviation limits and sustained minutes per chamber (CLI requires
   all three at creation; service/import omission means honestly
   `ungraded`, never silently graded, and stored excursions keep
   their recorded grade). ~~Escalation ages lose their silent
   values~~ Done (w8-sources): the operator states the
   minor/major/critical ages from site policy on every check, and
   ungraded excursions are named separately. The resulting grades
   are the site's triage labels only, never compliance; the binding
   band and escalation ages are the operator's.
2. ~~Sensor-health thresholds and calibration interval lose their
   silent values~~ Done (w8-sources): every detector threshold and
   the carry-forward cap are stated from site policy on each check,
   and calibration interval/tolerance are stated per sensor from the
   manufacturer specification or HACCP plan (or read from a stored
   active plan).
3. ~~Product temperature class loses its "frozen" default~~ Done in
   service, CLI, and both imports (w8-sources); the screen must ask
   the same way. ~~Placement stops following a built-in class
   table~~ Done (w8-sources): each product's operator-stated
   `allowed_chamber_kinds` decides putaway, suggestions, and
   capacity projection; unstated products are refused at putaway
   and excluded-and-labelled in capacity, the class table remains
   only as a labelled starting suggestion in one place, and the
   duplicate planning table was removed.
4. ~~Billing terms lose their silent value~~ Done in service, CLI,
   and both imports (w8-sources). ~~Dunning stages and cooldown lose
   their silent values~~ Done in service and CLI (w8-sources): the
   operator states the reminder/warning/final ages and the cooldown
   on every list and record. ~~SLA defaults lose their silent
   values~~ Done (w8-sources): unconfigured customers carry no
   targets and are excluded from judgement; the first service level
   states all three targets. ~~Labour defaults lose their silent
   values~~ Done (w8-sources): every shift states its standard
   minutes and overtime multiplier from site policy. Country presets
   may be offered only where a source is cited.
5. ~~The fixed-width shipment file is renamed so it never claims to be
   standard EDI~~ Done (w8-sources) in CLI help, JSON output, API
   primary names, and docs, with the HD/SH/TR layout unchanged; label
   codes are never called GTIN/SSCC unless they are allocated GS1
   keys.
6. Named temperature presets may be offered (US FDA Food Code chilled
   5 °C, frozen practice -18 °C) with the jurisdiction and link shown
   next to the preset, applied only when the operator chooses them.
7. ~~Planning defaults lose their silent values~~ Done
   (w8-sources): replenishment threshold, pick-rate and velocity
   windows, and prime aisles are stated from site planning policy
   in the service and on the CLI, and reports echo them; likewise
   task minutes/windows, dock doors/durations/day bounds, and the
   capacity horizon are required in service and CLI, with no
   built-in minutes table, door count, site hours, or horizon.
   Task priority points, greedy dock assignment, and the 90%/100%
   capacity warnings remain labelled Frostline heuristics.
8. ~~Quality severities lose their silent `major` default~~ Done
   (w8-sources): nonconformance and checklist-item severities are
   site-defined labels the operator chooses in service, CLI, and
   snapshot import (new records must state them; updates may keep
   the stored label).
9. ~~Session lifetime and portal-token daily cap lose their silent
   values~~ Done (w8-sources): the operator states the session
   lifetime at each login and the issuing admin states each portal
   token's daily cap, in service and CLI. Password minimum, lockout,
   and credential maxima are labelled site security policy (not
   runtime-adjustable); API-key scope defaults to read only, expiry
   is admin-chosen or none, and portal-token scopes default to
   every scope unless the admin narrows them.
