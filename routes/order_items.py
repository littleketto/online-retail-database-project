# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23)
"""Order items module: raw SQL queries and Flask routes for the order_items table."""
from decimal import Decimal
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import DataError, errors

from db import fetch_all, fetch_one, transaction
from validation import INTEGER_MAX, MONEY_MAX, parse_decimal, parse_id, parse_integer

order_items_bp = Blueprint("order_items", __name__, url_prefix="/order_items")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

ORDER_ITEM_FILTER = (
    "(%(order_id)s IS NULL OR oi.order_id = %(order_id)s) "
    "AND (NOT %(discounted_only)s OR oi.discount_rate > 0) "
    "AND (%(search)s = '' "
    "OR o.invoice_no ILIKE %(pattern)s "
    "OR p.stock_code ILIKE %(pattern)s "
    "OR p.product_name ILIKE %(pattern)s "
    "OR COALESCE(oi.item_notes, '') ILIKE %(pattern)s "
    "OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s)"
)

COUNT_ORDER_ITEMS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id "
    "JOIN products p ON p.product_id = oi.product_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE " + ORDER_ITEM_FILTER
)

LIST_ORDER_ITEMS_SQL = (
    "SELECT oi.item_id, oi.order_id, oi.product_id, oi.quantity, "
    "oi.unit_price, oi.discount_rate, oi.line_total, oi.item_notes, "
    "o.invoice_no, o.order_date, o.order_status, o.total_amount, "
    "p.stock_code, p.product_name, "
    "c.customer_id, c.first_name, c.last_name "
    "FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id "
    "JOIN products p ON p.product_id = oi.product_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE " + ORDER_ITEM_FILTER + " "
    "ORDER BY oi.item_id DESC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

LIST_ITEMS_FOR_ORDER_SQL = (
    "SELECT oi.item_id, oi.order_id, oi.product_id, oi.quantity, "
    "oi.unit_price, oi.discount_rate, oi.line_total, oi.item_notes, "
    "p.stock_code, p.product_name, p.stock_quantity "
    "FROM order_items oi "
    "JOIN products p ON p.product_id = oi.product_id "
    "WHERE oi.order_id = %s "
    "ORDER BY oi.item_id ASC"
)

GET_ORDER_HEADER_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_date, o.order_status, "
    "o.payment_method, o.shipping_address, o.total_amount, "
    "c.customer_id, c.first_name, c.last_name, c.email, c.country "
    "FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE o.order_id = %s"
)

GET_ORDER_ITEM_SQL = (
    "SELECT oi.item_id, oi.order_id, oi.product_id, oi.quantity, "
    "oi.unit_price, oi.discount_rate, oi.line_total, oi.item_notes, "
    "o.invoice_no, o.order_status, p.stock_code, p.product_name, p.stock_quantity "
    "FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id "
    "JOIN products p ON p.product_id = oi.product_id "
    "WHERE oi.item_id = %s"
)

LIST_PRODUCT_OPTIONS_SQL = (
    "SELECT product_id, stock_code, product_name, unit_price, stock_quantity "
    "FROM products "
    "ORDER BY product_name ASC "
    "LIMIT 200"
)

LIST_ORDER_OPTIONS_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_status, c.first_name, c.last_name "
    "FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "ORDER BY o.order_date DESC, o.order_id DESC "
    "LIMIT 500"
)

# line_total is a generated column: PostgreSQL computes it and rejects any attempt to write it.
INSERT_ORDER_ITEM_SQL = (
    "INSERT INTO order_items "
    "(order_id, product_id, quantity, unit_price, discount_rate, item_notes) "
    "VALUES (%(order_id)s, %(product_id)s, %(quantity)s, %(unit_price)s, "
    "%(discount_rate)s, %(item_notes)s) "
    "RETURNING item_id"
)

UPDATE_ORDER_ITEM_SQL = (
    "UPDATE order_items SET "
    "quantity = %(quantity)s, unit_price = %(unit_price)s, "
    "discount_rate = %(discount_rate)s, item_notes = %(item_notes)s "
    "WHERE item_id = %(item_id)s "
    "RETURNING line_total"
)

