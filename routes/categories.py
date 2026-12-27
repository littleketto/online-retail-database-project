# Owner: Emirhan Ulu (ulue23)
# Contributors: Özkan Öztürk (ozturkom22), Ozan Şahingöz (Ozian12125, sahingoz23)
"""Categories module: raw SQL queries and Flask routes for the categories table."""
from decimal import Decimal
from itertools import groupby

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import DataError, errors

from db import execute_query, fetch_all, fetch_one
from validation import INVALID_VALUE_MESSAGE, parse_decimal, parse_integer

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

INSERT_CATEGORY_SQL = (
    "INSERT INTO categories "
    "(category_name, description, department, tax_rate, display_order, is_active) "
    "VALUES (%(category_name)s, %(description)s, %(department)s, "
    "%(tax_rate)s, %(display_order)s, %(is_active)s) "
    "RETURNING category_id"
)

UPDATE_CATEGORY_SQL = (
    "UPDATE categories SET "
    "category_name = %(category_name)s, description = %(description)s, "
    "department = %(department)s, tax_rate = %(tax_rate)s, "
    "display_order = %(display_order)s, is_active = %(is_active)s "
    "WHERE category_id = %(category_id)s"
)

DELETE_CATEGORY_SQL = "DELETE FROM categories WHERE category_id = %s"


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
# Form validation
# ---------------------------------------------------------------------------

DEFAULT_TAX_RATE = Decimal("0.18")
MAX_TAX_RATE = Decimal("1.00")
MAX_DISPLAY_ORDER = 9999


def validate_category_form(form, exclude_id: int = None, include_is_active: bool = False):
    """Clean and validate submitted category fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    category_name = (form.get("category_name") or "").strip()
    if not category_name:
        form_errors["category_name"] = "Category name is required."
    elif len(category_name) > 60:
        form_errors["category_name"] = "Category name must be at most 60 characters."
    elif is_category_name_taken(category_name, exclude_id=exclude_id):
        form_errors["category_name"] = "Another category already uses this name."
    data["category_name"] = category_name

    department = (form.get("department") or "").strip()
    if not department:
        form_errors["department"] = "Department is required."
    elif len(department) > 50:
        form_errors["department"] = "Department must be at most 50 characters."
    data["department"] = department

    description = (form.get("description") or "").strip()
    if len(description) > 1000:
        form_errors["description"] = "Description must be at most 1000 characters."
    data["description"] = description or None

    raw_tax_rate = (form.get("tax_rate") or "").strip()
    if not raw_tax_rate:
        data["tax_rate"] = DEFAULT_TAX_RATE
    else:
        try:
            data["tax_rate"] = parse_decimal(raw_tax_rate, "Tax rate", MAX_TAX_RATE)
        except ValueError as exc:
            form_errors["tax_rate"] = str(exc)
            data["tax_rate"] = raw_tax_rate

    raw_display_order = (form.get("display_order") or "").strip()
    if not raw_display_order:
        data["display_order"] = 0
    else:
        try:
            data["display_order"] = parse_integer(
                raw_display_order, "Display order", maximum=MAX_DISPLAY_ORDER
            )
        except ValueError as exc:
            form_errors["display_order"] = str(exc)
            data["display_order"] = raw_display_order

    data["is_active"] = bool(form.get("is_active")) if include_is_active else True

    return data, form_errors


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


@categories_bp.route("/new", methods=["GET", "POST"])
def create_category():
    """Show the category creation form and insert a new category after validation."""
    form_data = {"tax_rate": DEFAULT_TAX_RATE, "display_order": 0}
    form_errors = {}
    status_code = 200

    if request.method == "POST":
        status_code = 400  # unless the category is saved, which redirects
        form_data, form_errors = validate_category_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_CATEGORY_SQL, form_data, returning=True)
            except errors.UniqueViolation:
                form_errors["category_name"] = "Another category already uses this name."
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(
                    f"Category '{form_data['category_name']}' (#{created['category_id']}) was created.",
                    "success",
                )
                return redirect(url_for("categories.list_categories"))
        if form_errors:
            flash("Please fix the highlighted fields.", "danger")

    return render_template(
        "categories/form.html",
        category=form_data,
        errors=form_errors,
        departments=department_summary(),
    ), status_code


@categories_bp.route("/<int:category_id>/edit", methods=["GET", "POST"])
def edit_category(category_id: int):
    """Show the pre-filled category edit form with active/passive checkbox and save changes."""
    category = get_category(category_id)
    if category is None:
        abort(404)

    form_data, form_errors = category, {}
    status_code = 200
    if request.method == "POST":
        status_code = 400  # unless the category is saved, which redirects
        form_data, form_errors = validate_category_form(
            request.form,
            exclude_id=category_id,
            include_is_active=True,
        )
        if not form_errors:
            form_data["category_id"] = category_id
            try:
                execute_query(UPDATE_CATEGORY_SQL, form_data)
            except errors.UniqueViolation:
                form_errors["category_name"] = "Another category already uses this name."
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(
                    f"Category '{form_data['category_name']}' (#{category_id}) was updated.",
                    "success",
                )
                return redirect(url_for("categories.list_categories"))
        if form_errors:
            flash("Please fix the highlighted fields.", "danger")

    return render_template(
        "categories/form.html",
        category=form_data,
        errors=form_errors,
        departments=department_summary(),
        category_id=category_id,
    ), status_code


@categories_bp.route("/<int:category_id>/delete", methods=["POST"])
def delete_category(category_id: int):
    """Delete a category unless products still belong to it (products.category_id is ON DELETE RESTRICT)."""
    category = get_category(category_id)
    if category is None:
        flash(f"Category #{category_id} does not exist.", "warning")
        return redirect(url_for("categories.list_categories"))

    product_count = get_category_product_count(category_id)
    if product_count > 0:
        flash(
            f"Category '{category['category_name']}' (#{category_id}) contains "
            f"{product_count} product{'s' if product_count != 1 else ''} and cannot be deleted. "
            "Reassign or delete those products first, or mark the category as inactive.",
            "danger",
        )
        return redirect(url_for("categories.list_categories"))

    try:
        execute_query(DELETE_CATEGORY_SQL, (category_id,))
    except errors.ForeignKeyViolation:
        flash(
            f"Category '{category['category_name']}' (#{category_id}) is still referenced by products and was not deleted.",
            "danger",
        )
    else:
        flash(f"Category '{category['category_name']}' (#{category_id}) was deleted.", "success")

    return redirect(url_for("categories.list_categories"))
