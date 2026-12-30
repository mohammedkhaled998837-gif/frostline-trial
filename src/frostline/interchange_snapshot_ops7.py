"""Snapshot version 12 and 13 export queries.

Workforce scheduling (rota patterns and days, assignments, leave
requests, roster entries, swaps, leave policies, the balance
ledger, and coverage requirements), the fixed-asset register
with its revaluation ledger, and the customer service desk (SLA
policies, tickets, messages) are version 12; budgets (cost
centres, budget years, lines, actuals, and the revision ledger),
training (courses, required roles, sessions, enrolments, and
competency records), and visitors (companies and visits) are
version 13. Split out of
:mod:`frostline.interchange_snapshot_ops5` at the version seam so
no module grows unwieldy; rows are keyed by operator codes, never
internal ids.

Workers and customers are earlier snapshot entities, so
scheduling and ticket rows name them by code. A roster entry
names its assignment operationally (worker, pattern, anchor
date) or carries empty assignment fields for an ad-hoc entry; a
swap names both entries the same operational way (worker, work
date, start, end). Leave requests import before roster entries
because a leave entry links the request that covers it. Budget
rows name their year and cost-centre code; training rows name
worker and course codes, and a session-sourced competency names
its session number; visits name company and site codes, empty
when unlinked.
"""

from __future__ import annotations

