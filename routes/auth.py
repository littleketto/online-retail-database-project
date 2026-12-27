from collections import deque
from functools import wraps
import math
import os
import re
import threading
import time
from urllib.parse import urlparse

import click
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
import psycopg2
from psycopg2 import errors
from werkzeug.security import check_password_hash, generate_password_hash

from db import execute_query, fetch_all, fetch_one, transaction

# cli_group=None exposes the command as `flask create-admin`, not `flask auth create-admin`.
auth_bp = Blueprint("auth", __name__, cli_group=None)

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,50}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LEN = 8
MIN_ADMIN_PASSWORD_LEN = 12
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 60
REGISTER_MAX_ATTEMPTS = 5
REGISTER_WINDOW_SECONDS = 300
# Equalize timing on unknown usernames during login so response latency cannot enumerate accounts.
_DUMMY_PASSWORD_HASH = generate_password_hash("dummy-timing-equalizer-password")
VALID_ROLES = ("admin", "staff", "viewer")
# Names nobody may self-register, in lowercase; create-admin may still use them.
RESERVED_USERNAMES = {
    "admin",
    "administrator",
    "moderator",
    "owner",
    "postgres",
    "root",
    "staff",
    "superadmin",
    "superuser",
    "support",
    "sysadmin",
    "system",
}
# The only endpoints reachable without a session; everything else is denied by default.
PUBLIC_ENDPOINTS = {"static", "health", "auth.login", "auth.logout", "auth.register"}
# Require a session, but are open to every role (viewers may change their own password).
ALL_ROLES_ENDPOINTS = {"auth.profile"}
# The users table is unreachable, or sql/schema.sql has not been (re)applied.
USER_DB_ERRORS = (errors.UndefinedTable, errors.UndefinedColumn, psycopg2.OperationalError)


# ---------------------------------------------------------------------------
# Raw SQL queries for users table
# ---------------------------------------------------------------------------

GET_USER_BY_USERNAME_SQL = (
    "SELECT user_id, username, email, password_hash, role, created_at, session_version "
    "FROM users WHERE LOWER(username) = LOWER(%s)"
)

GET_SESSION_USER_SQL = (
    "SELECT user_id, username, role, session_version FROM users WHERE user_id = %s"
)

GET_USER_BY_ID_SQL = (
    "SELECT user_id, username, email, password_hash, role, created_at "
    "FROM users WHERE user_id = %s"
)

INSERT_USER_SQL = (
    "INSERT INTO users (username, email, password_hash, role) "
    "VALUES (%(username)s, %(email)s, %(password_hash)s, %(role)s) "
    "RETURNING user_id, username, email, role, created_at, session_version"
)

# Incrementing session_version invalidates every session opened with the old password.
UPDATE_USER_PASSWORD_SQL = (
    "UPDATE users SET password_hash = %s, session_version = session_version + 1 "
    "WHERE user_id = %s RETURNING user_id, session_version"
)

LIST_USERS_SQL = (
    "SELECT user_id, username, email, role, created_at "
    "FROM users ORDER BY CASE role WHEN 'admin' THEN 1 WHEN 'staff' THEN 2 ELSE 3 END, username ASC"
)

UPDATE_USER_ROLE_SQL = "UPDATE users SET role = %s WHERE user_id = %s"

DELETE_USER_SQL = "DELETE FROM users WHERE user_id = %s"

COUNT_ADMINS_SQL = "SELECT COUNT(*) AS total FROM users WHERE role = 'admin'"


