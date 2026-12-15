"""Reviews module: raw SQL queries and Flask routes for the reviews table."""
from math import ceil

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg2 import errors

from db import execute_query, fetch_all, fetch_one

reviews_bp = Blueprint("reviews", __name__, url_prefix="/reviews")

REVIEWS_PER_PAGE = 20
VALID_RATINGS = (1, 2, 3, 4, 5)
DUPLICATE_REVIEW_MESSAGE = (
    "This customer has already reviewed this product. Edit the existing review instead."
)


# ---------------------------------------------------------------------------
# Raw SQL queries
# ---------------------------------------------------------------------------

# Optional rating (1-5), approval state ('approved'/'hidden'), product_id, and free-text search
REVIEW_FILTER = (
    "(%(rating)s IS NULL OR r.rating = %(rating)s) "
    "AND (%(approval)s = '' "
    "OR (%(approval)s = 'approved' AND r.is_approved = TRUE) "
    "OR (%(approval)s = 'hidden' AND r.is_approved = FALSE)) "
    "AND (%(product_id)s IS NULL OR r.product_id = %(product_id)s) "
    "AND (%(search)s = '' "
    "OR r.review_title ILIKE %(pattern)s "
    "OR r.review_text ILIKE %(pattern)s "
    "OR p.product_name ILIKE %(pattern)s "
    "OR p.stock_code ILIKE %(pattern)s "
    "OR CONCAT(c.first_name, ' ', c.last_name) ILIKE %(pattern)s "
    "OR c.email ILIKE %(pattern)s)"
)

COUNT_REVIEWS_SQL = (
    "SELECT COUNT(*) AS total "
    "FROM reviews r "
    "JOIN products p ON p.product_id = r.product_id "
    "JOIN customers c ON c.customer_id = r.customer_id "
    "WHERE " + REVIEW_FILTER
)

# Paginated reviews joined with product and customer details (newest first)
LIST_REVIEWS_SQL = (
    "SELECT r.review_id, r.product_id, r.customer_id, r.rating, "
    "r.review_title, r.review_text, r.review_date, r.is_approved, "
    "p.stock_code, p.product_name, "
    "c.first_name, c.last_name, c.email, c.country "
    "FROM reviews r "
    "JOIN products p ON p.product_id = r.product_id "
    "JOIN customers c ON c.customer_id = r.customer_id "
    "WHERE " + REVIEW_FILTER + " "
    "ORDER BY r.review_date DESC, r.review_id DESC "
    "LIMIT %(limit)s OFFSET %(offset)s"
)

RATING_SUMMARY_SQL = (
    "SELECT rating, COUNT(*) AS review_count "
    "FROM reviews "
    "GROUP BY rating "
    "ORDER BY rating DESC"
)

REVIEW_OVERALL_STATS_SQL = (
    "SELECT COUNT(*) AS total_reviews, "
    "COALESCE(ROUND(AVG(rating)::numeric, 2), 0) AS avg_rating, "
    "COUNT(*) FILTER (WHERE is_approved = TRUE) AS approved_count "
    "FROM reviews"
)

GET_REVIEW_SQL = (
    "SELECT r.review_id, r.product_id, r.customer_id, r.rating, "
    "r.review_title, r.review_text, r.review_date, r.is_approved, "
    "p.stock_code, p.product_name, "
    "c.first_name, c.last_name, c.email "
    "FROM reviews r "
    "JOIN products p ON p.product_id = r.product_id "
    "JOIN customers c ON c.customer_id = r.customer_id "
    "WHERE r.review_id = %s"
)

LIST_PRODUCT_OPTIONS_SQL = (
    "SELECT product_id, stock_code, product_name "
    "FROM products "
    "ORDER BY product_name ASC, product_id ASC"
)

LIST_CUSTOMER_OPTIONS_SQL = (
    "SELECT customer_id, first_name, last_name, country "
    "FROM customers "
    "ORDER BY last_name ASC, first_name ASC, customer_id ASC"
)

PRODUCT_EXISTS_SQL = "SELECT product_id FROM products WHERE product_id = %s"
CUSTOMER_EXISTS_SQL = "SELECT customer_id FROM customers WHERE customer_id = %s"

INSERT_REVIEW_SQL = (
    "INSERT INTO reviews "
    "(product_id, customer_id, rating, review_title, review_text, is_approved) "
    "VALUES (%(product_id)s, %(customer_id)s, %(rating)s, "
    "%(review_title)s, %(review_text)s, %(is_approved)s) "
    "RETURNING review_id"
)

UPDATE_REVIEW_SQL = (
    "UPDATE reviews SET "
    "product_id = %(product_id)s, customer_id = %(customer_id)s, "
    "rating = %(rating)s, review_title = %(review_title)s, "
    "review_text = %(review_text)s, is_approved = %(is_approved)s "
    "WHERE review_id = %(review_id)s"
)

SET_REVIEW_APPROVAL_SQL = (
    "UPDATE reviews SET is_approved = %s WHERE review_id = %s"
)

BULK_SET_REVIEW_APPROVAL_SQL = (
    "UPDATE reviews SET is_approved = %s WHERE review_id = ANY(%s)"
)

