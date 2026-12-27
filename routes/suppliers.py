# Owner: Özkan Öztürk (ozturkom22)
# Contributors: Ozan Şahingöz (Ozian12125, sahingoz23), Çağdaş Candan (littleketto)
"""Suppliers module: raw SQL queries and Flask routes for the suppliers table."""
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import DataError, errors

from db import execute_query, fetch_all, fetch_one
from validation import INVALID_VALUE_MESSAGE, parse_integer

suppliers_bp = Blueprint("suppliers", __name__, url_prefix="/suppliers")


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# Optional country and free-text search across company, contact, email and phone
SUPPLIER_FILTER = (
    "(%(country)s = '' OR s.country = %(country)s) "
    "AND (%(search)s = '' "
    "OR s.company_name ILIKE %(pattern)s "
    "OR s.contact_name ILIKE %(pattern)s "
    "OR s.contact_email ILIKE %(pattern)s "
    "OR COALESCE(s.contact_phone, '') ILIKE %(pattern)s)"
)

COUNT_SUPPLIERS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM suppliers s "
    "WHERE " + SUPPLIER_FILTER
)

# Supplier directory with the number of supplied products and their total stock
LIST_SUPPLIERS_SQL = (
    "SELECT s.supplier_id, s.company_name, s.contact_name, s.contact_email, "
    "s.contact_phone, s.country, s.lead_time_days, "
    "COUNT(p.product_id) AS product_count, "
    "COALESCE(SUM(p.stock_quantity), 0) AS total_stock "
    "FROM suppliers s "
    "LEFT JOIN products p ON p.supplier_id = s.supplier_id "
    "WHERE " + SUPPLIER_FILTER + " "
    "GROUP BY s.supplier_id "
    "ORDER BY s.company_name ASC"
)

# Countries with supplier counts, used by the country filter dropdown
COUNTRY_SUMMARY_SQL = (
    "SELECT s.country, COUNT(*) AS supplier_count "
    "FROM suppliers s "
    "GROUP BY s.country "
    "ORDER BY s.country ASC"
)

GET_SUPPLIER_SQL = (
    "SELECT s.supplier_id, s.company_name, s.contact_name, s.contact_email, "
    "s.contact_phone, s.country, s.lead_time_days, "
    "COUNT(p.product_id) AS product_count "
    "FROM suppliers s "
    "LEFT JOIN products p ON p.supplier_id = s.supplier_id "
    "WHERE s.supplier_id = %s "
    "GROUP BY s.supplier_id"
)

SUPPLIER_SCORECARD_SQL = (
    "SELECT "
    "COALESCE(inv.product_count, 0) AS product_count, "
    "COALESCE(inv.total_stock_units, 0) AS total_stock_units, "
    "COALESCE(inv.inventory_value, 0.00) AS inventory_value, "
    "COALESCE(inv.low_stock_count, 0) AS low_stock_count, "
    "COALESCE(sales.units_sold, 0) AS units_sold, "
    "COALESCE(sales.total_revenue, 0.00) AS total_revenue, "
    "rev.avg_product_rating, "
    "COALESCE(rev.review_count, 0) AS review_count, "
    "(SELECT ROUND(AVG(lead_time_days)::NUMERIC, 1) FROM suppliers) AS avg_catalog_lead_time "
    "FROM suppliers s "
    "LEFT JOIN ("
    "    SELECT supplier_id, COUNT(*) AS product_count, "
    "    COALESCE(SUM(stock_quantity), 0) AS total_stock_units, "
    "    COALESCE(SUM(unit_price * stock_quantity), 0.00) AS inventory_value, "
    "    COUNT(*) FILTER (WHERE stock_quantity <= 10) AS low_stock_count "
    "    FROM products GROUP BY supplier_id"
    ") inv ON inv.supplier_id = s.supplier_id "
    "LEFT JOIN ("
    "    SELECT p.supplier_id, SUM(oi.quantity) AS units_sold, "
    "    ROUND(SUM(oi.line_total), 2) AS total_revenue "
    "    FROM products p "
    "    JOIN order_items oi ON oi.product_id = p.product_id "
    "    JOIN orders o ON o.order_id = oi.order_id "
    "    WHERE o.order_status <> 'Cancelled' "
    "    GROUP BY p.supplier_id"
    ") sales ON sales.supplier_id = s.supplier_id "
    "LEFT JOIN ("
    "    SELECT p.supplier_id, COUNT(r.review_id) AS review_count, "
    "    ROUND(AVG(r.rating)::NUMERIC, 2) AS avg_product_rating "
    "    FROM products p "
    "    JOIN reviews r ON r.product_id = p.product_id "
    "    WHERE r.is_approved = TRUE "
    "    GROUP BY p.supplier_id"
    ") rev ON rev.supplier_id = s.supplier_id "
    "WHERE s.supplier_id = %s"
)