class SlidingWindowRateLimiter:
    """Thread-safe limit on attempts per key within a sliding time window.

    The counts live in this process: they reset on restart, and each worker process
    of a multi-process server counts separately.
    """

    def __init__(self, max_attempts: int, window_seconds: float):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._attempts = {}
        self._next_cleanup = 0.0

    def hit(self, key: str, now: float | None = None) -> int:
        """Record an attempt; return 0 if it is allowed, else the seconds until the next one is.

        Refused attempts are not recorded, so retrying does not prolong the block.
        """
        with self._lock:
            if now is None:
                now = time.monotonic()
            cutoff = now - self.window_seconds
            if now >= self._next_cleanup:
                # Forget idle keys, so the dictionary cannot grow without bound.
                self._attempts = {k: v for k, v in self._attempts.items() if v[-1] > cutoff}
                self._next_cleanup = now + self.window_seconds

            attempts = self._attempts.setdefault(key, deque())
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if len(attempts) >= self.max_attempts:
                return max(1, math.ceil(attempts[0] - cutoff))
            attempts.append(now)
            return 0

    def reset(self) -> None:
        """Forget all attempts."""
        with self._lock:
            self._attempts.clear()
            self._next_cleanup = 0.0


login_limiter = SlidingWindowRateLimiter(LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS)
register_limiter = SlidingWindowRateLimiter(REGISTER_MAX_ATTEMPTS, REGISTER_WINDOW_SECONDS)


def _is_safe_redirect_url(target: str) -> bool:
    """Allow only relative redirects on the same host."""
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


def _set_user_session(username: str, user_id: int, role: str, session_version: int) -> None:
    """Store authenticated user details in Flask session."""
    session.clear()
    session["admin_logged_in"] = True
    session["admin_username"] = username
    session["user_role"] = role
    session["user_id"] = user_id
    session["session_version"] = session_version


def _load_session_user():
    """Return the current users row behind the session, or None if the session is stale."""
    user_id = session.get("user_id")
    if user_id is None:
        return None
    user = fetch_one(GET_SESSION_USER_SQL, (user_id,))
    if user is None or user["session_version"] != session.get("session_version"):
        return None
    return user


