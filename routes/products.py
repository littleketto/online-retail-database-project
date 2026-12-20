"""Products module: raw SQL queries and Flask routes for the products table."""
from math import ceil

from flask import Blueprint, render_template, request

from db import fetch_all, fetch_one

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
    "p.image_filename, c.category_name, c.department, s.company_name AS supplier_name "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "JOIN suppliers s ON s.supplier_id = p.supplier_id "
    "WHERE " + PRODUCT_FILTER + " "
    "ORDER BY p.product_name ASC, p.product_id ASC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

GET_PRODUCT_SQL = (
    "SELECT p.product_id, p.category_id, p.supplier_id, p.stock_code, "
    "p.product_name, p.description, p.unit_price, p.stock_quantity, "
    "p.image_filename, c.category_name, s.company_name AS supplier_name "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "JOIN suppliers s ON s.supplier_id = p.supplier_id "
    "WHERE p.product_id = %s"
)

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


def list_category_options() -> list:
    """Return all categories ordered for dropdown selectors."""
    return fetch_all(LIST_CATEGORY_OPTIONS_SQL)


def list_supplier_options() -> list:
    """Return all suppliers ordered for dropdown selectors."""
    return fetch_all(LIST_SUPPLIER_OPTIONS_SQL)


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