SUPPLIER_PRODUCTS_SQL = (
    "SELECT p.product_id, p.stock_code, p.product_name, p.unit_price, p.stock_quantity, "
    "ROUND(p.unit_price * p.stock_quantity, 2) AS stock_value, "
    "c.category_name, "
    "COALESCE(sales.units_sold, 0) AS units_sold, "
    "COALESCE(sales.total_revenue, 0.00) AS total_revenue, "
    "rev.avg_rating, COALESCE(rev.review_count, 0) AS review_count "
    "FROM products p "
    "JOIN categories c ON c.category_id = p.category_id "
    "LEFT JOIN ("
    "    SELECT oi.product_id, SUM(oi.quantity) AS units_sold, "
    "    ROUND(SUM(oi.line_total), 2) AS total_revenue "
    "    FROM order_items oi "
    "    JOIN orders o ON o.order_id = oi.order_id "
    "    WHERE o.order_status <> 'Cancelled' "
    "    GROUP BY oi.product_id"
    ") sales ON sales.product_id = p.product_id "
    "LEFT JOIN ("
    "    SELECT product_id, COUNT(*) AS review_count, ROUND(AVG(rating)::NUMERIC, 2) AS avg_rating "
    "    FROM reviews WHERE is_approved = TRUE GROUP BY product_id"
    ") rev ON rev.product_id = p.product_id "
    "WHERE p.supplier_id = %s "
    "ORDER BY total_revenue DESC, p.product_name ASC"
)

SUPPLIER_PRODUCT_COUNT_SQL = (
    "SELECT COUNT(*) AS total FROM products WHERE supplier_id = %s"
)

COMPANY_NAME_TAKEN_SQL = (
    "SELECT 1 AS taken FROM suppliers "
    "WHERE LOWER(company_name) = LOWER(%s) AND (%s IS NULL OR supplier_id <> %s)"
)

CONTACT_EMAIL_TAKEN_SQL = (
    "SELECT 1 AS taken FROM suppliers "
    "WHERE LOWER(contact_email) = LOWER(%s) AND (%s IS NULL OR supplier_id <> %s)"
)

INSERT_SUPPLIER_SQL = (
    "INSERT INTO suppliers "
    "(company_name, contact_name, contact_email, contact_phone, country, lead_time_days) "
    "VALUES (%(company_name)s, %(contact_name)s, %(contact_email)s, "
    "%(contact_phone)s, %(country)s, %(lead_time_days)s) "
    "RETURNING supplier_id"
)

UPDATE_SUPPLIER_SQL = (
    "UPDATE suppliers SET "
    "company_name = %(company_name)s, contact_name = %(contact_name)s, "
    "contact_email = %(contact_email)s, contact_phone = %(contact_phone)s, "
    "country = %(country)s, lead_time_days = %(lead_time_days)s "
    "WHERE supplier_id = %(supplier_id)s"
)

DELETE_SUPPLIER_SQL = "DELETE FROM suppliers WHERE supplier_id = %s"


