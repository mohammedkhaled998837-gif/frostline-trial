# Troubleshooting

When Frostline refuses to do something, it says why in one line and
exits with a code you can branch on. This page explains the common
refusals, every `doctor` finding, the backup/restore runbook, and
the excursion response playbook. Workflow context is in the
[operator guide](operator-guide.md); exact options are in the
[CLI reference](cli-reference.md).

## First moves

```bash
frostline doctor                 # integrity + operational health
frostline movement verify        # does the ledger reconcile with stock?
frostline report dashboard       # what does the site look like right now?
frostline audit list --limit 20  # who changed what, most recently?
```

Add `--json` to any of these when filing a bug report or feeding a
script. Note the exit code: `2` validation, `3` not found, `4`
conflict, `5` wrong state, `6` insufficient stock, `7` capacity,
`8` database, `1` other (including doctor errors).

## Common errors

### "… not found" (exit 3)

The code, reference, or id does not exist *in this database*.
Check, in order: are you pointing at the right file (`--db` /
`$FROSTLINE_DB`)? Codes are case-insensitive, so case is never the
problem. SKUs are per customer — `product show ACME PEAS-1KG` needs
the owning customer. Lot references in count/damage/expiry accept an
id, an unambiguous lot code, or `CUSTOMER:SKU:LOT`; if a bare lot
code matches several customers' lots you get a conflict naming the
candidates instead of a guess.

### Validation errors (exit 2)

Input was rejected before anything changed. Frequent causes:

- **Money with three decimals** (`12.345`) — rejected, never
  rounded. Type `12.35` or `12.34`, whichever you mean.
- **Naive timestamp** (`2026-12-26T04:30:00`) — add the zone:
  `2026-12-26T04:30:00Z`, or an offset like `+02:00`, or use a bare
  date. Frostline stores UTC only, on purpose.
- **Temperature with four decimals** or outside −80…+80 °C — check
  for a stray digit or a missing minus sign. A freezer reading of
  `18.5` instead of `-18.5` is accepted as a (very warm) reading and
  opens a critical excursion, which is the correct alarm.
- **Code with spaces or symbols** — codes allow letters, digits,
  `.`, `_`, `-`, `/`, starting with a letter or digit, max 64
  characters. `A 01 1` should be `A-01-1`.
- **Band out of order** — chamber limits must satisfy
  min ≤ target ≤ max.
- **CSV header mismatch** — import headers are strict. The error
  lists missing and unknown columns and the expected set; fix the
  file, not the database. Run with `--dry-run` while iterating.

### Conflicts (exit 4)

The request clashes with existing state: a duplicate code or
reference, a lot code re-registered with a different expiry date, a
second open count at one location, a reading timestamp that already
exists with a different temperature, an invoice period overlapping
an existing non-void invoice. The message names the clash. For
invoices, void the old draft or pick the right period; `--force`
exists but leaves an overlap anyone auditing will find.

### Wrong state (exit 5)

The record exists but its status forbids the operation. Examples:
shipping an unpacked order, packing with units still reserved,
completing a receipt with short lines (use `--short-close --note`),
cancelling a receipt after units landed (short-close instead),
paying a draft or void invoice, adjusting an issued invoice,
resolving an excursion that has not ended or not been acknowledged,
confirming an order for a suspended customer, decommissioning a
chamber with active sensors. Check the record with its `show`
command; the lifecycle orders are in the
[data model](data-model.md).

### Insufficient stock (exit 6) and capacity (exit 7)

The error carries the real numbers: requested, available, shortfall.
Available is `qty − reserved`, so stock promised to another order
does not count. Diagnose with:

```bash
frostline stock show --customer ACME --sku PEAS-1KG
frostline stock plan-fefo --customer ACME --sku PEAS-1KG --qty 40
frostline lot list --customer ACME --sku PEAS-1KG
```

Remember FEFO skips quarantined, damaged, expired, and depleted
lots and blocked locations — stock can be physically present and
still unavailable, correctly. Capacity errors name the location;
`location find --chamber FZ-01 --units N` lists slots that fit.
Capacity `0` means uncapacitated, so a capacity error always comes
from a rated location.

### Database errors (exit 8)

- **Schema newer than supported** — the file was created by a newer
  Frostline. Upgrade Frostline; do not downgrade the file. Restore
  likewise refuses to downgrade a target's schema.
- **Cannot open database** — path wrong, directory missing (parent
  directories are created for you), or permissions. Check
  `$FROSTLINE_DB` first; a stray export in your shell profile is the
  classic cause of "my data disappeared" (you are looking at a
  different, empty file — which Frostline happily created).
- **Locked / busy** — another process holds the database. Frostline
  uses WAL mode with a busy timeout, so readers and one writer
  coexist; two writers serialize. If a process died mid-write, the
  transaction rolled back and the database is consistent — run
  `doctor` to confirm.

### "It worked but the number looks wrong"

- **Storage invoice higher than expected.** Accrual is end-of-day:
  received today counts today, picked today does not. Quarantined
  units are still stored and still billed. Preview the period and
  read the per-lot breakdown before generating.
- **Occupancy percentage looks low.** Uncapacitated locations
  (capacity 0) are kept out of the utilization denominator rather
  than inventing a limit.
