# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23)
"""Advanced SQL analytics module: Window Functions, CTEs, HAVING, and Subqueries."""
import threading
import time

from flask import Blueprint, render_template, request

from db import fetch_all

analytics_bp = Blueprint("analytics", __name__, url_prefix="/analytics")

ANALYTICS_CACHE_TTL_SECONDS = 30.0
_analytics_cache = {}
_analytics_cache_lock = threading.Lock()


def _cached_analytics(key, loader):
    """Short-lived TTL cache for heavy analytics aggregations (C4)."""
    now = time.monotonic()
    with _analytics_cache_lock:
        entry = _analytics_cache.get(key)
        if entry is not None and entry[0] > now:
            return entry[1]
    value = loader()
    with _analytics_cache_lock:
        _analytics_cache[key] = (now + ANALYTICS_CACHE_TTL_SECONDS, value)
    return value


# ---------------------------------------------------------------------------
# Non-trivial Raw SQL queries (PostgreSQL 16)
# ---------------------------------------------------------------------------

# 1. CTE + Window Functions (RANK, SUM OVER for revenue share %) + Stored Function
TOP_CUSTOMERS_RANKED_SQL = """
WITH customer_spend AS (
    SELECT
        c.customer_id,
        c.first_name || ' ' || c.last_name AS full_name,
        c.country,
        COUNT(o.order_id) AS order_count,
        COALESCE(SUM(o.total_amount), 0.00) AS total_spent,
        ROUND(COALESCE(AVG(o.total_amount), 0.00), 2) AS avg_order_value
    FROM customers c
    JOIN orders o ON o.customer_id = c.customer_id
    WHERE o.order_status <> 'Cancelled'
    GROUP BY c.customer_id, c.first_name, c.last_name, c.country
)
SELECT
    RANK() OVER (ORDER BY total_spent DESC) AS spend_rank,
    customer_id,
    full_name,
    country,
    order_count,
    total_spent,
    avg_order_value,
    ROUND(
        total_spent * 100.0 / NULLIF(SUM(total_spent) OVER (), 0),
        2
    ) AS revenue_share_pct,
    fn_customer_tier(customer_id) AS loyalty_tier
FROM customer_spend
ORDER BY spend_rank ASC, customer_id ASC
LIMIT %s
"""

# 2. CTE + Running Cumulative Revenue (SUM OVER) + Month-over-Month Growth (LAG OVER)
MONTHLY_CUMULATIVE_REVENUE_SQL = """
WITH monthly AS (
    SELECT
        DATE_TRUNC('month', order_date) AS month_start,
        TO_CHAR(DATE_TRUNC('month', order_date), 'YYYY-MM') AS month_label,
        COUNT(*) AS order_count,
        ROUND(COALESCE(SUM(total_amount), 0.00), 2) AS monthly_revenue
    FROM orders
    WHERE order_status <> 'Cancelled'
    GROUP BY DATE_TRUNC('month', order_date)
)
SELECT
    month_label,
    order_count,
    monthly_revenue,
    ROUND(
        SUM(monthly_revenue) OVER (ORDER BY month_start ASC),
        2
    ) AS cumulative_revenue,
    ROUND(
        monthly_revenue - LAG(monthly_revenue) OVER (ORDER BY month_start ASC),
        2
    ) AS mom_delta
FROM monthly
ORDER BY month_start ASC
"""

# 3. Multi-table JOIN + GROUP BY + HAVING threshold + pre-aggregated ratings
CATEGORY_PERFORMANCE_HAVING_SQL = """
SELECT
    c.category_id,
    c.category_name,
    c.department,
    COUNT(DISTINCT p.product_id) AS active_products,
    COUNT(DISTINCT o.order_id) AS order_count,
    COALESCE(SUM(oi.quantity), 0) AS units_sold,
    ROUND(COALESCE(SUM(oi.line_total), 0.00), 2) AS category_revenue,
    rev.avg_rating,
    COALESCE(rev.review_count, 0) AS review_count
FROM categories c
JOIN products p ON p.category_id = c.category_id
JOIN order_items oi ON oi.product_id = p.product_id
JOIN orders o ON o.order_id = oi.order_id AND o.order_status <> 'Cancelled'
LEFT JOIN (
    SELECT
        p2.category_id,
        COUNT(r.review_id) AS review_count,
        ROUND(AVG(r.rating)::NUMERIC, 2) AS avg_rating
    FROM products p2
    JOIN reviews r ON r.product_id = p2.product_id
    WHERE r.is_approved = TRUE
    GROUP BY p2.category_id
) rev ON rev.category_id = c.category_id
GROUP BY c.category_id, c.category_name, c.department, rev.avg_rating, rev.review_count
HAVING COUNT(DISTINCT o.order_id) >= %s
ORDER BY category_revenue DESC, units_sold DESC
"""