DELETE_REVIEW_SQL = "DELETE FROM reviews WHERE review_id = %s"


def _filter_params(
    search: str = "",
    rating: int = None,
    approval: str = "",
    product_id: int = None,
) -> dict:
    """Build parameters for REVIEW_FILTER, escaping LIKE wildcards."""
    search = (search or "").strip()
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    approval_value = approval if approval in ("approved", "hidden") else ""
    rating_value = rating if rating in VALID_RATINGS else None
    return {
        "search": search,
        "pattern": f"%{escaped}%",
        "rating": rating_value,
        "approval": approval_value,
        "product_id": product_id,
    }


def count_reviews(
    search: str = "",
    rating: int = None,
    approval: str = "",
    product_id: int = None,
) -> int:
    """Return how many reviews match the given filters."""
    return fetch_one(
        COUNT_REVIEWS_SQL,
        _filter_params(search=search, rating=rating, approval=approval, product_id=product_id),
    )["total"]


def list_reviews_page(
    search: str = "",
    rating: int = None,
    approval: str = "",
    product_id: int = None,
    page: int = 1,
    per_page: int = REVIEWS_PER_PAGE,
) -> list:
    """Return one page of reviews (newest first) joined with products and customers."""
    params = _filter_params(search=search, rating=rating, approval=approval, product_id=product_id)
    params["limit"] = per_page
    params["offset"] = (max(page, 1) - 1) * per_page
    return fetch_all(LIST_REVIEWS_SQL, params)


def rating_summary() -> dict:
    """Return {rating: count} for ratings 5 down to 1."""
    counts = {star: 0 for star in reversed(VALID_RATINGS)}
    for row in fetch_all(RATING_SUMMARY_SQL):
        counts[row["rating"]] = row["review_count"]
    return counts


def review_overall_stats() -> dict:
    """Return total review count, average rating, and approved review count."""
    return fetch_one(REVIEW_OVERALL_STATS_SQL)


def get_review(review_id: int):
    """Return a single review joined with product and customer info, or None."""
    return fetch_one(GET_REVIEW_SQL, (review_id,))


def list_product_options() -> list:
    """Return all products ordered for dropdown selection."""
    return fetch_all(LIST_PRODUCT_OPTIONS_SQL)


def list_customer_options() -> list:
    """Return all customers ordered for dropdown selection."""
    return fetch_all(LIST_CUSTOMER_OPTIONS_SQL)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _parse_optional_int(value: str):
    """Parse a positive integer query/form parameter, returning None if blank or invalid."""
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def validate_review_form(form):
    """Clean and validate submitted review fields. Returns (data, errors)."""
    data, form_errors = {}, {}

    product_id = _parse_optional_int(form.get("product_id"))
    if product_id is None:
        form_errors["product_id"] = "Select a product."
    elif fetch_one(PRODUCT_EXISTS_SQL, (product_id,)) is None:
        form_errors["product_id"] = "The selected product does not exist."
    data["product_id"] = product_id

    customer_id = _parse_optional_int(form.get("customer_id"))
    if customer_id is None:
        form_errors["customer_id"] = "Select a customer."
    elif fetch_one(CUSTOMER_EXISTS_SQL, (customer_id,)) is None:
        form_errors["customer_id"] = "The selected customer does not exist."
    data["customer_id"] = customer_id

    raw_rating = (form.get("rating") or "").strip()
    try:
        rating = int(raw_rating)
        if rating not in VALID_RATINGS:
            form_errors["rating"] = "Select a star rating between 1 and 5."
        data["rating"] = rating
    except ValueError:
        form_errors["rating"] = "Select a star rating between 1 and 5."
        data["rating"] = None

    review_title = (form.get("review_title") or "").strip()
    if not review_title:
        form_errors["review_title"] = "Review title is required."
    elif len(review_title) > 100:
        form_errors["review_title"] = "Review title must be at most 100 characters."
    data["review_title"] = review_title

    review_text = (form.get("review_text") or "").strip()
    if not review_text:
        form_errors["review_text"] = "Review text is required."
    elif len(review_text) > 2000:
        form_errors["review_text"] = "Review text must be at most 2000 characters."
    data["review_text"] = review_text

    data["is_approved"] = form.get("is_approved") == "1"

    return data, form_errors