def _filter_params(search: str = "", country: str = "") -> dict:
    """Build parameters for SUPPLIER_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "country": (country or "").strip(),
    }


def count_suppliers(search: str = "", country: str = "") -> int:
    """Return how many suppliers match the given filters."""
    return fetch_one(COUNT_SUPPLIERS_SQL, _filter_params(search, country))["total"]


def list_supplier_directory(search: str = "", country: str = "") -> list:
    """Return suppliers with their supplied product count and total stock, ordered by company name."""
    return fetch_all(LIST_SUPPLIERS_SQL, _filter_params(search, country))


def country_summary() -> list:
    """Return every supplier country with how many suppliers are based there."""
    return fetch_all(COUNTRY_SUMMARY_SQL)


def get_supplier(supplier_id: int):
    """Return a single supplier with its supplied product count, or None if not found."""
    return fetch_one(GET_SUPPLIER_SQL, (supplier_id,))


def get_supplier_product_count(supplier_id: int) -> int:
    """Return how many products are currently supplied by the given supplier."""
    return fetch_one(SUPPLIER_PRODUCT_COUNT_SQL, (supplier_id,))["total"]


def get_supplier_scorecard(supplier_id: int) -> dict:
    """Return aggregated inventory, sales, rating and lead-time benchmark metrics for a supplier."""
    return fetch_one(SUPPLIER_SCORECARD_SQL, (supplier_id,)) or {}


def list_supplier_products(supplier_id: int) -> list:
    """Return all products supplied by the given supplier with sales and rating metrics."""
    return fetch_all(SUPPLIER_PRODUCTS_SQL, (supplier_id,))


def is_company_name_taken(company_name: str, exclude_id: int = None) -> bool:
    """Check whether another supplier already uses this company name (case-insensitive)."""
    return fetch_one(COMPANY_NAME_TAKEN_SQL, (company_name, exclude_id, exclude_id)) is not None


def is_contact_email_taken(contact_email: str, exclude_id: int = None) -> bool:
    """Check whether another supplier already uses this contact email (case-insensitive)."""
    return fetch_one(CONTACT_EMAIL_TAKEN_SQL, (contact_email, exclude_id, exclude_id)) is not None


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_supplier_form(form, exclude_id: int = None):
    """Clean and validate submitted supplier fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    company_name = (form.get("company_name") or "").strip()
    if not company_name:
        form_errors["company_name"] = "Company name is required."
    elif len(company_name) > 120:
        form_errors["company_name"] = "Company name must be at most 120 characters."
    elif is_company_name_taken(company_name, exclude_id=exclude_id):
        form_errors["company_name"] = "Another supplier already uses this company name."
    data["company_name"] = company_name

    contact_name = (form.get("contact_name") or "").strip()
    if not contact_name:
        form_errors["contact_name"] = "Contact name is required."
    elif len(contact_name) > 80:
        form_errors["contact_name"] = "Contact name must be at most 80 characters."
    data["contact_name"] = contact_name

    contact_email = (form.get("contact_email") or "").strip().lower()
    if not contact_email:
        form_errors["contact_email"] = "Contact email is required."
    elif len(contact_email) > 120:
        form_errors["contact_email"] = "Contact email must be at most 120 characters."
    elif not EMAIL_PATTERN.match(contact_email):
        form_errors["contact_email"] = "Enter a valid email address."
    elif is_contact_email_taken(contact_email, exclude_id=exclude_id):
        form_errors["contact_email"] = "Another supplier already uses this contact email."
    data["contact_email"] = contact_email

    contact_phone = (form.get("contact_phone") or "").strip()
    if len(contact_phone) > 30:
        form_errors["contact_phone"] = "Contact phone must be at most 30 characters."
    data["contact_phone"] = contact_phone or None

    country = (form.get("country") or "").strip()
    if not country:
        form_errors["country"] = "Country is required."
    elif len(country) > 60:
        form_errors["country"] = "Country must be at most 60 characters."
    data["country"] = country

    raw_lead_time = (form.get("lead_time_days") or "").strip()
    if not raw_lead_time:
        data["lead_time_days"] = 7
    else:
        try:
            data["lead_time_days"] = parse_integer(raw_lead_time, "Lead time")
        except ValueError as exc:
            form_errors["lead_time_days"] = str(exc)
            data["lead_time_days"] = raw_lead_time

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@suppliers_bp.route("/")
def list_suppliers():
    """Supplier directory with free-text search and a country filter."""
    search = request.args.get("q", "").strip()
    country = request.args.get("country", "").strip()

    suppliers = list_supplier_directory(search, country)

    return render_template(
        "suppliers/list.html",
        suppliers=suppliers,
        countries=country_summary(),
        total=len(suppliers),
        search=search,
        country=country,
    )


