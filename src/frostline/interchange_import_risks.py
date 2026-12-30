"""Risk handlers for snapshot import (format version 14).

Risks are keyed by number; controls and treatment actions carry
no code of their own and are consumed one-for-one identical
under their risk; reviews are keyed by risk, review date, and
kind, with identical repeats consumed the same way. A closed
risk is terminal: an identical re-import converges, any rewrite
is refused, and new children under a pre-existing closed risk
are refused unless the risk arrives in the same document.
Scores must equal their factors, residual fields stand or fall
together and only once the risk has been assessed, and
acceptance and closure stamps tell the same story as the
status. Coherence re-judges the review history for risks the
snapshot names: an assessed risk's residual judgement is its
latest review, and an unassessed risk has no reviews at all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _int,
    _opt_date,
    _opt_int,
    _parent_row,
    _resolve_code_optional,
    _site_chamber,
    _text,
    _timestamp,
)
from frostline.interchange_import_numbered import numbered_upsert
from frostline.interchange_import_permits import consumed_child
from frostline.risks_common import (
    ACTION_STATUSES,
    CATEGORIES,
    CONTROL_EFFECTIVENESS,
    CONTROL_KINDS,
    CONTROL_STATUSES,
    REVIEW_KINDS,
    STATUSES,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _factor(row: dict[str, Any], field: str) -> int:
    return require_int_range(_int(row, field), field=field, minimum=1, maximum=5)


def _opt_factor(row: dict[str, Any], field: str) -> int | None:
    value = _opt_int(row, field)
    if value is None:
        return None
    return require_int_range(value, field=field, minimum=1, maximum=5)


def _check_risk_judgement(
    number: str,
    *,
    status: str,
    inherent: tuple[int, int, int],
    residual: tuple[int | None, int | None, int | None],
    identified_on: str,
    last_reviewed_on: str,
    next_review_date: str,
) -> None:
    """Scores equal their factors and the residual judgement agrees."""
    if inherent[2] != inherent[0] * inherent[1]:
        raise ValidationError(f"risk {number} inherent score is not likelihood times impact")
    if any(value is None for value in residual) and any(value is not None for value in residual):
        raise ValidationError(
            f"risk {number} residual likelihood, impact, and score stand together"
        )
    if residual[2] is not None and residual[2] != (residual[0] or 0) * (residual[1] or 0):
        raise ValidationError(f"risk {number} residual score is not likelihood times impact")
    if (status == "identified") != (residual[2] is None):
        raise ValidationError(f"risk {number} is {status} but its residual judgement disagrees")
    if not identified_on:
        raise ValidationError(f"risk {number} has no identified_on date")
    if last_reviewed_on and last_reviewed_on < identified_on:
        raise ValidationError(f"risk {number} was reviewed before it was identified")
    if (residual[2] is None) != (not last_reviewed_on):
        raise ValidationError(f"risk {number} residual judgement and last review date disagree")
    if not next_review_date:
        raise ValidationError(f"risk {number} has no next review date")


def _check_risk_stamps(
    number: str,
    *,
    status: str,
    accepted_by: str,
    accepted_at: str,
    acceptance_note: str,
    closed_at: str,
    closure_note: str,
) -> None:
    """Acceptance and closure stamps tell the status's story."""
    if (status == "accepted") != bool(accepted_at):
        raise ValidationError(f"risk {number} is {status} but its accepted_at disagrees")
    if status == "accepted" and (not accepted_by or not acceptance_note):
        raise ValidationError(f"risk {number} acceptance names who accepted and why")
    if (status == "closed") != bool(closed_at):
        raise ValidationError(f"risk {number} is {status} but its closed_at disagrees")
    if closure_note and status != "closed":
        raise ValidationError(f"risk {number} is {status} but carries a closure note")


