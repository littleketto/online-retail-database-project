# Owner: Emirhan Ulu (ulue23)
"""Payments module: raw SQL queries and Flask routes for the payments table."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import errors

from db import execute_query, fetch_all, fetch_one
from routes.auth import login_required

payments_bp = Blueprint("payments", __name__, url_prefix="/payments")

CURRENCIES = ("GBP", "EUR", "USD")
PAYMENT_STATUSES = ("Pending", "Completed", "Failed", "Refunded")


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

LIST_CUSTOMER_OPTIONS_SQL = (
    "SELECT customer_id, first_name, last_name, email, country "
    "FROM customers "
    "ORDER BY last_name ASC, first_name ASC "
    "LIMIT 500"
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


def list_customer_options() -> list:
    """Return customers for the payment form dropdown."""
    return fetch_all(LIST_CUSTOMER_OPTIONS_SQL)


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

    customer_id = _parse_positive_int(form.get("customer_id"), default=0)
    if customer_id <= 0:
        form_errors["customer_id"] = "Please select a valid customer."
    data["customer_id"] = customer_id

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
    customers = list_customer_options()

    if request.method == "POST":
        data, form_errors = validate_payment_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_PAYMENT_SQL, data, returning=True)
                flash(
                    f"Payment #{created['payment_id']} ({data['transaction_ref']}) recorded.",
                    "success",
                )
                return redirect(url_for("payments.list_payments"))
            except errors.UniqueViolation:
                form_errors["transaction_ref"] = "Another payment already uses this transaction reference."
            except errors.ForeignKeyViolation:
                form_errors["order_id"] = "Selected order or customer no longer exists."
        return render_template(
            "payments/form.html",
            payment=request.form,
            orders=orders,
            customers=customers,
            currencies=CURRENCIES,
            statuses=PAYMENT_STATUSES,
            errors=form_errors,
        ), 400

    return render_template(
        "payments/form.html",
        payment={},
        orders=orders,
        customers=customers,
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
    customers = list_customer_options()

    if request.method == "POST":
        data, form_errors = validate_payment_form(request.form, exclude_id=payment_id)
        if not form_errors:
            data["payment_id"] = payment_id
            try:
                execute_query(UPDATE_PAYMENT_SQL, data)
                flash(
                    f"Payment #{payment_id} ({data['transaction_ref']}) updated to {data['payment_status']}.",
                    "success",
                )
                return redirect(url_for("payments.list_payments"))
            except errors.UniqueViolation:
                form_errors["transaction_ref"] = "Another payment already uses this transaction reference."
            except errors.ForeignKeyViolation:
                form_errors["order_id"] = "Selected order or customer no longer exists."
        return render_template(
            "payments/form.html",
            payment_id=payment_id,
            payment=request.form,
            orders=orders,
            customers=customers,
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
        customers=customers,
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