# 4. Scalar Subquery comparison: products outperforming the catalog average product revenue
ABOVE_AVG_PRODUCTS_SUBQUERY_SQL = """
SELECT
    p.product_id,
    p.stock_code,
    p.product_name,
    c.category_name,
    s.company_name AS supplier_name,
    SUM(oi.quantity) AS units_sold,
    ROUND(SUM(oi.line_total), 2) AS product_revenue
FROM products p
JOIN categories c ON c.category_id = p.category_id
JOIN suppliers s ON s.supplier_id = p.supplier_id
JOIN order_items oi ON oi.product_id = p.product_id
JOIN orders o ON o.order_id = oi.order_id
WHERE o.order_status <> 'Cancelled'
GROUP BY p.product_id, p.stock_code, p.product_name, c.category_name, s.company_name
HAVING SUM(oi.line_total) > (
    SELECT COALESCE(AVG(prod_rev), 0)
    FROM (
        SELECT SUM(oi2.line_total) AS prod_rev
        FROM order_items oi2
        JOIN orders o2 ON o2.order_id = oi2.order_id
        WHERE o2.order_status <> 'Cancelled'
        GROUP BY oi2.product_id
    ) sub
)
ORDER BY product_revenue DESC
LIMIT %s
"""


def get_top_customers_ranked(limit: int = 10) -> list:
    """Return top customers ranked by lifetime spend with revenue share percentage."""
    return fetch_all(TOP_CUSTOMERS_RANKED_SQL, (limit,))


def get_monthly_cumulative_revenue() -> list:
    """Return monthly revenue with cumulative running total and month-over-month delta."""
    return fetch_all(MONTHLY_CUMULATIVE_REVENUE_SQL)


def get_category_performance(min_orders: int = 1) -> list:
    """Return categories meeting the minimum order count HAVING threshold."""
    return fetch_all(CATEGORY_PERFORMANCE_HAVING_SQL, (max(min_orders, 1),))


def get_above_average_products(limit: int = 12) -> list:
    """Return products whose total revenue exceeds the catalog average."""
    return fetch_all(ABOVE_AVG_PRODUCTS_SUBQUERY_SQL, (limit,))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@analytics_bp.route("/")
def analytics_index():
    """Render live results from non-trivial PostgreSQL analytical queries."""
    raw_min = (request.args.get("min_orders") or "1").strip()
    try:
        min_orders = max(int(raw_min), 1)
    except ValueError:
        min_orders = 1

    top_customers = _cached_analytics(("top_customers", 10), lambda: get_top_customers_ranked(limit=10))
    monthly_cumulative = _cached_analytics(("monthly_cumulative",), get_monthly_cumulative_revenue)
    category_performance = _cached_analytics(
        ("category_performance", min_orders), lambda: get_category_performance(min_orders=min_orders)
    )
    above_avg_products = _cached_analytics(("above_avg_products", 12), lambda: get_above_average_products(limit=12))

    return render_template(
        "analytics/index.html",
        min_orders=min_orders,
        top_customers=top_customers,
        monthly_cumulative=monthly_cumulative,
        category_performance=category_performance,
        above_avg_products=above_avg_products,
        sql_snippets={
            "customers": TOP_CUSTOMERS_RANKED_SQL.strip(),
            "monthly": MONTHLY_CUMULATIVE_REVENUE_SQL.strip(),
            "categories": CATEGORY_PERFORMANCE_HAVING_SQL.strip(),
            "products": ABOVE_AVG_PRODUCTS_SUBQUERY_SQL.strip(),
        },
    )
