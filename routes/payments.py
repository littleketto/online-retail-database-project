# Owner: Emirhan Ulu (ulue23)
"""Payments module: raw SQL queries and Flask routes for the payments table."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import errors

from audit import write_audit_log
from db import execute_query, fetch_all, fetch_one, transaction
from routes.auth import login_required

payments_bp = Blueprint("payments", __name__, url_prefix="/payments")

CURRENCIES = ("GBP", "EUR", "USD")
PAYMENT_STATUSES = ("Pending", "Completed", "Failed", "Refunded")
# Statuses that use up the order's debt; Failed and Refunded payments leave it open.
ACTIVE_PAYMENT_STATUSES = ("Pending", "Completed")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

PAYMENT_FILTER = (
    "(%(status)s = '' OR p.payment_status = %(status)s) "
    "AND (%(currency)s = '' OR p.currency = %(currency)s) "
    "AND (%(search)s = '' "
    "OR p.transaction_ref ILIKE %(pattern)s "
    "OR o.invoice_no ILIKE %(pattern)s "
    "OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s "
    "OR c.email ILIKE %(pattern)s "
    "OR COALESCE(p.notes, '') ILIKE %(pattern)s)"
)

COUNT_PAYMENTS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM payments p "
    "JOIN orders o ON o.order_id = p.order_id "
    "JOIN customers c ON c.customer_id = p.customer_id "
    "WHERE " + PAYMENT_FILTER
)

LIST_PAYMENTS_SQL = (
    "SELECT p.payment_id, p.order_id, p.customer_id, p.transaction_ref, "
    "p.payment_date, p.amount, p.currency, p.payment_status, p.notes, "
    "o.invoice_no, o.order_status, o.total_amount AS order_total, "
    "c.first_name, c.last_name, c.email, c.country "
    "FROM payments p "
    "JOIN orders o ON o.order_id = p.order_id "
    "JOIN customers c ON c.customer_id = p.customer_id "
    "WHERE " + PAYMENT_FILTER + " "
    "ORDER BY p.payment_date DESC, p.payment_id DESC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

PAYMENT_STATUS_SUMMARY_SQL = (
    "SELECT payment_status, COUNT(*) AS total_count, "
    "COALESCE(SUM(amount), 0) AS total_amount "
    "FROM payments "
    "GROUP BY payment_status"
)

GET_PAYMENT_SQL = (
    "SELECT p.payment_id, p.order_id, p.customer_id, p.transaction_ref, "
    "p.payment_date, p.amount, p.currency, p.payment_status, p.notes, "
    "o.invoice_no, o.order_status, o.total_amount AS order_total, "
    "c.first_name, c.last_name, c.email, c.country "
    "FROM payments p "
    "JOIN orders o ON o.order_id = p.order_id "
    "JOIN customers c ON c.customer_id = p.customer_id "
    "WHERE p.payment_id = %s"
)

TRANSACTION_REF_TAKEN_SQL = (
    "SELECT 1 AS taken FROM payments "
    "WHERE LOWER(transaction_ref) = LOWER(%s) AND (%s IS NULL OR payment_id <> %s)"
)

LIST_ORDER_OPTIONS_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_status, o.total_amount, "
    "o.customer_id, c.first_name, c.last_name "
    "FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "ORDER BY o.order_date DESC, o.order_id DESC "
    "LIMIT 500"
)

# Saving a payment locks the order first and then the payment, like cancelling an order does.
LOCK_ORDER_SQL = (
    "SELECT order_id, customer_id, invoice_no, order_status, total_amount "
    "FROM orders WHERE order_id = %s FOR UPDATE"
)

LOCK_PAYMENT_SQL = "SELECT payment_id, order_id FROM payments WHERE payment_id = %s FOR UPDATE"

# The payment being edited is left out, because its new amount replaces the old one.
ACTIVE_PAYMENT_TOTAL_SQL = (
    "SELECT COALESCE(SUM(amount), 0) AS total FROM payments "
    "WHERE order_id = %(order_id)s AND payment_status IN ('Pending', 'Completed') "
    "AND (%(payment_id)s IS NULL OR payment_id <> %(payment_id)s)"
)

INSERT_PAYMENT_SQL = (
    "INSERT INTO payments "
    "(order_id, customer_id, transaction_ref, payment_date, amount, currency, payment_status, notes) "
    "VALUES (%(order_id)s, %(customer_id)s, %(transaction_ref)s, "
    "COALESCE(%(payment_date)s, CURRENT_TIMESTAMP), "
    "%(amount)s, %(currency)s, %(payment_status)s, %(notes)s) "
    "RETURNING payment_id"
)

UPDATE_PAYMENT_SQL = (
    "UPDATE payments SET "
    "order_id = %(order_id)s, customer_id = %(customer_id)s, "
    "transaction_ref = %(transaction_ref)s, "
    "payment_date = COALESCE(%(payment_date)s, payment_date), "
    "amount = %(amount)s, currency = %(currency)s, "
    "payment_status = %(payment_status)s, notes = %(notes)s "
    "WHERE payment_id = %(payment_id)s"
)

DELETE_PAYMENT_SQL = "DELETE FROM payments WHERE payment_id = %s"


def _filter_params(search: str = "", status: str = "", currency: str = "") -> dict:
    """Build parameters for PAYMENT_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "status": status if status in PAYMENT_STATUSES else "",
        "currency": currency if currency in CURRENCIES else "",
    }


