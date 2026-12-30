"""Snapshot version 9 export queries.

Yard spots, vehicles, stays, moves, and temperature checks,
currencies with FX rates, rate-card and invoice currency records,
and contract shortfall billing links. Split out of
:mod:`frostline.interchange_snapshot_ops3` at the version seam;
rows are keyed by operator codes, never internal ids.

Yard stays are keyed by vehicle plate and check-in time; moves and
temperature checks also name the stay's final spot and check-out
so two stays of one vehicle starting together stay distinct. Rate
cards and invoices are not snapshot entities, so their currency
records name the card operationally (customer, name, effective
window) and the invoice by number, linking only when the record
already exists. Shortfall links are keyed by contract and month.
"""

from __future__ import annotations

# Stay identity shared by the move and temperature-check queries:
# plate and check-in, plus the final spot and check-out that tell
# two stays of one vehicle starting together apart.
_STAY_KEY = (
    "v.plate, st.checked_in_at AS stay_checked_in_at, "
    "final_spot.code AS stay_spot_code, "
    "st.checked_out_at AS stay_checked_out_at"
)
_STAY_JOINS = (
    "JOIN yard_stays st ON st.id = {alias}.stay_id "
    "JOIN yard_vehicles v ON v.id = st.vehicle_id "
    "JOIN yard_spots final_spot ON final_spot.id = st.spot_id"
)

OPS4_SNAPSHOT_QUERIES: dict[str, str] = {
    "yard_spots": (
        "SELECT sp.code, sp.name, COALESCE(s.code, '') AS site_code, "
        "sp.kind, sp.status, sp.note, sp.created_at, sp.retired_at "
        "FROM yard_spots sp LEFT JOIN sites s ON s.id = sp.site_id "
        "ORDER BY sp.code"
    ),
    "yard_vehicles": (
        "SELECT v.plate, v.kind, COALESCE(c.code, '') AS carrier_code, "
        "v.reefer_setpoint_milli, v.tolerance_milli, v.status, "
        "v.note, v.created_at, v.retired_at "
        "FROM yard_vehicles v "
        "LEFT JOIN dock_carriers c ON c.id = v.carrier_id "
        "ORDER BY v.plate"
    ),
    "yard_stays": (
        "SELECT v.plate, sp.code AS spot_code, "
        "COALESCE(a.number, '') AS appointment_number, st.status, "
        "st.checked_in_at, st.checked_out_at, st.note, st.created_at "
        "FROM yard_stays st "
        "JOIN yard_vehicles v ON v.id = st.vehicle_id "
        "JOIN yard_spots sp ON sp.id = st.spot_id "
        "LEFT JOIN dock_appointments a ON a.id = st.appointment_id "
        "ORDER BY v.plate, st.checked_in_at, sp.code, st.checked_out_at"
    ),
    "yard_moves": (
        f"SELECT {_STAY_KEY}, "  # noqa: S608
        "COALESCE(from_spot.code, '') AS from_spot_code, "
        "COALESCE(to_spot.code, '') AS to_spot_code, "
        "m.kind, m.moved_at, m.actor, m.note "
        "FROM yard_moves m "
        + _STAY_JOINS.format(alias="m")
        + " LEFT JOIN yard_spots from_spot ON from_spot.id = m.from_spot_id "
        "LEFT JOIN yard_spots to_spot ON to_spot.id = m.to_spot_id "
        "ORDER BY v.plate, st.checked_in_at, m.moved_at, m.id"
    ),
    "yard_temp_checks": (
        f"SELECT {_STAY_KEY}, sp.code AS spot_code, "  # noqa: S608
        "tc.checked_at, tc.temp_milli, tc.setpoint_milli, "
        "tc.tolerance_milli, tc.deviation_milli, tc.excursion, "
        "tc.actor, tc.note "
        "FROM yard_temp_checks tc "
        + _STAY_JOINS.format(alias="tc")
        + " JOIN yard_spots sp ON sp.id = tc.spot_id "
        "ORDER BY v.plate, st.checked_in_at, tc.checked_at, tc.id"
    ),
    "currencies": (
        "SELECT code, name, minor_units, is_base, status, note, "
        "created_at, retired_at FROM currencies ORDER BY code"
    ),
    "fx_rates": (
        "SELECT from_cur.code AS from_currency_code, "
        "to_cur.code AS to_currency_code, fx.rate_numerator, "
        "fx.rate_denominator, fx.valid_from, fx.valid_to, fx.source, "
        "fx.status, fx.created_at, fx.retired_at "
        "FROM fx_rates fx "
        "JOIN currencies from_cur ON from_cur.id = fx.from_currency_id "
        "JOIN currencies to_cur ON to_cur.id = fx.to_currency_id "
        "ORDER BY from_cur.code, to_cur.code, fx.valid_from, "
        "fx.status, fx.rate_numerator, fx.rate_denominator, "
        "fx.valid_to, fx.source, fx.created_at"
    ),
    "rate_card_currencies": (
        "SELECT COALESCE(c.code, '') AS customer_code, "
        "rc.name AS rate_card_name, rc.effective_from, "
        "rc.effective_to, cur.code AS currency_code, rcc.assigned_at "
        "FROM rate_card_currencies rcc "
        "JOIN rate_cards rc ON rc.id = rcc.rate_card_id "
        "LEFT JOIN customers c ON c.id = rc.customer_id "
        "JOIN currencies cur ON cur.id = rcc.currency_id "
        "ORDER BY COALESCE(c.code, ''), rc.name, rc.effective_from, "
        "rc.effective_to"
    ),
    "invoice_currencies": (
        "SELECT i.number AS invoice_number, ic.currency_code, "
        "ic.base_currency_code, ic.fx_rate_numerator, "
        "ic.fx_rate_denominator, ic.subtotal_base_cents, "
        "ic.tax_base_cents, ic.total_base_cents, ic.snapshotted_at "
        "FROM invoice_currencies ic "
        "JOIN invoices i ON i.id = ic.invoice_id "
        "ORDER BY i.number"
    ),
    # Ordered by billed_at so a released stale link lands before the
    # active link that replaced it, as with tempering billing.
    "contract_shortfall_billing": (
        "SELECT c.number AS contract_number, b.month, "
        "i.number AS invoice_number, b.shortfall_unit_days, "
        "b.storage_rate_cents, b.fee_bps, b.charge_cents, "
        "b.billed_at, b.billed_by, b.released_at, b.released_by, "
        "b.release_reason "
        "FROM contract_shortfall_billing b "
        "JOIN customer_contracts c ON c.id = b.contract_id "
        "JOIN invoices i ON i.id = b.invoice_id "
        "ORDER BY c.number, b.month, b.billed_at, i.number"
    ),
}

OPS4_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "yard_spots": ("yard_spots", "sites"),
    "yard_vehicles": ("yard_vehicles", "dock_carriers"),
    "yard_stays": (
        "yard_stays",
        "yard_vehicles",
        "yard_spots",
        "dock_appointments",
    ),
    "yard_moves": ("yard_moves", "yard_stays", "yard_vehicles", "yard_spots"),
    "yard_temp_checks": (
        "yard_temp_checks",
        "yard_stays",
        "yard_vehicles",
        "yard_spots",
    ),
    "currencies": ("currencies",),
    "fx_rates": ("fx_rates", "currencies"),
    "rate_card_currencies": (
        "rate_card_currencies",
        "rate_cards",
        "customers",
        "currencies",
    ),
    "invoice_currencies": ("invoice_currencies", "invoices", "currencies"),
    "contract_shortfall_billing": (
        "contract_shortfall_billing",
        "customer_contracts",
        "invoices",
    ),
}