OPS7_SNAPSHOT_QUERIES: dict[str, str] = {
    "scheduling_patterns": (
        "SELECT code, name, cycle_days, status, note, "
        "created_at, retired_at FROM scheduling_patterns "
        "ORDER BY code"
    ),
    "scheduling_pattern_days": (
        "SELECT p.code AS pattern_code, d.day_index, d.kind, "
        "d.start_minute, d.duration_minutes, d.break_minutes, "
        "d.role FROM scheduling_pattern_days d "
        "JOIN scheduling_patterns p ON p.id = d.pattern_id "
        "ORDER BY p.code, d.day_index"
    ),
    "scheduling_assignments": (
        "SELECT w.code AS worker_code, p.code AS pattern_code, "
        "a.starts_on, a.ends_on, a.status, a.note, "
        "a.created_at, a.ended_at, a.ended_reason "
        "FROM scheduling_assignments a "
        "JOIN labour_workers w ON w.id = a.worker_id "
        "JOIN scheduling_patterns p ON p.id = a.pattern_id "
        "ORDER BY w.code, p.code, a.starts_on"
    ),
    "scheduling_leave_requests": (
        "SELECT r.number, w.code AS worker_code, r.kind, "
        "r.starts_on, r.ends_on, r.minutes, r.status, r.reason, "
        "r.decided_by, r.decided_at, r.decision_reason, "
        "r.created_at FROM scheduling_leave_requests r "
        "JOIN labour_workers w ON w.id = r.worker_id "
        "ORDER BY r.number"
    ),
    "scheduling_roster_entries": (
        "SELECT w.code AS worker_code, "
        "COALESCE(ap.code, '') AS assignment_pattern_code, "
        "COALESCE(a.starts_on, '') AS assignment_starts_on, "
        "e.work_date, e.starts_at, e.ends_at, e.break_minutes, "
        "e.role, e.status, "
        "COALESCE(lr.number, '') AS leave_number, e.note, "
        "e.created_at, e.cancelled_at, e.cancelled_reason "
        "FROM scheduling_roster_entries e "
        "JOIN labour_workers w ON w.id = e.worker_id "
        "LEFT JOIN scheduling_assignments a "
        "ON a.id = e.assignment_id "
        "LEFT JOIN scheduling_patterns ap ON ap.id = a.pattern_id "
        "LEFT JOIN scheduling_leave_requests lr "
        "ON lr.id = e.leave_request_id "
        "ORDER BY w.code, e.work_date, e.starts_at, e.ends_at, "
        "e.status, e.created_at, e.id"
    ),
    "scheduling_swap_requests": (
        "SELECT s.number, ew.code AS entry_worker_code, "
        "e.work_date AS entry_work_date, "
        "e.starts_at AS entry_starts_at, "
        "e.ends_at AS entry_ends_at, "
        "ow.code AS other_worker_code, "
        "o.work_date AS other_work_date, "
        "o.starts_at AS other_starts_at, "
        "o.ends_at AS other_ends_at, s.status, s.reason, "
        "s.decided_by, s.decided_at, s.decision_reason, "
        "s.created_at FROM scheduling_swap_requests s "
        "JOIN scheduling_roster_entries e ON e.id = s.entry_id "
        "JOIN labour_workers ew ON ew.id = e.worker_id "
        "JOIN scheduling_roster_entries o "
        "ON o.id = s.other_entry_id "
        "JOIN labour_workers ow ON ow.id = o.worker_id "
        "ORDER BY s.number"
    ),
    "scheduling_leave_policies": (
        "SELECT w.code AS worker_code, p.kind, "
        "p.minutes_per_month, p.cap_minutes, p.enforce_balance, "
        "p.status, p.created_at, p.updated_at "
        "FROM scheduling_leave_policies p "
        "JOIN labour_workers w ON w.id = p.worker_id "
        "ORDER BY w.code, p.kind"
    ),
    "scheduling_leave_ledger": (
        "SELECT w.code AS worker_code, l.kind, l.entry_kind, "
        "l.minutes, l.period, "
        "COALESCE(lr.number, '') AS leave_number, l.note, "
        "l.actor, l.created_at FROM scheduling_leave_ledger l "
        "JOIN labour_workers w ON w.id = l.worker_id "
        "LEFT JOIN scheduling_leave_requests lr "
        "ON lr.id = l.leave_request_id "
        "ORDER BY w.code, l.kind, l.created_at, l.entry_kind, "
        "l.minutes, l.period, COALESCE(lr.number, ''), l.note, "
        "l.actor, l.id"
    ),
    "scheduling_coverage_requirements": (
        "SELECT role, weekday, start_minute, "
        "required_headcount, status, created_at, updated_at "
        "FROM scheduling_coverage_requirements "
        "ORDER BY weekday, start_minute, role"
    ),
    "fixed_assets": (
        "SELECT a.code, a.name, a.category, a.status, "
        "COALESCE(s.code, '') AS site_code, a.equipment_code, "
        "a.acquired_on, a.cost_cents, a.salvage_cents, "
        "a.useful_life_months, a.method, a.declining_rate_bp, "
        "a.disposed_on, a.disposal_kind, a.proceeds_cents, "
        "a.gain_loss_cents, a.disposal_note, a.note, "
        "a.created_at, a.updated_at FROM fixed_assets a "
        "LEFT JOIN sites s ON s.id = a.site_id ORDER BY a.code"
    ),
    "asset_revaluations": (
        "SELECT a.code AS asset_code, r.revalued_on, "
        "r.previous_book_cents, r.new_book_cents, r.delta_cents, "
        "r.remaining_life_months, r.reason, r.created_at "
        "FROM asset_revaluations r "
        "JOIN fixed_assets a ON a.id = r.asset_id "
        "ORDER BY a.code, r.revalued_on"
    ),
    "service_sla_policies": (
        "SELECT priority, response_minutes, resolution_minutes, "
        "updated_at FROM service_sla_policies ORDER BY priority"
    ),
    "service_tickets": (
        "SELECT t.number, c.code AS customer_code, t.category, "
        "t.priority, t.status, t.subject, t.description, "
        "t.channel, t.requester_name, t.requester_email, "
        "t.assignee, t.opened_at, t.first_response_at, "
        "t.response_due_at, t.resolution_due_at, t.resolved_at, "
        "t.resolution_note, t.closed_at, t.reopened_count, "
        "t.csat_score, t.csat_comment, t.csat_at, "
        "t.created_at, t.updated_at FROM service_tickets t "
        "JOIN customers c ON c.id = t.customer_id "
        "ORDER BY t.number"
    ),
    "service_ticket_messages": (
        "SELECT t.number AS ticket_number, m.kind, "
        "m.author_role, m.author, m.body, m.entry_at, "
        "m.created_at FROM service_ticket_messages m "
        "JOIN service_tickets t ON t.id = m.ticket_id "
        "ORDER BY t.number, m.entry_at, m.kind, m.author_role, "
        "m.author, m.body, m.created_at, m.id"
    ),
}