DELETE_ORDER_ITEM_SQL = (
    "DELETE FROM order_items WHERE item_id = %s RETURNING quantity, product_id"
)

# Every change to line items locks rows in the same sequence to avoid deadlocks: order, item,
# product. The order comes first because trg_order_items_sync_total updates its row as well.
LOCK_ORDER_SQL = (
    "SELECT order_id, invoice_no, order_status FROM orders WHERE order_id = %s FOR UPDATE"
)

LOCK_ORDER_OF_ITEM_SQL = (
    "SELECT order_id, invoice_no, order_status FROM orders "
    "WHERE order_id = (SELECT order_id FROM order_items WHERE item_id = %s) FOR UPDATE"
)

LOCK_ORDER_ITEM_SQL = (
    "SELECT product_id, quantity FROM order_items WHERE item_id = %s FOR UPDATE"
)

GET_ORDER_TOTAL_SQL = "SELECT total_amount FROM orders WHERE order_id = %s"

GET_PRODUCT_STOCK_SQL = (
    "SELECT product_name, stock_quantity FROM products WHERE product_id = %s FOR UPDATE"
)

DECREMENT_PRODUCT_STOCK_SQL = (
    "UPDATE products SET stock_quantity = stock_quantity - %s "
    "WHERE product_id = %s AND stock_quantity >= %s "
    "RETURNING product_name, stock_quantity"
)

INCREMENT_PRODUCT_STOCK_SQL = (
    "UPDATE products SET stock_quantity = stock_quantity + %s "
    "WHERE product_id = %s "
    "RETURNING product_name, stock_quantity"
)

RECALCULATE_ORDER_TOTAL_SQL = (
    "UPDATE orders "
    "SET total_amount = COALESCE("
    "    (SELECT ROUND(SUM(line_total), 2) FROM order_items WHERE order_id = %s), "
    "    0.00"
    ") "
    "WHERE order_id = %s"
)


# Valid fields can still overflow the columns PostgreSQL derives from them.
OVERFLOW_MESSAGE = (
    f"Nothing was saved: the line total or order total would exceed £{MONEY_MAX:,}, "
    f"or the product stock {INTEGER_MAX:,}."
)


class InsufficientStockError(Exception):
    """Raised inside a transaction when requested quantity exceeds available stock."""

    def __init__(self, product_name: str, requested: int, available: int):
        self.product_name = product_name
        self.requested = requested
        self.available = available
        super().__init__(
            f"Insufficient stock for '{product_name}': requested {requested:,}, only {available:,} available."
        )


