# Owner: Ozan Şahingöz (Ozian12125, sahingoz23)
# Contributors: Emirhan Ulu (ulue23), Çağdaş Candan (littleketto)
"""Customers module: raw SQL queries and Flask routes for the customers table."""
import re
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from psycopg2 import DataError, errors

from db import execute_query, fetch_all, fetch_one
from validation import INVALID_VALUE_MESSAGE

customers_bp = Blueprint("customers", __name__, url_prefix="/customers")

CUSTOMERS_PER_PAGE = 20
DUPLICATE_EMAIL_MESSAGE = "Another customer already uses this email address."


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# ORDER BY cannot take query parameters, so sorting is limited to this whitelist
SORT_OPTIONS = {
    "id": ("Customer ID", "c.customer_id"),
    "name": ("Name", "c.last_name, c.first_name, c.customer_id"),
    "country": ("Country", "c.country, c.customer_id"),
    "newest": ("Newest first", "c.registration_date DESC, c.customer_id DESC"),
}

# An empty search matches every customer; otherwise it matches the exact ID
# or a case-insensitive substring of the name, email, city or country
SEARCH_CONDITION = (
    "(%(search)s = '' "
    "OR CAST(c.customer_id AS TEXT) = %(search)s "
    "OR c.first_name ILIKE %(pattern)s "
    "OR c.last_name ILIKE %(pattern)s "
    "OR CONCAT(c.first_name, ' ', c.last_name) ILIKE %(pattern)s "
    "OR c.email ILIKE %(pattern)s "
    "OR c.city ILIKE %(pattern)s "
    "OR c.country ILIKE %(pattern)s)"
)

COUNT_CUSTOMERS_SQL = "SELECT COUNT(*) AS total FROM customers c WHERE " + SEARCH_CONDITION

_LIST_CUSTOMERS_SELECT = (
    "SELECT c.customer_id, c.first_name, c.last_name, c.email, c.phone, c.city, c.country, "
    "c.registration_date, COUNT(o.order_id) AS order_count, "
    "fn_customer_tier(c.customer_id) AS customer_tier "
    "FROM customers c "
    "LEFT JOIN orders o ON o.customer_id = c.customer_id "
    "WHERE " + SEARCH_CONDITION + " "
    "GROUP BY c.customer_id "
)

_LIST_CUSTOMERS_FALLBACK_SELECT = (
    "SELECT c.customer_id, c.first_name, c.last_name, c.email, c.phone, c.city, c.country, "
    "c.registration_date, COUNT(o.order_id) AS order_count, "
    "'Standard'::VARCHAR(20) AS customer_tier "
    "FROM customers c "
    "LEFT JOIN orders o ON o.customer_id = c.customer_id "
    "WHERE " + SEARCH_CONDITION + " "
    "GROUP BY c.customer_id "
)

LIST_CUSTOMERS_QUERIES = {
    key: _LIST_CUSTOMERS_SELECT + "ORDER BY " + order_expr + " LIMIT %(limit)s OFFSET %(offset)s"
    for key, (_, order_expr) in SORT_OPTIONS.items()
}

LIST_CUSTOMERS_FALLBACK_QUERIES = {
    key: _LIST_CUSTOMERS_FALLBACK_SELECT + "ORDER BY " + order_expr + " LIMIT %(limit)s OFFSET %(offset)s"
    for key, (_, order_expr) in SORT_OPTIONS.items()
}

GET_CUSTOMER_SQL = (
    "SELECT customer_id, first_name, last_name, email, phone, city, country, registration_date, "
    "fn_customer_tier(customer_id) AS customer_tier "
    "FROM customers WHERE customer_id = %s"
)

GET_CUSTOMER_FALLBACK_SQL = (
    "SELECT customer_id, first_name, last_name, email, phone, city, country, registration_date, "
    "'Standard'::VARCHAR(20) AS customer_tier "
    "FROM customers WHERE customer_id = %s"
)

EMAIL_TAKEN_SQL = (
    "SELECT 1 AS taken FROM customers "
    "WHERE LOWER(email) = LOWER(%(email)s) AND customer_id <> %(exclude_id)s"
)

INSERT_CUSTOMER_SQL = (
    "INSERT INTO customers (first_name, last_name, email, phone, city, country) "
    "VALUES (%(first_name)s, %(last_name)s, %(email)s, %(phone)s, %(city)s, %(country)s) "
    "RETURNING customer_id"
)

UPDATE_CUSTOMER_SQL = (
    "UPDATE customers SET "
    "first_name = %(first_name)s, last_name = %(last_name)s, email = %(email)s, "
    "phone = %(phone)s, city = %(city)s, country = %(country)s "
    "WHERE customer_id = %(customer_id)s"
)

