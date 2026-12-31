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
The paths the screen serves are listed in the handler's route
tables, one method per page or action; the GET page methods live
in :mod:`frostline.webui_route_pages`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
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
)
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
from frostline.webui_route_pages import GetPages
from frostline.webui_route_pages import RouteResult as _RouteResult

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


# Every entry in the route tables below has one of these shapes, so
# do_GET and do_POST only look the path up and render the result.
_GetRoute = Callable[["_Handler", sqlite3.Connection, dict[str, str]], _RouteResult]
_PostRoute = Callable[["_Handler", sqlite3.Connection, str, dict[str, str], str], _RouteResult]


class _Handler(GetPages, BaseHTTPRequestHandler):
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

    # -- POST actions, one method per entry in _POST_ROUTES below. --

    def _setup_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        body = webui_setup.handle_setup_post(conn, form, actor=actor)
        return _RouteResult("Set up your cold store", body)

    def _invoice_result(self, invoice: Record) -> _RouteResult:
        body = webui_pages.invoice_page(invoice=invoice)
        return _RouteResult(f"Invoice {invoice['number']}", body)

    def _billing_generate_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        return self._invoice_result(webui_billing.handle_generate(conn, form, actor))

    def _billing_issue_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        return self._invoice_result(webui_billing.handle_issue(conn, form, actor))

    def _billing_void_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        return self._invoice_result(webui_billing.handle_void(conn, form, actor))

    def _orders_import_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        body = webui_orders_import.handle_orders_import(conn, form, actor)
        return _RouteResult("Import orders", body)

    def _billing_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        """Price-list and preview posts; a refusal keeps the typed form."""
        try:
            if path == "/billing/rate-card":
                return _RouteResult("Billing", webui_billing.handle_rate_card(conn, form, actor))
            return _RouteResult("Billing", webui_billing.handle_preview(conn, form))
        except FrostlineError as exc:
            error = f"{exc} Nothing was saved; correct the form and try again."
            if path.endswith("rate-card"):
                body = webui_billing.billing_page(conn, error=error, card_form=form)
                return _RouteResult("Billing", body)
            body = webui_billing.billing_page(conn, error=error, form=form)
            return _RouteResult("Billing", body)

    def _receive_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        """Typed-delivery post; a refusal keeps the typed form."""
        try:
            message = _receive(conn, form, actor)
        except FrostlineError as exc:
            body = webui_pages.receive_form(
                message=(
                    f"{exc} Nothing was received; correct the delivery "
                    "below and press Receive this delivery again."
                ),
                error=True,
                form=form,
            )
            return _RouteResult("Receive goods", body)
        return _RouteResult("Receive goods", webui_pages.receive_form(message=message))

    def _order_create_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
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
            body = webui_pages.orders_page(
                orders=list_orders(conn, limit=50),
                message=(
                    f"{exc} Nothing was created; correct the order "
                    "below and press Create draft order again."
                ),
                error=True,
                form=form,
            )
            return _RouteResult("Orders", body)
        body = _order_body(
            order,
            "Draft order created. Confirm it to reserve earliest-expiry stock.",
        )
        return _RouteResult(f"Order {order['reference']}", body)

    def _alert_action(
        self, conn: sqlite3.Connection, path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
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
            return _RouteResult("Today in the cold store", body, status=400)
        return _RouteResult("Today in the cold store", _dashboard_body(conn, message))

    def _order_step_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        message = _order_action(conn, form, actor)
        order = orders.get_order(conn, form.get("reference", ""))
        return _RouteResult(f"Order {order['reference']}", _order_body(order, message))

    def _reading_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        """Temperature-reading post; a refusal keeps the typed form."""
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
            return _RouteResult("Today in the cold store", body)
        body = _dashboard_body(conn, _reading_message(result))
        return _RouteResult("Today in the cold store", body)

    def _import_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        summary = _import(conn, form, actor)
        body = webui_pages.import_page(entities=transfer.IMPORT_ENTITIES, summary=summary)
        return _RouteResult("Import a file", body)

    def _cancel_order_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        body = webui_orders_cancel.handle_cancel(conn, form, actor)
        return _RouteResult("Cancel order", body)

    def _payment_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        return _RouteResult("Payments", webui_payments.handle_payment(conn, form, actor))

    def _backup_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        return _RouteResult("Payments", webui_payments.handle_backup(conn, form, actor))

    def _trial_restore_action(
        self, conn: sqlite3.Connection, _path: str, form: dict[str, str], actor: str
    ) -> _RouteResult:
        body = webui_payments.handle_trial_restore(conn, form, actor)
        return _RouteResult("Payments", body)

    # The route tables: a path not listed here is the 404 below, and
    # adding a page or action means adding one method and one line.
    _GET_ROUTES: ClassVar[dict[str, _GetRoute]] = {
        "/": GetPages._dashboard_page,
        "/receive": GetPages._receive_page,
        "/orders": GetPages._orders_page,
        "/order": GetPages._order_page,
        "/import": GetPages._import_page,
        "/invoices": GetPages._invoices_page,
        "/invoice": GetPages._invoice_page,
        "/setup": GetPages._setup_page,
        "/billing": GetPages._billing_page,
        "/orders/import": GetPages._orders_import_page,
        "/temperature-proof": GetPages._temperature_proof_page,
        "/payments": GetPages._payments_page,
    }

    _POST_ROUTES: ClassVar[dict[str, _PostRoute]] = {
        "/receive": _receive_action,
        "/orders": _order_create_action,
        "/order/action": _order_step_action,
        "/reading": _reading_action,
        "/excursion/ack": _alert_action,
        "/excursion/resolve": _alert_action,
        "/import": _import_action,
        "/setup": _setup_action,
        "/billing/rate-card": _billing_action,
        "/billing/preview": _billing_action,
        "/billing/generate": _billing_generate_action,
        "/billing/issue": _billing_issue_action,
        "/billing/void": _billing_void_action,
        "/orders/import": _orders_import_action,
        "/order/cancel": _cancel_order_action,
        "/payments/record": _payment_action,
        "/backup/create": _backup_action,
        "/backup/trial-restore": _trial_restore_action,
    }

    def do_GET(self) -> None:
        webui_pages.set_form_token(self._form_token)
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        db_path, actor = self._config
        conn = db.connect(db_path)
        try:
            route = self._GET_ROUTES.get(parsed.path)
            if route is None:
                result = _RouteResult(
                    "Not found",
                    webui_pages.banner("That page does not exist.", error=True),
                    status=404,
                )
            else:
                result = route(self, conn, query)
            self._send(
                webui_pages.page(result.title, result.body, actor=actor),
                status=result.status,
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
            # The same-site guard runs before the route lookup, so a
            # refused post changes nothing, known path or not.
            form = self._validated_form()
            route = self._POST_ROUTES.get(parsed.path)
            if route is None:
                result = _RouteResult(
                    "Not found",
                    webui_pages.banner("That action does not exist.", error=True),
                    status=404,
                )
            else:
                result = route(self, conn, parsed.path, form, actor)
            self._send(
                webui_pages.page(result.title, result.body, actor=actor),
                status=result.status,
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