- **Excursion deviation changed after the fact.** Deviation and
  duration are computed against the chamber's current band; severity
  is frozen at close. See
  [known approximations](data-model.md#known-approximations).
- **Fill rate is empty.** It counts shipped/delivered orders in the
  period; nothing shipped means no rate, reported as such.
- **Pallet balance is negative.** That is a real state, not a bug:
  the warehouse holds pallets the customer supplied and owes
  pallets back. `pallets aging` shows what is still out and for
  how long; `pallets verify` replays the ledger if the history
  itself is in doubt.
- **Suggested return credit is lower than the goods value.** Only
  restocked units earn credit, less the restocking fee;
  quarantined and disposed units earn nothing. `returns show`
  breaks the number down per line.
- **Tempering job failed at completion.** The achieved core
  temperature missed the target (or tolerance band), so the job
  failed, charged zero, and held its lots in quarantine. Release
  through QA, then re-run the job; do not edit the outcome.
- **Audit list shows fewer entries than expected.** `--limit`
  defaults to 100; `total_matching` in JSON output says how many
  matched. Prefix filters match literally, including case.

## Doctor findings

`frostline doctor` exits `1` when any **error** finding exists;
**warnings** are operational rot to clear, not corruption. Findings
carry a check name, a message, and a count. Site holds have no
doctor check yet: inspect the register directly with
`site-holds list --status active` and `site-holds check SITE`
(exit 1 while a hold is active); a corrupt stored site hold
fails closed as a database error when read, rather than being
reported here.

### Errors

| Check | Meaning | What to do |
|---|---|---|
| `integrity` | SQLite integrity or foreign-key violation | Stop writing. Restore from the last verified backup (runbook below), then investigate how it happened. |
| `schema_version` (error) | Database schema newer than this Frostline | Upgrade Frostline before opening the file again. |
| `reserved_exceeds_stock` | A position reserves more than it holds | Should be impossible via the CLI. Check `movement verify` and the audit log around the lot; treat as corruption. |
| `negative_quantities` | Negative stock or reserved quantity | As above — restore or repair with a counted adjustment and a note explaining it. |
| `location_over_capacity` | A rated location holds more than its capacity | Move stock out (`stock move`) or correct the capacity if the rating was wrong (`location update`). |
| `invoice_total_mismatch` | Total ≠ subtotal + tax | Do not issue or pay it. Void and regenerate; if it recurs, it is a bug — keep the database copy. |
| `invoice_overpaid` | Paid beyond the total | Reconcile payments (`payment list --invoice …`); credit the customer on the next invoice. |
| `critical_excursion_unresolved` | Critical excursion still open/acknowledged | Work the [excursion playbook](#excursion-response-playbook) now; product may be at risk. |
| `transfer_line_over_accounted` | Transfer line received/damaged/short exceeds dispatched, or dispatched exceeds planned | Reconcile the transfer with both sites before receiving more; treat as corruption if the CLI produced it. |
| `ncr_closed_with_open_actions` | Closed nonconformance still carrying open corrective actions | Reopen the NCR or finish and verify the actions; closure was premature. |
| `inspection_completed_missing_required_results` | Completed inspection missing results for required checks | The completion should have been refused; re-inspect or record why in the audit trail. |
| `energy_reading_not_monotonic` | Normal meter reading below the previous dial value | A reset/replacement was recorded as normal, or a reading is wrong; correct with the reset procedure, never by editing history. |
| `return_line_over_dispositioned` | Return line received or dispositioned beyond its quantities | Reconcile the RMA against the quarantine lot; treat as corruption if the CLI produced it. |
| `closed_return_awaiting_inspection` | Closed RMA still carrying undispositioned received units | The units are somewhere — find them in quarantine and disposition through a new RMA or damage path; closure was premature. |
| `pallet_stock_negative` | Pallet ledger ends with negative warehouse stock | `pallets verify` replays history and names where it broke; correct with a compensating movement. |
| `pallet_repair_pool_negative` | More pallets repaired than the damaged pool holds | A lost pallet was repaired back on paper; record found pallets as `received_in` and compensate. |
| `tempering_completed_target_missed` | Completed job whose achieved core missed its target | Completion should have failed the job; treat the lots as a quality event and hold them. |
| `tempering_failed_without_hold` | Failed job lines not flagged on quality hold | Hold and quarantine the lots manually before anything ships. |
| `labour_shift_overlap` | Two shifts overlap for one worker | Shifts are immutable; correct pay in payroll and keep the audit trail as the record. |
| `labour_multiple_in_progress` | Worker has more than one in-progress task | Finish or cancel the extras; the guard should have refused the second start. |
| `labour_task_window_overlap` | Live tasks with overlapping windows for one worker | Reassign or reschedule; one worker cannot be in two windows. |
| `dock_appointment_overlap` | Holding appointments overlap on one door | Move one booking; check the audit log for how both were accepted. |
| `dock_holding_on_retired_door` | Truck holding on a retired door or for a closed carrier | Complete or cancel the appointment; retiring should have been refused while held. |
| `dock_truck_on_maintenance_door` | Checked-in or loading truck on a maintenance door | Move the truck or return the door to service deliberately. |
| `tempering_billing_link_mismatch` | Billing link charge disagrees with the job | Do not invoice from it; release the link and let the next run re-claim. |
| `tempering_billing_line_missing` | Active link whose invoice has no tempering line | The claim and the invoice disagree — void and regenerate the invoice. |
| `tempering_billing_customer_mismatch` | Job billed on another customer's invoice | Void that invoice; the job becomes billable again for its own customer. |
| `claim_approval_over_net` | Approved amount above the net claim (limit-capped, less deductible) | The approval should have been refused; reconcile with the insurer before paying. |
| `policy_approvals_over_limit` | Held approvals exceed the policy's aggregate limit | At least one approval is uncollectible; renegotiate or deny the weakest claim. |
| `claim_damage_event_double_claimed` | One damage event sits on two live claims | Double recovery: withdraw the event from one claim before either is paid. |
| `claim_line_over_event_qty` | Claim lines declare more units than the damage event recorded | Correct the line quantities; the event is the ceiling. |
| `claim_outside_policy` | Claim cause or incident window outside the policy's cover | It cannot be paid under this policy; refile against the right one or deny. |
| `wave_completed_open_members` | Completed wave still carrying live members | The wave closed early; finish or remove the members, or treat as corruption. |
| `wave_cancelled_live_members` | Cancelled wave still carrying live members | Members should have been removed; remove them so orders can join another wave. |
| `wave_planned_reserved_members` | Planned wave whose members already hold reservations | Release the wave properly or remove the members; stock is reserved outside a released wave. |
| `recall_closed_outstanding` | Closed recall with units still outstanding | Closure was premature; the units are unaccounted — reopen the recovery work on a new recall. |
| `recall_contained_blocked_lots` | Contained recall with lots still blocked from quarantine | Reserved units prevented containment; free the reservations and re-run containment. |
| `recall_cancelled_with_history` | Cancelled recall that quarantined lots or recorded recoveries | Cancellation should have been refused; the lots' state needs a quality decision. |
| `recall_recovery_ledger_mismatch` | Exposure counters disagree with the recovery ledger | Treat as corruption; the append-only ledger is the record to trust. |
| `contract_window_overlap` | Draft/active contract windows overlap for one customer | The overlap guard should have refused; terminate or cancel one window before invoicing the period. |
| `detention_link_mismatch` | Detention billing link minutes or amount disagree with the appointment | Do not invoice from it; release the link and let the next run re-claim. |
| `detention_link_wrong_payer` | Detention billed on an invoice for a customer who is not the resolved payer | Void that invoice; the charge becomes billable again for the right payer. |
| `tax_rule_window_overlap` | Active tax rules overlap for one jurisdiction and kind | Retire one rule; two rates cannot both price the same kind. |
| `invoice_tax_line_mismatch` | Snapshotted tax line is not the exact half-up figure for its taxable amount and rate | Do not issue or pay it; void and regenerate, and keep the database copy if it recurs. |
| `count_policy_multiple_active` | More than one count policy active at the same time | Retire all but one; exactly one policy drives the programme. |
| `count_schedule_open_under_retired` | Open schedule items under a retired or draft count policy | Cancel the items or reactivate deliberately; generation only runs under the active policy. |
| `count_schedule_class_mismatch` | Schedule item's ABC class disagrees with its recorded velocity | The class was not the one generation computed; treat as corruption and check the audit log. |
| `count_schedule_count_mismatch` | Completed schedule item whose count is missing, open, or at another location | The item closed against the wrong count; recount the location and reconcile. |
| `count_schedule_task_missing` | Schedule item naming a labour task that does not exist | The link is dangling; raise a fresh task or cancel the item. |
| `portal_pack_hash_duplicate` | Statement packs duplicating a customer, period, and content hash | Regeneration should reuse the row; keep one pack number as the record and investigate the duplicate. |
| `edi_error_count_mismatch` | EDI interchange or staged order error count disagrees with its segment errors | The staged record is inconsistent; re-stage from the original file under a new control number only if the sender reissues it. |
| `edi_status_incoherent` | EDI interchange status disagrees with its staged orders | Applied/partial/staged bookkeeping broke; inspect with `edi show` before applying anything else from that sender. |
| `edi_transaction_count_mismatch` | EDI interchange transaction count disagrees with its staged orders | The envelope count and the staged rows disagree; treat the file as suspect and ask the sender to reissue. |
| `yard_parked_incoherent` | Parked yard stay disagrees with its vehicle, spot, or move ledger | Inspect the stay and its moves; check the vehicle out and back in cleanly rather than trusting the record. |
| `yard_parked_duplicate` | Two parked stays share one spot or one vehicle | One vehicle per spot is strict; check out the stale stay — the guard should have refused the second check-in. |
| `yard_stay_ledger_incoherent` | Stay check-in/out stamps disagree with the append-only move ledger | The ledger is the record to trust; reconcile the stay against it and the audit log. |
| `yard_temp_check_incoherent` | Temperature check's deviation or excursion flag disagrees with its snapshotted setpoint and tolerance | Treat the check as corrupt evidence; re-probe the vehicle and record a fresh check. |
| `currency_base_incoherent` | Base currency designation is missing, duplicated, or retired | Exactly one active base must exist; designate it deliberately with finance before invoicing. |
| `fx_rate_overlap` | Active FX rate windows overlap for one ordered pair | Retire one rate; two rates cannot both price the same pair on the same day. |
| `invoice_currency_incoherent` | Invoice currency record disagrees with the invoice or its snapshotted base equivalent | Do not issue or pay it; void and regenerate, and keep the database copy if it recurs. |
| `rate_card_currency_retired` | Active rate card priced in a retired currency | Reassign the card to a live currency; previews refuse until then. |
| `shortfall_link_incoherent` | Shortfall billing link fee disagrees with the contract month it claims | Do not invoice from it; release the link and let the next covering run re-claim. |
| `shortfall_link_duplicate_active` | Two active shortfall links claim one contract month | Double charge: void one invoice or release its link before either is paid. |
| `mapping_study_incoherent` | Mapping study status, stamps, verdict, or window disagree | The lifecycle bookkeeping broke; treat the verdict as unproven and re-run the study. |
| `mapping_reading_incoherent` | Reading outside its study window, or placement naming a sensor from another chamber | The evidence does not belong to the study; re-import the logger export against the right placements. |
| `mapping_completed_coverage` | Completed study without placement reading coverage | Completion should have been refused; the verdict is unproven — complete the readings or re-run. |
| `calibration_certificate_incoherent` | Certificate result or due date disagrees with its errors, tolerance, or interval | The derived result was tampered with; trust the signed errors and re-record the certificate. |
| `purchase_order_status_incoherent` | Purchase order status disagrees with stamps, lines, or receipt coverage | Reconcile the order against its receipt ledger before receiving or paying more. |
| `purchase_receipt_totals_mismatch` | Order-line receipt totals disagree with the receipt ledger | The append-only ledger is the record to trust; treat the counters as corrupt. |
| `supplier_invoice_incoherent` | Supplier invoice mismatched to its order, mis-dated, lineless, overpaid, or void with payments | Do not pay it; void and re-record against the right order. |
| `crossdock_flow_incoherent` | Flow counters, stamps, exception, lane, or open-flow uniqueness disagree | Reconcile the flow against lane stock and allocations; treat as corruption if the CLI produced it. |
| `crossdock_allocation_mismatch` | Flow allocation links disagree with the allocated counter | The links are the record; do not dispatch from the counter alone. |
| `crossdock_lane_holding_out_of_service` | Lane out of service while still holding staged units | Dispatch or divert the units, or return the lane to service deliberately. |
| `incident_incoherent` | Incident status, stamps, effectiveness, or site/chamber links disagree | The lifecycle bookkeeping broke; treat the record as unproven and check the audit log before closing anything on it. |
| `incident_closure_gate` | Closed or awaiting-verification incident without a root cause, a completed action, or with actions open | Closure was premature; reopen the investigation and settle the actions properly. |
| `incident_child_incoherent` | Timeline entries predating their incident, or actions whose status and stamps disagree | The append-only timeline is the record to trust; reconcile the actions against it. |
| `onboarding_case_incoherent` | Case status, stamps, reasons, or live-case uniqueness disagree | One live case per customer is strict; inspect both cases and keep one as the record. |
| `onboarding_document_incoherent` | Document status, stamps, reasons, or expiry dates disagree | Re-record the document from the paper copy; do not approve on incoherent paper. |
| `onboarding_approval_gate` | Approved or suspended case whose required documents were not verified and unexpired at approval | The approval should have been refused; suspend the case until the paper is verified. |
| `transport_route_incoherent` | Route status, stamps, temperature band, or stop settlement disagree | Reconcile the route against its stops and driver paper before trusting its costs. |
| `transport_stop_incoherent` | Stop status, stamps, quantities, signature, exception, or open-route uniqueness disagree | The POD record is inconsistent; reconcile with the customer before crediting anything. |
| `transport_temp_check_incoherent` | Route temperature check predating departure | Backdated paper or wrong route; the check is not evidence for this load. |
| `scheduling_pattern_incoherent` | Rota pattern retired stamp or day rows disagree with its cycle | The pattern cannot generate a trustworthy roster; retire it and define a replacement. |
| `scheduling_entry_incoherent` | Roster entry stamps, assignment, or leave link disagree | Reconcile the entry against its assignment and leave request before paying from it. |
| `scheduling_request_incoherent` | Leave or swap request dates, decision stamps, or ledger signs disagree | Balances derive from the ledger, so fix the record before approving anything against it. |
| `asset_incoherent` | Fixed asset status, disposal stamps, method, or values disagree | The register row is unproven; reconcile it against the purchase and disposal paper. |
| `asset_revaluation_incoherent` | Revaluation delta, month, or book values disagree | Book value recomputes from the ledger; a broken row poisons every schedule after it. |
| `servicedesk_ticket_incoherent` | Ticket status, stamps, deadlines, or CSAT disagree | Reconcile the ticket against its thread before trusting breach or stats figures. |
| `servicedesk_message_incoherent` | Ticket message predating opening, role/kind mismatch, or first response outside the thread | The thread is the record; first response must be its first public agent message. |
| `budget_incoherent` | Budget status, approval, or locking stamps disagree, or a non-draft budget has no lines | The year's state is unproven; reconcile it against the revision ledger before posting actuals. |
| `budget_ledger_incoherent` | Revision ledger gaps or shape errors, or actuals posted on a draft budget | The append-only ledger is the record; a gap means history was tampered with — keep the database copy. |
| `training_course_incoherent` | Retired course still holding scheduled sessions, or required-role overflow | Cancel or complete the sessions; a retired course should carry no live commitments. |
| `training_session_incoherent` | Session completion, enrolments, or seats disagree | Reconcile the session against its enrolment marks before trusting minted competencies. |
| `training_competency_incoherent` | Competency expiry or session source disagrees | The record is unproven paper; re-record it from the certificate or session marks. |
| `visitor_company_incoherent` | Company approval stamp disagrees with its status | Inspect the company before the next check-in; the gate judges current state. |
| `visit_incoherent` | Visit status, stamps, badge, or gate record disagree, or one person checked in twice | The gate record broke; check the visitor out cleanly and reconcile against the badge log. |
| `permit_incoherent` | Permit status, stamps, window, issue gate, isolations, or chamber overlap disagree | The permit record is unproven; do not let work proceed on it — reconcile against the signed paper and isolation locks. |
| `document_incoherent` | Document status, legal hold, disposition, or version ledger disagree | The register row is unproven; check it against the controlled copy before anyone acknowledges or disposes of it. |
| `risk_incoherent` | Risk scores, workflow stamps, controls, actions, or review history disagree | The register row is unproven; re-judge the risk from its controls before reporting the heat map. |
| `portal_token_incoherent` | Token status/stamps/scopes, access-log rows, or daily usage counters disagree | The access record is unproven; reconcile it against the access log before trusting usage figures. |
| `credit_note_currency_incoherent` | Credit-note currency snapshot disagrees with its note or currencies | The frozen base equivalent is unproven; reconcile it against the source invoice's snapshot. |
| `webhook_incoherent` | Webhook subscription, delivery counters/stamps, or attempt log disagree | The delivery record is unproven; reconcile it against the attempt log before trusting delivery state. |
| `report_subscription_incoherent` | Subscription cadence, send time, recipients, last-run stamp, next due, or run ledger disagree | The schedule is unproven; reconcile it against the run ledger before the next due moment sends anything. |
| `api_key_incoherent` | API key status, expiry, revocation stamps, scopes, or usage evidence disagree | The credential record is unproven; revoke the key and reissue it under a new name rather than trusting its state. |
| `retention_incoherent` | Retention policy stamps, or sweep cutoff, batch arithmetic, target, or policy link disagree | The sweep ledger is unproven; reconcile it against the audit trail before the next sweep deletes anything. |
| `operator_incoherent` | Operator status, disabled stamps, lockout evidence, or login/password stamps disagree | The account record is unproven; reconcile it against the login audit before trusting its status or lockout. |
| `operator_session_incoherent` | Session status, lifetime, revocation stamps, or operator disagree, including a live session on a disabled operator or carrying a restored marker | Revoke the session and have the operator log in again; do not trust the presented token's state. |
| `login_attempt_incoherent` | Login attempt outcome, reason, username, or operator link disagree | The login audit is unproven; reconcile it against the operator register before drawing conclusions from denied history. |
| `feature_flag_incoherent` | Flag stamps or key, override subject or stamps, or history action/detail disagree | The flag record is unproven; reconcile overrides and history before trusting an evaluation. |
| `message_template_incoherent` | Template pointer, stamps, placeholder list, or channel subject rules disagree | The wording record is unproven; reconcile the register against its saved versions before rendering from it. |
| `scheduled_job_incoherent` | Job counters, last-run stamps, failure streak, or run durations disagree with the run ledger | The schedule record is unproven; reconcile it against the run ledger before trusting the due list. |
| `contact_incoherent` | Contact stamps or name spacing, channel values, channel positions, or tags disagree — including a contact with no reachable channel | The address-book record is unproven; reconcile its channels and tags before trusting it at 04:40, and repair outside the service if it will not present. |
| `saved_view_incoherent` | Saved view entity, filter, shared/default flags, or stamps disagree, including two defaults for one owner and entity | The view record is unproven; reconcile its filter and default against what the shift actually runs, and repair outside the service if it will not present. |
| `unit_incoherent` | Unit dimension, factor, code or name shape, base-unit definition, or retired stamps disagree, including a retired base unit | The unit definition is unproven; reconcile it against what conversions already used it, and repair outside the service if it will not present — never redefine a code in place. |
| `holiday_incoherent` | Holiday date, name spacing, site code, recurring flag, or stamps disagree, including a site holiday whose site no longer exists | The calendar entry is unproven; reconcile it against the site's actual closures, and repair outside the service if it will not present. |
| `fx_reference_rate_incoherent` | Reference rate pair, date, canonical decimal rate text, source or note shape, or stamps disagree | The published figure is unproven; reconcile it against the source's publication, and repair outside the service if it will not present — never rewrite a rate to make it fit. |
| `site_hours_profile_incoherent` | Site hours profile site, time zone shape, note, or stamps disagree, including a profile whose site no longer exists | The published hours are unproven; reconcile the profile against the site's actual zone, and repair outside the service if it will not present. |
| `site_opening_hours_incoherent` | Opening window weekday, times, or stamps disagree, including a window with no profile | The weekly pattern is unproven; reconcile it against the site's actual hours before trusting `site-hours check`, and repair outside the service if it will not present. |
| `holiday_pack_incoherent` | Holiday pack code, name, description, source, or stamps disagree | The pack list is unproven; reconcile it against its source publication before applying it, and repair outside the service if it will not present. |
| `holiday_pack_entry_incoherent` | Holiday pack entry date, name, recurring flag, note, or stamps disagree, including an entry with no pack | The entry is unproven; reconcile it against the pack's source before applying, and repair outside the service if it will not present. |
| `dock_door_blackout_incoherent` | Blackout window, reason, or stamps disagree, two active windows overlap on one door, or the door no longer exists | The closure record is unproven; reconcile it against the door's actual downtime before trusting `blackouts check` or booking against it, and repair outside the service if it will not present. |
| `chamber_defrost_schedule_incoherent` | Defrost schedule timing, note, or stamps disagree, two enabled runs overlap on one chamber, or the chamber no longer exists | The weekly pattern is unproven; reconcile it against the chamber's actual defrost timetable before trusting `defrost check`, and repair outside the service if it will not present. |
| `calibration_reminder_incoherent` | Reminder rule or assignment shape or stamps disagree, an identity is duplicated, or an assignment names an unknown rule or sensor | The reminder setup is unproven; reconcile it against the sensor register and the intended intervals before trusting `calibration-reminders due`, and repair outside the service if it will not present. |
| `chamber_energy_budget_incoherent` | Budget ceiling, month, alert percent, note, or stamps disagree, an identity is duplicated, or the chamber no longer exists | The ceiling is unproven; reconcile it against the chamber register and the intended monthly cap before trusting `chamber-budgets variance`, and repair outside the service if it will not present. |
| `dock_door_maintenance_incoherent` | Maintenance window, work, contractor, work order, status, closing stamps, or stamps disagree, two scheduled windows overlap on one door, or the door no longer exists | The maintenance record is unproven; reconcile it against the door's actual planned work before trusting `door-maintenance check` or booking against it, and repair outside the service if it will not present. |
| `customer_credit_hold_incoherent` | Credit hold reason, note, exposure, status, release stamps, or stamps disagree, two active holds stand on one customer, or the customer no longer exists | The hold record is unproven; reconcile it against the customer's actual credit decision before trusting `credit-holds check`, and repair outside the service if it will not present. |
| `location_quarantine_hold_incoherent` | Quarantine hold kind, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one location, or the location no longer exists | The hold record is unproven; reconcile it against the location's actual fence decision before trusting `quarantine check`, and repair outside the service if it will not present. |
| `supplier_quality_hold_incoherent` | Supplier hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one supplier, or the supplier no longer exists | The hold record is unproven; reconcile it against the supplier's actual quality decision before trusting `supplier-holds check`, and repair outside the service if it will not present. |
| `chamber_access_hold_incoherent` | Chamber hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one chamber, or the chamber no longer exists | The hold record is unproven; reconcile it against the chamber's actual access decision before trusting `chamber-holds check`, and repair outside the service if it will not present. |
| `dock_door_hold_incoherent` | Door hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one door, or the door no longer exists | The hold record is unproven; reconcile it against the door's actual access decision before trusting `door-holds check`, and repair outside the service if it will not present. |
| `sensor_hold_incoherent` | Sensor hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one sensor, or the sensor no longer exists | The hold record is unproven; reconcile it against the sensor's actual trust decision before trusting `sensor-holds check`, and repair outside the service if it will not present. |
| `customer_hold_incoherent` | Customer hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one customer, or the customer no longer exists | The hold record is unproven; reconcile it against the customer's actual serving decision before trusting `customer-holds check`, and repair outside the service if it will not present. |
| `location_hold_incoherent` | Location hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one location, or the location no longer exists | The hold record is unproven; reconcile it against the location's actual access decision before trusting `location-holds check`, and repair outside the service if it will not present. |
| `asset_hold_incoherent` | Asset hold category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one asset, or the asset no longer exists | The hold record is unproven; reconcile it against the asset's actual service decision before trusting `asset-holds check`, and repair outside the service if it will not present. |
| `vehicle_hold_incoherent` | Vehicle hold plate, category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one vehicle, or the vehicle no longer exists | The hold record is unproven; reconcile it against the vehicle's actual roadworthiness decision before trusting `vehicle-holds check`, and repair outside the service if it will not present. |
| `pallet_hold_incoherent` | Pallet hold code, category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one pallet type, or the pallet type no longer exists | The hold record is unproven; reconcile it against the pool's actual issue decision before trusting `pallet-holds check`, and repair outside the service if it will not present. |
| `container_hold_incoherent` | Container hold plate, category, severity, reason, note, review date, status, release stamps, or stamps disagree, two active holds stand on one container, or the yard register does not hold the plate as a container | The hold record is unproven; reconcile it against the container's actual handling decision before trusting `container-holds check`, and repair outside the service if it will not present. |

### Warnings

| Check | Meaning | What to do |
|---|---|---|
| `schema_version` (warning) | Schema behind this Frostline | Reopening the database migrates it; take a backup first. |
| `expired_lots_available` | Expired lots still available and holding stock | `expiry sweep`, then dispose or return per customer instruction. |
| `excursion_open_over_24h` | Excursion open more than 24 hours | Acknowledge, resolve with a note, or escalate — see the playbook. |
| `sensor_silent_24h` | Active sensors (named) with no reading in 24 hours | Check the probe and its feed; mark `faulty` if it is dead so the gap is explicit. |
| `sensor_faulty` | Sensors marked faulty | Repair or retire them; a chamber with no active sensor has no evidence. |
| `calibration_overdue` | Active sensors past calibration due date, or with an active plan and no calibration on record | Calibrate and record it (`sensor calibrate`, or `mapping calibration record` for the certificate ledger). |
| `invoice_past_due_unmarked` | Issued, past due, not yet marked overdue | `invoice overdue-sweep`. |
| `invoice_overdue` | Marked overdue and unpaid | Chase payment; consider suspending the customer. |
| `order_stuck_picking` | In picking, created over 48 hours ago (proxy — no picking-start timestamp) | Pick, short-pick, pack, or cancel; check with the floor first. |
| `stock_in_unavailable_location` | Stock in blocked/decommissioned locations | Move it out or reactivate the location deliberately. |
| `open_orders_for_inactive_customer` | Open orders for suspended/closed customers | Confirm nothing new; finish or cancel what exists, with the customer's instruction on file. |
| `receipt_overdue` | Still expected after its expected time | Chase the carrier or update the booking; `receipt schedule` shows the day. |
| `chamber_in_closed_site` | Chambers assigned to a closed site | Reassign the chambers or reopen the site deliberately. |
| `transfer_in_transit_stale` | Transfer dispatched over 7 days ago, not received | Chase the carrier and destination site; in-transit stock is nobody's available inventory. |
| `inspection_overdue` | Inspection scheduled before today, not completed | Run it or reschedule; overdue inspections are missing quality evidence. |
| `ncr_open_critical` | Critical nonconformance still open | Contain first, then corrective action with independent verification. |
| `corrective_action_overdue` | Corrective action past due, not closed | Chase the owner; verify closure independently, never self-verify. |
| `maintenance_plan_overdue` | Active preventive plan past its due date | Schedule the work order; completion must be strictly after the last-done date. |
| `work_order_overdue` | Open work order scheduled before today | Do it, reschedule it, or cancel it with a reason. |
| `equipment_out_of_service` | Equipment marked out of service | Confirm the repair path and whether chambers depending on it are covered. |
| `open_work_on_retired_equipment` | Open work or active plans on retired equipment | Cancel or reassign; retired equipment should carry no open commitments. |
| `downtime_open_stale` | Downtime open for more than 48 hours | Close it with the real end time or escalate the outage. |
| `active_meter_in_dead_scope` | Active meter on a decommissioned chamber or closed site | Retire the meter (final reading first) or fix the scope. |
| `energy_meter_reading_stale` | Active meter with no reading in 30 days | Read the dial; allocation honesty depends on bracketing readings. |
| `reading_after_meter_retired` | Reading dated after the meter retired | Backdated paper reading or wrong meter; reconcile before allocating. |
| `no_energy_tariff_in_effect` | Active meters but no tariff covering today | Add the current tariff; allocation cannot price without one. |
| `service_level_for_closed_customer` | Service level configured for a closed customer | Clear it (`sla clear`); closed customers should not accrue breaches. |
| `return_open_stale` | Return authorized or received over 30 days ago, still open | Chase the inspection; quarantine space is not free. |
| `open_return_for_closed_customer` | Open return belonging to a closed customer | Finish or cancel it with the customer's instruction on file. |
| `pallet_movement_after_retired` | Pallet movement dated after its type retired | Backdated paper note or wrong type; reconcile before trusting balances. |
| `tempering_job_overdue` | Job running past its scheduled end, or scheduled and never started | Probe and complete/fail it, or cancel the stranded schedule. |
| `tempering_open_job_dead_chamber` | Open job in a chamber that is not active | Cancel and re-schedule once the chamber returns; there is no reschedule. |
| `labour_live_task_inactive_worker` | Live task assigned to a suspended or departed worker | Reassign it; the worker cannot start it. |
| `labour_task_open_stale` | Task open far beyond its plan | Assign, do, or cancel it; stale tasks hide real backlog. |
| `labour_task_window_passed` | Task window ended while the task is still live | Reschedule or cancel; starting outside the window is refused. |
| `dock_no_show_overdue` | Booked appointment past window end plus grace, still booked | Mark the no-show or chase the carrier; the door is held meanwhile. |
| `dock_truck_long_dwell` | Truck checked in or loading far beyond its window | Detention is accruing at the stored rate; move it or accept the charge. |
| `tempering_billing_void_link_active` | Active billing link on a void invoice | Harmless but stale: release it or let the next covering run re-claim. |
| `tempering_job_unbilled_stale` | Completed charged job unbilled over 30 days | Run a covering billing period; the charge is stranded revenue. |
| `claim_draft_stale` | Claim sitting in draft | Finish the lines and submit, or abandon it deliberately. |
| `claim_review_stale` | Claim under review too long | Chase the insurer; evidence goes cold. |
| `claim_approved_unpaid_stale` | Approved claim still unpaid | Chase the payout; record partial payments as they arrive. |
| `policy_expired_open_claims` | Open claims on an expired policy | Occurrence-based claims may still pay; confirm cover before relying on them. |
| `wave_planned_stale` | Planned wave never released | Release it or cancel it; its orders are waiting. |
| `wave_picking_stale` | Wave stuck in picking | Walk the pick list or short-pick what is missing. |
| `wave_member_failed` | Wave member failed release (short stock or credit) | Fix the cause and re-release; the member retries alone. |
| `recall_open_stale` | Recall open without containment | Contain it; affected lots can still ship meanwhile. |
| `recall_lot_blocked` | Affected lot blocked from quarantine | Free its reservations, then re-run containment. |
| `recall_exposure_unnotified` | Customers with affected units not yet notified | Work the notification list; silence is the liability. |
| `recall_outstanding_stale` | Outstanding recovery aging | Chase returns or write off with a reason; closure needs full accounting. |
| `contract_active_past_window` | Active contract whose validity window has ended | Expire or renew it; periods past the window price from the rate card. |
| `contract_expiring_soon` | Active contract ending within 30 days | Renew into a successor draft before the window closes. |
| `contract_draft_stale` | Draft contract never activated | Activate it or cancel it; a stale draft still blocks overlapping windows. |
| `detention_link_void_invoice` | Active detention link on a void invoice | Harmless but stale: release it or let the next covering run re-claim. |
| `detention_unassigned_stale` | Detention with no resolved payer aging unassigned | Name the payer with `dock bill-assign`; unassigned detention is never billed. |
| `detention_unbilled_stale` | Assigned detention unbilled over 30 days | Run a covering billing period; the charge is stranded revenue. |
| `tax_exemption_expired` | Customer exemption certificate past expiry | Renew the certificate; previews for the customer refuse until it is current. |
| `tax_profile_retired_jurisdiction` | Tax profile pointing at a retired jurisdiction | Move the customer to a live jurisdiction; existing rules still price until then. |
| `count_schedule_overdue` | Open count schedule items past their due date | Work the due list or regenerate; overdue A locations are blind spots. |
| `portal_pack_directory_blank` | Statement pack with no recorded directory | The registry proves the pack existed but not where; regenerate it to restore the bundle and the path. |
| `edi_staged_stale` | EDI interchange staged or partial for over a week | Apply it, or chase the depositor; staged orders reserve nothing and age silently. |
| `edi_error_orders` | Staged EDI orders blocked by segment errors | `edi show` names every bad segment; the depositor fixes their extract — error orders never apply. |
| `yard_reefer_unplugged` | Reefer parked on a spot with no plug | Move it to a reefer-plug spot or accept it is running unpowered; occupancy reports call these out. |
| `yard_temp_check_stale` | Parked reefer with no recent temperature check | Probe it now; a reefer nobody checks is a claim waiting to happen. |
| `yard_excursion_recent` | Reefer temperature excursion in the last week | Review the stay's checks and the load's quality state before it ships. |
| `yard_dwell_long` | Vehicle parked far beyond a normal stay | Long-stay equipment is a customer conversation; chase the carrier or the owner. |
| `currency_no_base` | Currencies registered but no base designated | Designate the base; non-base previews refuse without one. |
| `fx_rate_expiring` | FX rate window ending soon with no successor | Record the next rate before previews for the new period refuse. |
| `rate_card_currency_no_fx` | Rate card currency has no FX rate covering today | Record a current rate; the card cannot preview a base equivalent without one. |
| `shortfall_link_void_invoice` | Active shortfall link on a void invoice | Harmless but stale: release it or let the next covering run re-claim. |
| `shortfall_link_billed_early` | Shortfall claimed before its covered month fully elapsed | The fee settled early; release the link and let the proper month-end run claim it. |
| `mapping_study_running_stale` | Mapping study still running a week past its window | Import the readings and complete it, or cancel it; a running study proves nothing. |
| `calibration_failed_sensor_active` | Active sensor whose latest calibration failed | Mark it faulty and recalibrate or replace it; its readings are suspect meanwhile. |
| `supplier_invoice_overdue` | Supplier invoice past due with money outstanding | Pay it or dispute it with the supplier; `purchasing report aging` shows the buckets. |
| `purchase_order_expected_overdue` | Open purchase order past its expected date | Chase the supplier or update the expectation; the goods were planned on. |
| `crossdock_dwell_breach` | Cross-dock flow dwelling past its lane SLA | Dispatch or divert it; staged goods aging in the lane are outdoor storage. |
| `crossdock_exception_stale` | Flow on exception hold for over a day | Resolve the exception or divert what can move; held freight blocks the lane. |
| `incident_action_overdue` | CAPA action past its due date on an open incident | Chase the owner; `incidents report overdue` lists them worst-first. |
| `incident_open_stale` | Incident still open a month after it was reported | Investigate it or cancel it with a reason; stale incidents hide live risk. |
| `onboarding_document_expired` | Verified required document past expiry on a live case | Chase the renewal; the customer is blocked until it is re-verified. |
| `onboarding_review_overdue` | Approved case past its periodic review date | Run the review; it re-checks the paper, so lapsed documents surface. |
| `transport_route_stale` | Route still in progress a day after departure | Complete it from the driver paper or chase the vehicle; costs and POD are missing meanwhile. |
| `transport_temp_excursion` | Route temperature check outside the route band | Review the load's quality state with the customer before the next delivery. |
| `scheduling_leave_pending` | Leave request still pending past its start date | Decide it; the roster and balance both wait on the answer. |
| `scheduling_swap_stale` | Swap request pending a fortnight after creation | Approve, reject, or cancel it; stale swaps strand both workers' plans. |
| `asset_past_useful_life` | Active asset past the end of its useful life | It sits at salvage; revalue with a remaining life, extend, or dispose of it. |
| `servicedesk_sla_breach` | Active ticket past its response or resolution deadline | `servicedesk report breaches` lists them most overdue first. |
| `servicedesk_waiting_stale` | Ticket waiting on the customer for over a week | Chase the customer or resolve it; the SLA clock kept running meanwhile. |
| `budget_draft_stale` | Draft budget for the current or a past year | Approve it or delete the pretence; actuals cannot post against a draft. |
| `budget_unbudgeted_spend` | Actual postings where no budget line plans the spend | Unbudgeted spend is visible in variance as its own row; plan it by revision or explain it. |
| `training_competency_expiring` | Latest competencies expired or expiring within 30 days | Book the refresher sessions; `training report expiry` names the workers. |
| `training_session_unmarked` | Scheduled session past its date with enrolments standing | Mark and complete it, or cancel it; unmarked sessions mint no competencies. |
| `visit_overstay` | Checked-in visitors past their expected departure | Find them or check them out; the on-site board is the evacuation list and it must be true. |
| `visitor_insurance_expiring` | Approved contractor with insurance missing, expired, or expiring within 30 days | Chase the renewal before the gate refuses their people; `visitors report compliance` lists them. |
| `permit_expired_live` | Live permit past its validity window | The work is no longer authorised; close it with handback or issue a fresh permit — never just extend the paper. |
| `permit_expiring` | Live permit expiring within 24 hours | Plan the handback or the extension now; `permits report board` shows what is still live. |
| `document_review_overdue` | Approved document past its review due date | Review it or return it to draft for revision; workers are acknowledging stale paper meanwhile. |
| `document_disposition_due` | Obsolete document past its derived disposition date, not on legal hold | Dispose of it by the policy action, or place a legal hold with a reason if it must stay. |
| `document_ack_outstanding` | Required acknowledgements still outstanding on approved documents | Chase the named workers; `documents report acknowledgements --outstanding` lists them. |
| `risk_review_overdue` | Risk past its next review date (accepted risks included) | Re-judge it; acceptance was a decision with a review date, not a burial. |
| `risk_action_overdue` | Open treatment action past its due date | Chase the owner or re-plan the action; the residual score assumes the treatment lands. |
| `risk_extreme` | Risk at extreme effective score (15–25) | Management attention: treat it, or accept it deliberately with a named accepter. |
| `portal_token_credential_not_restored` | Active portal token restored from a snapshot; its credential was not carried | Reissue the token — hashes never export, so the customer's copy will not verify until replaced. |
| `portal_token_expired` | Active portal token past its expiry | Revoke it or issue a replacement; verification already denies it. |
| `portal_token_expiring` | Active portal token expiring within 30 days | Rotate it with the customer before their integration breaks; `portal token expiring` lists them. |
| `webhook_secret_not_restored` | Webhook subscription restored from a snapshot; its signing secret was not carried | Rotate the secret, then resume — secrets never export, so deliveries would fail receiver verification until replaced. |
| `webhook_delivery_failed` | Webhook deliveries exhausted their attempt budget | Inspect `webhooks deliveries --status failed` and `attempts`, fix the receiver, then `requeue`. |
| `webhook_delivery_stale_pending` | Pending webhook deliveries more than a day past due | `webhooks dispatch` is not running or the receiver is down; check the timer, then dispatch. |
| `report_subscription_due_overdue` | Active report subscription more than a day past its due moment | The operator script is not polling `report-subscriptions due`, or a run failed before `mark-run`; produce it and mark it — one late mark settles every missed period. |
| `report_subscription_paused_stale` | Report subscription paused for more than 90 days | Confirm the audience is still away; resume it or accept that the report has quietly stopped. |
| `api_key_credential_not_restored` | Active API key restored from a snapshot; its credential was not carried | Reissue the key under a new name and move the integration over — hashes never export, so the presented key will not verify. |
| `api_key_expired` | Active API key past its expiry | Revoke it or issue a replacement; verification already denies it. |
| `api_key_expiring` | Active API key expiring within 30 days | Rotate it with the integration owner before their sync breaks; `api-keys expiring` lists them. |
| `retention_policy_paused_stale` | Retention policy paused for more than 90 days | Confirm the incident that paused it is over; resume it or accept that the log grows without bound. |
| `operator_credential_not_restored` | Operator restored from a snapshot; its password was not carried | Reset the password, then enable the account — hashes never export, so no old password will verify. |
| `operator_locked` | Active operator currently locked out after failed logins | Confirm it was fat fingers, not an attack (`operators history --outcome denied`), then wait out the lock or `operators unlock`. |
| `feature_flag_override_closed_subject` | Flag override pinned to a closed site or customer | Remove the override or reopen the subject deliberately; a forgotten override silently forces the flag for that subject. |
| `scheduled_job_overdue` | Enabled job overdue by more than its own interval | The timer or the owner has stopped; run it, mark the outcome, or disable the job deliberately. |
| `scheduled_job_failing` | Job with at least three consecutive failed runs | Read the failure notes (`jobs runs --status failure`) and fix the work, not the schedule. |
| `contact_archived_stale` | Contact archived for over a year; details are likely stale | Confirm the person is still gone; reactivate only with fresh channels, or leave the record archived. |
| `saved_view_stale` | Saved view untouched for over a year; its filter may be stale | Confirm the filter still matches how the shift works; update it in place or delete it. |
| `unit_retired_stale` | Unit retired over a year ago; it still clutters the registry | Confirm nothing still names it; retired units stay on the record by design, so this is housekeeping, not corruption. |
| `holiday_past` | One-off holiday over a year past; it shows on no calendar | Leave it as history or delete it; recurring holidays never raise this. |
| `fx_reference_rate_stale` | Currency pair whose newest reference rate is over a year old; lookup answers from stale evidence | Record the current published rate, or stop converting that pair — `--max-age-days` makes scripted conversions refuse instead. |
| `site_hours_profile_empty` | Site hours profile with no open day; the site reads closed all week | Publish its weekday windows with `site-hours set-day`, or delete the profile if the site keeps no published hours. |
| `holiday_pack_empty` | Holiday pack with no entries; it cannot be applied | Add its entries with `holiday-packs add-entry`, or delete the pack if the list is obsolete. |
| `dock_door_blackout_stale` | Active blackout that ended over a year ago; it blocks nothing now | Leave it as history, or cancel it with `blackouts cancel` if the record should read closed. |
| `chamber_defrost_schedule_decommissioned` | Enabled defrost schedule on a decommissioned chamber; the run will never fire | Disable or delete it with `defrost update --disabled` or `defrost delete`, or leave the pattern as history. |
| `calibration_reminder_assignment_retired` | Calibration reminder assignment on a retired sensor; the due list leaves it off | Unassign it with `calibration-reminders unassign` once the sensor is gone for good, or leave the assignment as history. |
| `chamber_energy_budget_decommissioned` | Enabled chamber energy budget on a decommissioned chamber; the ceiling reads as live when the chamber will never run again | Park or delete it with `chamber-budgets update --disabled` or `chamber-budgets delete`, or leave the recorded month as history. |
| `dock_door_maintenance_stale` | Scheduled maintenance window that ended over a year ago and was never closed; the door's history still reads as under maintenance | Close it with `door-maintenance complete` or `door-maintenance cancel` if the work is settled, or leave the record as history. |
| `customer_credit_hold_closed_customer` | Active credit hold on a closed customer; the hold reads as live when the customer will never trade again | Release it with `credit-holds release`, or leave the recorded hold as history. |
| `location_quarantine_hold_decommissioned_location` | Active quarantine hold on a decommissioned location; the fence reads as live when the location will never hold stock again | Release it with `quarantine release`, or leave the recorded hold as history. |
| `supplier_quality_hold_closed_supplier` | Active supplier quality hold on a closed supplier; the hold reads as live when the supplier will never trade again | Release it with `supplier-holds release`, or leave the recorded hold as history. |
| `chamber_access_hold_decommissioned_chamber` | Active chamber access hold on a decommissioned chamber; the fence reads as live when the chamber will never hold stock again | Release it with `chamber-holds release`, or leave the recorded hold as history. |
| `dock_door_hold_retired_door` | Active dock door access hold on a retired door; the fence reads as live when the door will never take a truck again | Release it with `door-holds release`, or leave the recorded hold as history. |
| `sensor_hold_retired_sensor` | Active sensor hold on a retired sensor; the hold reads as live when the sensor will never report again | Release it with `sensor-holds release`, or leave the recorded hold as history. |
| `customer_hold_closed_customer` | Active customer hold on a closed customer; the hold reads as live when the customer will never be served again | Release it with `customer-holds release`, or leave the recorded hold as history. |
| `location_hold_decommissioned_location` | Active location hold on a decommissioned location; the fence reads as live when the location will never hold stock again | Release it with `location-holds release`, or leave the recorded hold as history. |
| `asset_hold_disposed_asset` | Active asset hold on a disposed asset; the fence reads as live when the asset will never be operated again | Release it with `asset-holds release`, or leave the recorded hold as history. |
| `vehicle_hold_retired_vehicle` | Active vehicle hold on a retired vehicle; the fence reads as live when the vehicle will never roll again | Release it with `vehicle-holds release`, or leave the recorded hold as history. |
| `pallet_hold_retired_type` | Active pallet hold on a retired pallet type; the fence reads as live when the pool will never be issued again | Release it with `pallet-holds release`, or leave the recorded hold as history. |
| `container_hold_retired_container` | Active container hold on a retired container; the fence reads as live when the box will never be handled again | Release it with `container-holds release`, or leave the recorded hold as history. |

Domain checks are skipped when their tables are absent, so an
older database still gets a report instead of a crash.

## Backup and restore runbook

Backups are verified copies: SQLite online backup, integrity check
of the copy, and a JSON manifest sidecar with schema version, table
counts, and the file's SHA-256.

```bash
frostline backup create --dir backups --label month-end
frostline backup list --dir backups
```

`backup list` re-checks each file against its manifest, so tampering
or bit-rot shows up before you need the file. Copy backups off the
warehouse machine; a backup on the same disk is a snapshot, not a
backup.

Restore:

```bash
# 1. Stop other writers (handhelds, cron) for the target database.
# 2. Restore; the replaced database is kept as a timestamped safety copy.
frostline backup restore backups/frostline-20261226-040000-month-end.db
# 3. Verify before letting operations resume.
frostline doctor
frostline movement verify
frostline report dashboard
```

Restore refuses a corrupt backup, a schema newer than supported,
and downgrading the target schema, and it records the restore in the
restored database's audit log. Use `--target PATH` to restore into a
different file than `--db` — the right way to rehearse: restore
last night's backup to a scratch file, run `doctor --db scratch.db`,
and delete it. Rehearse monthly; an untested backup is a hope.

If the live database is corrupt (`integrity` errors): stop writing,
copy the corrupt file aside untouched for forensics, restore the
newest verified backup, verify as above, then re-enter any
operations between the backup and the failure from paper/audit
exports, noting each re-entry in `--note` or the audit actor.

## Excursion response playbook

An excursion means product may have been out of temperature. The
record matters as much as the response: customers and auditors will
read it later.

1. **See it.** `excursion list --status open` and
   `excursion show ID` — chamber, sensor, direction, peak, duration
   so far, severity. Critical and unresolved also fails `doctor`.
2. **Acknowledge promptly**, with what you know:
   `excursion ack ID --note "Door seal iced; engineer called 04:40"`.
   Acknowledgement stops the "nobody is looking" clock; it does not
   claim the problem is solved.
3. **Protect product first.** Check core temperatures of the
   warmest pallets. Move stock to a healthy chamber if the fault
   will outlast the product's tolerance (`stock move` keeps the
   ledger honest). Quarantine anything doubtful
   (`damage report --disposition quarantine`) rather than shipping
   it and hoping.
4. **Fix the cause** — seal, compressor, door discipline, sensor
   fault. If the sensor itself is lying, mark it `faulty`
   (`sensor status CODE faulty`) so the evidence gap is explicit,
   and rely on the chamber's other sensors.
5. **Confirm recovery.** Readings back in band stamp the excursion's
   end time. Watch a few more readings before declaring it over; a
   fresh breach opens a new excursion even if the old one is
   unresolved.
6. **Resolve with a real note**: cause, product checks performed,
   disposition of affected lots, who was notified.
   `excursion resolve ID --note "Seal replaced; core temps all below -18; QA cleared lots LOT-2601"`.
   Resolution is refused before acknowledgement, before the
   temperature returns to band, or without a note — all deliberate.
7. **Report.** `excursion report --chamber FZ-01 --since …` and
   `report compliance` produce the evidence pack for the customer.
   Repeat excursions in one chamber are a maintenance pattern, not
   bad luck.

Severity reminder: peak deviation ≤2 °C is minor, ≤5 °C major,
above that critical, escalating one grade when sustained four hours
or more. Treat sustained minor excursions in a freezer as seriously
as brief major ones — the grading already does.

## See also

- [Operator guide](operator-guide.md) — the workflows behind these
  commands.
- [CLI reference](cli-reference.md) — options and exit codes.
- [Data model](data-model.md) — invariants and known
  approximations.