def count_payments(search: str = "", status: str = "", currency: str = "") -> int:
    """Return how many payments match the given filters."""
    return fetch_one(COUNT_PAYMENTS_SQL, _filter_params(search, status, currency))["total"]


def list_payments_page(
    search: str = "",
    status: str = "",
    currency: str = "",
    limit: int = 20,
    offset: int = 0,
) -> list:
    """Return a page of payments joined with order and customer details."""
    params = _filter_params(search, status, currency)
    params.update({"limit": limit, "offset": offset})
    return fetch_all(LIST_PAYMENTS_SQL, params)


def payment_status_summary() -> dict:
    """Return a mapping of payment_status -> {count, total_amount}."""
    rows = fetch_all(PAYMENT_STATUS_SUMMARY_SQL)
    summary = {
        st: {"count": 0, "total_amount": 0}
        for st in PAYMENT_STATUSES
    }
    for row in rows:
        st = row["payment_status"]
        summary[st] = {
            "count": row["total_count"],
            "total_amount": row["total_amount"],
        }
    return summary


def get_payment(payment_id: int):
    """Return a single payment with order and customer details, or None."""
    return fetch_one(GET_PAYMENT_SQL, (payment_id,))


def is_transaction_ref_taken(transaction_ref: str, exclude_id: int = None) -> bool:
    """Check whether another payment already uses this transaction reference."""
    return fetch_one(
        TRANSACTION_REF_TAKEN_SQL,
        (transaction_ref, exclude_id, exclude_id),
    ) is not None


def list_order_options() -> list:
    """Return orders for the payment form dropdown."""
    return fetch_all(LIST_ORDER_OPTIONS_SQL)


class PaymentRuleError(Exception):
    """Raised inside a transaction when a payment does not fit its order."""

    def __init__(self, field: str, message: str):
        self.field = field
        super().__init__(message)


def _check_payment_fits_order(cur, data: dict, order: dict, current: dict = None) -> None:
    """Raise PaymentRuleError unless the payment is allowed on the locked order.

    current is the locked payment being edited, or None for a new payment.
    """
    if data["customer_id"] and data["customer_id"] != str(order["customer_id"]):
        raise PaymentRuleError(
            "order_id", "The payment's customer must be the customer of the selected order."
        )

    active = data["payment_status"] in ACTIVE_PAYMENT_STATUSES
    if order["order_status"] == "Cancelled":
        if current is None or current["order_id"] != order["order_id"]:
            raise PaymentRuleError(
                "order_id",
                f"Order {order['invoice_no']} is cancelled; payments cannot be added to it.",
            )
        if active:
            raise PaymentRuleError(
                "payment_status",
                f"Order {order['invoice_no']} is cancelled; its payments can only be Failed or Refunded.",
            )

    if active:
        cur.execute(
            ACTIVE_PAYMENT_TOTAL_SQL,
            {
                "order_id": order["order_id"],
                "payment_id": current["payment_id"] if current else None,
            },
        )
        remaining = max(order["total_amount"] - cur.fetchone()["total"], Decimal("0.00"))
        if data["amount"] > remaining:
            raise PaymentRuleError(
                "amount",
                f"The amount exceeds the remaining balance of order {order['invoice_no']} "
                f"({remaining:,.2f}).",
            )


