# Owner: Ozan Şahingöz (Ozian12125, sahingoz23)
# Contributors: Emirhan Ulu (ulue23), Özkan Öztürk (ozturkom22)
"""Orders module: raw SQL queries and Flask routes for the orders table."""
from datetime import datetime
from decimal import Decimal
from math import ceil
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import DataError, errors

from db import execute_query, fetch_all, fetch_one, transaction
from routes.order_items import INCREMENT_PRODUCT_STOCK_SQL, LOCK_ORDER_SQL
from validation import INTEGER_MAX, INVALID_VALUE_MESSAGE, parse_id

orders_bp = Blueprint("orders", __name__, url_prefix="/orders")

ORDERS_PER_PAGE = 20

# Values allowed by the CHECK constraints in sql/schema.sql
ORDER_STATUSES = ("Pending", "Processing", "Shipped", "Delivered", "Cancelled")
PAYMENT_METHODS = ("Credit Card", "Bank Transfer", "PayPal")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# Optional status filter plus free-text search on invoice number, customer ID,
# customer name or email; empty values disable a filter
ORDER_FILTER = (
    "(%(status)s = '' OR o.order_status = %(status)s) "
    "AND (%(search)s = '' "
    "OR o.invoice_no ILIKE %(pattern)s "
    "OR CAST(o.customer_id AS TEXT) = %(search)s "
    "OR CONCAT(c.first_name, ' ', c.last_name) ILIKE %(pattern)s "
    "OR c.email ILIKE %(pattern)s)"
)

COUNT_ORDERS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE " + ORDER_FILTER
)

# Select the 20-row page first, then aggregate order_items only for those rows via LATERAL (C1).
LIST_ORDERS_SQL = (
    "SELECT page.order_id, page.invoice_no, page.order_date, page.order_status, "
    "page.payment_method, page.total_amount, "
    "page.customer_id, page.first_name, page.last_name, page.country, "
    "COALESCE(items.item_count, 0) AS item_count, "
    "COALESCE(items.unit_count, 0) AS unit_count "
    "FROM ( "
    "    SELECT o.order_id, o.invoice_no, o.order_date, o.order_status, o.payment_method, o.total_amount, "
    "           c.customer_id, c.first_name, c.last_name, c.country "
    "    FROM orders o "
    "    JOIN customers c ON c.customer_id = o.customer_id "
    "    WHERE " + ORDER_FILTER + " "
    "    ORDER BY o.order_date DESC, o.order_id DESC "
    "    LIMIT %(limit)s OFFSET %(offset)s "
    ") AS page "
    "LEFT JOIN LATERAL ( "
    "    SELECT COUNT(oi.item_id) AS item_count, COALESCE(SUM(oi.quantity), 0) AS unit_count "
    "    FROM order_items oi "
    "    WHERE oi.order_id = page.order_id "
    ") AS items ON TRUE "
    "ORDER BY page.order_date DESC, page.order_id DESC"
)

STATUS_SUMMARY_SQL = (
    "SELECT order_status, COUNT(*) AS order_count, COALESCE(SUM(total_amount), 0) AS revenue "
    "FROM orders GROUP BY order_status"
)

GET_ORDER_SQL = (
    "SELECT o.order_id, o.customer_id, o.invoice_no, o.order_date, o.order_status, o.payment_method, "
    "o.shipping_address, o.total_amount, "
    "c.first_name, c.last_name, c.email, c.phone, c.city, c.country "
    "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE o.order_id = %s"
)

ORDER_ITEMS_SQL = (
    "SELECT oi.item_id, oi.quantity, oi.unit_price, oi.discount_rate, oi.line_total, oi.item_notes, "
    "p.product_id, p.stock_code, p.product_name "
    "FROM order_items oi JOIN products p ON p.product_id = oi.product_id "
    "WHERE oi.order_id = %s "
    "ORDER BY oi.item_id"
)