OPS7_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "scheduling_patterns": ("scheduling_patterns",),
    "scheduling_pattern_days": (
        "scheduling_pattern_days",
        "scheduling_patterns",
    ),
    "scheduling_assignments": (
        "scheduling_assignments",
        "labour_workers",
        "scheduling_patterns",
    ),
    "scheduling_leave_requests": (
        "scheduling_leave_requests",
        "labour_workers",
    ),
    "scheduling_roster_entries": (
        "scheduling_roster_entries",
        "labour_workers",
        "scheduling_assignments",
        "scheduling_patterns",
        "scheduling_leave_requests",
    ),
    "scheduling_swap_requests": (
        "scheduling_swap_requests",
        "scheduling_roster_entries",
        "labour_workers",
    ),
    "scheduling_leave_policies": (
        "scheduling_leave_policies",
        "labour_workers",
    ),
    "scheduling_leave_ledger": (
        "scheduling_leave_ledger",
        "labour_workers",
        "scheduling_leave_requests",
    ),
    "scheduling_coverage_requirements": ("scheduling_coverage_requirements",),
    "fixed_assets": ("fixed_assets", "sites"),
    "asset_revaluations": ("asset_revaluations", "fixed_assets"),
    "service_sla_policies": ("service_sla_policies",),
    "service_tickets": ("service_tickets", "customers"),
    "service_ticket_messages": (
        "service_ticket_messages",
        "service_tickets",
    ),
}


