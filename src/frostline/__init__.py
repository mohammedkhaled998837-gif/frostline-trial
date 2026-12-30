"""Frostline: cold-storage warehouse operations from the command line.

Frostline runs the day-to-day operations of a refrigerated or frozen
warehouse: chambers and their temperature limits, sensor readings and
excursion alerts, storage locations, customers and products, lots with
expiry dates picked first-expired-first-out (FEFO), inbound receiving,
outbound orders, cycle counts, damage handling, and storage billing in
exact cents. Everything lives in a single SQLite database file, so a
site can run it offline on one machine and back it up by copying a file.
"""

__version__ = "0.77.1"

__all__ = ["__version__"]
