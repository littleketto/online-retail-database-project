"""Categories module: raw SQL queries and Flask routes for the categories table."""
from itertools import groupby

from flask import Blueprint, render_template, request

from db import fetch_all, fetch_one

categories_bp = Blueprint("categories", __name__, url_prefix="/categories")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# Optional department, active state ('active'/'inactive'), and free-text search
CATEGORY_FILTER = (
    "(%(department)s = '' OR c.department = %(department)s) "
    "AND (%(active)s = '' "
    "OR (%(active)s = 'active' AND c.is_active = TRUE) "
    "OR (%(active)s = 'inactive' AND c.is_active = FALSE)) "
    "AND (%(search)s = '' "
    "OR c.category_name ILIKE %(pattern)s "
    "OR COALESCE(c.description, '') ILIKE %(pattern)s "
    "OR c.department ILIKE %(pattern)s)"
)

COUNT_CATEGORIES_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM categories c "
    "WHERE " + CATEGORY_FILTER
)

# Full category catalog with product count and total stock per category,
# ordered by department and display_order for grouped display
LIST_CATEGORIES_SQL = (
    "SELECT c.category_id, c.category_name, c.description, c.department, "
    "c.tax_rate, c.display_order, c.is_active, "
    "COUNT(p.product_id) AS product_count, "
    "COALESCE(SUM(p.stock_quantity), 0) AS total_stock "
    "FROM categories c "
    "LEFT JOIN products p ON p.category_id = c.category_id "
    "WHERE " + CATEGORY_FILTER + " "
    "GROUP BY c.category_id "
    "ORDER BY c.department ASC, c.display_order ASC, c.category_name ASC"
)

DEPARTMENT_SUMMARY_SQL = (
    "SELECT c.department, "
    "COUNT(DISTINCT c.category_id) AS category_count, "
    "COUNT(p.product_id) AS product_count "
    "FROM categories c "
    "LEFT JOIN products p ON p.category_id = c.category_id "
    "GROUP BY c.department "
    "ORDER BY c.department ASC"
)

GET_CATEGORY_SQL = (
    "SELECT c.category_id, c.category_name, c.description, c.department, "
    "c.tax_rate, c.display_order, c.is_active, "
    "COUNT(p.product_id) AS product_count "
    "FROM categories c "
    "LEFT JOIN products p ON p.category_id = c.category_id "
    "WHERE c.category_id = %s "
    "GROUP BY c.category_id"
)

CATEGORY_PRODUCT_COUNT_SQL = (
    "SELECT COUNT(*) AS total FROM products WHERE category_id = %s"
)

CATEGORY_NAME_TAKEN_SQL = (
    "SELECT 1 AS taken FROM categories "
    "WHERE LOWER(category_name) = LOWER(%s) AND (%s IS NULL OR category_id <> %s)"
)


def _filter_params(search: str = "", department: str = "", active: str = "") -> dict:
    """Build parameters for CATEGORY_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    active_value = active if active in ("active", "inactive") else ""
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "department": (department or "").strip(),
        "active": active_value,
    }


def count_categories(search: str = "", department: str = "", active: str = "") -> int:
    """Return how many categories match the given filters."""
    return fetch_one(COUNT_CATEGORIES_SQL, _filter_params(search, department, active))["total"]


def list_category_catalog(search: str = "", department: str = "", active: str = "") -> list:
    """Return categories with product counts and total stock, ordered by department and display_order."""
    return fetch_all(LIST_CATEGORIES_SQL, _filter_params(search, department, active))


def department_summary() -> list:
    """Return per-department category and product counts."""
    return fetch_all(DEPARTMENT_SUMMARY_SQL)


def get_category(category_id: int):
    """Return a single category with its product count, or None if not found."""
    return fetch_one(GET_CATEGORY_SQL, (category_id,))


def get_category_product_count(category_id: int) -> int:
    """Return how many products currently belong to the given category."""
    return fetch_one(CATEGORY_PRODUCT_COUNT_SQL, (category_id,))["total"]


def is_category_name_taken(category_name: str, exclude_id: int = None) -> bool:
    """Check whether another category already uses this name (case-insensitive)."""
    return fetch_one(CATEGORY_NAME_TAKEN_SQL, (category_name, exclude_id, exclude_id)) is not None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@categories_bp.route("/")
def list_categories():
    """Category table grouped by department, with search and department/active filters."""
    search = request.args.get("q", "").strip()
    department = request.args.get("department", "").strip()
    active = request.args.get("active", "")
    if active not in ("active", "inactive"):
        active = ""

    categories = list_category_catalog(search, department, active)

    # Rows arrive ordered by department, so consecutive rows form one group
    groups = []
    for name, rows in groupby(categories, key=lambda row: row["department"]):
        rows = list(rows)
        groups.append({
            "department": name,
            "categories": rows,
            "product_count": sum(row["product_count"] for row in rows),
            "total_stock": sum(row["total_stock"] for row in rows),
        })

    return render_template(
        "categories/list.html",
        groups=groups,
        departments=department_summary(),
        total=len(categories),
        search=search,
        department=department,
        active=active,
    )
