"""Yard stay coherence checks for snapshot import (version 9).

Coherence replays each touched stay's move chain spot to spot
inside its window, with every temperature check on the spot
occupied at that moment. Only stays the document names are
judged; a stay with no moves in the document keeps whatever
ledger it already had, but a document that carries moves must
carry the whole chain. The stay lookup the handlers and these
checks share lives here too, and the public entry point is
re-exported from ``interchange_import_yard_stays``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.interchange_import_common import _existing_row

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _stay_candidates(imp: _Importer, vehicle_id: int, checked_in_at: str) -> list[Any]:
    return imp.conn.execute(
        "SELECT * FROM yard_stays WHERE vehicle_id = ? AND checked_in_at = ? ORDER BY id",
        (vehicle_id, checked_in_at),
    ).fetchall()


def validate_yard_coherence(imp: _Importer, stay_rows: list[Any], move_rows: list[Any]) -> None:
    """Replay touched stays' move chains end to end.

    Only stays the document names are judged; a stay with no moves
    in the document keeps whatever ledger it already had, but a
    document that carries moves must carry the whole chain.
    """
    if not move_rows:
        return
    named = {
        (str(row.get("plate", "")).strip().upper(), str(row.get("stay_checked_in_at", "")))
        for row in move_rows
        if isinstance(row, dict)
    }
    for plate, checked_in_at in sorted(named):
        vehicle = _existing_row(imp.conn, "yard_vehicles", "plate", plate)
        if vehicle is None:
            continue  # the move rows already reported it
        for stay in _stay_candidates(imp, int(vehicle["id"]), checked_in_at):
            _validate_stay_chain(imp, stay, plate)


def _validate_stay_chain(imp: _Importer, stay: Any, plate: str) -> None:
    label = f"yard stay {plate} checked in {stay['checked_in_at']}"
    moves = imp.conn.execute(
        "SELECT * FROM yard_moves WHERE stay_id = ? ORDER BY moved_at, id",
        (int(stay["id"]),),
    ).fetchall()
    problems: list[str] = []
    if not moves or str(moves[0]["kind"]) != "check_in":
        problems.append("has no check-in move")
    current: int | None = None
    for move in moves:
        if move["from_spot_id"] != current:
            problems.append(f"move chain breaks at {move['moved_at']}")
            break
        current = move["to_spot_id"]
    departed = str(stay["status"]) == "departed"
    if departed and (not moves or str(moves[-1]["kind"]) != "check_out"):
        problems.append("is departed but has no check-out move")
    if not departed and moves and str(moves[-1]["kind"]) == "check_out":
        problems.append("is parked but its ledger checks it out")
    if not departed and current != int(stay["spot_id"]):
        problems.append("move chain does not end on its spot")
    if departed and len(moves) >= 2 and int(moves[-2]["to_spot_id"] or 0) != int(stay["spot_id"]):
        problems.append("move chain does not end on its spot")
    for problem in problems:
        imp.errors.append({"entity": "yard_stays", "key": label, "error": f"{label} {problem}"})
    if problems:
        return
    _validate_check_spots(imp, stay, plate, moves)


def _validate_check_spots(imp: _Importer, stay: Any, plate: str, moves: list[Any]) -> None:
    """Each check must name the spot occupied at that moment."""
    checks = imp.conn.execute(
        "SELECT * FROM yard_temp_checks WHERE stay_id = ? ORDER BY checked_at, id",
        (int(stay["id"]),),
    ).fetchall()
    for check in checks:
        occupied: int | None = None
        for move in moves:
            if str(move["moved_at"]) <= str(check["checked_at"]):
                occupied = move["to_spot_id"]
        if occupied != int(check["spot_id"]):
            imp.errors.append(
                {
                    "entity": "yard_temp_checks",
                    "key": f"{plate}@{check['checked_at']}",
                    "error": (
                        f"temperature check {plate}@{check['checked_at']} "
                        "names a spot the vehicle did not occupy then"
                    ),
                }
            )
