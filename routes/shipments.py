# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23)
"""Shipments module: raw SQL queries and Flask routes for the shipments table."""
from datetime import date
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import DataError, errors

from db import execute_query, fetch_all, fetch_one, transaction
from routes.order_items import LOCK_ORDER_SQL
from routes.orders import UPDATE_ORDER_STATUS_SQL
from validation import INVALID_VALUE_MESSAGE, SHIPPING_COST_MAX, parse_decimal, parse_id

shipments_bp = Blueprint("shipments", __name__, url_prefix="/shipments")

CARRIERS = ("DHL", "FedEx", "UPS", "Royal Mail")
SHIPMENT_STATUSES = ("Preparing", "In Transit", "Delivered", "Returned")

# Order status that follows from a shipment status; the other statuses leave the order alone.
ORDER_STATUS_BY_SHIPMENT = {"In Transit": "Shipped", "Delivered": "Delivered"}


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

SHIPMENT_FILTER = (
    "(%(status)s = '' OR s.shipment_status = %(status)s) "
    "AND (%(carrier)s = '' OR s.carrier_name = %(carrier)s) "
    "AND (%(search)s = '' "
    "OR s.tracking_number ILIKE %(pattern)s "
    "OR o.invoice_no ILIKE %(pattern)s "
    "OR s.carrier_name ILIKE %(pattern)s "
    "OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s "
    "OR c.country ILIKE %(pattern)s)"
)

COUNT_SHIPMENTS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM shipments s "
    "JOIN orders o ON o.order_id = s.order_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE " + SHIPMENT_FILTER
)

LIST_SHIPMENTS_SQL = (
    "SELECT s.shipment_id, s.order_id, s.carrier_name, s.tracking_number, "
    "s.shipping_date, s.estimated_delivery, s.shipping_cost, s.shipment_status, "
    "o.invoice_no, o.order_status, o.total_amount, "
    "c.customer_id, c.first_name, c.last_name, c.country "
    "FROM shipments s "
    "JOIN orders o ON o.order_id = s.order_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE " + SHIPMENT_FILTER + " "
    "ORDER BY s.shipping_date DESC, s.shipment_id DESC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

SHIPMENT_STATUS_COUNTS_SQL = (
    "SELECT shipment_status, COUNT(*) AS total "
    "FROM shipments "
    "GROUP BY shipment_status"
)

GET_SHIPMENT_SQL = (
    "SELECT s.shipment_id, s.order_id, s.carrier_name, s.tracking_number, "
    "s.shipping_date, s.estimated_delivery, s.shipping_cost, s.shipment_status, "
    "o.invoice_no, o.order_status, o.shipping_address, "
    "c.customer_id, c.first_name, c.last_name, c.country "
    "FROM shipments s "
    "JOIN orders o ON o.order_id = s.order_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE s.shipment_id = %s"
)

TRACKING_NUMBER_TAKEN_SQL = (
    "SELECT 1 AS taken FROM shipments "
    "WHERE LOWER(tracking_number) = LOWER(%s) AND (%s IS NULL OR shipment_id <> %s)"
)

LIST_ORDER_OPTIONS_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_status, "
    "c.first_name, c.last_name, c.country "
    "FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "ORDER BY o.order_date DESC, o.order_id DESC "
    "LIMIT 500"
)

GET_SHIPMENT_ORDER_SQL = "SELECT order_id FROM shipments WHERE shipment_id = %s"

LOCK_SHIPMENT_SQL = "SELECT order_id FROM shipments WHERE shipment_id = %s FOR UPDATE"

INSERT_SHIPMENT_SQL = (
    "INSERT INTO shipments "
    "(order_id, carrier_name, tracking_number, shipping_date, "
    "estimated_delivery, shipping_cost, shipment_status) "
    "VALUES (%(order_id)s, %(carrier_name)s, %(tracking_number)s, %(shipping_date)s, "
    "%(estimated_delivery)s, %(shipping_cost)s, %(shipment_status)s) "
    "RETURNING shipment_id"
)

UPDATE_SHIPMENT_SQL = (
    "UPDATE shipments SET "
    "order_id = %(order_id)s, carrier_name = %(carrier_name)s, "
    "tracking_number = %(tracking_number)s, shipping_date = %(shipping_date)s, "
    "estimated_delivery = %(estimated_delivery)s, shipping_cost = %(shipping_cost)s, "
    "shipment_status = %(shipment_status)s "
    "WHERE shipment_id = %(shipment_id)s"
)