ORDER_SHIPMENTS_SQL = (
    "SELECT shipment_id, carrier_name, tracking_number, shipping_date, "
    "estimated_delivery, shipping_cost, shipment_status "
    "FROM shipments WHERE order_id = %s ORDER BY shipping_date DESC, shipment_id DESC"
)

CUSTOMER_OPTIONS_SQL = (
    "SELECT customer_id, first_name, last_name, city, country "
    "FROM customers ORDER BY last_name, first_name, customer_id LIMIT 200"
)

GET_SINGLE_CUSTOMER_OPTION_SQL = (
    "SELECT customer_id, first_name, last_name, city, country "
    "FROM customers WHERE customer_id = %s"
)

CUSTOMER_EXISTS_SQL = "SELECT customer_id FROM customers WHERE customer_id = %s"

INVOICE_TAKEN_SQL = "SELECT 1 AS taken FROM orders WHERE invoice_no = %s"
INVOICE_TAKEN_OTHER_SQL = "SELECT 1 AS taken FROM orders WHERE invoice_no = %s AND order_id <> %s"

UPDATE_ORDER_SQL = (
    "UPDATE orders SET "
    "customer_id = %(customer_id)s, "
    "invoice_no = %(invoice_no)s, "
    "order_date = %(order_date)s, "
    "payment_method = %(payment_method)s, "
    "shipping_address = %(shipping_address)s "
    "WHERE order_id = %(order_id)s"
)

INSERT_ORDER_SQL = (
    "INSERT INTO orders "
    "(customer_id, invoice_no, order_date, order_status, payment_method, shipping_address, total_amount) "
    "VALUES (%(customer_id)s, %(invoice_no)s, %(order_date)s, %(order_status)s, %(payment_method)s, "
    "%(shipping_address)s, %(total_amount)s) "
    "RETURNING order_id"
)

UPDATE_ORDER_STATUS_SQL = "UPDATE orders SET order_status = %s WHERE order_id = %s"

ACTIVE_SHIPMENT_COUNT_SQL = (
    "SELECT COUNT(*) AS total FROM shipments "
    "WHERE order_id = %s AND shipment_status IN ('In Transit', 'Delivered')"
)

DELETE_ORDER_SQL = "DELETE FROM orders WHERE order_id = %s"

# One row per product; the fixed product order keeps concurrent restores from deadlocking.
ORDER_STOCK_TO_RESTORE_SQL = (
    "SELECT product_id, SUM(quantity) AS quantity FROM order_items "
    "WHERE order_id = %s GROUP BY product_id ORDER BY product_id"
)

# Money already received is refunded; a payment that never completed can only fail.
CLOSE_ORDER_PAYMENTS_SQL = (
    "UPDATE payments SET payment_status = "
    "CASE payment_status WHEN 'Completed' THEN 'Refunded' ELSE 'Failed' END "
    "WHERE order_id = %s AND payment_status IN ('Completed', 'Pending') "
    "RETURNING payment_id, payment_status"
)

NON_DELETABLE_STATUSES =("Shipped", "Delivered")

# Restoring stock is the only step of cancelling or deleting an order that can overflow a column.
STOCK_OVERFLOW_MESSAGE = (
    "Nothing was changed: returning the items would raise a product's stock "
    f"above {INTEGER_MAX:,}."
)


def _filter_params(search: str, status: str) -> dict:
    """Build parameters for ORDER_FILTER, escaping LIKE wildcards typed by the user."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "status": status if status in ORDER_STATUSES else "",
    }


def count_orders(search: str = "", status: str = "") -> int:
    """Return how many orders match the search text and status filter."""
    return fetch_one(COUNT_ORDERS_SQL, _filter_params(search, status))["total"]


def search_orders(search: str = "", status: str = "", page: int = 1,
                  per_page: int = ORDERS_PER_PAGE) -> list:
    """Return one page of orders (newest first) joined with customers and item totals."""
    params = _filter_params(search, status)
    params["limit"] = per_page
    params["offset"] = (max(page, 1) - 1) * per_page
    return fetch_all(LIST_ORDERS_SQL, params)


def status_summary() -> dict:
    """Return {status: {"order_count": n, "revenue": amount}} for every order status."""
    summary = {status: {"order_count": 0, "revenue": 0} for status in ORDER_STATUSES}
    for row in fetch_all(STATUS_SUMMARY_SQL):
        summary[row["order_status"]] = {"order_count": row["order_count"], "revenue": row["revenue"]}
    return summary


def get_order(order_id: int):
    """Return one order with its customer's details, or None if it does not exist."""
    return fetch_one(GET_ORDER_SQL, (order_id,))


