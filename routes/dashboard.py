# Owner: Emirhan Ulu (ulue23)
# Contributors: Çağdaş Candan (littleketto)
from datetime import date

from flask import Blueprint, jsonify, render_template, request
from psycopg2 import errors

from db import fetch_all, fetch_one

dashboard_bp = Blueprint("dashboard", __name__)

LOW_STOCK_THRESHOLD = 10


def _parse_date_range(start_raw: str, end_raw: str) -> tuple:
    """Safely parse optional YYYY-MM-DD start and end date filters."""
    start_date = None
    end_date = None
    for raw, is_start in ((start_raw, True), (end_raw, False)):
        val = (raw or "").strip()
        if not val:
            continue
        try:
            parsed = date.fromisoformat(val)
        except ValueError:
            continue
        if is_start:
            start_date = parsed
        else:
            end_date = parsed
    if start_date and end_date and start_date > end_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


def _get_low_stock_products(threshold: int = LOW_STOCK_THRESHOLD, limit: int = 8) -> tuple:
    """Return (low_stock_products, total_low_stock_count) for products at or below threshold."""
    count_row = fetch_one(
        "SELECT COUNT(*) AS cnt FROM products WHERE stock_quantity <= %s",
        (threshold,),
    ) or {}
    items = fetch_all(
        """
        SELECT
            p.product_id,
            p.stock_code,
            p.product_name,
            p.stock_quantity,
            s.company_name AS supplier_name,
            s.lead_time_days
        FROM products p
        JOIN suppliers s ON s.supplier_id = p.supplier_id
        WHERE p.stock_quantity <= %s
        ORDER BY p.stock_quantity ASC, p.product_name ASC
        LIMIT %s
        """,
        (threshold, limit),
    )
    return items, int(count_row.get("cnt") or 0)


def _get_monthly_sales(start_date=None, end_date=None) -> list:
    """Return monthly revenue and order counts for non-cancelled orders."""
    rows = fetch_all(
        """
        SELECT month, revenue, order_count
        FROM (
            SELECT
                DATE_TRUNC('month', order_date) AS month_start,
                TO_CHAR(DATE_TRUNC('month', order_date), 'YYYY-MM') AS month,
                COALESCE(SUM(total_amount), 0) AS revenue,
                COUNT(*) AS order_count
            FROM orders
            WHERE order_status <> 'Cancelled'
              AND (%s IS NULL OR order_date >= %s::date)
              AND (%s IS NULL OR order_date < (%s::date + INTERVAL '1 day'))
            GROUP BY DATE_TRUNC('month', order_date)
            ORDER BY month_start DESC
            LIMIT 24
        ) AS recent_months
        ORDER BY month_start ASC
        """,
        (start_date, start_date, end_date, end_date),
    )
    return [
        {
            "month": row["month"],
            "revenue": float(row["revenue"] or 0),
            "order_count": int(row["order_count"] or 0),
        }
        for row in rows
    ]


