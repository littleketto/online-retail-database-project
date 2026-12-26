from functools import wraps
import hmac
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

auth_bp = Blueprint("auth", __name__)


def _is_safe_redirect_url(target: str) -> bool:
    """Allow only relative redirects on the same host."""
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


def login_required(view_func):
    """Require an active admin session before accessing a protected route."""

    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not session.get("admin_logged_in"):
            flash("Please log in as an administrator to access that page.", "warning")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view_func(*args, **kwargs)

    return wrapped_view


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Render the admin login form and authenticate credentials into session."""
    if session.get("admin_logged_in"):
        return redirect(url_for("index"))

    next_url = request.args.get("next") or request.form.get("next") or ""

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        expected_user = current_app.config.get("ADMIN_USERNAME", "admin")
        expected_pass = current_app.config.get("ADMIN_PASSWORD", "admin123")

        user_ok = hmac.compare_digest(username, expected_user)
        pass_ok = hmac.compare_digest(password, expected_pass)

        if user_ok and pass_ok:
            session.clear()
            session["admin_logged_in"] = True
            session["admin_username"] = username
            flash(f"Welcome back, {username}.", "success")
            if _is_safe_redirect_url(next_url):
                return redirect(next_url)
            return redirect(url_for("index"))

        flash("Invalid administrator username or password.", "danger")
        return render_template("auth/login.html", username=username, next_url=next_url), 401

    return render_template("auth/login.html", username="", next_url=next_url)


@auth_bp.route("/logout", methods=["POST", "GET"])
def logout():
    """Clear the current administrator session and redirect to login."""
    was_logged_in = session.get("admin_logged_in", False)
    session.clear()
    if was_logged_in:
        flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