DELETE_SHIPMENT_SQL = "DELETE FROM shipments WHERE shipment_id = %s"


def _filter_params(search: str = "", status: str = "", carrier: str = "") -> dict:
    """Build parameters for SHIPMENT_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "status": status if status in SHIPMENT_STATUSES else "",
        "carrier": carrier if carrier in CARRIERS else "",
    }


def count_shipments(search: str = "", status: str = "", carrier: str = "") -> int:
    """Return how many shipments match the given filters."""
    return fetch_one(COUNT_SHIPMENTS_SQL, _filter_params(search, status, carrier))["total"]


def list_shipments_page(
    search: str = "",
    status: str = "",
    carrier: str = "",
    limit: int = 20,
    offset: int = 0,
) -> list:
    """Return a page of shipments joined with order and customer details."""
    params = _filter_params(search, status, carrier)
    params.update({"limit": limit, "offset": offset})
    return fetch_all(LIST_SHIPMENTS_SQL, params)


def shipment_status_counts() -> dict:
    """Return a mapping of shipment_status -> count."""
    rows = fetch_all(SHIPMENT_STATUS_COUNTS_SQL)
    return {row["shipment_status"]: row["total"] for row in rows}


def get_shipment(shipment_id: int):
    """Return a single shipment with order and customer details, or None."""
    return fetch_one(GET_SHIPMENT_SQL, (shipment_id,))


def is_tracking_number_taken(tracking_number: str, exclude_id: int = None) -> bool:
    """Check whether another shipment already uses this tracking number."""
    return fetch_one(TRACKING_NUMBER_TAKEN_SQL, (tracking_number, exclude_id, exclude_id)) is not None


GET_SINGLE_ORDER_OPTION_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_status, "
    "c.first_name, c.last_name, c.country "
    "FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE o.order_id = %s"
)


def list_order_options(include_order_id: int = None) -> list:
    """Return orders for the shipment dispatch dropdown, always including include_order_id if given."""
    options = fetch_all(LIST_ORDER_OPTIONS_SQL)
    if include_order_id is not None and not any(o["order_id"] == include_order_id for o in options):
        current_order = fetch_one(GET_SINGLE_ORDER_OPTION_SQL, (include_order_id,))
        if current_order is not None:
            options.insert(0, current_order)
    return options


class ShipmentRuleError(Exception):
    """Raised inside a transaction when a shipment cannot be saved for its order."""


def _lock_open_order(cur, order_id: int) -> dict:
    """Lock the order until the transaction ends; refuse a missing or cancelled one."""
    cur.execute(LOCK_ORDER_SQL, (order_id,))
    order = cur.fetchone()
    if order is None:
        raise ShipmentRuleError("Selected order no longer exists.")
    if order["order_status"] == "Cancelled":
        raise ShipmentRuleError(
            f"Order {order['invoice_no']} is cancelled; "
            "its shipments cannot be created or changed."
        )
    return order


def save_shipment(data: dict, shipment_id: int = None) -> int:
    """Insert the shipment, or update shipment_id, and its order's status; return its ID.

    Orders are locked before the shipment, like deleting an order does, and an order cannot
    be cancelled while a shipment is being saved for it.
    """
    with transaction() as cur:
        order_ids = {data["order_id"]}
        previous_order_id = None
        if shipment_id is not None:
            cur.execute(GET_SHIPMENT_ORDER_SQL, (shipment_id,))
            current = cur.fetchone()
            if current is None:
                abort(404)
            previous_order_id = current["order_id"]
            order_ids.add(previous_order_id)

        # Moving a shipment locks both orders; the fixed sequence prevents deadlocks.
        locked = {order_id: _lock_open_order(cur, order_id) for order_id in sorted(order_ids)}

        if shipment_id is None:
            cur.execute(INSERT_SHIPMENT_SQL, data)
            shipment_id = cur.fetchone()["shipment_id"]
        else:
            # The shipment may have changed while this request waited for the orders.
            cur.execute(LOCK_SHIPMENT_SQL, (shipment_id,))
            current = cur.fetchone()
            if current is None:
                abort(404)
            if current["order_id"] != previous_order_id:
                raise ShipmentRuleError(
                    "The shipment was moved to another order in the meantime. Please try again."
                )
            cur.execute(UPDATE_SHIPMENT_SQL, {**data, "shipment_id": shipment_id})

        current_status = locked[data["order_id"]]["order_status"]
        if data["shipment_status"] == "Returned":
            # Returned shipment: refund completed payments and restock/cancel the order if not already cancelled.
            cur.execute(
                "UPDATE payments SET payment_status = 'Refunded' "
                "WHERE order_id = %s AND payment_status = 'Completed'",
                (data["order_id"],),
            )
            if current_status != "Cancelled":
                cur.execute(
                    "SELECT product_id, quantity FROM order_items WHERE order_id = %s ORDER BY product_id",
                    (data["order_id"],),
                )
                for row in cur.fetchall():
                    cur.execute(
                        "UPDATE products SET stock_quantity = stock_quantity + %s WHERE product_id = %s",
                        (row["quantity"], row["product_id"]),
                    )
                cur.execute(UPDATE_ORDER_STATUS_SQL, ("Cancelled", data["order_id"]))
        else:
            new_status = ORDER_STATUS_BY_SHIPMENT.get(data["shipment_status"])
            # A delivered order never goes back to Shipped.
            if new_status and current_status not in (new_status, "Delivered"):
                cur.execute(UPDATE_ORDER_STATUS_SQL, (new_status, data["order_id"]))
    return shipment_id


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

def _parse_iso_date(raw: str):
    """Parse a YYYY-MM-DD date string, returning None if empty or raising ValueError."""
    raw = (raw or "").strip()
    if not raw:
        return None
    return date.fromisoformat(raw)


def validate_shipment_form(form, exclude_id: int = None):
    """Clean and validate submitted shipment fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    order_id = parse_id(form.get("order_id"))
    if order_id is None:
        form_errors["order_id"] = "Please select a valid order."
    data["order_id"] = order_id

    carrier_name = (form.get("carrier_name") or "").strip()
    if carrier_name not in CARRIERS:
        form_errors["carrier_name"] = "Please select a valid carrier."
    data["carrier_name"] = carrier_name

    tracking_number = (form.get("tracking_number") or "").strip().upper()
    if not tracking_number:
        form_errors["tracking_number"] = "Tracking number is required."
    elif len(tracking_number) > 50:
        form_errors["tracking_number"] = "Tracking number must be at most 50 characters."
    elif is_tracking_number_taken(tracking_number, exclude_id=exclude_id):
        form_errors["tracking_number"] = "Another shipment already uses this tracking number."
    data["tracking_number"] = tracking_number

    raw_cost = (form.get("shipping_cost") or "").strip()
    try:
        data["shipping_cost"] = parse_decimal(raw_cost, "Shipping cost", SHIPPING_COST_MAX)
    except ValueError as exc:
        form_errors["shipping_cost"] = str(exc)
        data["shipping_cost"] = raw_cost

    shipping_date = None
    try:
        shipping_date = _parse_iso_date(form.get("shipping_date"))
        if shipping_date is None:
            form_errors["shipping_date"] = "Shipping date is required."
    except ValueError:
        form_errors["shipping_date"] = "Enter a valid shipping date (YYYY-MM-DD)."
    data["shipping_date"] = shipping_date

    estimated_delivery = None
    try:
        estimated_delivery = _parse_iso_date(form.get("estimated_delivery"))
        if shipping_date and estimated_delivery and estimated_delivery < shipping_date:
            form_errors["estimated_delivery"] = "Estimated delivery cannot be earlier than shipping date."
    except ValueError:
        form_errors["estimated_delivery"] = "Enter a valid estimated delivery date (YYYY-MM-DD)."
    data["estimated_delivery"] = estimated_delivery

    shipment_status = (form.get("shipment_status") or "Preparing").strip()
    if shipment_status not in SHIPMENT_STATUSES:
        form_errors["shipment_status"] = "Please select a valid shipment status."
    data["shipment_status"] = shipment_status

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

