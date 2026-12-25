"""Shipments module: raw SQL queries and Flask routes for the shipments table."""
from flask import Blueprint

from db import fetch_all, fetch_one

shipments_bp = Blueprint("shipments", __name__, url_prefix="/shipments")

CARRIERS = ("DHL", "FedEx", "UPS", "Royal Mail")
SHIPMENT_STATUSES = ("Preparing", "In Transit", "Delivered", "Returned")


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


def list_order_options() -> list:
    """Return orders for the shipment dispatch dropdown."""
    return fetch_all(LIST_ORDER_OPTIONS_SQL)