CUSTOMER_ORDER_COUNT_SQL = "SELECT COUNT(*) AS total FROM orders WHERE customer_id = %s"

DELETE_CUSTOMER_SQL = "DELETE FROM customers WHERE customer_id = %s"

# Cancelled orders are listed in the history but excluded from the spending totals
CUSTOMER_STATS_SQL = (
    "SELECT COUNT(*) AS order_count, "
    "COUNT(*) FILTER (WHERE order_status <> 'Cancelled') AS paid_order_count, "
    "COALESCE(SUM(total_amount) FILTER (WHERE order_status <> 'Cancelled'), 0) AS total_spent, "
    "MIN(order_date) AS first_order_date, MAX(order_date) AS last_order_date "
    "FROM orders WHERE customer_id = %s"
)

CUSTOMER_ORDERS_SQL = (
    "SELECT o.order_id, o.invoice_no, o.order_date, o.order_status, o.payment_method, "
    "o.total_amount, COUNT(oi.item_id) AS item_count "
    "FROM orders o "
    "LEFT JOIN order_items oi ON oi.order_id = o.order_id "
    "WHERE o.customer_id = %s "
    "GROUP BY o.order_id "
    "ORDER BY o.order_date DESC, o.order_id DESC"
)


def _search_params(search: str) -> dict:
    """Build parameters for SEARCH_CONDITION, escaping LIKE wildcards typed by the user."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return {"search": search, "pattern": f"%{escaped}%"}


def count_customers(search: str = "") -> int:
    """Return how many customers match the search text."""
    return fetch_one(COUNT_CUSTOMERS_SQL, _search_params(search))["total"]


def search_customers(search: str = "", page: int = 1, per_page: int = CUSTOMERS_PER_PAGE,
                     sort: str = "id") -> list:
    """Return one page of customers matching the search text, with order counts and loyalty tier."""
    sort_key = sort if sort in LIST_CUSTOMERS_QUERIES else "id"
    params = _search_params(search)
    params["limit"] = per_page
    params["offset"] = (max(page, 1) - 1) * per_page
    try:
        return fetch_all(LIST_CUSTOMERS_QUERIES[sort_key], params)
    except errors.UndefinedFunction:
        return fetch_all(LIST_CUSTOMERS_FALLBACK_QUERIES[sort_key], params)


def get_customer(customer_id: int):
    """Return a single customer as a dict (including fn_customer_tier), or None."""
    try:
        return fetch_one(GET_CUSTOMER_SQL, (customer_id,))
    except errors.UndefinedFunction:
        return fetch_one(GET_CUSTOMER_FALLBACK_SQL, (customer_id,))


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^\+?[0-9 ()\-]{6,30}$")

# field name -> (label, max length, required); limits match sql/schema.sql
CUSTOMER_FIELDS = {
    "first_name": ("First name", 50, True),
    "last_name": ("Last name", 50, True),
    "email": ("Email", 120, True),
    "phone": ("Phone", 30, False),
    "city": ("City", 60, False),
    "country": ("Country", 60, True),
}


def validate_customer_form(form, exclude_id=None):
    """Clean and validate submitted customer fields. Returns (data, errors)."""
    data, form_errors = {}, {}
    for field, (label, max_length, required) in CUSTOMER_FIELDS.items():
        value = (form.get(field) or "").strip()
        if field == "email":
            value = value.lower()  # before the length check: lowercasing "İ" adds a character
        if required and not value:
            form_errors[field] = f"{label} is required."
        elif len(value) > max_length:
            form_errors[field] = f"{label} must be at most {max_length} characters."
        data[field] = value or None

    if data["email"] and "email" not in form_errors:
        if not EMAIL_PATTERN.match(data["email"]):
            form_errors["email"] = "Enter a valid email address."
        elif fetch_one(EMAIL_TAKEN_SQL, {"email": data["email"], "exclude_id": exclude_id or 0}):
            form_errors["email"] = DUPLICATE_EMAIL_MESSAGE

    if data["phone"] and "phone" not in form_errors and not PHONE_PATTERN.match(data["phone"]):
        form_errors["phone"] = "Phone may only contain digits, spaces, +, - and parentheses."

    return data, form_errors


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _mask_customer_pii(row: dict) -> dict:
    """Mask personal contact fields (email, phone) for viewer accounts."""
    if session.get("user_role") != "viewer":
        return row
    masked = dict(row)
    email = masked.get("email") or ""
    if "@" in email:
        local, domain = email.split("@", 1)
        masked["email"] = f"{local[:1]}***@{domain}"
    phone = masked.get("phone") or ""
    if phone:
        masked["phone"] = f"***{phone[-2:]}" if len(phone) >= 2 else "***"
    return masked


@customers_bp.route("/")
def list_customers():
    """Paginated, searchable and sortable customer list."""
    search = request.args.get("q", "").strip()
    sort = request.args.get("sort", "id")
    if sort not in SORT_OPTIONS:
        sort = "id"

    total = count_customers(search)
    total_pages = max(1, ceil(total / CUSTOMERS_PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)

    customers = [_mask_customer_pii(c) for c in search_customers(search, page, CUSTOMERS_PER_PAGE, sort)]

    return render_template(
        "customers/list.html",
        customers=customers,
        search=search,
        sort=sort,
        sort_options=SORT_OPTIONS,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@customers_bp.route("/new", methods=["GET", "POST"])
def create_customer():
    """Show the new-customer form and insert the customer after validation."""
    form_data, form_errors = {}, {}
    status_code = 200
    if request.method == "POST":
        form_data, form_errors = validate_customer_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_CUSTOMER_SQL, form_data, returning=True)
            except errors.UniqueViolation:
                form_errors["email"] = DUPLICATE_EMAIL_MESSAGE
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
                status_code = 400
            else:
                flash(f"Customer #{created['customer_id']} was created.", "success")
                return redirect(url_for("customers.list_customers"))
        if form_errors.get("email") == DUPLICATE_EMAIL_MESSAGE:
            flash(DUPLICATE_EMAIL_MESSAGE, "danger")
        elif form_errors:
            flash("Please fix the highlighted fields.", "danger")

    return render_template(
        "customers/form.html", customer=form_data, errors=form_errors
    ), status_code


@customers_bp.route("/<int:customer_id>/edit", methods=["GET", "POST"])
def edit_customer(customer_id: int):
    """Show the edit form pre-filled with the customer's data and save changes."""
    customer = get_customer(customer_id)
    if customer is None:
        abort(404)

    form_data, form_errors = customer, {}
    status_code = 200
    if request.method == "POST":
        form_data, form_errors = validate_customer_form(request.form, exclude_id=customer_id)
        if not form_errors:
            form_data["customer_id"] = customer_id
            try:
                execute_query(UPDATE_CUSTOMER_SQL, form_data)
            except errors.UniqueViolation:
                form_errors["email"] = DUPLICATE_EMAIL_MESSAGE
            except DataError:
                flash(INVALID_VALUE_MESSAGE, "danger")
                status_code = 400
            else:
                flash(f"Customer #{customer_id} was updated.", "success")
                return redirect(url_for("customers.list_customers"))
        if form_errors.get("email") == DUPLICATE_EMAIL_MESSAGE:
            flash(DUPLICATE_EMAIL_MESSAGE, "danger")
        elif form_errors:
            flash("Please fix the highlighted fields.", "danger")

    return render_template(
        "customers/form.html", customer=form_data, errors=form_errors, customer_id=customer_id
    ), status_code


