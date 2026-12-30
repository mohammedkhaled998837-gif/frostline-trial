"""Adversarial review of the supplier quality-hold fence (round 50).

Round 72 fixed the credit/quarantine registers binding
``judge_all_rows=False``: a hand-restored active hold whose code is
padded never matches through ``COLLATE NOCASE``, so the refusal
fence, check, and placing all silently passed while list called
the same row incoherent. The supplier register bound the same
``False``; these pins hold it to the fail-closed doctrine its
module docstring already claims -- corrupt stored holds block
rather than vanishing.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import purchasing, supplierhold
from frostline.errors import DatabaseError
from frostline.supplierhold_schema import apply_supplierhold_schema


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_supplierhold_schema(conn)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    yield conn


def test_padded_hold_code_cannot_evade_fence(sconn: sqlite3.Connection) -> None:
    created = supplierhold.place_hold(sconn, "GLOVE-CO", "Gloves split on arrival", actor="qa")
    sconn.execute(
        "UPDATE supplier_quality_holds SET supplier_code = ' GLOVE-CO' WHERE id = ?",
        (created["id"],),
    )
    sconn.commit()
    # A hand-restored padded code never matches through COLLATE
    # NOCASE; the corrupt row must fail closed everywhere, not
    # vanish from the fence while list calls it incoherent.
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.refuse_if_on_quality_hold(sconn, "GLOVE-CO")
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.check_supplier_hold(sconn, "GLOVE-CO")
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.place_hold(sconn, "GLOVE-CO", "More split gloves")
    with pytest.raises(DatabaseError, match="incoherent"):
        supplierhold.list_holds(sconn)