@reviews_bp.route("/")
def list_reviews():
    """Paginated product reviews table with star rating badges and filters."""
    search = request.args.get("q", "").strip()
    rating = _parse_optional_int(request.args.get("rating"))
    if rating not in VALID_RATINGS:
        rating = None
    approval = request.args.get("approval", "").strip()
    if approval not in ("approved", "hidden"):
        approval = ""
    product_id = _parse_optional_int(request.args.get("product_id"))

    total = count_reviews(search=search, rating=rating, approval=approval, product_id=product_id)
    total_pages = max(1, ceil(total / REVIEWS_PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)

    reviews = list_reviews_page(
        search=search,
        rating=rating,
        approval=approval,
        product_id=product_id,
        page=page,
        per_page=REVIEWS_PER_PAGE,
    )
    summary = rating_summary()
    stats = review_overall_stats()

    return render_template(
        "reviews/list.html",
        reviews=reviews,
        search=search,
        rating=rating,
        approval=approval,
        product_id=product_id,
        rating_summary=summary,
        stats=stats,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@reviews_bp.route("/new", methods=["GET", "POST"])
def create_review():
    """Render and handle the new product review submission form."""
    products = list_product_options()
    customers = list_customer_options()

    if request.method == "POST":
        data, form_errors = validate_review_form(request.form)
        if not form_errors:
            try:
                created = execute_query(INSERT_REVIEW_SQL, data, returning=True)
            except errors.ForeignKeyViolation:
                flash("Selected product or customer no longer exists.", "danger")
            except errors.UniqueViolation:
                flash(DUPLICATE_REVIEW_MESSAGE, "danger")
            else:
                flash(
                    f"Review #{created['review_id']} ({data['rating']}/5 stars) submitted.",
                    "success",
                )
                return redirect(url_for("reviews.list_reviews"))
        return render_template(
            "reviews/form.html",
            review=request.form,
            products=products,
            customers=customers,
            errors=form_errors,
        ), 400

    initial = {
        "product_id": request.args.get("product_id", type=int),
        "customer_id": request.args.get("customer_id", type=int),
        "is_approved": True,
    }
    return render_template(
        "reviews/form.html",
        review=initial,
        products=products,
        customers=customers,
        errors={},
    )


@reviews_bp.route("/<int:review_id>/edit", methods=["GET", "POST"])
def edit_review(review_id: int):
    """Edit an existing product review."""
    review = get_review(review_id)
    if review is None:
        abort(404)

    products = list_product_options()
    customers = list_customer_options()

    if request.method == "POST":
        data, form_errors = validate_review_form(request.form)
        if not form_errors:
            data["review_id"] = review_id
            try:
                execute_query(UPDATE_REVIEW_SQL, data)
            except errors.ForeignKeyViolation:
                flash("Selected product or customer no longer exists.", "danger")
            except errors.UniqueViolation:
                flash(DUPLICATE_REVIEW_MESSAGE, "danger")
            else:
                flash(f"Review #{review_id} was updated.", "success")
                return redirect(url_for("reviews.list_reviews"))
        return render_template(
            "reviews/form.html",
            review=request.form,
            review_id=review_id,
            products=products,
            customers=customers,
            errors=form_errors,
        ), 400

    return render_template(
        "reviews/form.html",
        review=review,
        review_id=review_id,
        products=products,
        customers=customers,
        errors={},
    )


def _redirect_to_list_from_form():
    """Redirect back to the reviews list while preserving active filter parameters."""
    return redirect(
        url_for(
            "reviews.list_reviews",
            q=request.form.get("q") or None,
            rating=request.form.get("rating") or None,
            approval=request.form.get("approval") or None,
            product_id=request.form.get("product_id") or None,
            page=request.form.get("page") or None,
        )
    )


@reviews_bp.route("/<int:review_id>/approval", methods=["POST"])
def toggle_review_approval(review_id: int):
    """Toggle a review's is_approved flag from the inline checkbox control."""
    review = get_review(review_id)
    if review is None:
        flash(f"Review #{review_id} does not exist.", "warning")
        return redirect(url_for("reviews.list_reviews"))

    new_approved = request.form.get("is_approved") == "1"
    execute_query(SET_REVIEW_APPROVAL_SQL, (new_approved, review_id))
    state_label = "approved" if new_approved else "hidden"
    flash(f"Review #{review_id} marked as {state_label}.", "success")
    return _redirect_to_list_from_form()


@reviews_bp.route("/bulk-approval", methods=["POST"])
def bulk_review_approval():
    """Approve or hide multiple selected reviews in a single SQL UPDATE."""
    action = (request.form.get("action") or "").strip().lower()
    if action not in ("approve", "hide"):
        flash("Select a valid bulk action.", "warning")
        return _redirect_to_list_from_form()

    review_ids = []
    seen = set()
    for raw_id in request.form.getlist("review_ids"):
        parsed = _parse_optional_int(raw_id)
        if parsed is not None and parsed not in seen:
            seen.add(parsed)
            review_ids.append(parsed)

    if not review_ids:
        flash("Select at least one review first.", "warning")
        return _redirect_to_list_from_form()

    new_approved = action == "approve"
    updated = execute_query(BULK_SET_REVIEW_APPROVAL_SQL, (new_approved, review_ids))
    state_label = "approved" if new_approved else "hidden"
    noun = "review" if updated == 1 else "reviews"
    flash(f"{updated} {noun} marked as {state_label}.", "success")
    return _redirect_to_list_from_form()


@reviews_bp.route("/<int:review_id>/delete", methods=["POST"])
def delete_review(review_id: int):
    """Delete a product review."""
    review = get_review(review_id)
    if review is None:
        flash(f"Review #{review_id} does not exist.", "warning")
        return redirect(url_for("reviews.list_reviews"))

    execute_query(DELETE_REVIEW_SQL, (review_id,))
    flash(f"Review #{review_id} ({review['review_title']}) was deleted.", "success")
    return redirect(url_for("reviews.list_reviews"))
