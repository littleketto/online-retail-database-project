# Owner: Emirhan Ulu (ulue23)
# Contributors: Özkan Öztürk (ozturkom22)
import csv
from datetime import date, datetime
from decimal import Decimal
import io
import json

from flask import Blueprint, Response, abort, render_template, request

from db import fetch_all, fetch_one
from routes.auth import role_required

export_bp = Blueprint("export", __name__, url_prefix="/export")

# Bulk downloads contain customer and payment data, so viewers are excluded.
EXPORT_ROLES = ("admin", "staff")

# Strict static SQL map for all 9 main tables (prevents SQL injection via table/column names)
EXPORT_TABLES = {
    "customers": {
        "label": "Customers",
        "icon": "bi-people",
        "columns": [
            "customer_id", "first_name", "last_name", "email",
            "phone", "city", "country", "registration_date",
        ],
        "order_by": "customer_id ASC",
        "search_columns": ["first_name", "last_name", "email", "city", "country"],
        "count_query": "SELECT COUNT(*) AS cnt FROM customers",
    },
    "orders": {
        "label": "Orders",
        "icon": "bi-receipt",
        "columns": [
            "order_id", "customer_id", "invoice_no", "order_date",
            "order_status", "payment_method", "shipping_address", "total_amount",
        ],
        "order_by": "order_id ASC",
        "search_columns": ["invoice_no", "payment_method", "shipping_address"],
        "status_column": "order_status",
        "status_options": ["Pending", "Processing", "Shipped", "Delivered", "Cancelled"],
        "count_query": "SELECT COUNT(*) AS cnt FROM orders",
    },
    "categories": {
        "label": "Categories",
        "icon": "bi-tags",
        "columns": [
            "category_id", "category_name", "description",
            "department", "tax_rate", "display_order", "is_active",
        ],
        "order_by": "category_id ASC",
        "search_columns": ["category_name", "description", "department"],
        "status_column": "is_active",
        "status_options": ["true", "false"],
        "count_query": "SELECT COUNT(*) AS cnt FROM categories",
    },
    "products": {
        "label": "Products",
        "icon": "bi-box-seam",
        "columns": [
            "product_id", "category_id", "supplier_id", "stock_code",
            "product_name", "description", "unit_price", "stock_quantity",
        ],
        "order_by": "product_id ASC",
        "search_columns": ["stock_code", "product_name", "description"],
        "count_query": "SELECT COUNT(*) AS cnt FROM products",
    },
    "suppliers": {
        "label": "Suppliers",
        "icon": "bi-building",
        "columns": [
            "supplier_id", "company_name", "contact_name",
            "contact_email", "contact_phone", "country", "lead_time_days",
        ],
        "order_by": "supplier_id ASC",
        "search_columns": ["company_name", "contact_name", "contact_email", "country"],
        "count_query": "SELECT COUNT(*) AS cnt FROM suppliers",
    },
    "shipments": {
        "label": "Shipments",
        "icon": "bi-truck",
        "columns": [
            "shipment_id", "order_id", "carrier_name", "tracking_number",
            "shipping_date", "estimated_delivery", "shipping_cost", "shipment_status",
        ],
        "order_by": "shipment_id ASC",
        "search_columns": ["carrier_name", "tracking_number"],
        "status_column": "shipment_status",
        "status_options": ["Preparing", "In Transit", "Delivered", "Returned"],
        "count_query": "SELECT COUNT(*) AS cnt FROM shipments",
    },
    "order_items": {
        "label": "Order Items",
        "icon": "bi-list-check",
        "columns": [
            "item_id", "order_id", "product_id", "quantity",
            "unit_price", "discount_rate", "line_total", "item_notes",
        ],
        "order_by": "item_id ASC",
        "search_columns": ["item_notes"],
        "count_query": "SELECT COUNT(*) AS cnt FROM order_items",
    },
    "reviews": {
        "label": "Reviews",
        "icon": "bi-star",
        "columns": [
            "review_id", "product_id", "customer_id", "rating",
            "review_title", "review_text", "review_date", "is_approved",
        ],
        "order_by": "review_id ASC",
        "search_columns": ["review_title", "review_text"],
        "status_column": "is_approved",
        "status_options": ["true", "false"],
        "count_query": "SELECT COUNT(*) AS cnt FROM reviews",
    },
    "payments": {
        "label": "Payments",
        "icon": "bi-credit-card",
        "columns": [
            "payment_id", "order_id", "customer_id", "transaction_ref",
            "payment_date", "amount", "currency", "payment_status", "notes",
        ],
        "order_by": "payment_id ASC",
        "search_columns": ["transaction_ref", "currency", "notes"],
        "status_column": "payment_status",
        "status_options": ["Pending", "Completed", "Failed", "Refunded"],
        "count_query": "SELECT COUNT(*) AS cnt FROM payments",
    },
}