def import_risks(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "category",
        "status",
        "title",
        "description",
        "cause",
        "consequence",
        "site_id",
        "chamber_id",
        "owner",
        "identified_by",
        "identified_on",
        "inherent_likelihood",
        "inherent_impact",
        "inherent_score",
        "residual_likelihood",
        "residual_impact",
        "residual_score",
        "review_interval_days",
        "last_reviewed_on",
        "next_review_date",
        "accepted_by",
        "accepted_at",
        "acceptance_note",
        "closed_at",
        "closure_note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="risk number")
        status = require_choice(
            _text(row, "status", default="identified"), STATUSES, field="status"
        )
        inherent_likelihood = _factor(row, "inherent_likelihood")
        inherent_impact = _factor(row, "inherent_impact")
        inherent_score = _int(row, "inherent_score", default=inherent_likelihood * inherent_impact)
        residual_likelihood = _opt_factor(row, "residual_likelihood")
        residual_impact = _opt_factor(row, "residual_impact")
        residual_score = _opt_int(row, "residual_score")
        identified_on = _opt_date(row, "identified_on")
        last_reviewed_on = _opt_date(row, "last_reviewed_on")
        next_review_date = _opt_date(row, "next_review_date")
        _check_risk_judgement(
            number,
            status=status,
            inherent=(inherent_likelihood, inherent_impact, inherent_score),
            residual=(residual_likelihood, residual_impact, residual_score),
            identified_on=identified_on,
            last_reviewed_on=last_reviewed_on,
            next_review_date=next_review_date,
        )
        accepted_by = optional_text(_text(row, "accepted_by"), field="accepted by", max_length=120)
        accepted_at = _timestamp(row, "accepted_at") if _text(row, "accepted_at") else ""
        acceptance_note = optional_text(_text(row, "acceptance_note"), field="acceptance note")
        closed_at = _timestamp(row, "closed_at") if _text(row, "closed_at") else ""
        closure_note = optional_text(_text(row, "closure_note"), field="closure note")
        _check_risk_stamps(
            number,
            status=status,
            accepted_by=accepted_by,
            accepted_at=accepted_at,
            acceptance_note=acceptance_note,
            closed_at=closed_at,
            closure_note=closure_note,
        )
        site_code, _chamber_code, chamber_id = _site_chamber(imp, row, noun="risk", number=number)
        values = (
            require_choice(_text(row, "category"), CATEGORIES, field="category"),
            status,
            require_text(_text(row, "title"), field="title", max_length=300),
            optional_text(_text(row, "description"), field="description", max_length=2000),
            optional_text(_text(row, "cause"), field="cause", max_length=1000),
            optional_text(_text(row, "consequence"), field="consequence", max_length=1000),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            chamber_id,
            require_text(_text(row, "owner"), field="owner", max_length=120),
            optional_text(_text(row, "identified_by"), field="identified by", max_length=120),
            identified_on,
            inherent_likelihood,
            inherent_impact,
            inherent_score,
            residual_likelihood,
            residual_impact,
            residual_score,
            require_int_range(
                _int(row, "review_interval_days", default=90),
                field="review interval days",
                minimum=1,
                maximum=1825,
            ),
            last_reviewed_on,
            next_review_date,
            accepted_by,
            accepted_at,
            acceptance_note,
            closed_at,
            closure_note,
        )
        existing_row = _existing_row(imp.conn, "risks", "number", number)
        numbered_upsert(
            imp,
            "risks",
            number,
            existing_row,
            row=row,
            fields=fields,
            values=values,
            label=f"risk {number}",
            terminal_statuses=("closed",),
        )

    imp._each("risks", rows, handle)


def _risk_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "risk_number"), field="risk number")
    return _parent_row(imp.conn, "risks", "number", number, "risk")


