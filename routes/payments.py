# Owner: Emirhan Ulu (ulue23)
"""Payments module: raw SQL queries and Flask routes for the payments table."""
from math import ceil

from flask import Blueprint, render_template, request

from db import execute_query, fetch_all, fetch_one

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
