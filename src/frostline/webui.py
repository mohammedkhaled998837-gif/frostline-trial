"""Local web screen for warehouse operators who do not use a terminal.

Standard library only: an ``http.server`` bound to 127.0.0.1 serving
plain HTML forms. Every button calls the same domain services as the
command line (receiving, orders with FEFO allocation, temperature
readings and excursions, CSV import, invoices), so the screen can
never do something the CLI would refuse, and every refusal is shown
in plain language instead of being silently corrected.

Open it with ``frostline web --db frostline.db`` and visit the printed
address. It is a single-site operator screen, not a public website:
it listens on this machine only and has no login of its own, exactly
like the CLI on the same machine.

The form actions live in :mod:`frostline.webui_actions` and are
re-exported here; this module holds the HTTP handler and server.
"""

from __future__ import annotations

import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from frostline import (
    chambers_monitoring,
    db,
    orders,
    transfer,
    webui_billing,
    webui_orders_cancel,
    webui_orders_import,
    webui_pages,
    webui_payments,
    webui_security,
    webui_setup,
    webui_temp_proof,
)
from frostline.billing_invoices import get_invoice, list_invoices
from frostline.errors import FrostlineError, ValidationError
from frostline.orders_reports import list_orders
from frostline.validation import parse_temp_milli
from frostline.webui_actions import (
    Record,
    _dashboard_body,
    _dashboard_data,
    _decode_strict,
    _excursion_action,
    _guidance,
    _import,
    _int_field,
    _order_action,
    _order_body,
    _parse_multipart,
    _reading_message,
    _receive,
    _rows,
)

__all__ = [
    "MAX_BODY_BYTES",
    "Record",
    "_dashboard_body",
    "_dashboard_data",
    "_decode_strict",
    "_excursion_action",
    "_guidance",
    "_import",
    "_int_field",
    "_order_action",
    "_order_body",
    "_parse_multipart",
    "_reading_message",
    "_receive",
    "_rows",
    "make_server",
    "serve",
]