def _child(
    imp: _Importer,
    entity: str,
    *,
    state: dict[tuple[str, int], tuple[list[Any], set[int]]],
    risk: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    consumed_child(
        imp,
        entity,
        state,
        table=entity,
        parent_field="risk_id",
        parent=risk,
        parent_entity="risks",
        parent_key=str(risk["number"]),
        terminal_statuses=("closed",),
        label=f"risk {risk['number']} is closed",
        fields=fields,
        values=values,
    )


def import_risk_controls(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = (
        "description",
        "kind",
        "effectiveness",
        "status",
        "owner",
        "created_at",
        "updated_at",
    )

    def handle(row: dict[str, Any]) -> None:
        risk = _risk_parent(imp, row)
        values = (
            require_text(_text(row, "description"), field="control description", max_length=1000),
            require_choice(_text(row, "kind", default="preventive"), CONTROL_KINDS, field="kind"),
            require_choice(
                _text(row, "effectiveness", default="untested"),
                CONTROL_EFFECTIVENESS,
                field="effectiveness",
            ),
            require_choice(
                _text(row, "status", default="active"), CONTROL_STATUSES, field="status"
            ),
            optional_text(_text(row, "owner"), field="owner", max_length=120),
            _timestamp(row, "created_at"),
            _timestamp(row, "updated_at"),
        )
        _child(imp, "risk_controls", state=state, risk=risk, fields=fields, values=values)

    imp._each("risk_controls", rows, handle)


def import_risk_actions(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = (
        "description",
        "owner",
        "due_date",
        "target_likelihood",
        "target_impact",
        "status",
        "completed_at",
        "completion_note",
        "cancel_reason",
        "created_at",
        "updated_at",
    )

    def handle(row: dict[str, Any]) -> None:
        risk = _risk_parent(imp, row)
        status = require_choice(
            _text(row, "status", default="open"), ACTION_STATUSES, field="status"
        )
        target_likelihood = _opt_factor(row, "target_likelihood")
        target_impact = _opt_factor(row, "target_impact")
        if (target_likelihood is None) != (target_impact is None):
            raise ValidationError("a target likelihood and impact are given together")
        due_date = _opt_date(row, "due_date")
        if not due_date:
            raise ValidationError("a treatment action has no due date")
        completed_at = _timestamp(row, "completed_at") if _text(row, "completed_at") else ""
        cancel_reason = optional_text(_text(row, "cancel_reason"), field="cancel reason")
        if (status == "completed") != bool(completed_at):
            raise ValidationError(f"a {status} action's completed_at disagrees")
        if (status == "cancelled") != bool(cancel_reason):
            raise ValidationError(f"a {status} action's cancel_reason disagrees")
        values = (
            require_text(_text(row, "description"), field="action description", max_length=1000),
            require_text(_text(row, "owner"), field="owner", max_length=120),
            due_date,
            target_likelihood,
            target_impact,
            status,
            completed_at,
            optional_text(_text(row, "completion_note"), field="completion note"),
            cancel_reason,
            _timestamp(row, "created_at"),
            _timestamp(row, "updated_at"),
        )
        _child(imp, "risk_actions", state=state, risk=risk, fields=fields, values=values)

    imp._each("risk_actions", rows, handle)


def import_risk_reviews(imp: _Importer, rows: list[Any]) -> None:
    state: dict[tuple[str, int], tuple[list[Any], set[int]]] = {}
    fields = (
        "kind",
        "likelihood",
        "impact",
        "score",
        "reviewer",
        "note",
        "reviewed_on",
        "next_review_date",
        "created_at",
    )

    def handle(row: dict[str, Any]) -> None:
        risk = _risk_parent(imp, row)
        likelihood = _factor(row, "likelihood")
        impact = _factor(row, "impact")
        score = _int(row, "score", default=likelihood * impact)
        if score != likelihood * impact:
            raise ValidationError("a review score is not likelihood times impact")
        reviewed_on = _opt_date(row, "reviewed_on")
        next_review_date = _opt_date(row, "next_review_date")
        if not reviewed_on or not next_review_date:
            raise ValidationError("a review carries its date and the next review date")
        if reviewed_on < str(risk["identified_on"]):
            raise ValidationError(f"risk {risk['number']} was reviewed before it was identified")
        values = (
            require_choice(_text(row, "kind"), REVIEW_KINDS, field="review kind"),
            likelihood,
            impact,
            score,
            optional_text(_text(row, "reviewer"), field="reviewer", max_length=120),
            optional_text(_text(row, "note"), field="note"),
            reviewed_on,
            next_review_date,
            _timestamp(row, "created_at"),
        )
        _child(imp, "risk_reviews", state=state, risk=risk, fields=fields, values=values)

    imp._each("risk_reviews", rows, handle)


def validate_risk_coherence(imp: _Importer, risk_rows: list[Any]) -> None:
    """Re-judge the review history for risks the snapshot names.

    An unassessed risk has no reviews; an assessed risk's
    residual factors and last review date are its latest
    review's judgement, and its first review is the
    assessment.
    """
    numbers = {
        str(row.get("number")) for row in risk_rows if isinstance(row, dict) and row.get("number")
    }
    for number in sorted(numbers):
        risk = _existing_row(imp.conn, "risks", "number", number)
        if risk is None:
            continue
        reviews = imp.conn.execute(
            "SELECT kind, likelihood, impact, reviewed_on, "
            "next_review_date FROM risk_reviews WHERE risk_id = ? "
            "ORDER BY reviewed_on, created_at, id",
            (int(risk["id"]),),
        ).fetchall()
        problems: list[str] = []
        if risk["residual_score"] is None:
            if reviews:
                problems.append("an unassessed risk carries review history")
        elif not reviews:
            problems.append("an assessed risk has no review history")
        else:
            if str(reviews[0]["kind"]) != "assessment":
                problems.append("the first review is not the assessment")
            latest = reviews[-1]
            # The next review date is not judged: changing the
            # review interval reschedules it without a new review.
            if (
                int(latest["likelihood"]) != int(risk["residual_likelihood"])
                or int(latest["impact"]) != int(risk["residual_impact"])
                or str(latest["reviewed_on"]) != str(risk["last_reviewed_on"])
            ):
                problems.append("the residual judgement is not the latest review")
        for problem in problems:
            imp.errors.append(
                {"entity": "risks", "key": number, "error": f"risk {number}: {problem}"}
            )
