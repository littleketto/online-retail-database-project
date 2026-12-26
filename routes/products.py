"""Products module: raw SQL queries and Flask routes for the products table."""
from decimal import Decimal, InvalidOperation
from math import ceil
import os
import uuid

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for
import psycopg2
from psycopg2 import errors
from werkzeug.utils import secure_filename

from config import Config
from db import execute_query, fetch_all, fetch_one

products_bp = Blueprint("products", __name__, url_prefix="/products")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# Optional category_id, supplier_id, and free-text search across product/category/supplier
PRODUCT_FILTER = (
    "(%(category_id)s IS NULL OR p.category_id = %(category_id)s) "
    "AND (%(supplier_id)s IS NULL OR p.supplier_id = %(supplier_id)s) "
    "AND (%(search)s = '' "
    "OR p.stock_code ILIKE %(pattern)s "
    "OR p.product_name ILIKE %(pattern)s "
    "OR COALESCE(p.description, '') ILIKE %(pattern)s "
    "OR c.category_name ILIKE %(pattern)s "
    "OR s.company_name ILIKE %(pattern)s)"
)

COUNT_PRODUCTS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "JOIN suppliers s ON s.supplier_id = p.supplier_id "
    "WHERE " + PRODUCT_FILTER
)

LIST_PRODUCTS_SQL = (
    "SELECT p.product_id, p.category_id, p.supplier_id, p.stock_code, "
    "p.product_name, p.description, p.unit_price, p.stock_quantity, "
    "p.image_filename, pi.file_size AS blob_size, pi.mime_type AS blob_mime, "
    "c.category_name, c.department, s.company_name AS supplier_name "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "JOIN suppliers s ON s.supplier_id = p.supplier_id "
    "LEFT JOIN product_images pi ON pi.product_id = p.product_id "
    "WHERE " + PRODUCT_FILTER + " "
    "ORDER BY p.product_name ASC, p.product_id ASC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

GET_PRODUCT_SQL = (
    "SELECT p.product_id, p.category_id, p.supplier_id, p.stock_code, "
    "p.product_name, p.description, p.unit_price, p.stock_quantity, "
    "p.image_filename, pi.file_size AS blob_size, pi.mime_type AS blob_mime, "
    "c.category_name, c.department, c.tax_rate, "
    "s.company_name AS supplier_name, s.country AS supplier_country, "
    "s.lead_time_days, s.contact_email AS supplier_email "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "JOIN suppliers s ON s.supplier_id = p.supplier_id "
    "LEFT JOIN product_images pi ON pi.product_id = p.product_id "
    "WHERE p.product_id = %s"
)

PRODUCT_SALES_STATS_SQL = (
    "SELECT "
    "COALESCE(SUM(oi.quantity), 0) AS units_sold, "
    "COALESCE(SUM(oi.line_total), 0.00) AS total_revenue, "
    "COUNT(DISTINCT oi.order_id) AS order_count, "
    "MAX(o.order_date) AS last_sold_at "
    "FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id "
    "WHERE oi.product_id = %s AND o.order_status <> 'Cancelled'"
)

PRODUCT_REVIEW_STATS_SQL = (
    "SELECT "
    "COUNT(*) AS total_reviews, "
    "COUNT(*) FILTER (WHERE is_approved = TRUE) AS approved_reviews, "
    "ROUND(AVG(rating) FILTER (WHERE is_approved = TRUE)::NUMERIC, 2) AS avg_rating "
    "FROM reviews WHERE product_id = %s"
)

PRODUCT_REVIEWS_SQL = (
    "SELECT r.review_id, r.customer_id, r.rating, r.review_title, r.review_text, "
    "r.review_date, r.is_approved, c.first_name, c.last_name, c.country "
    "FROM reviews r "
    "JOIN customers c ON c.customer_id = r.customer_id "
    "WHERE r.product_id = %s "
    "ORDER BY r.review_date DESC, r.review_id DESC "
    "LIMIT 20"
)

PRODUCT_RECENT_ORDERS_SQL = (
    "SELECT oi.item_id, oi.order_id, oi.quantity, oi.unit_price, oi.discount_rate, oi.line_total, "
    "o.invoice_no, o.order_date, o.order_status, "
    "c.customer_id, c.first_name, c.last_name "
    "FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id "
    "JOIN customers c ON c.customer_id = o.customer_id "
    "WHERE oi.product_id = %s "
    "ORDER BY o.order_date DESC, oi.item_id DESC "
    "LIMIT 10"
)

GET_PRODUCT_BLOB_SQL = (
    "SELECT filename, mime_type, file_size, image_data "
    "FROM product_images WHERE product_id = %s"
)

UPSERT_PRODUCT_BLOB_SQL = (
    "INSERT INTO product_images (product_id, filename, mime_type, file_size, image_data) "
    "VALUES (%(product_id)s, %(filename)s, %(mime_type)s, %(file_size)s, %(image_data)s) "
    "ON CONFLICT (product_id) DO UPDATE SET "
    "filename = EXCLUDED.filename, mime_type = EXCLUDED.mime_type, "
    "file_size = EXCLUDED.file_size, image_data = EXCLUDED.image_data, "
    "uploaded_at = CURRENT_TIMESTAMP"
)

DELETE_PRODUCT_BLOB_SQL = "DELETE FROM product_images WHERE product_id = %s"

PRODUCT_STOCK_CODE_TAKEN_SQL = (
    "SELECT 1 AS taken FROM products "
    "WHERE LOWER(stock_code) = LOWER(%s) AND (%s IS NULL OR product_id <> %s)"
)

PRODUCT_ORDER_ITEM_COUNT_SQL = (
    "SELECT COUNT(*) AS total FROM order_items WHERE product_id = %s"
)

LIST_CATEGORY_OPTIONS_SQL = (
    "SELECT category_id, category_name, department "
    "FROM categories "
    "ORDER BY department ASC, display_order ASC, category_name ASC"
)

LIST_SUPPLIER_OPTIONS_SQL = (
    "SELECT supplier_id, company_name, country "
    "FROM suppliers "
    "ORDER BY company_name ASC"
)

INSERT_PRODUCT_SQL = (
    "INSERT INTO products "
    "(category_id, supplier_id, stock_code, product_name, description, "
    "unit_price, stock_quantity, image_filename) "
    "VALUES (%(category_id)s, %(supplier_id)s, %(stock_code)s, %(product_name)s, "
    "%(description)s, %(unit_price)s, %(stock_quantity)s, %(image_filename)s) "
    "RETURNING product_id"
)

UPDATE_PRODUCT_SQL = (
    "UPDATE products SET "
    "category_id = %(category_id)s, supplier_id = %(supplier_id)s, "
    "stock_code = %(stock_code)s, product_name = %(product_name)s, "
    "description = %(description)s, unit_price = %(unit_price)s, "
    "stock_quantity = %(stock_quantity)s, image_filename = %(image_filename)s "
    "WHERE product_id = %(product_id)s"
)

ADJUST_PRODUCT_STOCK_SQL = (
    "UPDATE products SET stock_quantity = stock_quantity + %s "
    "WHERE product_id = %s AND stock_quantity + %s >= 0 "
    "RETURNING stock_quantity"
)

DELETE_PRODUCT_SQL = "DELETE FROM products WHERE product_id = %s"


def _filter_params(search: str = "", category_id: int = None, supplier_id: int = None) -> dict:
    """Build parameters for PRODUCT_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "category_id": category_id,
        "supplier_id": supplier_id,
    }


def count_products(search: str = "", category_id: int = None, supplier_id: int = None) -> int:
    """Return how many products match the given filters."""
    return fetch_one(COUNT_PRODUCTS_SQL, _filter_params(search, category_id, supplier_id))["total"]


def list_products_page(
    search: str = "",
    category_id: int = None,
    supplier_id: int = None,
    limit: int = 20,
    offset: int = 0,
) -> list:
    """Return a page of products joined with category and supplier details."""
    params = _filter_params(search, category_id, supplier_id)
    params.update({"limit": limit, "offset": offset})
    return fetch_all(LIST_PRODUCTS_SQL, params)


def get_product(product_id: int):
    """Return a single product joined with category and supplier names, or None."""
    return fetch_one(GET_PRODUCT_SQL, (product_id,))


def is_stock_code_taken(stock_code: str, exclude_id: int = None) -> bool:
    """Check whether another product already uses this stock code (case-insensitive)."""
    return fetch_one(PRODUCT_STOCK_CODE_TAKEN_SQL, (stock_code, exclude_id, exclude_id)) is not None


def get_product_order_item_count(product_id: int) -> int:
    """Return how many order_items rows reference this product."""
    return fetch_one(PRODUCT_ORDER_ITEM_COUNT_SQL, (product_id,))["total"]


def get_product_sales_stats(product_id: int) -> dict:
    """Return non-cancelled units sold, revenue, order count and last sale date."""
    return fetch_one(PRODUCT_SALES_STATS_SQL, (product_id,)) or {}


def get_product_review_stats(product_id: int) -> dict:
    """Return total/approved review counts and average approved rating."""
    return fetch_one(PRODUCT_REVIEW_STATS_SQL, (product_id,)) or {}


def list_product_reviews(product_id: int) -> list:
    """Return recent customer reviews for a product."""
    return fetch_all(PRODUCT_REVIEWS_SQL, (product_id,))


def list_product_recent_orders(product_id: int) -> list:
    """Return recent order line items containing this product."""
    return fetch_all(PRODUCT_RECENT_ORDERS_SQL, (product_id,))


def list_category_options() -> list:
    """Return all categories ordered for dropdown selectors."""
    return fetch_all(LIST_CATEGORY_OPTIONS_SQL)


def list_supplier_options() -> list:
    """Return all suppliers ordered for dropdown selectors."""
    return fetch_all(LIST_SUPPLIER_OPTIONS_SQL)


def get_product_blob(product_id: int):
    """Fetch stored BYTEA image record for a product, or None."""
    return fetch_one(GET_PRODUCT_BLOB_SQL, (product_id,))


def save_product_blob(product_id: int, blob: dict) -> None:
    """Insert or replace a product's binary image in PostgreSQL product_images."""
    execute_query(
        UPSERT_PRODUCT_BLOB_SQL,
        {
            "product_id": product_id,
            "filename": blob["filename"],
            "mime_type": blob["mime_type"],
            "file_size": blob["file_size"],
            "image_data": psycopg2.Binary(blob["image_data"]),
        },
    )


def delete_product_blob(product_id: int) -> None:
    """Remove any stored BYTEA image for the given product."""
    execute_query(DELETE_PRODUCT_BLOB_SQL, (product_id,))


# ---------------------------------------------------------------------------
# Form validation & BLOB image helpers
# ---------------------------------------------------------------------------

MIME_TYPES_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MAX_BLOB_SIZE = 5 * 1024 * 1024


def _read_uploaded_image_blob(uploaded_file):
    """Read raw bytes and metadata from an uploaded image for PostgreSQL BYTEA storage."""
    if not uploaded_file or not uploaded_file.filename:
        return None

    original_name = secure_filename(uploaded_file.filename)
    if not original_name or not _is_allowed_image(original_name):
        return None

    _, ext = os.path.splitext(original_name)
    mime_type = MIME_TYPES_BY_EXT.get(ext.lower())
    if not mime_type:
        return None

    raw_bytes = uploaded_file.read()
    if uploaded_file.stream and hasattr(uploaded_file.stream, "seek"):
        uploaded_file.stream.seek(0)

    file_size = len(raw_bytes)
    if file_size == 0 or file_size > MAX_BLOB_SIZE:
        return None

    return {
        "filename": original_name[:255],
        "mime_type": mime_type,
        "file_size": file_size,
        "image_data": raw_bytes,
    }

def _is_allowed_image(filename: str) -> bool:
    """Return True if the uploaded filename has an allowed image extension."""
    if "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[1].lower()
    return ext in Config.ALLOWED_EXTENSIONS


def _get_upload_folder() -> str:
    """Return the configured product image upload directory, creating it if needed."""
    upload_folder = current_app.config.get("UPLOAD_FOLDER", Config.UPLOAD_FOLDER)
    os.makedirs(upload_folder, exist_ok=True)
    return upload_folder


def _save_product_image(uploaded_file) -> str | None:
    """Securely store an uploaded product image and return its relative filename."""
    if not uploaded_file or not uploaded_file.filename:
        return None

    original_name = secure_filename(uploaded_file.filename)
    if not original_name or not _is_allowed_image(original_name):
        return None

    stem, ext = os.path.splitext(original_name)
    safe_stem = (stem[:80] or "product").strip("._-") or "product"
    unique_filename = f"{uuid.uuid4().hex[:12]}_{safe_stem}{ext.lower()}"

    upload_folder = _get_upload_folder()
    target_path = os.path.join(upload_folder, unique_filename)
    uploaded_file.save(target_path)
    return unique_filename


def _remove_product_image(filename: str | None) -> None:
    """Safely delete a stored product image inside the upload directory."""
    if not filename:
        return
    safe_name = os.path.basename(filename)
    if safe_name != filename:
        return
    upload_folder = os.path.realpath(_get_upload_folder())
    target_path = os.path.realpath(os.path.join(upload_folder, safe_name))
    if not target_path.startswith(upload_folder + os.sep):
        return
    try:
        if os.path.isfile(target_path):
            os.remove(target_path)
    except OSError:
        pass


def validate_product_form(form, files=None, exclude_id: int = None, allow_stock_adjustment: bool = False):
    """Clean and validate submitted product fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    stock_code = (form.get("stock_code") or "").strip().upper()
    if not stock_code:
        form_errors["stock_code"] = "Stock code is required."
    elif len(stock_code) > 30:
        form_errors["stock_code"] = "Stock code must be at most 30 characters."
    elif is_stock_code_taken(stock_code, exclude_id=exclude_id):
        form_errors["stock_code"] = "Another product already uses this stock code."
    data["stock_code"] = stock_code

    product_name = (form.get("product_name") or "").strip()
    if not product_name:
        form_errors["product_name"] = "Product name is required."
    elif len(product_name) > 150:
        form_errors["product_name"] = "Product name must be at most 150 characters."
    data["product_name"] = product_name

    category_id = _parse_optional_int(form.get("category_id"))
    if category_id is None:
        form_errors["category_id"] = "Please select a valid category."
    data["category_id"] = category_id

    supplier_id = _parse_optional_int(form.get("supplier_id"))
    if supplier_id is None:
        form_errors["supplier_id"] = "Please select a valid supplier."
    data["supplier_id"] = supplier_id

    raw_price = (form.get("unit_price") or "").strip()
    try:
        unit_price = Decimal(raw_price)
        if unit_price < 0:
            form_errors["unit_price"] = "Unit price cannot be negative."
        else:
            unit_price = unit_price.quantize(Decimal("0.01"))
        data["unit_price"] = unit_price
    except (InvalidOperation, ValueError):
        form_errors["unit_price"] = "Enter a valid non-negative price (e.g. 9.99)."
        data["unit_price"] = raw_price

    raw_stock = (form.get("stock_quantity") or "").strip()
    try:
        stock_quantity = int(raw_stock)
        if stock_quantity < 0:
            form_errors["stock_quantity"] = "Stock quantity cannot be negative."
        data["stock_quantity"] = stock_quantity
    except ValueError:
        form_errors["stock_quantity"] = "Enter a valid non-negative whole number."
        data["stock_quantity"] = raw_stock

    if allow_stock_adjustment:
        raw_adjustment = (form.get("stock_adjustment") or "").strip()
        if raw_adjustment:
            try:
                adjustment = int(raw_adjustment)
            except ValueError:
                form_errors["stock_adjustment"] = "Enter a whole number adjustment (e.g. 10 or -5)."
            else:
                if "stock_quantity" not in form_errors:
                    adjusted_stock = data["stock_quantity"] + adjustment
                    if adjusted_stock < 0:
                        form_errors["stock_adjustment"] = (
                            f"Adjustment ({adjustment:+d}) would make stock negative."
                        )
                    else:
                        data["stock_quantity"] = adjusted_stock

    description = (form.get("description") or "").strip()
    if len(description) > 2000:
        form_errors["description"] = "Description must be at most 2000 characters."
    data["description"] = description or None

    uploaded_file = files.get("product_image") if files else None
    if uploaded_file and uploaded_file.filename:
        if not _is_allowed_image(uploaded_file.filename):
            allowed = ", ".join(sorted(Config.ALLOWED_EXTENSIONS)).upper()
            form_errors["product_image"] = f"Invalid image format. Allowed: {allowed}."

    data["image_filename"] = None
    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

PER_PAGE = 20


def _parse_optional_int(value: str):
    """Parse a positive integer query parameter, returning None if blank or invalid."""
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


@products_bp.route("/")
def list_products():
    """Display paginated products with search, category, and supplier filters."""
    search = (request.args.get("q") or "").strip()
    category_id = _parse_optional_int(request.args.get("category_id"))
    supplier_id = _parse_optional_int(request.args.get("supplier_id"))
    page = _parse_optional_int(request.args.get("page")) or 1

    total = count_products(search=search, category_id=category_id, supplier_id=supplier_id)
    total_pages = max(ceil(total / PER_PAGE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * PER_PAGE

    products = list_products_page(
        search=search,
        category_id=category_id,
        supplier_id=supplier_id,
        limit=PER_PAGE,
        offset=offset,
    )
    categories = list_category_options()
    suppliers = list_supplier_options()

    return render_template(
        "products/list.html",
        products=products,
        categories=categories,
        suppliers=suppliers,
        search=search,
        category_id=category_id,
        supplier_id=supplier_id,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@products_bp.route("/<int:product_id>")
def product_detail(product_id: int):
    """Display product overview with BLOB image, supplier, sales metrics, orders and reviews."""
    product = get_product(product_id)
    if product is None:
        abort(404)

    sales_stats = get_product_sales_stats(product_id)
    review_stats = get_product_review_stats(product_id)
    reviews = list_product_reviews(product_id)
    recent_orders = list_product_recent_orders(product_id)

    return render_template(
        "products/detail.html",
        product=product,
        sales_stats=sales_stats,
        review_stats=review_stats,
        reviews=reviews,
        recent_orders=recent_orders,
    )


@products_bp.route("/<int:product_id>/image")
def serve_product_image(product_id: int):
    """Serve a product image directly from PostgreSQL BYTEA BLOB storage (with disk fallback)."""
    blob = get_product_blob(product_id)
    if blob is not None and blob["image_data"] is not None:
        response = Response(bytes(blob["image_data"]), mimetype=blob["mime_type"])
        response.headers["Content-Disposition"] = f'inline; filename="{blob["filename"]}"'
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    product = get_product(product_id)
    if product and product["image_filename"]:
        safe_name = os.path.basename(product["image_filename"])
        if safe_name == product["image_filename"]:
            upload_folder = _get_upload_folder()
            if os.path.isfile(os.path.join(upload_folder, safe_name)):
                return send_from_directory(upload_folder, safe_name)

    abort(404)


@products_bp.route("/new", methods=["GET", "POST"])
def create_product():
    """Render and handle the new product creation form."""
    categories = list_category_options()
    suppliers = list_supplier_options()

    if request.method == "POST":
        data, form_errors = validate_product_form(request.form, request.files)
        if not form_errors:
            saved_filename = None
            image_blob = None
            uploaded_file = request.files.get("product_image")
            if uploaded_file and uploaded_file.filename:
                image_blob = _read_uploaded_image_blob(uploaded_file)
                saved_filename = _save_product_image(uploaded_file)
                data["image_filename"] = saved_filename
            try:
                created = execute_query(INSERT_PRODUCT_SQL, data, returning=True)
                if image_blob is not None:
                    save_product_blob(created["product_id"], image_blob)
                flash(
                    f"Product #{created['product_id']} ({data['product_name']}) created.",
                    "success",
                )
                return redirect(url_for("products.list_products"))
            except errors.UniqueViolation:
                _remove_product_image(saved_filename)
                form_errors["stock_code"] = "Another product already uses this stock code."
            except errors.ForeignKeyViolation:
                _remove_product_image(saved_filename)
                flash("Selected category or supplier no longer exists.", "danger")
            except Exception:
                _remove_product_image(saved_filename)
                raise
        return render_template(
            "products/form.html",
            product=request.form,
            categories=categories,
            suppliers=suppliers,
            errors=form_errors,
        ), 400

    return render_template(
        "products/form.html",
        product={},
        categories=categories,
        suppliers=suppliers,
        errors={},
    )


@products_bp.route("/<int:product_id>/edit", methods=["GET", "POST"])
def edit_product(product_id: int):
    """Edit an existing product, including stock quantity adjustment and image updates."""
    product = get_product(product_id)
    if product is None:
        abort(404)

    categories = list_category_options()
    suppliers = list_supplier_options()

    if request.method == "POST":
        data, form_errors = validate_product_form(
            request.form,
            request.files,
            exclude_id=product_id,
            allow_stock_adjustment=True,
        )
        if not form_errors:
            old_filename = product["image_filename"]
            new_filename = None
            new_blob = None
            remove_image = request.form.get("remove_image") == "1"
            uploaded_file = request.files.get("product_image")

            if uploaded_file and uploaded_file.filename:
                new_blob = _read_uploaded_image_blob(uploaded_file)
                new_filename = _save_product_image(uploaded_file)
                data["image_filename"] = new_filename
            elif remove_image:
                data["image_filename"] = None
            else:
                data["image_filename"] = old_filename

            data["product_id"] = product_id
            try:
                execute_query(UPDATE_PRODUCT_SQL, data)
                if new_blob is not None:
                    save_product_blob(product_id, new_blob)
                elif remove_image:
                    delete_product_blob(product_id)
            except errors.UniqueViolation:
                _remove_product_image(new_filename)
                form_errors["stock_code"] = "Another product already uses this stock code."
            except errors.ForeignKeyViolation:
                _remove_product_image(new_filename)
                flash("Selected category or supplier no longer exists.", "danger")
            except Exception:
                _remove_product_image(new_filename)
                raise
            else:
                if (new_filename or remove_image) and old_filename and old_filename != new_filename:
                    _remove_product_image(old_filename)
                flash(
                    f"Product #{product_id} ({data['product_name']}) updated "
                    f"(stock: {data['stock_quantity']}).",
                    "success",
                )
                return redirect(url_for("products.list_products"))

        form_state = dict(request.form)
        form_state["image_filename"] = product["image_filename"]
        form_state["blob_size"] = product.get("blob_size")
        form_state["blob_mime"] = product.get("blob_mime")
        return render_template(
            "products/form.html",
            product=form_state,
            product_id=product_id,
            categories=categories,
            suppliers=suppliers,
            errors=form_errors,
        ), 400

    return render_template(
        "products/form.html",
        product=product,
        product_id=product_id,
        categories=categories,
        suppliers=suppliers,
        errors={},
    )


@products_bp.route("/<int:product_id>/stock", methods=["POST"])
def adjust_product_stock(product_id: int):
    """Atomically adjust a product's stock quantity by a positive or negative delta."""
    next_url = (request.form.get("next") or "").strip()
    redirect_target = (
        next_url
        if next_url.startswith("/") and not next_url.startswith("//")
        else url_for("products.list_products")
    )

    product = get_product(product_id)
    if product is None:
        flash(f"Product #{product_id} does not exist.", "warning")
        return redirect(redirect_target)

    raw_delta = (request.form.get("delta") or "").strip()
    try:
        delta = int(raw_delta)
    except ValueError:
        flash("Stock adjustment must be a whole number.", "danger")
        return redirect(redirect_target)

    if delta == 0:
        flash("Stock adjustment was 0; no changes made.", "info")
        return redirect(redirect_target)

    updated = execute_query(ADJUST_PRODUCT_STOCK_SQL, (delta, product_id, delta), returning=True)
    if updated is None:
        flash(
            f"Cannot adjust stock for {product['product_name']} by {delta:+d}: "
            "stock quantity cannot go below 0.",
            "danger",
        )
    else:
        flash(
            f"Stock for {product['product_name']} adjusted by {delta:+d} "
            f"(new stock: {updated['stock_quantity']}).",
            "success",
        )
    return redirect(redirect_target)


@products_bp.route("/<int:product_id>/delete", methods=["POST"])
def delete_product(product_id: int):
    """Delete a product unless it is referenced by order_items (ON DELETE RESTRICT)."""
    product = get_product(product_id)
    if product is None:
        flash(f"Product #{product_id} does not exist.", "warning")
        return redirect(url_for("products.list_products"))

    order_item_count = get_product_order_item_count(product_id)
    if order_item_count:
        flash(
            f"Product #{product_id} ({product['product_name']}) is referenced by "
            f"{order_item_count} order item{'s' if order_item_count != 1 else ''} "
            "and cannot be deleted.",
            "danger",
        )
        return redirect(url_for("products.list_products"))

    try:
        # Product reviews are removed via ON DELETE CASCADE
        execute_query(DELETE_PRODUCT_SQL, (product_id,))
    except errors.ForeignKeyViolation:
        flash(
            f"Product #{product_id} ({product['product_name']}) is still referenced by "
            "other records and was not deleted.",
            "danger",
        )
    else:
        _remove_product_image(product["image_filename"])
        flash(f"Product #{product_id} ({product['product_name']}) was deleted.", "success")
    return redirect(url_for("products.list_products"))