def _parse_limit(raw_limit: str | None) -> int | None:
    """Parse an optional positive integer row limit."""
    raw = (raw_limit or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return min(value, 50000)


def _fetch_export_rows(table_key: str, search: str = "", status: str = "", limit: int | None = None):
    """Fetch rows for an export table with optional parameterized search, status, and limit filters."""
    spec = EXPORT_TABLES[table_key]
    cols_sql = ", ".join(spec["columns"])
    where_clauses = []
    params = {}

    search = (search or "").strip()
    if search and spec.get("search_columns"):
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["pattern"] = f"%{escaped}%"
        or_parts = [f"COALESCE(CAST({col} AS TEXT), '') ILIKE %(pattern)s" for col in spec["search_columns"]]
        where_clauses.append("(" + " OR ".join(or_parts) + ")")

    status = (status or "").strip()
    status_col = spec.get("status_column")
    valid_statuses = spec.get("status_options") or []
    applied_status = ""
    if status and status_col and status in valid_statuses:
        applied_status = status
        if status in ("true", "false"):
            params["status"] = status == "true"
        else:
            params["status"] = status
        where_clauses.append(f"{status_col} = %(status)s")

    sql = f"SELECT {cols_sql} FROM {table_key}"
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    sql += f" ORDER BY {spec['order_by']}"
    if limit is not None:
        params["limit"] = limit
        sql += " LIMIT %(limit)s"

    rows = fetch_all(sql, params or None)
    applied_filters = {}
    if search:
        applied_filters["q"] = search
    if applied_status:
        applied_filters["status"] = applied_status
    if limit is not None:
        applied_filters["limit"] = limit
    return rows, applied_filters


def _json_default(value):
    """Serialize Decimal and date/datetime objects for JSON output."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


@export_bp.route("/")
@role_required(*EXPORT_ROLES)
def export_index():
    """Show a unified CSV and JSON download center for all 9 database tables."""
    tables = []
    total_rows = 0
    for key, spec in EXPORT_TABLES.items():
        row = fetch_one(spec["count_query"])
        cnt = row["cnt"] if row else 0
        total_rows += cnt
        tables.append(
            {
                "name": key,
                "label": spec["label"],
                "icon": spec.get("icon", "bi-table"),
                "row_count": cnt,
                "column_count": len(spec["columns"]),
                "status_options": spec.get("status_options", []),
            }
        )
    return render_template("export/index.html", tables=tables, total_rows=total_rows)


@export_bp.route("/<string:table_name>.csv")
@export_bp.route("/<string:table_name>")
@role_required(*EXPORT_ROLES)
def export_table_csv(table_name: str):
    """Export the requested table as a downloadable UTF-8 CSV file using raw SQL."""
    key = table_name.lower()
    spec = EXPORT_TABLES.get(key)
    if spec is None:
        abort(404)

    search = request.args.get("q", "")
    status = request.args.get("status", "")
    limit = _parse_limit(request.args.get("limit"))

    rows, _ = _fetch_export_rows(key, search=search, status=status, limit=limit)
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
            "Content-Disposition": f'attachment; filename="{key}.csv"'
        },
    )


@export_bp.route("/<string:table_name>.json")
@role_required(*EXPORT_ROLES)
def export_table_json(table_name: str):
    """Export the requested table as a downloadable UTF-8 JSON file using raw SQL."""
    key = table_name.lower()
    spec = EXPORT_TABLES.get(key)
    if spec is None:
        abort(404)

    search = request.args.get("q", "")
    status = request.args.get("status", "")
    limit = _parse_limit(request.args.get("limit"))

    rows, applied_filters = _fetch_export_rows(key, search=search, status=status, limit=limit)
    payload = {
        "table": key,
        "label": spec["label"],
        "count": len(rows),
        "filters": applied_filters,
        "data": [dict(row) for row in rows],
    }
    json_data = json.dumps(payload, indent=2, ensure_ascii=False, default=_json_default)
    return Response(
        json_data,
        mimetype="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{key}.json"'
        },
    )