OPS8_SNAPSHOT_QUERIES: dict[str, str] = {
    "cost_centres": (
        "SELECT c.code, c.name, c.kind, c.status, "
        "COALESCE(s.code, '') AS site_code, c.manager, c.note, "
        "c.created_at, c.updated_at FROM cost_centres c "
        "LEFT JOIN sites s ON s.id = c.site_id ORDER BY c.code"
    ),
    "budgets": (
        "SELECT year, status, approved_at, approved_by, "
        "locked_at, locked_by, note, created_at, updated_at "
        "FROM budgets ORDER BY year"
    ),
    "budget_lines": (
        "SELECT b.year AS budget_year, c.code AS cost_centre_code, "
        "l.category, l.month, l.amount_cents, l.created_at, "
        "l.updated_at FROM budget_lines l "
        "JOIN budgets b ON b.id = l.budget_id "
        "JOIN cost_centres c ON c.id = l.cost_centre_id "
        "ORDER BY b.year, c.code, l.category, l.month"
    ),
    # Referenced actuals are keyed by year and reference;
    # unreferenced postings are consumed one-for-one identical,
    # so the order spells out every field they can repeat on.
    "budget_actuals": (
        "SELECT b.year AS budget_year, c.code AS cost_centre_code, "
        "a.category, a.month, a.amount_cents, a.source, "
        "a.reference, a.note, a.created_at FROM budget_actuals a "
        "JOIN budgets b ON b.id = a.budget_id "
        "JOIN cost_centres c ON c.id = a.cost_centre_id "
        "ORDER BY b.year, a.reference, c.code, a.category, "
        "a.month, a.amount_cents, a.source, a.note, "
        "a.created_at, a.id"
    ),
    "budget_revisions": (
        "SELECT b.year AS budget_year, r.revision_no, r.kind, "
        "r.cost_centre_code, r.category, r.month, "
        "r.old_amount_cents, r.new_amount_cents, r.reason, "
        "r.actor, r.created_at FROM budget_revisions r "
        "JOIN budgets b ON b.id = r.budget_id "
        "ORDER BY b.year, r.revision_no"
    ),
    "training_courses": (
        "SELECT code, title, category, validity_months, "
        "duration_minutes, assessment_required, status, "
        "description, created_at, updated_at "
        "FROM training_courses ORDER BY code"
    ),
    "training_course_roles": (
        "SELECT c.code AS course_code, r.role "
        "FROM training_course_roles r "
        "JOIN training_courses c ON c.id = r.course_id "
        "ORDER BY c.code, r.role"
    ),
    "training_sessions": (
        "SELECT s.number, c.code AS course_code, s.scheduled_on, "
        "s.trainer, s.location, s.capacity, s.status, "
        "s.completed_on, s.cancelled_reason, s.created_at, "
        "s.updated_at FROM training_sessions s "
        "JOIN training_courses c ON c.id = s.course_id "
        "ORDER BY s.number"
    ),
    "training_enrolments": (
        "SELECT s.number AS session_number, "
        "w.code AS worker_code, e.status, e.assessment, "
        "e.score_percent, e.enrolled_at, e.marked_at "
        "FROM training_enrolments e "
        "JOIN training_sessions s ON s.id = e.session_id "
        "JOIN labour_workers w ON w.id = e.worker_id "
        "ORDER BY s.number, w.code"
    ),
    "training_competencies": (
        "SELECT w.code AS worker_code, c.code AS course_code, "
        "t.achieved_on, t.expires_on, t.source, "
        "COALESCE(s.number, '') AS session_number, "
        "t.certificate_ref, t.note, t.recorded_at "
        "FROM training_competencies t "
        "JOIN labour_workers w ON w.id = t.worker_id "
        "JOIN training_courses c ON c.id = t.course_id "
        "LEFT JOIN training_sessions s ON s.id = t.session_id "
        "ORDER BY w.code, c.code, t.achieved_on"
    ),
    "visitor_companies": (
        "SELECT code, name, kind, status, insurance_expiry, "
        "insurance_reference, contact_name, contact_email, "
        "contact_phone, approved_at, created_at, updated_at "
        "FROM visitor_companies ORDER BY code"
    ),
    "visits": (
        "SELECT v.number, v.visitor_name, "
        "COALESCE(c.code, '') AS company_code, "
        "COALESCE(s.code, '') AS site_code, v.host, v.purpose, "
        "v.status, v.expected_from, v.expected_until, "
        "v.checked_in_at, v.checked_out_at, v.badge_number, "
        "v.induction_ack_at, v.escort_required, "
        "v.vehicle_plate, v.cancel_reason, v.created_at, "
        "v.updated_at FROM visits v "
        "LEFT JOIN visitor_companies c ON c.id = v.company_id "
        "LEFT JOIN sites s ON s.id = v.site_id "
        "ORDER BY v.number"
    ),
}

OPS8_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "cost_centres": ("cost_centres", "sites"),
    "budgets": ("budgets",),
    "budget_lines": ("budget_lines", "budgets", "cost_centres"),
    "budget_actuals": ("budget_actuals", "budgets", "cost_centres"),
    "budget_revisions": ("budget_revisions", "budgets"),
    "training_courses": ("training_courses",),
    "training_course_roles": (
        "training_course_roles",
        "training_courses",
    ),
    "training_sessions": ("training_sessions", "training_courses"),
    "training_enrolments": (
        "training_enrolments",
        "training_sessions",
        "labour_workers",
    ),
    "training_competencies": (
        "training_competencies",
        "labour_workers",
        "training_courses",
        "training_sessions",
    ),
    "visitor_companies": ("visitor_companies",),
    "visits": ("visits", "visitor_companies", "sites"),
}
