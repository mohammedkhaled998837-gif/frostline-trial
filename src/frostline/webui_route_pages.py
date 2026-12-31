"""GET pages for the operator screen's route table.

Each method builds one page (title and body) for one entry in the
handler's ``_GET_ROUTES`` table in :mod:`frostline.webui`; the
handler mixes this class in, so dispatch stays a table lookup and
the POST actions stay with the handler.
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from frostline import (
    orders,
    transfer,
    webui_billing,
    webui_orders_import,
    webui_pages,
    webui_payments,
    webui_setup,
    webui_temp_proof,
)
from frostline.billing_invoices import get_invoice, list_invoices
from frostline.orders_reports import list_orders
from frostline.webui_actions import _dashboard_body, _order_body


class RouteResult(NamedTuple):
    """One routed page: the title and body to render, and its status."""

    title: str
    body: str
    status: int = 200


class GetPages:
    """The GET page methods, one per entry in the handler's route table."""

    def _dashboard_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Today in the cold store", _dashboard_body(conn))

    def _receive_page(self, _conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Receive goods", webui_pages.receive_form())

    def _orders_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        body = webui_pages.orders_page(orders=list_orders(conn, limit=50))
        return RouteResult("Orders", body)

    def _order_page(self, conn: sqlite3.Connection, query: dict[str, str]) -> RouteResult:
        order = orders.get_order(conn, query.get("ref", ""))
        return RouteResult(f"Order {order['reference']}", _order_body(order))

    def _import_page(self, _conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        body = webui_pages.import_page(entities=transfer.IMPORT_ENTITIES)
        return RouteResult("Import a file", body)

    def _invoices_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        body = webui_pages.invoices_page(invoices=list_invoices(conn, limit=50))
        return RouteResult("Invoices", body)

    def _invoice_page(self, conn: sqlite3.Connection, query: dict[str, str]) -> RouteResult:
        invoice = get_invoice(conn, query.get("number", ""))
        body = webui_pages.invoice_page(invoice=invoice)
        return RouteResult(f"Invoice {invoice['number']}", body)

    def _setup_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Set up your cold store", webui_setup.setup_page(conn))

    def _billing_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Billing", webui_billing.billing_page(conn))

    def _orders_import_page(self, _conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Import orders", webui_orders_import.orders_import_page())

    def _temperature_proof_page(
        self, conn: sqlite3.Connection, query: dict[str, str]
    ) -> RouteResult:
        body = webui_temp_proof.temp_proof_page(conn, query)
        return RouteResult("Temperature proof", body)

    def _payments_page(self, conn: sqlite3.Connection, _query: dict[str, str]) -> RouteResult:
        return RouteResult("Payments", webui_payments.payments_page(conn))