def get_order_items(order_id: int) -> list:
    """Return the order's line items with product details."""
    return fetch_all(ORDER_ITEMS_SQL, (order_id,))


# The helpers below run in the caller's transaction, after _lock_order has locked the order.
# Line item changes, new shipments and saved payments wait for that lock.

def _lock_order(cur, order_id: int):
    """Lock the order row until the transaction ends and return it, or None."""
    cur.execute(LOCK_ORDER_SQL, (order_id,))
    return cur.fetchone()


def _is_shipped(cur, order: dict) -> bool:
    """Return whether the locked order has left the warehouse, so its stock must not return."""
    if order["order_status"] in NON_DELETABLE_STATUSES:
        return True
    cur.execute(ACTIVE_SHIPMENT_COUNT_SQL, (order["order_id"],))
    return cur.fetchone()["total"] > 0


def _restore_stock(cur, order_id: int) -> None:
    """Return the quantities of all line items of the locked order to the product stock."""
    cur.execute(ORDER_STOCK_TO_RESTORE_SQL, (order_id,))
    for row in cur.fetchall():
        # Each UPDATE locks its product, in product_id order.
        cur.execute(INCREMENT_PRODUCT_STOCK_SQL, (row["quantity"], row["product_id"]))


def _set_status(cur, order_id: int, new_status: str) -> None:
    """Write the locked order's new status. Cancelling must go through _cancel_order instead."""
    cur.execute(UPDATE_ORDER_STATUS_SQL, (new_status, order_id))


def _close_payments(cur, order_id: int) -> int:
    """Refund completed and fail pending payments of the locked order; return how many changed."""
    cur.execute(CLOSE_ORDER_PAYMENTS_SQL, (order_id,))
    return len(cur.fetchall())


def _cancel_order(cur, order: dict) -> tuple:
    """Cancel the locked order, restore its stock and close its payments, unless it is
    cancelled or shipped already.

    Every route that cancels an order must use this. Returns the (message, category) to flash
    after the transaction; the category is "success" only if the order was cancelled now.
    """
    if order["order_status"] == "Cancelled":
        return f"Order {order['invoice_no']} is already Cancelled.", "info"
    if _is_shipped(cur, order):
        return (
            f"Order {order['invoice_no']} cannot be cancelled because it was already shipped "
            "or has an active/delivered shipment.",
            "danger",
        )
    _restore_stock(cur, order["order_id"])
    _set_status(cur, order["order_id"], "Cancelled")
    message = f"Order {order['invoice_no']} (#{order['order_id']}) has been cancelled."
    closed = _close_payments(cur, order["order_id"])
    if closed:
        message += f" {closed} payment(s) were marked as Refunded or Failed."
    return message, "success"


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

INVOICE_PATTERN = re.compile(r"^[A-Z0-9-]{1,20}$")


def generate_invoice_no() -> str:
    """Invoice number for orders created in the app, e.g. W261216153045 (dataset ones are numeric)."""
    return "W" + datetime.now().strftime("%y%m%d%H%M%S")


def list_customer_options(include_customer_id: int = None) -> list:
    """Return customers for the order form dropdown, always including include_customer_id if given."""
    options = fetch_all(CUSTOMER_OPTIONS_SQL)
    if include_customer_id is not None and not any(c["customer_id"] == include_customer_id for c in options):
        current_customer = fetch_one(GET_SINGLE_CUSTOMER_OPTION_SQL, (include_customer_id,))
        if current_customer is not None:
            options.insert(0, current_customer)
    return options


