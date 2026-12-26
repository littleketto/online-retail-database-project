from flask import Blueprint, jsonify, render_template

from db import fetch_all, fetch_one

dashboard_bp = Blueprint("dashboard", __name__)

LOW_STOCK_THRESHOLD = 10


def _get_low_stock_products(threshold: int = LOW_STOCK_THRESHOLD, limit: int = 8) -> tuple:
    """Return (low_stock_products, total_low_stock_count) for products at or below threshold."""
    count_row = fetch_one(
        "SELECT COUNT(*) AS cnt FROM products WHERE stock_quantity <= %s",
        (threshold,),
    ) or {}
    items = fetch_all(
        """
        SELECT product_id, stock_code, product_name, stock_quantity
        FROM products
        WHERE stock_quantity <= %s
        ORDER BY stock_quantity ASC, product_name ASC
        LIMIT %s
        """,
        (threshold, limit),
    )
    return items, int(count_row.get("cnt") or 0)


def _get_monthly_sales() -> list:
    """Return monthly revenue and order counts for non-cancelled orders."""
    rows = fetch_all(
        """
        SELECT
            TO_CHAR(DATE_TRUNC('month', order_date), 'YYYY-MM') AS month,
            COALESCE(SUM(total_amount), 0) AS revenue,
            COUNT(*) AS order_count
        FROM orders
        WHERE order_status <> 'Cancelled'
        GROUP BY DATE_TRUNC('month', order_date)
        ORDER BY DATE_TRUNC('month', order_date) ASC
        LIMIT 12
        """
    )
    return [
        {
            "month": row["month"],
            "revenue": float(row["revenue"] or 0),
            "order_count": int(row["order_count"] or 0),
        }
        for row in rows
    ]


def _get_top_products(limit: int = 8) -> list:
    """Return top selling products by total quantity sold."""
    rows = fetch_all(
        """
        SELECT
            p.product_name,
            COALESCE(SUM(oi.quantity), 0) AS units_sold,
            COALESCE(SUM(oi.line_total), 0) AS revenue
        FROM order_items oi
        JOIN products p ON p.product_id = oi.product_id
        JOIN orders o ON o.order_id = oi.order_id
        WHERE o.order_status <> 'Cancelled'
        GROUP BY p.product_id, p.product_name
        ORDER BY units_sold DESC, revenue DESC
        LIMIT %s
        """,
        (limit,),
    )
    return [
        {
            "product_name": row["product_name"],
            "units_sold": int(row["units_sold"] or 0),
            "revenue": float(row["revenue"] or 0),
        }
        for row in rows
    ]


def _get_kpis() -> dict:
    """Fetch executive KPI metrics using raw SQL."""
    revenue_row = fetch_one(
        """
        SELECT
            COALESCE(SUM(CASE WHEN order_status <> 'Cancelled' THEN total_amount ELSE 0 END), 0) AS total_revenue,
            COUNT(*) AS total_orders,
            COUNT(*) FILTER (WHERE order_status IN ('Pending', 'Processing')) AS active_orders,
            COALESCE(AVG(CASE WHEN order_status <> 'Cancelled' THEN total_amount END), 0) AS avg_order_value
        FROM orders
        """
    ) or {}

    customer_row = fetch_one("SELECT COUNT(*) AS total_customers FROM customers") or {}
    product_row = fetch_one(
        """
        SELECT
            COUNT(*) AS total_products,
            COALESCE(SUM(stock_quantity), 0) AS total_stock_units
        FROM products
        """
    ) or {}

    return {
        "total_revenue": float(revenue_row.get("total_revenue") or 0),
        "total_orders": int(revenue_row.get("total_orders") or 0),
        "active_orders": int(revenue_row.get("active_orders") or 0),
        "avg_order_value": float(revenue_row.get("avg_order_value") or 0),
        "total_customers": int(customer_row.get("total_customers") or 0),
        "total_products": int(product_row.get("total_products") or 0),
        "total_stock_units": int(product_row.get("total_stock_units") or 0),
    }


@dashboard_bp.route("/")
def index():
    """Render the executive dashboard with KPI cards and recent orders."""
    kpis = _get_kpis()
    recent_orders = fetch_all(
        """
        SELECT
            o.order_id,
            o.invoice_no,
            o.order_date,
            o.order_status,
            o.total_amount,
            c.first_name || ' ' || c.last_name AS customer_name
        FROM orders o
        JOIN customers c ON c.customer_id = o.customer_id
        ORDER BY o.order_date DESC, o.order_id DESC
        LIMIT 8
        """
    )
    status_breakdown = fetch_all(
        """
        SELECT order_status, COUNT(*) AS order_count
        FROM orders
        GROUP BY order_status
        ORDER BY order_count DESC
        """
    )
    monthly_sales = _get_monthly_sales()
    top_products = _get_top_products()
    low_stock_products, low_stock_count = _get_low_stock_products()

    return render_template(
        "dashboard/index.html",
        kpis=kpis,
        recent_orders=recent_orders,
        status_breakdown=status_breakdown,
        monthly_sales=monthly_sales,
        top_products=top_products,
        low_stock_products=low_stock_products,
        low_stock_count=low_stock_count,
        low_stock_threshold=LOW_STOCK_THRESHOLD,
    )


@dashboard_bp.route("/api/analytics")
def analytics_api():
    """Return JSON analytics payloads for monthly sales trends and top products."""
    return jsonify(
        {
            "monthly_sales": _get_monthly_sales(),
            "top_products": _get_top_products(),
        }
    )
