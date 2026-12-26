from flask import Blueprint, render_template

from db import fetch_all, fetch_one

dashboard_bp = Blueprint("dashboard", __name__)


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
    return render_template(
        "dashboard/index.html",
        kpis=kpis,
        recent_orders=recent_orders,
        status_breakdown=status_breakdown,
    )