def validate_order_form(form, exclude_order_id: int = None):
    """Clean and validate the new/edit order form. Returns (data, errors)."""
    data, form_errors = {}, {}

    customer_id = parse_id(form.get("customer_id"))
    if customer_id is None:
        form_errors["customer_id"] = "Select a customer."
    elif fetch_one(CUSTOMER_EXISTS_SQL, (customer_id,)) is None:
        form_errors["customer_id"] = "The selected customer does not exist."
    data["customer_id"] = customer_id

    invoice_no = (form.get("invoice_no") or "").strip().upper() or (
        "" if exclude_order_id is not None else generate_invoice_no()
    )
    if not invoice_no:
        form_errors["invoice_no"] = "Invoice number is required."
    elif not INVOICE_PATTERN.match(invoice_no):
        form_errors["invoice_no"] = "Use up to 20 letters, digits or dashes."
    elif exclude_order_id is not None and fetch_one(INVOICE_TAKEN_OTHER_SQL, (invoice_no, exclude_order_id)):
        form_errors["invoice_no"] = f"Invoice {invoice_no} already exists."
    elif exclude_order_id is None and fetch_one(INVOICE_TAKEN_SQL, (invoice_no,)):
        form_errors["invoice_no"] = f"Invoice {invoice_no} already exists."
    data["invoice_no"] = invoice_no

    order_date = (form.get("order_date") or "").strip()
    try:
        parsed_date = datetime.fromisoformat(order_date) if order_date else datetime.now().replace(microsecond=0)
        if not (2000 <= parsed_date.year <= 2100):
            form_errors["order_date"] = "Order date must be between 2000 and 2100."
            data["order_date"] = order_date
        else:
            data["order_date"] = parsed_date
    except ValueError:
        form_errors["order_date"] = "Enter a valid date and time."
        data["order_date"] = order_date

    # New orders always start in Pending so they cannot bypass the order lifecycle.
    data["order_status"] = "Pending"
    if data["order_status"] not in ORDER_STATUSES:
        form_errors["order_status"] = "Select a valid status."

    data["payment_method"] = form.get("payment_method") or ""
    if data["payment_method"] not in PAYMENT_METHODS:
        form_errors["payment_method"] = "Select a payment method."

    data["shipping_address"] = (form.get("shipping_address") or "").strip()
    if not data["shipping_address"]:
        form_errors["shipping_address"] = "Shipping address is required."
    elif len(data["shipping_address"]) > 500:
        form_errors["shipping_address"] = "Shipping address must be at most 500 characters."

    # Never taken from the form: trg_order_items_sync_total derives it from the line items.
    data["total_amount"] = Decimal("0.00")

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@orders_bp.route("/")
def list_orders():
    """Paginated order table with status filter tabs and search."""
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    if status not in ORDER_STATUSES:
        status = ""

    total = count_orders(search, status)
    total_pages = max(1, ceil(total / ORDERS_PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)
    summary = status_summary()

    return render_template(
        "orders/list.html",
        orders=search_orders(search, status, page, ORDERS_PER_PAGE),
        search=search,
        status=status,
        statuses=ORDER_STATUSES,
        summary=summary,
        all_count=sum(item["order_count"] for item in summary.values()),
        page=page,
        total=total,
        total_pages=total_pages,
    )


@orders_bp.route("/new", methods=["GET", "POST"])
def create_order():
    """New order form with a customer dropdown."""
    form_data, form_errors = {}, {}
    status_code = 200
    if request.method == "POST":
        status_code = 400  # unless the order is saved, which redirects
        form_data, form_errors = validate_order_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_ORDER_SQL, form_data, returning=True)
            except errors.UniqueViolation:
                form_errors["invoice_no"] = f"Invoice {form_data['invoice_no']} already exists."
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(f"Order {form_data['invoice_no']} (#{created['order_id']}) was created.", "success")
                return redirect(url_for("orders.list_orders"))
        if form_errors:
            flash("Please fix the highlighted fields.", "danger")
    else:
        # Allow /orders/new?customer_id=12346 to preselect a customer
        form_data["customer_id"] = request.args.get("customer_id", type=int)

    return render_template(
        "orders/form.html",
        order=form_data,
        errors=form_errors,
        customers=list_customer_options(include_customer_id=form_data.get("customer_id")),
        statuses=ORDER_STATUSES,
        payment_methods=PAYMENT_METHODS,
    ), status_code


