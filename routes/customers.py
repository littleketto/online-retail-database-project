"""Customers module: raw SQL queries and Flask routes for the customers table."""
from math import ceil

from flask import Blueprint, render_template, request

from db import fetch_all, fetch_one

customers_bp = Blueprint("customers", __name__, url_prefix="/customers")

CUSTOMERS_PER_PAGE = 20


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# ORDER BY cannot take query parameters, so sorting is limited to this whitelist
SORT_OPTIONS = {
    "id": ("Customer ID", "c.customer_id"),
    "name": ("Name", "c.last_name, c.first_name, c.customer_id"),
    "country": ("Country", "c.country, c.customer_id"),
    "newest": ("Newest first", "c.registration_date DESC, c.customer_id DESC"),
}

# An empty search matches every customer; otherwise it matches the exact ID
# or a case-insensitive substring of the name, email, city or country
SEARCH_CONDITION = (
    "(%(search)s = '' "
    "OR CAST(c.customer_id AS TEXT) = %(search)s "
    "OR c.first_name ILIKE %(pattern)s "
    "OR c.last_name ILIKE %(pattern)s "
    "OR CONCAT(c.first_name, ' ', c.last_name) ILIKE %(pattern)s "
    "OR c.email ILIKE %(pattern)s "
    "OR c.city ILIKE %(pattern)s "
    "OR c.country ILIKE %(pattern)s)"
)

COUNT_CUSTOMERS_SQL = "SELECT COUNT(*) AS total FROM customers c WHERE " + SEARCH_CONDITION

LIST_CUSTOMERS_SQL = (
    "SELECT c.customer_id, c.first_name, c.last_name, c.email, c.phone, c.city, c.country, "
    "c.registration_date, COUNT(o.order_id) AS order_count "
    "FROM customers c "
    "LEFT JOIN orders o ON o.customer_id = c.customer_id "
    "WHERE " + SEARCH_CONDITION + " "
    "GROUP BY c.customer_id "
    "ORDER BY {order_by} "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

GET_CUSTOMER_SQL = (
    "SELECT customer_id, first_name, last_name, email, phone, city, country, registration_date "
    "FROM customers WHERE customer_id = %s"
)


def _search_params(search: str) -> dict:
    """Build parameters for SEARCH_CONDITION, escaping LIKE wildcards typed by the user."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {"search": search, "pattern": f"%{escaped}%"}


def count_customers(search: str = "") -> int:
    """Return how many customers match the search text."""
    return fetch_one(COUNT_CUSTOMERS_SQL, _search_params(search))["total"]


def search_customers(search: str = "", page: int = 1, per_page: int = CUSTOMERS_PER_PAGE,
                     sort: str = "id") -> list:
    """Return one page of customers matching the search text, with their order counts."""
    order_by = SORT_OPTIONS.get(sort, SORT_OPTIONS["id"])[1]
    params = _search_params(search)
    params["limit"] = per_page
    params["offset"] = (max(page, 1) - 1) * per_page
    return fetch_all(LIST_CUSTOMERS_SQL.format(order_by=order_by), params)


def get_customer(customer_id: int):
    """Return a single customer as a dict, or None if it does not exist."""
    return fetch_one(GET_CUSTOMER_SQL, (customer_id,))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@customers_bp.route("/")
def list_customers():
    """Paginated, searchable and sortable customer list."""
    search = request.args.get("q", "").strip()
    sort = request.args.get("sort", "id")
    if sort not in SORT_OPTIONS:
        sort = "id"

    total = count_customers(search)
    total_pages = max(1, ceil(total / CUSTOMERS_PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)

    return render_template(
        "customers/list.html",
        customers=search_customers(search, page, CUSTOMERS_PER_PAGE, sort),
        search=search,
        sort=sort,
        sort_options=SORT_OPTIONS,
        page=page,
        total=total,
        total_pages=total_pages,
    )