def _filter_params(search: str = "", order_id: int = None, discounted_only: bool = False) -> dict:
    """Build parameters for ORDER_ITEM_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "order_id": order_id,
        "discounted_only": bool(discounted_only),
    }


def count_order_items(search: str = "", order_id: int = None, discounted_only: bool = False) -> int:
    """Return how many order_items match the given filters."""
    return fetch_one(
        COUNT_ORDER_ITEMS_SQL, _filter_params(search, order_id, discounted_only)
    )["total"]


def list_order_items_page(
    search: str = "",
    order_id: int = None,
    discounted_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> list:
    """Return a page of order items joined with order, product, and customer info."""
    params = _filter_params(search, order_id, discounted_only)
    params.update({"limit": limit, "offset": offset})
    return fetch_all(LIST_ORDER_ITEMS_SQL, params)


def list_items_for_order(order_id: int) -> list:
    """Return all line items belonging to a single order."""
    return fetch_all(LIST_ITEMS_FOR_ORDER_SQL, (order_id,))


def get_order_header(order_id: int):
    """Return order and customer header details for an order detail page."""
    return fetch_one(GET_ORDER_HEADER_SQL, (order_id,))


def get_order_item(item_id: int):
    """Return a single order item with order and product details, or None."""
    return fetch_one(GET_ORDER_ITEM_SQL, (item_id,))


def list_product_options() -> list:
    """Return products with unit_price for selector dropdown and auto-fill."""
    return fetch_all(LIST_PRODUCT_OPTIONS_SQL)


def list_order_options() -> list:
    """Return recent orders for filtering or adding items."""
    return fetch_all(LIST_ORDER_OPTIONS_SQL)


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

def validate_order_item_form(form, require_product: bool = True):
    """Clean and validate order item fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    if require_product:
        product_id = parse_id(form.get("product_id"))
        if product_id is None:
            form_errors["product_id"] = "Please select a valid product."
        data["product_id"] = product_id

    raw_qty = (form.get("quantity") or "").strip()
    try:
        data["quantity"] = parse_integer(raw_qty, "Quantity", minimum=1)
    except ValueError as exc:
        form_errors["quantity"] = str(exc)
        data["quantity"] = raw_qty

    raw_price = (form.get("unit_price") or "").strip()
    try:
        data["unit_price"] = parse_decimal(raw_price, "Unit price")
    except ValueError as exc:
        form_errors["unit_price"] = str(exc)
        data["unit_price"] = raw_price

    raw_discount = (form.get("discount_rate") or "0").strip()
    try:
        data["discount_rate"] = parse_decimal(raw_discount, "Discount rate", Decimal("1.00"))
    except ValueError as exc:
        form_errors["discount_rate"] = str(exc)
        data["discount_rate"] = raw_discount

    item_notes = (form.get("item_notes") or "").strip()
    if len(item_notes) > 500:
        form_errors["item_notes"] = "Item notes must be at most 500 characters."
    data["item_notes"] = item_notes or None

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

PER_PAGE = 20


