"""Temperature classes and operator-stated chamber kinds.

Split out of :mod:`frostline.catalog` (which owns customers, with
products in :mod:`frostline.catalog_products`) to keep both files
focused. Everything is re-exported from ``catalog``, so callers may
import from either module.

Which chamber kinds may hold a product is the operator's choice,
stated per product from the product specification and stored on the
product row; placement services enforce that stated list and refuse
a product whose kinds were never stated. The table below is only
Frostline's starting suggestion for that choice, labelled as such:
no law or standard maps temperature classes to chamber kinds (real
limits are per product), so the suggestion is never enforced on its
own and the operator may state any kinds, including ones the
suggestion would not pick.
"""

from __future__ import annotations

from collections.abc import Iterable

from frostline.errors import ValidationError
from frostline.validation import require_choice

TEMP_CLASSES = ("frozen", "chilled", "ambient")
CHAMBER_KINDS = ("chiller", "freezer", "blast", "ambient")

# Frostline's suggestion only, shown to the operator as a starting
# point when they state a product's allowed chamber kinds. It is not
# a standard and is not enforced: enforcement uses the kinds stored
# on each product.
TEMP_CLASS_CHAMBERS: dict[str, tuple[str, ...]] = {
    "frozen": ("freezer", "blast"),
    "chilled": ("chiller",),
    "ambient": ("ambient", "chiller"),
}

__all__ = [
    "CHAMBER_KINDS",
    "TEMP_CLASSES",
    "TEMP_CLASS_CHAMBERS",
    "chamber_kinds_for",
    "is_compatible",
    "parse_allowed_chamber_kinds",
    "require_compatible",
    "validate_allowed_chamber_kinds",
]


def chamber_kinds_for(temp_class: str) -> tuple[str, ...]:
    """Frostline's suggested chamber kinds for a temperature class.

    A starting suggestion for the operator's per-product choice, not
    a rule: placement enforces the kinds stated on the product.
    """
    clean = require_choice(temp_class, TEMP_CLASSES, field="temperature class")
    return TEMP_CLASS_CHAMBERS[clean]


def is_compatible(temp_class: str, chamber_kind: str) -> bool:
    """Whether a chamber kind matches the suggestion for a class."""
    clean_kind = require_choice(chamber_kind, CHAMBER_KINDS, field="chamber kind")
    return clean_kind in chamber_kinds_for(temp_class)


def require_compatible(temp_class: str, chamber_kind: str, *, context: str = "") -> None:
    """Raise unless the pairing matches Frostline's suggestion table."""
    if is_compatible(temp_class, chamber_kind):
        return
    allowed = ", ".join(chamber_kinds_for(temp_class))
    prefix = f"{context}: " if context else ""
    raise ValidationError(
        f"{prefix}{temp_class} goods are not suggested for a {chamber_kind} chamber; "
        f"Frostline's suggestion is a chamber of kind: {allowed}"
    )


def validate_allowed_chamber_kinds(kinds: Iterable[str] | str) -> tuple[str, ...]:
    """Validate operator-stated allowed chamber kinds for a product.

    Accepts an iterable of kinds or one comma-separated string (the
    CLI and snapshot shape). At least one known kind must be stated;
    duplicates collapse, keeping the operator's order.
    """
    raw = kinds.replace(";", ",").split(",") if isinstance(kinds, str) else list(kinds)
    cleaned: list[str] = []
    for entry in raw:
        if not isinstance(entry, str) or not entry.strip():
            raise ValidationError(
                "allowed chamber kinds must name at least one chamber kind "
                f"({', '.join(CHAMBER_KINDS)}), stated by the operator"
            )
        kind = require_choice(entry.strip().lower(), CHAMBER_KINDS, field="allowed chamber kinds")
        if kind not in cleaned:
            cleaned.append(kind)
    if not cleaned:
        raise ValidationError(
            "allowed chamber kinds must name at least one chamber kind "
            f"({', '.join(CHAMBER_KINDS)}), stated by the operator"
        )
    return tuple(cleaned)


def parse_allowed_chamber_kinds(stored: object) -> tuple[str, ...]:
    """Stored allowed kinds as a tuple; empty when never stated."""
    if stored is None or stored == "":
        return ()
    return validate_allowed_chamber_kinds(str(stored))