PER_PAGE = 20


@shipments_bp.route("/")
def list_shipments():
    """Display paginated shipments with status tabs, carrier filter, and search."""
    search = (request.args.get("q") or "").strip()
    status = (request.args.get("status") or "").strip()
    if status not in SHIPMENT_STATUSES:
        status = ""
    carrier = (request.args.get("carrier") or "").strip()
    if carrier not in CARRIERS:
        carrier = ""
    page = parse_id(request.args.get("page")) or 1

    total = count_shipments(search=search, status=status, carrier=carrier)
    total_pages = max(ceil(total / PER_PAGE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * PER_PAGE

    shipments = list_shipments_page(
        search=search,
        status=status,
        carrier=carrier,
        limit=PER_PAGE,
        offset=offset,
    )
    status_counts = shipment_status_counts()

    return render_template(
        "shipments/list.html",
        shipments=shipments,
        carriers=CARRIERS,
        statuses=SHIPMENT_STATUSES,
        status_counts=status_counts,
        search=search,
        status=status,
        carrier=carrier,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@shipments_bp.route("/new", methods=["GET", "POST"])
def create_shipment():
    """Render and handle the new shipment dispatch form."""
    orders = list_order_options()
    default_date = date.today().isoformat()

    if request.method == "POST":
        data, form_errors = validate_shipment_form(request.form)
        if not form_errors:
            try:
                shipment_id = save_shipment(data)
                flash(
                    f"Shipment #{shipment_id} ({data['tracking_number']}) dispatched.",
                    "success",
                )
                return redirect(url_for("shipments.list_shipments"))
            except errors.UniqueViolation:
                form_errors["tracking_number"] = "Another shipment already uses this tracking number."
            except ShipmentRuleError as exc:
                form_errors["order_id"] = str(exc)
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
        return render_template(
            "shipments/form.html",
            shipment=request.form,
            orders=orders,
            carriers=CARRIERS,
            statuses=SHIPMENT_STATUSES,
            default_date=default_date,
            errors=form_errors,
        ), 400

    return render_template(
        "shipments/form.html",
        shipment={},
        orders=orders,
        carriers=CARRIERS,
        statuses=SHIPMENT_STATUSES,
        default_date=default_date,
        errors={},
    )


@shipments_bp.route("/<int:shipment_id>/edit", methods=["GET", "POST"])
def edit_shipment(shipment_id: int):
    """Update shipment details, status, and estimated delivery date."""
    existing = get_shipment(shipment_id)
    if existing is None:
        abort(404)

    orders = list_order_options(include_order_id=existing["order_id"])
    default_date = date.today().isoformat()

    if request.method == "POST":
        data, form_errors = validate_shipment_form(request.form, exclude_id=shipment_id)
        if not form_errors:
            try:
                save_shipment(data, shipment_id)
                flash(
                    f"Shipment #{shipment_id} ({data['tracking_number']}) updated to {data['shipment_status']}.",
                    "success",
                )
                return redirect(url_for("shipments.list_shipments"))
            except errors.UniqueViolation:
                form_errors["tracking_number"] = "Another shipment already uses this tracking number."
            except ShipmentRuleError as exc:
                form_errors["order_id"] = str(exc)
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
        return render_template(
            "shipments/form.html",
            shipment_id=shipment_id,
            shipment=request.form,
            orders=orders,
            carriers=CARRIERS,
            statuses=SHIPMENT_STATUSES,
            default_date=default_date,
            errors=form_errors,
        ), 400

    shipment_data = dict(existing)
    if shipment_data.get("shipping_date"):
        shipment_data["shipping_date"] = shipment_data["shipping_date"].isoformat()
    if shipment_data.get("estimated_delivery"):
        shipment_data["estimated_delivery"] = shipment_data["estimated_delivery"].isoformat()

    return render_template(
        "shipments/form.html",
        shipment_id=shipment_id,
        shipment=shipment_data,
        orders=orders,
        carriers=CARRIERS,
        statuses=SHIPMENT_STATUSES,
        default_date=default_date,
        errors={},
    )


@shipments_bp.route("/<int:shipment_id>/delete", methods=["POST"])
def delete_shipment(shipment_id: int):
    """Delete a shipment record."""
    existing = get_shipment(shipment_id)
    if existing is None:
        flash(f"Shipment #{shipment_id} does not exist.", "warning")
        return redirect(url_for("shipments.list_shipments"))

    try:
        execute_query(DELETE_SHIPMENT_SQL, (shipment_id,))
    except errors.ForeignKeyViolation:
        flash(
            f"Shipment #{shipment_id} ({existing['tracking_number']}) is still referenced and cannot be deleted.",
            "danger",
        )
    else:
        flash(
            f"Shipment #{shipment_id} ({existing['tracking_number']}) was deleted.",
            "success",
        )
    return redirect(url_for("shipments.list_shipments"))