@order_items_bp.route("/")
def list_order_items():
    """Display paginated order items across all orders with search and order filter."""
    search = (request.args.get("q") or "").strip()
    order_id = parse_id(request.args.get("order_id"))
    discounted_only = request.args.get("discounted_only") in ("1", "true", "on")
    page = parse_id(request.args.get("page")) or 1

    total = count_order_items(
        search=search, order_id=order_id, discounted_only=discounted_only
    )
    total_pages = max(ceil(total / PER_PAGE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * PER_PAGE

    items = list_order_items_page(
        search=search,
        order_id=order_id,
        discounted_only=discounted_only,
        limit=PER_PAGE,
        offset=offset,
    )
    orders = list_order_options()

    return render_template(
        "order_items/list.html",
        items=items,
        orders=orders,
        search=search,
        order_id=order_id,
        discounted_only=discounted_only,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@order_items_bp.route("/order/<int:order_id>")
def order_detail_items(order_id: int):
    """Display order header and its line items table."""
    order = get_order_header(order_id)
    if order is None:
        abort(404)

    items = list_items_for_order(order_id)
    products = list_product_options()
    items_subtotal = sum((item["line_total"] for item in items), Decimal("0.00"))
    total_units = sum(item["quantity"] for item in items)

    return render_template(
        "order_items/order_detail.html",
        order=order,
        items=items,
        products=products,
        items_subtotal=items_subtotal,
        total_units=total_units,
    )


LOCKED_ORDER_STATUSES = ("Shipped", "Delivered", "Cancelled")

ORDER_ACTIVE_PAYMENTS_SQL = (
    "SELECT COALESCE(SUM(amount), 0) AS paid "
    "FROM payments WHERE order_id = %s AND payment_status IN ('Completed', 'Pending')"
)


class PaymentCoverageError(Exception):
    """Raised when reducing/removing an item would drop the order total below active payments."""


def _locked_order_redirect(order: dict, restriction: str):
    """Explain that the order's status forbids the change and return to its items page."""
    flash(f"Order {order['invoice_no']} is {order['order_status']}; {restriction}.", "danger")
    return redirect(url_for("order_items.order_detail_items", order_id=order["order_id"]))


@order_items_bp.route("/order/<int:order_id>/add", methods=["POST"])
def add_order_item(order_id: int):
    """Add a new line item to an order and recalculate the order total atomically."""
    data, form_errors = validate_order_item_form(request.form, require_product=True)
    data["order_id"] = order_id
    try:
        with transaction() as cur:
            cur.execute(LOCK_ORDER_SQL, (order_id,))
            order = cur.fetchone()
            if order is None:
                abort(404)
            if order["order_status"] in LOCKED_ORDER_STATUSES:
                return _locked_order_redirect(order, "new items cannot be added")
            if form_errors:
                first_error = next(iter(form_errors.values()))
                flash(f"Could not add item: {first_error}", "danger")
                return redirect(url_for("order_items.order_detail_items", order_id=order_id))

            # Lock product row and atomically decrement stock before inserting item
            cur.execute(GET_PRODUCT_STOCK_SQL, (data["product_id"],))
            prod = cur.fetchone()
            if prod is None:
                flash("Selected product no longer exists.", "danger")
                return redirect(url_for("order_items.order_detail_items", order_id=order_id))

            cur.execute(
                DECREMENT_PRODUCT_STOCK_SQL,
                (data["quantity"], data["product_id"], data["quantity"]),
            )
            stock_after = cur.fetchone()
            if stock_after is None:
                raise InsufficientStockError(
                    prod["product_name"], data["quantity"], prod["stock_quantity"]
                )

            # trg_order_items_sync_total automatically recalculates orders.total_amount
            cur.execute(INSERT_ORDER_ITEM_SQL, data)
            created = cur.fetchone()
            cur.execute(GET_ORDER_TOTAL_SQL, (order_id,))
            new_total = cur.fetchone()["total_amount"]
        flash(
            f"Line item #{created['item_id']} added (remaining stock: {stock_after['stock_quantity']:,}, "
            f"order total auto-synced to £{new_total:,.2f}).",
            "success",
        )
    except InsufficientStockError as exc:
        flash(str(exc), "danger")
    except errors.ForeignKeyViolation:
        flash("Selected product or order no longer exists.", "danger")
    except errors.UniqueViolation:
        # The rollback has also undone the stock decrement.
        flash(
            "This product is already on the order. Edit the quantity of its line item instead.",
            "danger",
        )
    except DataError:
        flash(OVERFLOW_MESSAGE, "danger")
    return redirect(url_for("order_items.order_detail_items", order_id=order_id))


@order_items_bp.route("/<int:item_id>/edit", methods=["GET", "POST"])
def edit_order_item(item_id: int):
    """Update a line item atomically adjusting product stock; DB trigger syncs order total."""
    form_errors = {}
    if request.method == "POST":
        data, form_errors = validate_order_item_form(request.form, require_product=False)
        if not form_errors:
            data["item_id"] = item_id
            try:
                with transaction() as cur:
                    cur.execute(LOCK_ORDER_OF_ITEM_SQL, (item_id,))
                    order = cur.fetchone()
                    if order is None:
                        abort(404)
                    if order["order_status"] in LOCKED_ORDER_STATUSES:
                        return _locked_order_redirect(order, "line items cannot be edited")

                    # The delta must come from the locked row, not from an earlier read.
                    cur.execute(LOCK_ORDER_ITEM_SQL, (item_id,))
                    current = cur.fetchone()
                    if current is None:
                        abort(404)
                    # The form cannot change the product, so there is only one product to lock.
                    cur.execute(GET_PRODUCT_STOCK_SQL, (current["product_id"],))
                    prod = cur.fetchone()

                    qty_delta = data["quantity"] - current["quantity"]
                    if qty_delta > 0:
                        cur.execute(
                            DECREMENT_PRODUCT_STOCK_SQL,
                            (qty_delta, current["product_id"], qty_delta),
                        )
                        if cur.fetchone() is None:
                            raise InsufficientStockError(
                                prod["product_name"],
                                data["quantity"],
                                current["quantity"] + prod["stock_quantity"],
                            )
                    elif qty_delta < 0:
                        cur.execute(
                            INCREMENT_PRODUCT_STOCK_SQL,
                            (abs(qty_delta), current["product_id"]),
                        )

                    # trg_order_items_sync_total automatically recalculates orders.total_amount
                    cur.execute(UPDATE_ORDER_ITEM_SQL, data)
                    line_total = cur.fetchone()["line_total"]
                    cur.execute(GET_ORDER_TOTAL_SQL, (order["order_id"],))
                    new_total = cur.fetchone()["total_amount"]
                    cur.execute(ORDER_ACTIVE_PAYMENTS_SQL, (order["order_id"],))
                    active_paid = cur.fetchone()["paid"]
                    if new_total < active_paid:
                        raise PaymentCoverageError(
                            f"New order total (£{new_total:,.2f}) cannot be less than "
                            f"active payments (£{active_paid:,.2f})."
                        )
                flash(
                    f"Line item #{item_id} updated (line total: £{line_total:,.2f}, "
                    f"order total auto-synced to £{new_total:,.2f}).",
                    "success",
                )
                return redirect(
                    url_for("order_items.order_detail_items", order_id=order["order_id"])
                )
            except PaymentCoverageError as exc:
                form_errors["quantity"] = str(exc)
            except InsufficientStockError as exc:
                form_errors["quantity"] = str(exc)
            except DataError:
                form_errors["quantity"] = OVERFLOW_MESSAGE

    # This read only fills the page; saving re-reads the item under lock.
    item = get_order_item(item_id)
    if item is None:
        abort(404)
    if item["order_status"] in LOCKED_ORDER_STATUSES:
        return _locked_order_redirect(item, "line items cannot be edited")

    return render_template(
        "order_items/edit.html",
        item=item,
        form_data=request.form,
        errors=form_errors,
    ), (400 if form_errors else 200)


@order_items_bp.route("/<int:item_id>/delete", methods=["POST"])
def delete_order_item(item_id: int):
    """Remove a line item and atomically restore stock; DB trigger recalculates order total."""
    try:
        with transaction() as cur:
            cur.execute(LOCK_ORDER_OF_ITEM_SQL, (item_id,))
            order = cur.fetchone()
            if order is None:
                flash(f"Line item #{item_id} does not exist.", "warning")
                return redirect(url_for("order_items.list_order_items"))
            if order["order_status"] in LOCKED_ORDER_STATUSES:
                return _locked_order_redirect(order, "line items cannot be removed")

            # trg_order_items_sync_total automatically recalculates orders.total_amount
            cur.execute(DELETE_ORDER_ITEM_SQL, (item_id,))
            deleted = cur.fetchone()
            if deleted is None:
                # A concurrent request removed the item and has already restored its stock.
                flash(f"Line item #{item_id} does not exist.", "warning")
                return redirect(url_for("order_items.list_order_items"))

            cur.execute(
                INCREMENT_PRODUCT_STOCK_SQL,
                (deleted["quantity"], deleted["product_id"]),
            )
            restored = cur.fetchone()
            cur.execute(GET_ORDER_TOTAL_SQL, (order["order_id"],))
            new_total = cur.fetchone()["total_amount"]
            cur.execute(ORDER_ACTIVE_PAYMENTS_SQL, (order["order_id"],))
            active_paid = cur.fetchone()["paid"]
            if new_total < active_paid:
                raise PaymentCoverageError(
                    f"Removing this item would drop order total (£{new_total:,.2f}) below "
                    f"active payments (£{active_paid:,.2f})."
                )
    except PaymentCoverageError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("order_items.order_detail_items", order_id=order["order_id"]))
    except DataError:
        # Only reachable after the order was read: returning the stock overflowed its column.
        flash(OVERFLOW_MESSAGE, "danger")
        return redirect(url_for("order_items.order_detail_items", order_id=order["order_id"]))

    flash(
        f"Removed '{restored['product_name']}' (item #{item_id}, "
        f"stock restored to {restored['stock_quantity']:,}); "
        f"order total auto-synced to £{new_total:,.2f}.",
        "success",
    )
    return redirect(url_for("order_items.order_detail_items", order_id=order["order_id"]))