@customers_bp.route("/<int:customer_id>/delete", methods=["POST"])
def delete_customer(customer_id: int):
    """Delete a customer unless they still have orders (orders.customer_id is ON DELETE RESTRICT)."""
    customer = get_customer(customer_id)
    if customer is None:
        flash(f"Customer #{customer_id} does not exist.", "warning")
        return redirect(url_for("customers.list_customers"))

    order_count = fetch_one(CUSTOMER_ORDER_COUNT_SQL, (customer_id,))["total"]
    if order_count:
        flash(
            f"Customer #{customer_id} has {order_count} order{'s' if order_count != 1 else ''} "
            "and cannot be deleted. Delete their orders first.",
            "danger",
        )
        return redirect(url_for("customers.list_customers"))

    try:
        # The customer's reviews are removed too (reviews.customer_id is ON DELETE CASCADE)
        execute_query(DELETE_CUSTOMER_SQL, (customer_id,))
    except errors.ForeignKeyViolation:
        flash(f"Customer #{customer_id} is still referenced by other records and was not deleted.", "danger")
    else:
        flash(f"Customer #{customer_id} ({customer['first_name']} {customer['last_name']}) was deleted.", "success")
    return redirect(url_for("customers.list_customers"))


@customers_bp.route("/<int:customer_id>")
def customer_detail(customer_id: int):
    """Customer profile with order history and spending summary."""
    customer = get_customer(customer_id)
    if customer is None:
        abort(404)

    return render_template(
        "customers/detail.html",
        customer=_mask_customer_pii(customer),
        stats=fetch_one(CUSTOMER_STATS_SQL, (customer_id,)),
        orders=fetch_all(CUSTOMER_ORDERS_SQL, (customer_id,)),
    )