def save_payment(data: dict, payment_id: int = None) -> int:
    """Insert the payment, or update payment_id, for the customer of its order; return its ID.

    The order stays locked until the commit, so concurrent payments cannot exceed its total
    together and the order cannot be cancelled in between.
    """
    with transaction() as cur:
        cur.execute(LOCK_ORDER_SQL, (data["order_id"],))
        order = cur.fetchone()
        if order is None:
            raise PaymentRuleError("order_id", "Selected order no longer exists.")

        current = None
        if payment_id is not None:
            cur.execute(LOCK_PAYMENT_SQL, (payment_id,))
            current = cur.fetchone()
            if current is None:
                abort(404)

        _check_payment_fits_order(cur, data, order, current)

        params = {**data, "customer_id": order["customer_id"], "payment_id": payment_id}
        if current is None:
            operation = "INSERT"
            cur.execute(INSERT_PAYMENT_SQL, params)
            payment_id = cur.fetchone()["payment_id"]
        else:
            operation = "UPDATE"
            cur.execute(UPDATE_PAYMENT_SQL, params)
        write_audit_log(
            cur,
            "payments",
            operation,
            record_id=payment_id,
            details=f"{operation} on payments (1 row(s))",
        )
    return payment_id


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

def _parse_iso_datetime(raw: str):
    """Parse an ISO datetime string (YYYY-MM-DDTHH:MM), returning None if empty."""
    raw = (raw or "").strip()
    if not raw:
        return None
    return datetime.fromisoformat(raw)


