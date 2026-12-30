"""Opening-balance movements, separate from receiving.

Opening stock used to write a ``receive`` movement, so billing
charged it receiving fees as if a delivery had been unloaded. This
migration rebuilds ``movements`` admitting an ``opening`` kind and a
``charge_receiving`` flag: an opening balance is charged receiving
fees only when the operator explicitly chose that at entry. Every
existing row is preserved with ``charge_receiving = 0``; historical
``receive`` rows keep meaning what they meant.
"""

from __future__ import annotations

RECEIVING_AUTHORIZATION_DDL = """
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE movements_new (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN (
        'receive', 'opening', 'putaway', 'move', 'pick', 'ship',
        'adjust', 'damage', 'dispose', 'return', 'count')),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    from_location_id INTEGER REFERENCES locations(id),
    to_location_id INTEGER REFERENCES locations(id),
    qty_units INTEGER NOT NULL CHECK (qty_units != 0),
    reference TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'operator',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    charge_receiving INTEGER NOT NULL DEFAULT 0
        CHECK (charge_receiving IN (0, 1)),
    CHECK (charge_receiving = 0 OR kind = 'opening')
);
INSERT INTO movements_new
    (id, kind, lot_id, from_location_id, to_location_id, qty_units,
     reference, actor, note, created_at, charge_receiving)
SELECT id, kind, lot_id, from_location_id, to_location_id, qty_units,
       reference, actor, note, created_at, 0
FROM movements;
DROP TABLE movements;
ALTER TABLE movements_new RENAME TO movements;
CREATE INDEX idx_movements_lot ON movements(lot_id, created_at);
CREATE INDEX idx_movements_created_kind ON movements(created_at, kind);
CREATE INDEX idx_movements_day_kind
    ON movements(substr(created_at, 1, 10), kind);
COMMIT;
PRAGMA foreign_keys = ON;
"""

__all__ = ["RECEIVING_AUTHORIZATION_DDL"]