@orders_bp.route("/<int:order_id>/edit", methods=["GET", "POST"])
def edit_order(order_id: int):
    """Edit an existing order's customer, invoice number, date, payment method, and shipping address."""
    existing = get_order(order_id)
    if existing is None:
        abort(404)

    form_data, form_errors = existing, {}
    status_code = 200
    if request.method == "POST":
        status_code = 400
        form_data, form_errors = validate_order_form(request.form, exclude_order_id=order_id)
        form_data["order_status"] = existing["order_status"]
        form_data["total_amount"] = existing["total_amount"]
        if not form_errors:
            form_data["order_id"] = order_id
            try:
                execute_query(UPDATE_ORDER_SQL, form_data)
            except errors.UniqueViolation:
                form_errors["invoice_no"] = f"Invoice {form_data['invoice_no']} already exists."
            except errors.ForeignKeyViolation:
                form_errors["customer_id"] = (
                    "Cannot change customer because existing payments reference this order and customer."
                )
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(f"Order {form_data['invoice_no']} (#{order_id}) was updated.", "success")
                return redirect(url_for("orders.list_orders"))
        if form_errors:
            flash("Please fix the highlighted fields.", "danger")

    return render_template(
        "orders/form.html",
        order=form_data,
        order_id=order_id,
        errors=form_errors,
        customers=list_customer_options(include_customer_id=existing["customer_id"]),
        statuses=ORDER_STATUSES,
        payment_methods=PAYMENT_METHODS,
    ), status_code


ALLOWED_STATUS_TRANSITIONS = {
    "Pending": ("Processing", "Shipped", "Cancelled"),
    "Processing": ("Shipped", "Delivered", "Cancelled"),
    "Shipped": ("Delivered",),
    "Delivered": (),
    "Cancelled": (),  # Final: the stock was already returned, so the order cannot be reopened.
}


@orders_bp.route("/<int:order_id>/status", methods=["GET", "POST"])
def update_order_status(order_id: int):
    """Change an order's status with a radio button selector and lifecycle transition guard."""
    status_code = 200
    if request.method == "POST":
        new_status = request.form.get("order_status", "")
        if new_status not in ORDER_STATUSES:
            flash("Select a valid status.", "danger")
        else:
            try:
                with transaction() as cur:
                    order = _lock_order(cur, order_id)
                    if order is None:
                        abort(404)
                    current_status = order["order_status"]
                    if new_status == "Cancelled":
                        message, category = _cancel_order(cur, order)
                    elif new_status == current_status:
                        message, category = f"Order {order['invoice_no']} is already {new_status}.", "info"
                    elif new_status not in ALLOWED_STATUS_TRANSITIONS.get(current_status, ()):
                        message = (
                            f"Invalid status transition: {current_status} orders cannot be "
                            f"changed to {new_status}."
                        )
                        category = "danger"
                    elif new_status == "Shipped":
                        cur.execute("SELECT COUNT(*) AS n FROM order_items WHERE order_id = %s", (order_id,))
                        has_items = cur.fetchone()["n"] > 0
                        cur.execute("SELECT COUNT(*) AS n FROM shipments WHERE order_id = %s", (order_id,))
                        has_shipment = cur.fetchone()["n"] > 0
                        if not has_items or not has_shipment:
                            message = "An order must have at least one item and a shipment record before being marked Shipped."
                            category = "danger"
                        else:
                            _set_status(cur, order_id, new_status)
                            message = f"Order {order['invoice_no']} status updated from {current_status} to {new_status}."
                            category = "success"
                    else:
                        _set_status(cur, order_id, new_status)
                        message = f"Order {order['invoice_no']} changed from {current_status} to {new_status}."
                        category = "success"
            except DataError:
                message, category = STOCK_OVERFLOW_MESSAGE, "danger"
                status_code = 400
            flash(message, category)
            if category != "danger":
                return redirect(url_for("orders.list_orders"))

    # This read only fills the page; saving re-reads the order under lock.
    order = get_order(order_id)
    if order is None:
        abort(404)

    return render_template(
        "orders/status.html",
        order=order,
        item_count=len(get_order_items(order_id)),
        statuses=ORDER_STATUSES,
        allowed_next=ALLOWED_STATUS_TRANSITIONS.get(order["order_status"], ()),
    ), status_code