def validate_payment_form(form, exclude_id: int = None):
    """Clean and validate submitted payment fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    order_id = _parse_positive_int(form.get("order_id"), default=0)
    if order_id <= 0:
        form_errors["order_id"] = "Please select a valid order."
    data["order_id"] = order_id

    # Optional: save_payment takes the customer from the order and rejects a different one.
    data["customer_id"] = (form.get("customer_id") or "").strip()

    transaction_ref = (form.get("transaction_ref") or "").strip().upper()
    if not transaction_ref:
        form_errors["transaction_ref"] = "Transaction reference is required."
    elif len(transaction_ref) > 60:
        form_errors["transaction_ref"] = "Transaction reference must be at most 60 characters."
    elif is_transaction_ref_taken(transaction_ref, exclude_id=exclude_id):
        form_errors["transaction_ref"] = "Another payment already uses this transaction reference."
    data["transaction_ref"] = transaction_ref

    raw_amount = (form.get("amount") or "").strip()
    try:
        amount = Decimal(raw_amount)
        if amount < 0:
            form_errors["amount"] = "Payment amount cannot be negative."
        else:
            amount = amount.quantize(Decimal("0.01"))
        data["amount"] = amount
    except (InvalidOperation, ValueError):
        form_errors["amount"] = "Enter a valid non-negative payment amount."
        data["amount"] = raw_amount

    currency = (form.get("currency") or "GBP").strip().upper()
    if currency not in CURRENCIES:
        form_errors["currency"] = "Please select a valid currency."
    data["currency"] = currency

    payment_status = (form.get("payment_status") or "Completed").strip()
    if payment_status not in PAYMENT_STATUSES:
        form_errors["payment_status"] = "Please select a valid payment status."
    data["payment_status"] = payment_status

    payment_date = None
    try:
        payment_date = _parse_iso_datetime(form.get("payment_date"))
    except ValueError:
        form_errors["payment_date"] = "Enter a valid payment date and time."
    data["payment_date"] = payment_date

    notes = (form.get("notes") or "").strip()
    data["notes"] = notes or None

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

PER_PAGE = 20


def _parse_positive_int(value: str, default: int = 1) -> int:
    """Parse a positive integer query parameter, falling back to default."""
    try:
        parsed = int((value or "").strip())
    except ValueError:
        return default
    return parsed if parsed > 0 else default


@payments_bp.route("/")
def list_payments():
    """Display paginated payments with status summary, status tabs, currency filter, and search."""
    search = (request.args.get("q") or "").strip()
    status = (request.args.get("status") or "").strip()
    if status not in PAYMENT_STATUSES:
        status = ""
    currency = (request.args.get("currency") or "").strip().upper()
    if currency not in CURRENCIES:
        currency = ""
    page = _parse_positive_int(request.args.get("page"), default=1)

    total = count_payments(search=search, status=status, currency=currency)
    total_pages = max(ceil(total / PER_PAGE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * PER_PAGE

    payments = list_payments_page(
        search=search,
        status=status,
        currency=currency,
        limit=PER_PAGE,
        offset=offset,
    )
    status_summary = payment_status_summary()

    return render_template(
        "payments/list.html",
        payments=payments,
        currencies=CURRENCIES,
        statuses=PAYMENT_STATUSES,
        status_summary=status_summary,
        search=search,
        status=status,
        currency=currency,
        page=page,
        total=total,
        total_pages=total_pages,
        export_table="payments",
    )


@payments_bp.route("/new", methods=["GET", "POST"])
@login_required
def create_payment():
    """Render and handle the new payment creation form."""
    orders = list_order_options()

    if request.method == "POST":
        data, form_errors = validate_payment_form(request.form)
        if not form_errors:
            try:
                payment_id = save_payment(data)
                flash(
                    f"Payment #{payment_id} ({data['transaction_ref']}) recorded.",
                    "success",
                )
                return redirect(url_for("payments.list_payments"))
            except PaymentRuleError as exc:
                form_errors[exc.field] = str(exc)
            except errors.UniqueViolation:
                form_errors["transaction_ref"] = "Another payment already uses this transaction reference."
        return render_template(
            "payments/form.html",
            payment=request.form,
            orders=orders,
            currencies=CURRENCIES,
            statuses=PAYMENT_STATUSES,
            errors=form_errors,
        ), 400

    return render_template(
        "payments/form.html",
        payment={},
        orders=orders,
        currencies=CURRENCIES,
        statuses=PAYMENT_STATUSES,
        errors={},
    )


@payments_bp.route("/<int:payment_id>/edit", methods=["GET", "POST"])
@login_required
def edit_payment(payment_id: int):
    """Update payment details, amount, currency, and status."""
    existing = get_payment(payment_id)
    if existing is None:
        abort(404)

    orders = list_order_options()

    if request.method == "POST":
        data, form_errors = validate_payment_form(request.form, exclude_id=payment_id)
        if not form_errors:
            try:
                save_payment(data, payment_id)
                flash(
                    f"Payment #{payment_id} ({data['transaction_ref']}) updated to {data['payment_status']}.",
                    "success",
                )
                return redirect(url_for("payments.list_payments"))
            except PaymentRuleError as exc:
                form_errors[exc.field] = str(exc)
            except errors.UniqueViolation:
                form_errors["transaction_ref"] = "Another payment already uses this transaction reference."
        return render_template(
            "payments/form.html",
            payment_id=payment_id,
            payment=request.form,
            orders=orders,
            currencies=CURRENCIES,
            statuses=PAYMENT_STATUSES,
            errors=form_errors,
        ), 400

    payment_data = dict(existing)
    if payment_data.get("payment_date"):
        payment_data["payment_date"] = payment_data["payment_date"].strftime("%Y-%m-%dT%H:%M")

    return render_template(
        "payments/form.html",
        payment_id=payment_id,
        payment=payment_data,
        orders=orders,
        currencies=CURRENCIES,
        statuses=PAYMENT_STATUSES,
        errors={},
    )


@payments_bp.route("/<int:payment_id>/delete", methods=["POST"])
@login_required
def delete_payment(payment_id: int):
    """Delete a payment record."""
    existing = get_payment(payment_id)
    if existing is None:
        flash(f"Payment #{payment_id} does not exist.", "warning")
        return redirect(url_for("payments.list_payments"))

    try:
        execute_query(DELETE_PAYMENT_SQL, (payment_id,))
    except errors.ForeignKeyViolation:
        flash(
            f"Payment #{payment_id} ({existing['transaction_ref']}) is still referenced and cannot be deleted.",
            "danger",
        )
    else:
        flash(
            f"Payment #{payment_id} ({existing['transaction_ref']}) was deleted.",
            "success",
        )
    return redirect(url_for("payments.list_payments"))