def _get_top_products(limit: int = 8, start_date=None, end_date=None) -> list:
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
          AND (%s IS NULL OR o.order_date >= %s::date)
          AND (%s IS NULL OR o.order_date < (%s::date + INTERVAL '1 day'))
        GROUP BY p.product_id, p.product_name
        ORDER BY units_sold DESC, revenue DESC
        LIMIT %s
        """,
        (start_date, start_date, end_date, end_date, limit),
    )
    return [
        {
            "product_name": row["product_name"],
            "units_sold": int(row["units_sold"] or 0),
            "revenue": float(row["revenue"] or 0),
        }
        for row in rows
    ]


def _get_revenue_by_country(limit: int = 8, start_date=None, end_date=None) -> list:
    """Return non-cancelled order revenue grouped by customer country."""
    rows = fetch_all(
        """
        SELECT
            c.country,
            COUNT(o.order_id) AS order_count,
            ROUND(COALESCE(SUM(o.total_amount), 0), 2) AS revenue
        FROM orders o
        JOIN customers c ON c.customer_id = o.customer_id
        WHERE o.order_status <> 'Cancelled'
          AND (%s IS NULL OR o.order_date >= %s::date)
          AND (%s IS NULL OR o.order_date < (%s::date + INTERVAL '1 day'))
        GROUP BY c.country
        ORDER BY revenue DESC, order_count DESC
        LIMIT %s
        """,
        (start_date, start_date, end_date, end_date, limit),
    )
    return [
        {
            "country": row["country"],
            "order_count": int(row["order_count"] or 0),
            "revenue": float(row["revenue"] or 0),
        }
        for row in rows
    ]


def _get_revenue_by_category(limit: int = 10, start_date=None, end_date=None) -> list:
    """Return non-cancelled sales revenue and units grouped by product category."""
    rows = fetch_all(
        """
        SELECT
            c.category_name,
            COALESCE(SUM(oi.quantity), 0) AS units_sold,
            ROUND(COALESCE(SUM(oi.line_total), 0), 2) AS revenue
        FROM order_items oi
        JOIN products p ON p.product_id = oi.product_id
        JOIN categories c ON c.category_id = p.category_id
        JOIN orders o ON o.order_id = oi.order_id
        WHERE o.order_status <> 'Cancelled'
          AND (%s IS NULL OR o.order_date >= %s::date)
          AND (%s IS NULL OR o.order_date < (%s::date + INTERVAL '1 day'))
        GROUP BY c.category_id, c.category_name
        ORDER BY revenue DESC, units_sold DESC
        LIMIT %s
        """,
        (start_date, start_date, end_date, end_date, limit),
    )
    return [
        {
            "category_name": row["category_name"],
            "units_sold": int(row["units_sold"] or 0),
            "revenue": float(row["revenue"] or 0),
        }
        for row in rows
    ]


def _get_kpis(start_date=None, end_date=None) -> dict:
    """Fetch executive KPI metrics using raw SQL, optionally filtered by date range."""
    revenue_row = fetch_one(
        """
        SELECT
            COALESCE(SUM(CASE WHEN order_status <> 'Cancelled' THEN total_amount ELSE 0 END), 0) AS total_revenue,
            COUNT(*) AS total_orders,
            COUNT(*) FILTER (WHERE order_status IN ('Pending', 'Processing')) AS active_orders,
            COALESCE(AVG(CASE WHEN order_status <> 'Cancelled' THEN total_amount END), 0) AS avg_order_value
        FROM orders
        WHERE (%s IS NULL OR order_date >= %s::date)
          AND (%s IS NULL OR order_date < (%s::date + INTERVAL '1 day'))
        """,
        (start_date, start_date, end_date, end_date),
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


def _get_top_customers_from_view(limit: int = 8) -> list:
    """Query v_customer_lifetime_value for top spending customers."""
    try:
        return fetch_all(
            """
            SELECT
                customer_id,
                full_name,
                country,
                completed_order_count,
                total_spent,
                avg_order_value,
                review_count
            FROM v_customer_lifetime_value
            WHERE completed_order_count > 0
            ORDER BY total_spent DESC, completed_order_count DESC
            LIMIT %s
            """,
            (limit,),
        )
    except errors.UndefinedTable:
        return []


def _get_product_performance_from_view(limit: int = 12) -> list:
    """Query v_product_performance for top revenue products with ratings."""
    try:
        return fetch_all(
            """
            SELECT
                product_id,
                stock_code,
                product_name,
                category_name,
                supplier_name,
                unit_price,
                stock_quantity,
                units_sold,
                total_revenue,
                order_count,
                review_count,
                avg_rating
            FROM v_product_performance
            ORDER BY total_revenue DESC, units_sold DESC
            LIMIT %s
            """,
            (limit,),
        )
    except errors.UndefinedTable:
        return []


def _get_supplier_overview_from_view() -> list:
    """Query v_supplier_overview for supplier inventory value and ratings."""
    try:
        return fetch_all(
            """
            SELECT
                supplier_id,
                company_name,
                country,
                lead_time_days,
                product_count,
                total_stock_units,
                inventory_value,
                low_stock_count,
                avg_product_rating
            FROM v_supplier_overview
            ORDER BY inventory_value DESC, company_name ASC
            """
        )
    except errors.UndefinedTable:
        return []


@dashboard_bp.route("/")
def index():
    """Render the executive dashboard with KPI cards, charts and optional date-range filters."""
    start_date, end_date = _parse_date_range(
        request.args.get("start_date"),
        request.args.get("end_date"),
    )
    kpis = _get_kpis(start_date=start_date, end_date=end_date)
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
        WHERE (%s IS NULL OR o.order_date >= %s::date)
          AND (%s IS NULL OR o.order_date < (%s::date + INTERVAL '1 day'))
        ORDER BY o.order_date DESC, o.order_id DESC
        LIMIT 8
        """,
        (start_date, start_date, end_date, end_date),
    )
    status_breakdown = fetch_all(
        """
        SELECT order_status, COUNT(*) AS order_count
        FROM orders
        WHERE (%s IS NULL OR order_date >= %s::date)
          AND (%s IS NULL OR order_date < (%s::date + INTERVAL '1 day'))
        GROUP BY order_status
        ORDER BY order_count DESC
        """,
        (start_date, start_date, end_date, end_date),
    )
    monthly_sales = _get_monthly_sales(start_date=start_date, end_date=end_date)
    top_products = _get_top_products(start_date=start_date, end_date=end_date)
    country_sales = _get_revenue_by_country(start_date=start_date, end_date=end_date)
    category_sales = _get_revenue_by_category(start_date=start_date, end_date=end_date)
    low_stock_products, low_stock_count = _get_low_stock_products()
    top_customers_ltv = _get_top_customers_from_view(limit=5)

    return render_template(
        "dashboard/index.html",
        kpis=kpis,
        recent_orders=recent_orders,
        status_breakdown=status_breakdown,
        monthly_sales=monthly_sales,
        top_products=top_products,
        country_sales=country_sales,
        category_sales=category_sales,
        start_date=start_date.isoformat() if start_date else "",
        end_date=end_date.isoformat() if end_date else "",
        low_stock_products=low_stock_products,
        low_stock_count=low_stock_count,
        low_stock_threshold=LOW_STOCK_THRESHOLD,
        top_customers_ltv=top_customers_ltv,
    )


@dashboard_bp.route("/views")
def sql_views_summary():
    """Display live results from PostgreSQL analytical SQL views."""
    customers_ltv = _get_top_customers_from_view(limit=15)
    product_perf = _get_product_performance_from_view(limit=15)
    supplier_overview = _get_supplier_overview_from_view()
    return render_template(
        "dashboard/views.html",
        customers_ltv=customers_ltv,
        product_perf=product_perf,
        supplier_overview=supplier_overview,
    )


@dashboard_bp.route("/api/analytics")
def analytics_api():
    """Return JSON analytics payloads for monthly sales, products, countries and categories."""
    start_date, end_date = _parse_date_range(
        request.args.get("start_date"),
        request.args.get("end_date"),
    )
    return jsonify(
        {
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            "monthly_sales": _get_monthly_sales(start_date=start_date, end_date=end_date),
            "top_products": _get_top_products(start_date=start_date, end_date=end_date),
            "country_sales": _get_revenue_by_country(start_date=start_date, end_date=end_date),
            "category_sales": _get_revenue_by_category(start_date=start_date, end_date=end_date),
        }
    )
