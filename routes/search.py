# Owner: Çağdaş Candan (littleketto)
"""Global cross-table search module: parameterized raw SQL search across 5 main entities."""
from flask import Blueprint, render_template, request

from db import fetch_all

search_bp = Blueprint("search", __name__, url_prefix="/search")

VALID_SCOPES = ("all", "customers", "products", "orders", "suppliers", "payments")
RESULTS_PER_TABLE = 10


# ---------------------------------------------------------------------------
# Raw SQL queries (parameterized, wildcard-escaped ILIKE)
# ---------------------------------------------------------------------------

SEARCH_CUSTOMERS_SQL = """
SELECT
    c.customer_id,
    c.first_name,
    c.last_name,
    c.email,
    c.city,
    c.country,
    fn_customer_tier(c.customer_id) AS customer_tier
FROM customers c
WHERE CAST(c.customer_id AS TEXT) = %(exact)s
   OR c.first_name ILIKE %(pattern)s
   OR c.last_name ILIKE %(pattern)s
   OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s
   OR c.email ILIKE %(pattern)s
   OR COALESCE(c.city, '') ILIKE %(pattern)s
   OR c.country ILIKE %(pattern)s
ORDER BY c.last_name ASC, c.first_name ASC
LIMIT %(limit)s
"""

SEARCH_PRODUCTS_SQL = """
SELECT
    p.product_id,
    p.stock_code,
    p.product_name,
    p.unit_price,
    p.stock_quantity,
    c.category_name
FROM products p
JOIN categories c ON c.category_id = p.category_id
WHERE p.stock_code ILIKE %(pattern)s
   OR p.product_name ILIKE %(pattern)s
   OR COALESCE(p.description, '') ILIKE %(pattern)s
   OR c.category_name ILIKE %(pattern)s
ORDER BY p.product_name ASC
LIMIT %(limit)s
"""

SEARCH_ORDERS_SQL = """
SELECT
    o.order_id,
    o.invoice_no,
    o.order_date,
    o.order_status,
    o.total_amount,
    c.customer_id,
    c.first_name || ' ' || c.last_name AS customer_name
FROM orders o
JOIN customers c ON c.customer_id = o.customer_id
WHERE o.invoice_no ILIKE %(pattern)s
   OR o.order_status ILIKE %(pattern)s
   OR o.shipping_address ILIKE %(pattern)s
   OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s
ORDER BY o.order_date DESC, o.order_id DESC
LIMIT %(limit)s
"""

SEARCH_SUPPLIERS_SQL = """
SELECT
    supplier_id,
    company_name,
    contact_name,
    contact_email,
    country,
    lead_time_days
FROM suppliers
WHERE company_name ILIKE %(pattern)s
   OR contact_name ILIKE %(pattern)s
   OR contact_email ILIKE %(pattern)s
   OR country ILIKE %(pattern)s
ORDER BY company_name ASC
LIMIT %(limit)s
"""

SEARCH_PAYMENTS_SQL = """
SELECT
    pay.payment_id,
    pay.transaction_ref,
    pay.amount,
    pay.currency,
    pay.payment_status,
    pay.payment_date,
    o.order_id,
    o.invoice_no,
    c.first_name || ' ' || c.last_name AS customer_name
FROM payments pay
JOIN orders o ON o.order_id = pay.order_id
JOIN customers c ON c.customer_id = pay.customer_id
WHERE pay.transaction_ref ILIKE %(pattern)s
   OR pay.payment_status ILIKE %(pattern)s
   OR pay.currency ILIKE %(pattern)s
   OR o.invoice_no ILIKE %(pattern)s
   OR (c.first_name || ' ' || c.last_name) ILIKE %(pattern)s
ORDER BY pay.payment_date DESC, pay.payment_id DESC
LIMIT %(limit)s
"""


def _build_params(query: str, limit: int = RESULTS_PER_TABLE) -> dict:
    """Escape LIKE wildcards and build parameterized query dict."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "exact": query,
        "pattern": f"%{escaped}%",
        "limit": limit,
    }


def run_global_search(query: str, scope: str = "all") -> dict:
    """Execute cross-table raw SQL searches and return grouped results."""
    results = {
        "customers": [],
        "products": [],
        "orders": [],
        "suppliers": [],
        "payments": [],
    }
    if not query:
        return results

    params = _build_params(query)
    if scope in ("all", "customers"):
        results["customers"] = fetch_all(SEARCH_CUSTOMERS_SQL, params)
    if scope in ("all", "products"):
        results["products"] = fetch_all(SEARCH_PRODUCTS_SQL, params)
    if scope in ("all", "orders"):
        results["orders"] = fetch_all(SEARCH_ORDERS_SQL, params)
    if scope in ("all", "suppliers"):
        results["suppliers"] = fetch_all(SEARCH_SUPPLIERS_SQL, params)
    if scope in ("all", "payments"):
        results["payments"] = fetch_all(SEARCH_PAYMENTS_SQL, params)
    return results


@search_bp.route("/")
def global_search():
    """Render cross-table search results grouped by entity."""
    query = (request.args.get("q") or "").strip()
    scope = (request.args.get("scope") or "all").strip().lower()
    if scope not in VALID_SCOPES:
        scope = "all"

    results = run_global_search(query, scope=scope)
    counts = {key: len(rows) for key, rows in results.items()}
    total_matches = sum(counts.values())

    return render_template(
        "search/results.html",
        query=query,
        scope=scope,
        results=results,
        counts=counts,
        total_matches=total_matches,
        limit_per_table=RESULTS_PER_TABLE,
    )