@orders_bp.route("/<int:order_id>/cancel", methods=["POST"])
def cancel_order(order_id: int):
    """Cancel an order and restore its stock unless it was already shipped, delivered, or cancelled."""
    try:
        with transaction() as cur:
            order = _lock_order(cur, order_id)
            if order is None:
                flash(f"Order #{order_id} does not exist.", "warning")
                return redirect(url_for("orders.list_orders"))

            message, category = _cancel_order(cur, order)
    except DataError:
        message, category = STOCK_OVERFLOW_MESSAGE, "danger"

    flash(message, category)
    return redirect(url_for("orders.list_orders"))


@orders_bp.route("/<int:order_id>/delete", methods=["POST"])
def delete_order(order_id: int):
    """Delete an order and restore its stock unless it was shipped or has an active shipment."""
    try:
        with transaction() as cur:
            order = _lock_order(cur, order_id)
            if order is None:
                flash(f"Order #{order_id} does not exist.", "warning")
                return redirect(url_for("orders.list_orders"))

            if _is_shipped(cur, order):
                flash(
                    f"Order {order['invoice_no']} cannot be deleted because it is "
                    f"{order['order_status'].lower()} or has an active/delivered shipment.",
                    "danger",
                )
                return redirect(url_for("orders.list_orders"))

            # Cancelling has already restored the stock; doing it again would inflate it.
            if order["order_status"] != "Cancelled":
                _restore_stock(cur, order_id)
            # Related order_items and non-active shipments are removed via ON DELETE CASCADE
            cur.execute(DELETE_ORDER_SQL, (order_id,))
    except errors.ForeignKeyViolation:
        # Only payments restrict the delete; the rollback also undoes the restored stock.
        flash(
            f"Order {order['invoice_no']} cannot be deleted because it has payment records. "
            "To stop an open order, cancel it instead.",
            "danger",
        )
    except DataError:
        flash(STOCK_OVERFLOW_MESSAGE, "danger")
    else:
        flash(f"Order {order['invoice_no']} (#{order_id}) was deleted.", "success")
    return redirect(url_for("orders.list_orders"))


@orders_bp.route("/<int:order_id>/invoice")
def order_invoice(order_id: int):
    """Printable invoice view showing order summary, line items, and customer details."""
    order = get_order(order_id)
    if order is None:
        abort(404)

    items = get_order_items(order_id)
    shipments = fetch_all(ORDER_SHIPMENTS_SQL, (order_id,))
    items_subtotal = sum((item["line_total"] for item in items), Decimal("0.00"))
    shipping_total = sum((shipment["shipping_cost"] for shipment in shipments), Decimal("0.00"))
    total_units = sum(item["quantity"] for item in items)

    return render_template(
        "orders/invoice.html",
        order=order,
        items=items,
        shipments=shipments,
        items_subtotal=items_subtotal,
        shipping_total=shipping_total,
        total_units=total_units,
    )
