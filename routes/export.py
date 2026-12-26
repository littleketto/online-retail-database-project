import csv
import io

from flask import Blueprint, Response, abort, render_template

from db import fetch_all, fetch_one

export_bp = Blueprint("export", __name__, url_prefix="/export")

# Strict static SQL map for all 8 main tables (prevents SQL injection via table name)
EXPORT_TABLES = {
    "customers": {
        "label": "Customers",
        "columns": [
            "customer_id", "first_name", "last_name", "email",
            "phone", "city", "country", "registration_date",
        ],
        "query": """
            SELECT customer_id, first_name, last_name, email,
                   phone, city, country, registration_date
            FROM customers
            ORDER BY customer_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM customers",
    },
    "orders": {
        "label": "Orders",
        "columns": [
            "order_id", "customer_id", "invoice_no", "order_date",
            "order_status", "payment_method", "shipping_address", "total_amount",
        ],
        "query": """
            SELECT order_id, customer_id, invoice_no, order_date,
                   order_status, payment_method, shipping_address, total_amount
            FROM orders
            ORDER BY order_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM orders",
    },
    "categories": {
        "label": "Categories",
        "columns": [
            "category_id", "category_name", "description",
            "department", "tax_rate", "display_order", "is_active",
        ],
        "query": """
            SELECT category_id, category_name, description,
                   department, tax_rate, display_order, is_active
            FROM categories
            ORDER BY category_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM categories",
    },
    "products": {
        "label": "Products",
        "columns": [
            "product_id", "category_id", "supplier_id", "stock_code",
            "product_name", "description", "unit_price", "stock_quantity", "image_filename",
        ],
        "query": """
            SELECT product_id, category_id, supplier_id, stock_code,
                   product_name, description, unit_price, stock_quantity, image_filename
            FROM products
            ORDER BY product_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM products",
    },
    "suppliers": {
        "label": "Suppliers",
        "columns": [
            "supplier_id", "company_name", "contact_name",
            "contact_email", "contact_phone", "country", "lead_time_days",
        ],
        "query": """
            SELECT supplier_id, company_name, contact_name,
                   contact_email, contact_phone, country, lead_time_days
            FROM suppliers
            ORDER BY supplier_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM suppliers",
    },
    "shipments": {
        "label": "Shipments",
        "columns": [
            "shipment_id", "order_id", "carrier_name", "tracking_number",
            "shipping_date", "estimated_delivery", "shipping_cost", "shipment_status",
        ],
        "query": """
            SELECT shipment_id, order_id, carrier_name, tracking_number,
                   shipping_date, estimated_delivery, shipping_cost, shipment_status
            FROM shipments
            ORDER BY shipment_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM shipments",
    },
    "order_items": {
        "label": "Order Items",
        "columns": [
            "item_id", "order_id", "product_id", "quantity",
            "unit_price", "discount_rate", "line_total", "item_notes",
        ],
        "query": """
            SELECT item_id, order_id, product_id, quantity,
                   unit_price, discount_rate, line_total, item_notes
            FROM order_items
            ORDER BY item_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM order_items",
    },
    "reviews": {
        "label": "Reviews",
        "columns": [
            "review_id", "product_id", "customer_id", "rating",
            "review_title", "review_text", "review_date", "is_approved",
        ],
        "query": """
            SELECT review_id, product_id, customer_id, rating,
                   review_title, review_text, review_date, is_approved
            FROM reviews
            ORDER BY review_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM reviews",
    },
    "payments": {
        "label": "Payments",
        "columns": [
            "payment_id", "order_id", "customer_id", "transaction_ref",
            "payment_date", "amount", "currency", "payment_status", "notes",
        ],
        "query": """
            SELECT payment_id, order_id, customer_id, transaction_ref,
                   payment_date, amount, currency, payment_status, notes
            FROM payments
            ORDER BY payment_id ASC
        """,
        "count_query": "SELECT COUNT(*) AS cnt FROM payments",
    },
}


@export_bp.route("/")
def export_index():
    """Show a download center for all 8 main tables."""
    tables = []
    for key, spec in EXPORT_TABLES.items():
        row = fetch_one(spec["count_query"])
        tables.append(
            {
                "name": key,
                "label": spec["label"],
                "row_count": row["cnt"] if row else 0,
            }
        )
    return render_template("export/index.html", tables=tables)


@export_bp.route("/<string:table_name>.csv")
@export_bp.route("/<string:table_name>")
def export_table_csv(table_name: str):
    """Export the requested main table as a downloadable CSV file using raw SQL."""
    spec = EXPORT_TABLES.get(table_name.lower())
    if spec is None:
        abort(404)

    rows = fetch_all(spec["query"])
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=spec["columns"], extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)

    csv_data = output.getvalue()
    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{table_name.lower()}.csv"'
        },
    )
