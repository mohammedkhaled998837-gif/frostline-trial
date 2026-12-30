"""Shared race harness for the round-4 adversarial review tests.

Concurrency tests use two real connections to one file database. A
sync hook at ``db.transaction`` entry forces the dangerous
interleaving deterministically: both writers finish every read/check
they do *before* opening their transaction, rendezvous, and only then
race for ``BEGIN IMMEDIATE``. Code that checks state before the
transaction therefore acts on a stale snapshot in these tests every
run, while code that re-reads inside the transaction serializes and
the loser sees fresh state. Exactly one writer may win; the loser
must get a typed Frostline error, never a leaked ``sqlite3`` error,
and stored state must satisfy the invariant both writers checked.

Import as ``from review_round4_helpers import race`` — pytest puts
the tests directory on the import path.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from frostline import db as db_module
from frostline.errors import FrostlineError


def race(db_path: Path, actions: list[Callable[[sqlite3.Connection], Any]]) -> list[Any]:
    """Run actions concurrently, one connection each; collect outcomes."""
    barrier = threading.Barrier(len(actions))
    outcomes: list[Any] = [None] * len(actions)

    def run(index: int, action: Callable[[sqlite3.Connection], Any]) -> None:
        conn = db_module.connect(db_path)
        try:
            barrier.wait(timeout=10)
            outcomes[index] = action(conn)
        except BaseException as exc:  # outcomes are asserted by the caller
            outcomes[index] = exc
        finally:
            conn.close()

    threads = [
        threading.Thread(target=run, args=(index, action)) for index, action in enumerate(actions)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def sync_at_transaction(monkeypatch: pytest.MonkeyPatch, parties: int = 2) -> None:
    """Rendezvous the first ``parties`` transaction entries.

    Installed after seeding. Writers that check state before opening
    their transaction both pass their checks on the same snapshot
    before either writes; writers that check inside the transaction
    rendezvous first and then serialize on ``BEGIN IMMEDIATE``.
    """
    real_transaction = db_module.transaction
    barrier = threading.Barrier(parties)
    lock = threading.Lock()
    entries = 0

    @contextmanager
    def synced(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        nonlocal entries
        with lock:
            entries += 1
            mine = entries
        if mine <= parties:
            barrier.wait(timeout=10)
        with real_transaction(conn) as active:
            yield active

    monkeypatch.setattr(db_module, "transaction", synced)


def assert_one_winner(outcomes: list[Any], error_type: type[Exception]) -> None:
    errors = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], error_type), outcomes
    assert isinstance(errors[0], FrostlineError), outcomes
    assert not isinstance(errors[0], sqlite3.Error), outcomes


def query(path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    conn = db_module.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()