@suppliers_bp.route("/<int:supplier_id>")
def supplier_detail(supplier_id: int):
    """Display supplier performance scorecard with inventory valuation, ratings and products."""
    supplier = get_supplier(supplier_id)
    if supplier is None:
        abort(404)

    scorecard = get_supplier_scorecard(supplier_id)
    products = list_supplier_products(supplier_id)

    return render_template(
        "suppliers/detail.html",
        supplier=supplier,
        scorecard=scorecard,
        products=products,
    )


@suppliers_bp.route("/new", methods=["GET", "POST"])
def create_supplier():
    """Render and handle the new supplier creation form."""
    if request.method == "POST":
        data, form_errors = validate_supplier_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_SUPPLIER_SQL, data, returning=True)
            except errors.UniqueViolation:
                if is_company_name_taken(data["company_name"]):
                    form_errors["company_name"] = "Another supplier already uses this company name."
                if is_contact_email_taken(data["contact_email"]):
                    form_errors["contact_email"] = "Another supplier already uses this contact email."
                if not form_errors:
                    flash("Supplier company name or contact email already exists.", "danger")
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(
                    f"Supplier #{created['supplier_id']} ({data['company_name']}) created.",
                    "success",
                )
                return redirect(url_for("suppliers.list_suppliers"))
        return render_template(
            "suppliers/form.html",
            supplier=request.form,
            errors=form_errors,
        ), 400

    return render_template("suppliers/form.html", supplier={}, errors={})


@suppliers_bp.route("/<int:supplier_id>/edit", methods=["GET", "POST"])
def edit_supplier(supplier_id: int):
    """Edit an existing supplier's company details and contact information."""
    supplier = get_supplier(supplier_id)
    if supplier is None:
        abort(404)

    if request.method == "POST":
        data, form_errors = validate_supplier_form(request.form, exclude_id=supplier_id)
        if not form_errors:
            data["supplier_id"] = supplier_id
            try:
                execute_query(UPDATE_SUPPLIER_SQL, data)
            except errors.UniqueViolation:
                if is_company_name_taken(data["company_name"], exclude_id=supplier_id):
                    form_errors["company_name"] = "Another supplier already uses this company name."
                if is_contact_email_taken(data["contact_email"], exclude_id=supplier_id):
                    form_errors["contact_email"] = "Another supplier already uses this contact email."
                if not form_errors:
                    flash("Supplier company name or contact email already exists.", "danger")
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
            else:
                flash(
                    f"Supplier #{supplier_id} ({data['company_name']}) updated.",
                    "success",
                )
                return redirect(url_for("suppliers.list_suppliers"))

        return render_template(
            "suppliers/form.html",
            supplier=request.form,
            supplier_id=supplier_id,
            product_count=supplier["product_count"],
            errors=form_errors,
        ), 400

    return render_template(
        "suppliers/form.html",
        supplier=supplier,
        supplier_id=supplier_id,
        product_count=supplier["product_count"],
        errors={},
    )


@suppliers_bp.route("/<int:supplier_id>/delete", methods=["POST"])
def delete_supplier(supplier_id: int):
    """Delete a supplier unless products still reference it (ON DELETE RESTRICT)."""
    supplier = get_supplier(supplier_id)
    if supplier is None:
        flash(f"Supplier #{supplier_id} does not exist.", "warning")
        return redirect(url_for("suppliers.list_suppliers"))

    product_count = get_supplier_product_count(supplier_id)
    if product_count:
        flash(
            f"Supplier #{supplier_id} ({supplier['company_name']}) supplies "
            f"{product_count} product{'s' if product_count != 1 else ''} "
            "and cannot be deleted. Reassign or delete those products first.",
            "danger",
        )
        return redirect(url_for("suppliers.list_suppliers"))

    try:
        execute_query(DELETE_SUPPLIER_SQL, (supplier_id,))
    except errors.ForeignKeyViolation:
        flash(
            f"Supplier #{supplier_id} ({supplier['company_name']}) is still referenced "
            "by other records and was not deleted.",
            "danger",
        )
    else:
        flash(
            f"Supplier #{supplier_id} ({supplier['company_name']}) was deleted.",
            "success",
        )
    return redirect(url_for("suppliers.list_suppliers"))
