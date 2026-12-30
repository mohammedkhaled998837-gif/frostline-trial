"""Master-data handlers for snapshot import.

Sites, chambers, sensors, excursions, customers, locations, and
products, applied in dependency order by the importer in
``interchange_import``. Updates under the ``update`` conflict policy
enforce the same guards as the services: a closed site or customer
and a retired sensor are terminal, a chamber cannot be newly
assigned into a closed site, stored stock pins a location's
chamber, kind, capacity, and status, and a product's temperature
class cannot change under stored stock.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.chambers_common import validate_grading
from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _opt_int,
    _optional_code,
    _resolve_code_optional,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.sites_common import require_timezone
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_temp_milli,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_sites(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "timezone", "city", "country", "status")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="site code")
        values = (
            require_text(_text(row, "name"), field="name"),
            require_timezone(_text(row, "timezone", default="UTC")),
            optional_text(_text(row, "city"), field="city", max_length=100),
            optional_text(_text(row, "country"), field="country", max_length=100),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "inactive", "closed"),
                field="status",
            ),
        )
        existing_row = imp.conn.execute("SELECT * FROM sites WHERE code = ?", (code,)).fetchone()
        _terminal_field_upsert(
            imp,
            "sites",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"site {code}",
            terminal_statuses=("closed",),
            key_field="code",
        )

    imp._each("sites", rows, handle)


def import_chambers(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="chamber code")
        name = require_text(_text(row, "name"), field="name")
        kind = require_choice(
            _text(row, "kind"), ("chiller", "freezer", "blast", "ambient"), field="kind"
        )
        temp_min = require_temp_milli(_int(row, "temp_min_milli"), field="temp_min_milli")
        temp_max = require_temp_milli(_int(row, "temp_max_milli"), field="temp_max_milli")
        target = require_temp_milli(_int(row, "target_milli"), field="target_milli")
        if not temp_min <= target <= temp_max:
            raise ValidationError(
                f"chamber {code}: target must lie between min and max temperature"
            )
        status = require_choice(
            _text(row, "status", default="active"),
            ("active", "maintenance", "decommissioned"),
            field="status",
        )
        site_code = _optional_code(row, "site_code")
        site_id = _resolve_code_optional(imp.conn, "sites", "site", site_code)
        existing_row = imp.conn.execute("SELECT * FROM chambers WHERE code = ?", (code,)).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        # Grading thresholds are the operator's stated policy: a row
        # may carry all three, or omit them and keep the stored
        # thresholds (none for a new chamber, so its excursions stay
        # ungraded rather than silently graded).
        grading = validate_grading(
            _opt_int(row, "severity_minor_limit_milli"),
            _opt_int(row, "severity_major_limit_milli"),
            _opt_int(row, "severity_sustained_minutes"),
        )
        if grading is None and existing_row is not None:
            grading_values = (
                existing_row["severity_minor_limit_milli"],
                existing_row["severity_major_limit_milli"],
                existing_row["severity_sustained_minutes"],
            )
        elif grading is None:
            grading_values = (None, None, None)
        else:
            grading_values = grading
        if existing is None:
            imp.conn.execute(
                "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
                "target_milli, severity_minor_limit_milli, severity_major_limit_milli, "
                "severity_sustained_minutes, status, site_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    temp_min,
                    temp_max,
                    target,
                    *grading_values,
                    status,
                    site_id,
                    _timestamp(row, "created_at"),
                ),
            )
            imp.counts["chambers"]["created"] += 1
            imp.created_keys.add(("chambers", code))
        elif imp.conflict("chambers", code) == "update":
            # Assigning a chamber into a closed site is refused by
            # the sites service; import must not do it either. An
            # existing assignment, or a site this import created
            # (a restore), is history, not a new assignment.
            if (
                site_id is not None
                and existing_row is not None
                and existing_row["site_id"] != site_id
                and not imp.was_created("sites", site_code)
            ):
                row = imp.conn.execute(
                    "SELECT status FROM sites WHERE id = ?", (site_id,)
                ).fetchone()
                if row is not None and str(row["status"]) == "closed":
                    raise StateError(f"site {site_code} is closed and cannot take chambers")
            imp.conn.execute(
                "UPDATE chambers SET name = ?, kind = ?, temp_min_milli = ?, "
                "temp_max_milli = ?, target_milli = ?, severity_minor_limit_milli = ?, "
                "severity_major_limit_milli = ?, severity_sustained_minutes = ?, "
                "status = ?, site_id = ? WHERE id = ?",
                (
                    name,
                    kind,
                    temp_min,
                    temp_max,
                    target,
                    *grading_values,
                    status,
                    site_id,
                    existing,
                ),
            )
            imp.counts["chambers"]["updated"] += 1

    imp._each("chambers", rows, handle)


from frostline.interchange_import_catalog import (  # noqa: E402
    import_customers,
    import_locations,
    import_products,
)
from frostline.master_import_telemetry import (  # noqa: E402
    import_excursions,
    import_sensors,
)

__all__ = [
    "import_chambers",
    "import_customers",
    "import_excursions",
    "import_locations",
    "import_products",
    "import_sensors",
    "import_sites",
]