MAX_BODY_BYTES = 8 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    """One request = one fresh database connection, like one CLI run."""

    server_version = "FrostlineWeb/1"

    @property
    def _config(self) -> tuple[str, str]:
        server = self.server
        return str(getattr(server, "db_path", "frostline.db")), str(
            getattr(server, "actor", "operator")
        )

    @property
    def _form_token(self) -> str:
        return str(getattr(self.server, "form_token", ""))

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Keep the operator terminal quiet; the audit log is the record."""

    def _send(self, body: str, *, status: int = 200) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def _form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise ValidationError("that upload is too large for the operator screen")
        body = self.rfile.read(length) if length else b""
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("multipart/form-data"):
            return _parse_multipart(body, content_type)
        try:
            parsed = parse_qs(_decode_strict(body), keep_blank_values=True, errors="strict")
        except UnicodeDecodeError as exc:
            raise ValidationError(
                "that form contained bytes that are not valid UTF-8 text; "
                "nothing was saved -- retype the value and try again"
            ) from exc
        return {key: values[0] if values else "" for key, values in parsed.items()}

    def _extra_page(
        self, conn: sqlite3.Connection, path: str, query: dict[str, str]
    ) -> tuple[str, str] | None:
        """Setup, billing, orders import, and temperature proof pages."""
        if path == "/setup":
            return "Set up your cold store", webui_setup.setup_page(conn)
        if path == "/billing":
            return "Billing", webui_billing.billing_page(conn)
        if path == "/orders/import":
            return "Import orders", webui_orders_import.orders_import_page()
        if path == "/temperature-proof":
            return "Temperature proof", webui_temp_proof.temp_proof_page(conn, query)
        if path == "/payments":
            return "Payments", webui_payments.payments_page(conn)
        return None

    def _extra_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> tuple[str, str] | None:
        """Setup, billing, and orders-import form posts."""
        if path == "/setup":
            body = webui_setup.handle_setup_post(conn, form, actor=actor)
            return "Set up your cold store", body
        if path in ("/billing/rate-card", "/billing/preview"):
            return self._billing_action(conn, path, form, actor)
        if path in ("/billing/generate", "/billing/issue", "/billing/void"):
            if path.endswith("/generate"):
                invoice = webui_billing.handle_generate(conn, form, actor)
            elif path.endswith("/void"):
                invoice = webui_billing.handle_void(conn, form, actor)
            else:
                invoice = webui_billing.handle_issue(conn, form, actor)
            return f"Invoice {invoice['number']}", webui_pages.invoice_page(invoice=invoice)
        if path == "/orders/import":
            body = webui_orders_import.handle_orders_import(conn, form, actor)
            return "Import orders", body
        return self._money_action(conn, path, form, actor)

    def _billing_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> tuple[str, str]:
        """Price-list and preview posts; a refusal keeps the typed form."""
        try:
            if path == "/billing/rate-card":
                return "Billing", webui_billing.handle_rate_card(conn, form, actor)
            return "Billing", webui_billing.handle_preview(conn, form)
        except FrostlineError as exc:
            error = f"{exc} Nothing was saved; correct the form and try again."
            if path.endswith("rate-card"):
                return "Billing", webui_billing.billing_page(conn, error=error, card_form=form)
            return "Billing", webui_billing.billing_page(conn, error=error, form=form)

    def _receive_action(self, conn: sqlite3.Connection, form: dict[str, str], actor: str) -> str:
        """Typed-delivery post; a refusal keeps the typed form."""
        try:
            message = _receive(conn, form, actor)
        except FrostlineError as exc:
            return webui_pages.receive_form(
                message=(
                    f"{exc} Nothing was received; correct the delivery "
                    "below and press Receive this delivery again."
                ),
                error=True,
                form=form,
            )
        return webui_pages.receive_form(message=message)

    def _order_create_action(
        self, conn: sqlite3.Connection, form: dict[str, str], actor: str
    ) -> tuple[str, str]:
        """Typed-order post; a refusal keeps the typed form."""
        try:
            order = orders.create_order(
                conn,
                customer_code=form.get("customer_code", ""),
                reference=form.get("reference", ""),
                carrier=form.get("carrier") or None,
                lines=[(form.get("sku", ""), _int_field(form, "qty"))],
                actor=actor,
            )
        except FrostlineError as exc:
            return "Orders", webui_pages.orders_page(
                orders=list_orders(conn, limit=50),
                message=(
                    f"{exc} Nothing was created; correct the order "
                    "below and press Create draft order again."
                ),
                error=True,
                form=form,
            )
        return f"Order {order['reference']}", _order_body(
            order,
            "Draft order created. Confirm it to reserve earliest-expiry stock.",
        )

    def _alert_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> tuple[str, int]:
        """Alert acknowledge/resolve post; a refusal keeps the note."""
        try:
            message = _excursion_action(conn, path, form, actor)
        except FrostlineError as exc:
            body = _dashboard_body(
                conn,
                f"{exc} The alert is unchanged below; your note is still in its box.",
                error=True,
                excursion_form=form,
            )
            return body, 400
        return _dashboard_body(conn, message), 200

    def _money_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> tuple[str, str] | None:
        """Cancel-order, payment, and backup form posts."""
        if path == "/order/cancel":
            return "Cancel order", webui_orders_cancel.handle_cancel(conn, form, actor)
        if path == "/payments/record":
            return "Payments", webui_payments.handle_payment(conn, form, actor)
        if path == "/backup/create":
            return "Payments", webui_payments.handle_backup(conn, form, actor)
        if path == "/backup/trial-restore":
            return "Payments", webui_payments.handle_trial_restore(conn, form, actor)
        return None

    def do_GET(self) -> None:
        webui_pages.set_form_token(self._form_token)
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        db_path, actor = self._config
        conn = db.connect(db_path)
        try:
            if parsed.path == "/":
                body = _dashboard_body(conn)
                self._send(webui_pages.page("Today in the cold store", body, actor=actor))
            elif parsed.path == "/receive":
                self._send(
                    webui_pages.page("Receive goods", webui_pages.receive_form(), actor=actor)
                )
            elif parsed.path == "/orders":
                body = webui_pages.orders_page(orders=list_orders(conn, limit=50))
                self._send(webui_pages.page("Orders", body, actor=actor))
            elif parsed.path == "/order":
                order = orders.get_order(conn, query.get("ref", ""))
                body = _order_body(order)
                self._send(webui_pages.page(f"Order {order['reference']}", body, actor=actor))
            elif parsed.path == "/import":
                body = webui_pages.import_page(entities=transfer.IMPORT_ENTITIES)
                self._send(webui_pages.page("Import a file", body, actor=actor))
            elif parsed.path == "/invoices":
                body = webui_pages.invoices_page(invoices=list_invoices(conn, limit=50))
                self._send(webui_pages.page("Invoices", body, actor=actor))
            elif parsed.path == "/invoice":
                invoice = get_invoice(conn, query.get("number", ""))
                body = webui_pages.invoice_page(invoice=invoice)
                self._send(webui_pages.page(f"Invoice {invoice['number']}", body, actor=actor))
            elif (extra := self._extra_page(conn, parsed.path, query)) is not None:
                title, body = extra
                self._send(webui_pages.page(title, body, actor=actor))
            else:
                self._send(
                    webui_pages.page(
                        "Not found",
                        webui_pages.banner("That page does not exist.", error=True),
                        actor=actor,
                    ),
                    status=404,
                )
        except FrostlineError as exc:
            self._send(
                webui_pages.page("Problem", webui_pages.banner(str(exc), error=True), actor=actor),
                status=400,
            )
        finally:
            conn.close()

    def _validated_form(self) -> dict[str, str]:
        """Parse the post and run the same-site guard before any action.

        A foreign Origin/Host or a missing/wrong form token raises
        here, so the refusal changes nothing.
        """
        webui_pages.set_form_token(self._form_token)
        form = self._form()
        webui_security.validate_post(dict(self.headers.items()), form, self._form_token)
        return form

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        db_path, actor = self._config
        conn = db.connect(db_path)
        try:
            form = self._validated_form()
            if parsed.path == "/receive":
                body = self._receive_action(conn, form, actor)
                self._send(webui_pages.page("Receive goods", body, actor=actor))
            elif parsed.path == "/orders":
                title, body = self._order_create_action(conn, form, actor)
                self._send(webui_pages.page(title, body, actor=actor))
            elif parsed.path == "/order/action":
                message = _order_action(conn, form, actor)
                order = orders.get_order(conn, form.get("reference", ""))
                body = _order_body(order, message)
                self._send(webui_pages.page(f"Order {order['reference']}", body, actor=actor))
            elif parsed.path == "/reading":
                try:
                    result = chambers_monitoring.record_reading(
                        conn,
                        sensor_code=form.get("sensor_code", ""),
                        temp_milli=parse_temp_milli(form.get("temp_c", ""), field="temperature"),
                        recorded_at=form.get("recorded_at") or None,
                        actor=actor,
                    )
                except FrostlineError as exc:
                    body = _dashboard_body(
                        conn,
                        f"{exc} Nothing was recorded; correct the reading "
                        "below and press Record reading again.",
                        error=True,
                        reading_form=form,
                    )
                    self._send(webui_pages.page("Today in the cold store", body, actor=actor))
                else:
                    message = _reading_message(result)
                    body = _dashboard_body(conn, message)
                    self._send(webui_pages.page("Today in the cold store", body, actor=actor))
            elif parsed.path in ("/excursion/ack", "/excursion/resolve"):
                body, status = self._alert_action(conn, parsed.path, form, actor)
                self._send(
                    webui_pages.page("Today in the cold store", body, actor=actor),
                    status=status,
                )
            elif parsed.path == "/import":
                summary = _import(conn, form, actor)
                body = webui_pages.import_page(entities=transfer.IMPORT_ENTITIES, summary=summary)
                self._send(webui_pages.page("Import a file", body, actor=actor))
            elif (extra := self._extra_action(conn, parsed.path, form, actor)) is not None:
                title, body = extra
                self._send(webui_pages.page(title, body, actor=actor))
            else:
                self._send(
                    webui_pages.page(
                        "Not found",
                        webui_pages.banner("That action does not exist.", error=True),
                        actor=actor,
                    ),
                    status=404,
                )
        except FrostlineError as exc:
            body = webui_pages.banner(
                f"{exc} Nothing was silently changed; correct the form and try again.",
                error=True,
            )
            self._send(webui_pages.page("Problem", body, actor=actor), status=400)
        finally:
            conn.close()


def make_server(db_path: str, *, port: int = 8765, actor: str = "operator") -> ThreadingHTTPServer:
    """Build the screen server bound to this machine only (127.0.0.1)."""
    # Touch the database once so a bad path fails before we announce a URL.
    conn = db.connect(db_path)
    conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.db_path = db_path  # type: ignore[attr-defined]
    server.actor = actor  # type: ignore[attr-defined]
    server.form_token = webui_security.new_form_token()  # type: ignore[attr-defined]
    return server


def serve(
    db_path: str,
    *,
    port: int = 8765,
    actor: str = "operator",
    announce: Any = None,
) -> int:
    """Serve the operator screen until interrupted (Ctrl-C)."""
    server = make_server(db_path, port=port, actor=actor)
    bound_port = int(server.server_address[1])
    host = "127.0.0.1"
    if announce is not None:
        announce(f"Frostline screen: open http://{host}:{bound_port}/ in your browser")
        announce("Press Ctrl-C to stop. The screen is reachable from this machine only.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if announce is not None:
            announce("Frostline screen stopped.")
    finally:
        server.server_close()
    return 0
