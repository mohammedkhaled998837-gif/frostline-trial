"""Inbound receiving: expected deliveries, dock arrival, and putaway.

This module is the public face of receiving. The implementation is
split by concern:

- :mod:`frostline.receiving_core` -- shared lookups, summaries,
  validation, and the design rules (damaged sibling lots, no cancel
  after units land).
- :mod:`frostline.receiving_booking` -- booking, line amendments,
  arrival, completion, cancellation.
- :mod:`frostline.receiving_putaway` -- unloading lines into lots and
  locations, including damaged-goods quarantine.
- :mod:`frostline.receiving_reports` -- lists, dock schedule,
  discrepancy report, putaway suggestions.

Import from here for the lifecycle operations; import the reports
module directly for queries.
"""

from frostline.receiving_booking import (
    add_line,
    arrive_receipt,
    cancel_receipt,
    complete_receipt,
    create_receipt,
    start_receiving,
)
from frostline.receiving_core import (
    DAMAGED_LOT_SUFFIX,
    RECEIPT_STATUSES,
    ReceiptLineInput,
    get_receipt,
)
from frostline.receiving_putaway import receive_line

__all__ = [
    "DAMAGED_LOT_SUFFIX",
    "RECEIPT_STATUSES",
    "ReceiptLineInput",
    "add_line",
    "arrive_receipt",
    "cancel_receipt",
    "complete_receipt",
    "create_receipt",
    "get_receipt",
    "receive_line",
    "start_receiving",
]