@auth_bp.cli.command("create-admin")
def create_admin():
    """Create the first admin from ADMIN_USERNAME and ADMIN_PASSWORD.

    Refuses to run once any admin exists, and never changes an existing account.
    """
    username = os.getenv("ADMIN_USERNAME", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")

    if not username or not password:
        raise click.ClickException("Set ADMIN_USERNAME and ADMIN_PASSWORD (see .env.example).")
    if not USERNAME_RE.match(username):
        raise click.ClickException(
            "ADMIN_USERNAME must be 3-50 characters (letters, digits, _, ., -)."
        )
    if len(password) < MIN_ADMIN_PASSWORD_LEN:
        raise click.ClickException(
            f"ADMIN_PASSWORD must be at least {MIN_ADMIN_PASSWORD_LEN} characters."
        )

    try:
        if fetch_one(COUNT_ADMINS_SQL)["total"] > 0:
            raise click.ClickException("An admin account already exists; nothing was changed.")
        if fetch_one(GET_USER_BY_USERNAME_SQL, (username,)) is not None:
            raise click.ClickException(
                f"User '{username}' already exists without the admin role; "
                "choose a different ADMIN_USERNAME."
            )
        created = execute_query(
            INSERT_USER_SQL,
            {
                "username": username,
                "email": f"{username.lower()}@retail.local",
                "password_hash": generate_password_hash(password),
                "role": "admin",
            },
            returning=True,
        )
    except errors.UniqueViolation:
        raise click.ClickException(
            "That username or its @retail.local email is already registered; "
            "choose a different ADMIN_USERNAME."
        )
    except (errors.UndefinedTable, errors.UndefinedColumn):
        raise click.ClickException(
            "Database tables are missing or outdated; apply sql/schema.sql first."
        )
    except psycopg2.OperationalError as exc:
        raise click.ClickException(f"Cannot reach PostgreSQL: {exc}")

    click.echo(f"Admin '{created['username']}' created. Remove ADMIN_PASSWORD from .env now.")


def login_required(view_func):
    """Require an active user session before accessing a protected route."""

    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not session.get("admin_logged_in"):
            flash("Please log in to access that page.", "warning")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view_func(*args, **kwargs)

    return wrapped_view


def role_required(*allowed_roles):
    """Require an active user session whose role is in allowed_roles (else HTTP 403)."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(*args, **kwargs):
            if not session.get("admin_logged_in"):
                flash("Please log in to access that page.", "warning")
                return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
            current_role = session.get("user_role", "viewer")
            if current_role not in allowed_roles:
                roles_label = ", ".join(allowed_roles)
                return (
                    render_template(
                        "auth/forbidden.html",
                        message=(
                            f"This action requires one of the following roles: {roles_label}. "
                            f"Your current role is '{current_role}'."
                        ),
                    ),
                    403,
                )
            return view_func(*args, **kwargs)

        return wrapped_view

    return decorator


@auth_bp.app_context_processor
def inject_role_helpers():
    """Expose current_user_role and has_role(*roles) to all Jinja2 templates."""
    current_role = session.get("user_role") if session.get("admin_logged_in") else None

    def has_role(*roles) -> bool:
        return current_role in roles

    return {"current_user_role": current_role, "has_role": has_role}


@auth_bp.before_app_request
def enforce_rbac():
    """Deny anonymous and stale sessions, then enforce viewer and staff role permissions.

    The session cookie only says who the user is. The account and its role are read from
    the database on every request, so demotions and deletions apply immediately.
    """
    endpoint = request.endpoint or ""
    if endpoint in PUBLIC_ENDPOINTS:
        return None

    user = None
    message = "Please log in to access that page."
    if session.get("admin_logged_in"):
        try:
            user = _load_session_user()
        except USER_DB_ERRORS:
            # Fail closed, but keep the session: it may still be valid once the database is back.
            current_app.logger.exception("Could not verify the session against the users table")
            return "Service unavailable: your session cannot be verified right now.", 503
        if user is None:
            session.clear()
            message = "Your session is no longer valid. Please log in again."

    if user is None:
        # Unmatched URLs (e.g. the browser's /favicon.ico) should not queue a message.
        if endpoint:
            flash(message, "warning")
        # The login redirect is a GET, so do not send users back to a POST-only URL.
        accepts_get = request.method == "GET" or (
            request.url_rule is not None and "GET" in request.url_rule.methods
        )
        next_url = request.full_path.rstrip("?") if accepts_get else None
        return redirect(url_for("auth.login", next=next_url))

    role = user["role"]
    # Write only on change, so ordinary responses do not re-send the session cookie.
    if session.get("user_role") != role:
        session["user_role"] = role

    if endpoint in ALL_ROLES_ENDPOINTS:
        return None

    path = request.path.rstrip("/")

    if role == "viewer":
        is_write_form = path.endswith("/new") or path.endswith("/edit") or path.endswith("/status")
        if request.method != "GET" or is_write_form:
            return (
                render_template(
                    "auth/forbidden.html",
                    message="Viewer accounts have read-only access. Ask an administrator to upgrade your role to Staff or Admin.",
                ),
                403,
            )

    if role == "staff" and path.endswith("/delete"):
        return (
            render_template(
                "auth/forbidden.html",
                message="Only Admin accounts are allowed to delete records.",
            ),
            403,
        )

    return None


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Render the login form and authenticate against the PostgreSQL users table."""
    if session.get("admin_logged_in"):
        return redirect("/")

    next_url = request.args.get("next") or request.form.get("next") or ""

    if request.method == "POST":
        retry_after = register_limiter.hit((request.remote_addr or "").strip())
        if retry_after:
            flash(f"Too many registration attempts. Try again in {retry_after} seconds.", "danger")
            page = render_template("auth/register.html", form_data={}, errors={})
            return page, 429, {"Retry-After": str(retry_after)}

        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        # Key by both IP and username so one client behind a shared NAT/Docker IP
        # cannot lock out other accounts.
        rate_key = f"{(request.remote_addr or '').strip()}:{username.lower()}"
        retry_after = login_limiter.hit(rate_key)
        if retry_after:
            flash(f"Too many login attempts. Try again in {retry_after} seconds.", "danger")
            page = render_template("auth/login.html", username=username, next_url=next_url)
            return page, 429, {"Retry-After": str(retry_after)}

        try:
            db_user = fetch_one(GET_USER_BY_USERNAME_SQL, (username,))
        except USER_DB_ERRORS:
            flash("Login is unavailable because the user database cannot be reached.", "danger")
            return render_template("auth/login.html", username=username, next_url=next_url), 503

        if db_user is None:
            # Always run a hash check to prevent username enumeration via response timing.
            check_password_hash(_DUMMY_PASSWORD_HASH, password)
        elif check_password_hash(db_user["password_hash"], password):
            _set_user_session(
                db_user["username"],
                user_id=db_user["user_id"],
                role=db_user["role"],
                session_version=db_user["session_version"],
            )
            flash(f"Welcome back, {db_user['username']}.", "success")
            if _is_safe_redirect_url(next_url):
                return redirect(next_url)
            return redirect("/")

        flash("Invalid username or password.", "danger")
        return render_template("auth/login.html", username=username, next_url=next_url), 401

    return render_template("auth/login.html", username="", next_url=next_url)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Register a new application account with a hashed password in PostgreSQL."""
    if session.get("admin_logged_in"):
        return redirect("/")

    if request.method == "POST":
        retry_after = register_limiter.hit((request.remote_addr or "").strip())
        if retry_after:
            flash(f"Too many registration attempts. Try again in {retry_after} seconds.", "danger")
            page = render_template("auth/register.html", form_data={}, errors={})
            return page, 429, {"Retry-After": str(retry_after)}

        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        form_errors = {}
        if not USERNAME_RE.match(username):
            form_errors["username"] = "Username must be 3-50 characters (letters, digits, _, ., -)."
        elif username.lower() in RESERVED_USERNAMES:
            form_errors["username"] = "That username is reserved. Choose a different one."
        if not EMAIL_RE.match(email) or len(email) > 120:
            form_errors["email"] = "Enter a valid email address (max 120 characters)."
        if len(password) < MIN_PASSWORD_LEN:
            form_errors["password"] = f"Password must be at least {MIN_PASSWORD_LEN} characters."
        if password != confirm_password:
            form_errors["confirm_password"] = "Passwords do not match."

        if not form_errors:
            try:
                if fetch_one(GET_USER_BY_USERNAME_SQL, (username,)) is not None:
                    form_errors["username"] = "That username or email is already registered."
            except USER_DB_ERRORS:
                flash("Registration is unavailable because the user database cannot be reached.", "danger")
                return render_template(
                    "auth/register.html",
                    form_data={"username": username, "email": email},
                    errors={},
                ), 503

        if not form_errors:
            try:
                created = execute_query(
                    INSERT_USER_SQL,
                    {
                        "username": username,
                        "email": email,
                        "password_hash": generate_password_hash(password),
                        "role": "viewer",
                    },
                    returning=True,
                )
                _set_user_session(
                    created["username"],
                    user_id=created["user_id"],
                    role=created["role"],
                    session_version=created["session_version"],
                )
                flash(f"Account created! Welcome, {created['username']}.", "success")
                return redirect("/")
            except errors.UniqueViolation:
                # Duplicate email, or a concurrent request took the name after the check above.
                form_errors["username"] = "That username or email is already registered."

        return render_template(
            "auth/register.html",
            form_data={"username": username, "email": email},
            errors=form_errors,
        ), 400

    return render_template("auth/register.html", form_data={}, errors={})


@auth_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    """Display the logged-in user's account profile and allow password updates."""
    user = None
    user_id = session.get("user_id")
    username = session.get("admin_username", "admin")

    try:
        if user_id is not None:
            user = fetch_one(GET_USER_BY_ID_SQL, (user_id,))
        if user is None:
            user = fetch_one(GET_USER_BY_USERNAME_SQL, (username,))
    except (errors.UndefinedTable, psycopg2.OperationalError):
        user = None

    form_errors = {}
    if request.method == "POST":
        current_password = request.form.get("current_password") or ""
        new_password = request.form.get("new_password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        if user is None:
            flash("User account record is not stored in the database yet.", "warning")
            return redirect(url_for("auth.profile"))

        if not check_password_hash(user["password_hash"], current_password):
            form_errors["current_password"] = "Current password is incorrect."
        if len(new_password) < MIN_PASSWORD_LEN:
            form_errors["new_password"] = f"New password must be at least {MIN_PASSWORD_LEN} characters."
        if new_password != confirm_password:
            form_errors["confirm_password"] = "New passwords do not match."

        if not form_errors:
            updated = execute_query(
                UPDATE_USER_PASSWORD_SQL,
                (generate_password_hash(new_password), user["user_id"]),
                returning=True,
            )
            if updated is not None:  # None: the account was deleted during this request.
                # Keep this session signed in; all others still carry the old version.
                session["session_version"] = updated["session_version"]
                flash("Your password has been updated. Other sessions were signed out.", "success")
            return redirect(url_for("auth.profile"))

        return render_template("auth/profile.html", user=user, errors=form_errors), 400

    return render_template("auth/profile.html", user=user, errors=form_errors)


@auth_bp.route("/users")
@role_required("admin")
def manage_users():
    """Admin-only user management directory for viewing accounts and assigning roles."""
    users = fetch_all(LIST_USERS_SQL)
    return render_template("auth/users.html", users=users, roles=VALID_ROLES)


@auth_bp.route("/users/<int:user_id>/role", methods=["POST"])
@role_required("admin")
def update_user_role(user_id: int):
    """Update a user's RBAC role while preventing demotion of the last admin."""
    new_role = (request.form.get("role") or "").strip().lower()
    if new_role not in VALID_ROLES:
        flash("Select a valid role (admin, staff, or viewer).", "danger")
        return redirect(url_for("auth.manage_users"))

    with transaction() as cur:
        # Lock all admin rows in deterministic user_id order to prevent concurrent last-admin demotion.
        cur.execute("SELECT user_id FROM users WHERE role = 'admin' ORDER BY user_id FOR UPDATE")
        admin_ids = [row["user_id"] for row in cur.fetchall()]

        cur.execute(GET_USER_BY_ID_SQL, (user_id,))
        target = cur.fetchone()
        if target is None:
            flash(f"User #{user_id} does not exist.", "warning")
            return redirect(url_for("auth.manage_users"))

        if target["role"] == "admin" and new_role != "admin" and len(admin_ids) <= 1:
            flash("Cannot demote the last remaining administrator account.", "danger")
            return redirect(url_for("auth.manage_users"))

        cur.execute(UPDATE_USER_ROLE_SQL, (new_role, user_id))

    if session.get("user_id") == user_id:
        session["user_role"] = new_role
    flash(f"Updated '{target['username']}' role to {new_role.upper()}.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/users/<int:user_id>/delete", methods=["POST"])
@role_required("admin")
def delete_user(user_id: int):
    """Delete a user account while protecting self and the last remaining admin."""
    if session.get("user_id") == user_id:
        flash("You cannot delete your own currently logged-in account.", "danger")
        return redirect(url_for("auth.manage_users"))

    with transaction() as cur:
        # Lock all admin rows in deterministic user_id order to prevent concurrent last-admin deletion.
        cur.execute("SELECT user_id FROM users WHERE role = 'admin' ORDER BY user_id FOR UPDATE")
        admin_ids = [row["user_id"] for row in cur.fetchall()]

        cur.execute(GET_USER_BY_ID_SQL, (user_id,))
        target = cur.fetchone()
        if target is None:
            flash(f"User #{user_id} does not exist.", "warning")
            return redirect(url_for("auth.manage_users"))

        if target["role"] == "admin" and len(admin_ids) <= 1:
            flash("Cannot delete the last remaining administrator account.", "danger")
            return redirect(url_for("auth.manage_users"))

        cur.execute(DELETE_USER_SQL, (user_id,))

    flash(f"User '{target['username']}' (#{user_id}) was deleted.", "success")
    return redirect(url_for("auth.manage_users"))


@auth_bp.route("/logout", methods=["POST"])
def logout():
    """Clear the current user session and redirect to login."""
    was_logged_in = session.get("admin_logged_in", False)
    session.clear()
    if was_logged_in:
        flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
