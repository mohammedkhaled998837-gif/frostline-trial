"""Typed errors raised by Frostline services.

Every failure a caller can reasonably react to is a subclass of
:class:`FrostlineError`, so the command line layer can turn it into a
clean message and a stable exit code instead of a traceback. Messages
are written for warehouse operators: they name the record, the value
that was rejected, and what would be accepted instead.
"""

from __future__ import annotations


class FrostlineError(Exception):
    """Base class for all expected Frostline failures."""

    exit_code = 1


class ValidationError(FrostlineError):
    """Input failed validation before any state was changed."""

    exit_code = 2


class NotFoundError(FrostlineError):
    """A referenced record does not exist."""

    exit_code = 3

    def __init__(self, entity: str, identifier: object) -> None:
        self.entity = entity
        self.identifier = identifier
        super().__init__(f"{entity} not found: {identifier!r}")


class ConflictError(FrostlineError):
    """The request clashes with existing state, such as a duplicate code."""

    exit_code = 4


class StateError(FrostlineError):
    """The record exists but its current status forbids the operation."""

    exit_code = 5


class InsufficientStockError(FrostlineError):
    """Available stock cannot cover the requested quantity."""

    exit_code = 6

    def __init__(self, product_label: str, requested: int, available: int) -> None:
        self.product_label = product_label
        self.requested = requested
        self.available = available
        shortfall = requested - available
        super().__init__(
            f"insufficient stock for {product_label}: requested {requested}, "
            f"available {available} (short {shortfall})"
        )


class CapacityError(FrostlineError):
    """A storage location cannot hold the requested quantity."""

    exit_code = 7


class DatabaseError(FrostlineError):
    """The database file is missing, corrupt, or from a newer version."""

    exit_code = 8


class AuthorizationError(FrostlineError):
    """Opt-in authorization enforcement refused the command."""

    exit_code = 9
