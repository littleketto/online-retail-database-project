"""Suppliers module: raw SQL queries and Flask routes for the suppliers table."""
from flask import Blueprint, render_template, request

from db import fetch_all, fetch_one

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


def is_company_name_taken(company_name: str, exclude_id: int = None) -> bool:
    """Check whether another supplier already uses this company name (case-insensitive)."""
    return fetch_one(COMPANY_NAME_TAKEN_SQL, (company_name, exclude_id, exclude_id)) is not None


def is_contact_email_taken(contact_email: str, exclude_id: int = None) -> bool:
    """Check whether another supplier already uses this contact email (case-insensitive)."""
    return fetch_one(CONTACT_EMAIL_TAKEN_SQL, (contact_email, exclude_id, exclude_id)) is not None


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
