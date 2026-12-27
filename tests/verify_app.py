# Owner: Emirhan Ulu (ulue23)
"""Verification script for all 8 CRUD endpoints, auth/export/dashboard routes, and SQL safety.

Usage:
    python tests/verify_app.py
    python tests/verify_app.py --live-db

The checks against PostgreSQL run whenever it is reachable, and their changes are rolled back.
With --live-db an unreachable database is a failure; without it those checks are skipped.
"""

import argparse
import ast
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import psycopg2
import psycopg2.errors
from dotenv import load_dotenv
from flask import render_template, session
from psycopg2.extensions import TRANSACTION_STATUS_IDLE
from psycopg2.pool import PoolError
from werkzeug.datastructures import FileStorage

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# config.py refuses to load without a key; use a throwaway one for this run.
os.environ["FLASK_SECRET_KEY"] = secrets.token_hex(32)
# It also requires a database password; keep the real one from .env for the live checks.
load_dotenv(ROOT_DIR / ".env")
if not os.environ.get("APP_DB_PASSWORD", "").strip():
    os.environ["APP_DB_PASSWORD"] = secrets.token_hex(24)

import db
import seed_data
from app import create_app
from config import Config
from routes import (
    auth,
    categories,
    customers,
    export,
    order_items,
    orders,
    payments,
    products,
    reviews,
    shipments,
    suppliers,
)

MAIN_ENTITIES = (
    "customers",
    "orders",
    "categories",
    "products",
    "suppliers",
    "shipments",
    "order_items",
    "reviews",
    "payments",
)

# Primary key of every table with an fn_audit_log() trigger in sql/schema.sql
AUDITED_TABLES = {
    "customers": "customer_id",
    "orders": "order_id",
    "suppliers": "supplier_id",
    "categories": "category_id",
    "products": "product_id",
    "order_items": "item_id",
    "shipments": "shipment_id",
    "reviews": "review_id",
    "payments": "payment_id",
    "users": "user_id",
    "product_images": "image_id",
}

# CHECK constraints of sql/schema.sql (O1): (table, column) -> expression.
# Each one is named ck_<table>_<column>.
CHECK_CONSTRAINTS = {
    ("categories", "tax_rate"): "tax_rate BETWEEN 0 AND 1",
    ("order_items", "discount_rate"): "discount_rate BETWEEN 0 AND 1",
    ("order_items", "line_total"): "line_total >= 0",
    ("orders", "total_amount"): "total_amount >= 0",
    ("payments", "currency"): "currency = 'GBP'",
    ("shipments", "estimated_delivery"): (
        "estimated_delivery IS NULL OR shipping_date IS NULL "
        "OR estimated_delivery >= shipping_date"
    ),
    **{
        (table, column): rf"{column} ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'"
        for table, column in (
            ("customers", "email"),
            ("suppliers", "contact_email"),
            ("users", "email"),
        )
    },
    **{
        (table, column): f"length(trim({column})) > 0"
        for table, columns in {
            "customers": ("first_name", "last_name", "country"),
            "orders": ("invoice_no", "shipping_address"),
            "suppliers": ("company_name", "contact_name", "country"),
            "categories": ("category_name", "department"),
            "products": ("stock_code", "product_name"),
            "shipments": ("tracking_number",),
            "reviews": ("review_title", "review_text"),
            "payments": ("transaction_ref",),
            "users": ("username",),
        }.items()
        for column in columns
    },
}

# UNIQUE constraints of sql/schema.sql against duplicate records (O2): (table, name, columns)
UNIQUE_CONSTRAINTS = (
    ("order_items", "uq_order_items_order_product", "order_id, product_id"),
    ("reviews", "uq_reviews_product_customer", "product_id, customer_id"),
)

# Definition of the generated column order_items.line_total (O3)
LINE_TOTAL_SQL = (
    "line_total NUMERIC(10, 2) "
    "GENERATED ALWAYS AS (ROUND(quantity * unit_price * (1 - discount_rate), 2)) STORED"
)

EXTRA_BLUEPRINTS = ("auth", "audit", "export", "dashboard")

# Who may use which endpoint (O11), written down independently of the code in routes/auth.py.
# check_role_matrix() fails for a route missing here, so new routes need a decision.
PUBLIC_ENDPOINTS = {"static", "health", "auth.login", "auth.logout", "auth.register"}
ENDPOINT_ROLES = {
    **dict.fromkeys(
        (
            "auth.profile",
            "dashboard.index", "dashboard.sql_views_summary", "dashboard.analytics_api",
            "analytics.analytics_index", "search.global_search",
            "customers.list_customers", "customers.customer_detail",
            "orders.list_orders", "orders.order_invoice",
            "categories.list_categories",
            "products.list_products", "products.product_detail", "products.serve_product_image",
            "suppliers.list_suppliers", "suppliers.supplier_detail",
            "shipments.list_shipments",
            "order_items.list_order_items", "order_items.order_detail_items",
            "reviews.list_reviews",
            "payments.list_payments",
        ),
        ("viewer", "staff", "admin"),
    ),
    **dict.fromkeys(
        (
            "export.export_index", "export.export_table_csv", "export.export_table_json",
            "customers.create_customer", "customers.edit_customer",
            "orders.create_order", "orders.edit_order", "orders.update_order_status", "orders.cancel_order",
            "categories.create_category", "categories.edit_category",
            "products.create_product", "products.edit_product", "products.adjust_product_stock",
            "suppliers.create_supplier", "suppliers.edit_supplier",
            "shipments.create_shipment", "shipments.edit_shipment",
            "order_items.add_order_item", "order_items.edit_order_item",
            "reviews.create_review", "reviews.edit_review",
            "reviews.toggle_review_approval", "reviews.bulk_review_approval",
            "payments.create_payment", "payments.edit_payment",
        ),
        ("staff", "admin"),
    ),
    **dict.fromkeys(
        (
            "audit.list_audit_logs",
            "auth.manage_users", "auth.update_user_role", "auth.delete_user",
            "customers.delete_customer", "orders.delete_order", "categories.delete_category",
            "products.delete_product", "suppliers.delete_supplier", "shipments.delete_shipment",
            "order_items.delete_order_item", "reviews.delete_review", "payments.delete_payment",
        ),
        ("admin",),
    ),
}

# Pages requested from the live database, with the roles that must get a 200
LIVE_ENDPOINTS = {
    **dict.fromkeys(
        ("/", "/views", "/api/analytics", "/analytics/", "/search/",
         *(f"/{entity}/" for entity in MAIN_ENTITIES)),
        ("viewer", "staff", "admin"),
    ),
    **dict.fromkeys(
        ("/export/", "/export/customers.csv", "/export/customers.json"), ("staff", "admin")
    ),
    **dict.fromkeys(("/audit/", "/users"), ("admin",)),
}

# The lock taken by the routes that change or delete a user
LOCK_ADMINS_SQL = "SELECT user_id FROM users WHERE role = 'admin' ORDER BY user_id FOR UPDATE"

SQL_KEYWORD_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE)\b", re.IGNORECASE)
DB_CALL_NAMES = {"fetch_all", "fetch_one", "execute_query", "execute"}


def check_blueprints_and_routes(app) -> list:
    """Verify all 8 main CRUD blueprints and supporting blueprints are registered."""
    errors = []
    registered = set(app.blueprints.keys())

    for name in MAIN_ENTITIES + EXTRA_BLUEPRINTS:
        if name not in registered:
            errors.append(f"Missing blueprint: {name}")

    rules_by_bp = {}
    for rule in app.url_map.iter_rules():
        bp = rule.endpoint.split(".")[0] if "." in rule.endpoint else ""
        rules_by_bp.setdefault(bp, []).append(rule)

    for entity in MAIN_ENTITIES:
        bp_rules = rules_by_bp.get(entity, [])
        if not bp_rules:
            errors.append(f"Entity '{entity}' has no registered routes.")
            continue
        methods = set()
        for r in bp_rules:
            methods.update(r.methods or set())
        if "GET" not in methods:
            errors.append(f"Entity '{entity}' is missing GET routes.")
        if "POST" not in methods:
            errors.append(f"Entity '{entity}' is missing POST routes for mutations.")

    return errors


def check_secret_key_required() -> list:
    """Verify the app refuses to start when FLASK_SECRET_KEY is empty or blank."""
    errors = []
    for value in ("", "   "):
        # An existing (even empty) variable is not overridden by load_dotenv().
        result = subprocess.run(
            [sys.executable, "-c", "import app"],
            cwd=ROOT_DIR,
            env={**os.environ, "FLASK_SECRET_KEY": value},
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 or "RuntimeError: FLASK_SECRET_KEY" not in result.stderr:
            errors.append(f"App did not reject FLASK_SECRET_KEY={value!r}")
    return errors


def reset_limiters() -> None:
    """Forget the attempts of earlier checks, which all come from the same address."""
    auth.login_limiter.reset()
    auth.register_limiter.reset()


class FakeUsersTable:
    """In-memory stand-in for the users table, so auth checks never touch a real database."""

    def __init__(self):
        self.rows = []
        self._result = []

    @contextmanager
    def transaction(self):
        """Yield this table as the cursor; a failed block leaves the rows as they were."""
        saved = [dict(row) for row in self.rows]
        try:
            yield self
        except Exception:
            self.rows[:] = saved
            raise

    def execute(self, query, params=None):
        self._result = []
        if query == LOCK_ADMINS_SQL:
            self._result = [
                {"user_id": row["user_id"]} for row in self.rows if row["role"] == "admin"
            ]
        elif query == auth.GET_USER_BY_ID_SQL:
            row = self.fetch_one(query, params)
            self._result = [] if row is None else [row]
        else:
            self.execute_query(query, params)

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return self._result

    def fetch_one(self, query, params=None):
        if query == auth.COUNT_ADMINS_SQL:
            return {"total": sum(row["role"] == "admin" for row in self.rows)}
        if query == auth.GET_USER_BY_USERNAME_SQL:
            name = params[0].lower()
            return next((row for row in self.rows if row["username"].lower() == name), None)
        if query in (auth.GET_SESSION_USER_SQL, auth.GET_USER_BY_ID_SQL):
            return next((dict(row) for row in self.rows if row["user_id"] == params[0]), None)
        raise AssertionError(f"Unexpected query: {query}")

    def fetch_all(self, query, params=None):
        if query != auth.LIST_USERS_SQL:
            raise AssertionError(f"Unexpected query: {query}")
        return [dict(row) for row in self.rows]

    def add(self, username, role, password=None):
        """Insert a user directly, bypassing /register and create-admin."""
        row = {
            "user_id": len(self.rows) + 1,
            "username": username,
            "email": f"{username}@example.com",
            "password_hash": auth.generate_password_hash(password) if password else "",
            "role": role,
            "session_version": 1,
        }
        self.rows.append(row)
        return row

    def execute_query(self, query, params=None, returning=False):
        if query in (auth.UPDATE_USER_PASSWORD_SQL, auth.UPDATE_USER_ROLE_SQL):
            value, user_id = params
            row = next((row for row in self.rows if row["user_id"] == user_id), None)
            if row is None:
                return None if returning else 0
            if query == auth.UPDATE_USER_ROLE_SQL:
                row["role"] = value
            else:
                row["password_hash"] = value
                row["session_version"] += 1
            return dict(row) if returning else 1
        if query == auth.DELETE_USER_SQL:
            before = len(self.rows)
            self.rows[:] = [row for row in self.rows if row["user_id"] != params[0]]
            return before - len(self.rows)
        if query != auth.INSERT_USER_SQL:
            raise AssertionError(f"Unexpected query: {query}")
        # Mirrors uq_users_lower_username and the UNIQUE constraint on email.
        for existing in self.rows:
            if (
                existing["username"].lower() == params["username"].lower()
                or existing.get("email") == params["email"]
            ):
                raise psycopg2.errors.UniqueViolation("duplicate key")
        row = {"user_id": len(self.rows) + 1, "session_version": 1, **params}
        self.rows.append(row)
        return row

    def patched(self):
        return patch.multiple(
            auth,
            fetch_one=self.fetch_one,
            fetch_all=self.fetch_all,
            execute_query=self.execute_query,
            transaction=self.transaction,
        )


def open_session(client, user) -> None:
    """Give the test client the session cookie that a login as this user would set."""
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = user["username"]
        sess["user_role"] = user["role"]
        sess["user_id"] = user["user_id"]
        sess["session_version"] = user["session_version"]


def check_admin_bootstrap(app) -> list:
    """Verify admins come only from create-admin and login never creates or recreates one."""
    errors = []
    reset_limiters()
    users = FakeUsersTable()
    username = "first_admin"
    password = secrets.token_urlsafe(16)

    def create_admin(name, secret):
        return app.test_cli_runner().invoke(
            args=["create-admin"], env={"ADMIN_USERNAME": name, "ADMIN_PASSWORD": secret}
        )

    def login_status(name, secret):
        resp = app.test_client().post("/login", data={"username": name, "password": secret})
        return resp.status_code

    # Login must ignore these variables even while they are set.
    login_env = patch.dict(os.environ, {"ADMIN_USERNAME": username, "ADMIN_PASSWORD": password})
    with users.patched(), login_env:
        for name, secret in (("admin", "admin123"), (username, password)):
            if login_status(name, secret) != 401 or users.rows:
                errors.append(f"Login as '{name}' was not rejected with an empty users table.")

        for name, secret in (("", password), (username, ""), (username, "admin123")):
            if create_admin(name, secret).exit_code == 0 or users.rows:
                errors.append("create-admin accepted a missing username or missing/short password.")

        users.rows.append({"user_id": 1, "username": username, "role": "viewer"})
        if create_admin(username, password).exit_code == 0 or users.rows[0]["role"] != "viewer":
            errors.append("create-admin took over an existing non-admin account.")
        users.rows.clear()

        result = create_admin(username, password)
        if result.exit_code != 0 or [row["role"] for row in users.rows] != ["admin"]:
            errors.append(f"create-admin did not create the admin: {result.output}")
        elif password in result.output or users.rows[0]["password_hash"] == password:
            errors.append("create-admin exposed the plaintext password.")
        if login_status(username, password) not in (302, 303):
            errors.append("The admin made by create-admin could not log in.")

        if create_admin("second_admin", password).exit_code == 0 or len(users.rows) != 1:
            errors.append("create-admin ran again although an admin already exists.")

        users.rows.clear()
        if login_status(username, password) != 401 or users.rows:
            errors.append("A deleted admin was able to log in or was recreated.")

    with patch.object(auth, "fetch_one", side_effect=psycopg2.OperationalError("down")):
        if login_status("admin", "admin123") != 503:
            errors.append("Login did not fail with 503 while the database is unreachable.")

    return errors


def check_registration(app) -> list:
    """Verify /register rejects reserved names and names differing only in letter case."""
    errors = []
    users = FakeUsersTable()
    password = secrets.token_urlsafe(16)

    def register(name, email):
        reset_limiters()  # this check registers more often than the limit allows
        return app.test_client().post(
            "/register",
            data={
                "username": name,
                "email": email,
                "password": password,
                "confirm_password": password,
            },
        )

    def expect_duplicate(name, email, case):
        resp = register(name, email)
        rejected = resp.status_code == 400 and b"already registered" in resp.data
        if not rejected or len(users.rows) != 1:
            errors.append(f"{case} was not rejected by /register ({resp.status_code}).")

    with users.patched():
        required = {"admin", "administrator", "root", "system", "superuser"}
        for reserved in sorted(required | auth.RESERVED_USERNAMES):
            for name in (reserved, reserved.upper(), reserved.capitalize(), f" {reserved} "):
                resp = register(name, "someone@example.com")
                if resp.status_code != 400 or b"is reserved" not in resp.data or users.rows:
                    errors.append(f"Reserved username {name!r} was not rejected by /register.")
                    users.rows.clear()

        resp = register("Alice", "alice@example.com")
        if resp.status_code != 302 or [row["role"] for row in users.rows] != ["viewer"]:
            errors.append(f"A valid registration did not create a viewer ({resp.status_code}).")

        # The lookup alone must catch these, so reaching the INSERT is a failure.
        with patch.object(auth, "execute_query", side_effect=AssertionError("INSERT attempted")):
            for name in ("Alice", "alice", "ALICE"):
                expect_duplicate(name, "other@example.com", f"Duplicate username {name!r}")

        expect_duplicate("bob", "alice@example.com", "Duplicate email")

        # A concurrent registration passes the lookup and is stopped by the unique index.
        with patch.object(auth, "fetch_one", return_value=None):
            expect_duplicate("ALICE", "other@example.com", "Concurrent duplicate username")

    with patch.object(auth, "fetch_one", side_effect=psycopg2.OperationalError("down")):
        if register("carol", "carol@example.com").status_code != 503:
            errors.append("Registration did not fail with 503 while the database is unreachable.")

    schema = (ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8")
    index_sql = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_lower_username ON users (LOWER(username));"
    )
    if index_sql not in schema.splitlines():
        errors.append("sql/schema.sql lacks the unique index on LOWER(username).")

    return errors


def check_auth_and_health(app) -> list:
    """Verify /health, /login, and /logout work without requiring a live DB."""
    errors = []
    reset_limiters()
    client = app.test_client()
    password = secrets.token_urlsafe(16)
    users = FakeUsersTable()
    users.add("admin", "admin", password)

    resp = client.get("/health")
    if resp.status_code != 200 or resp.get_json() != {"status": "ok"}:
        errors.append(f"/health check failed: status={resp.status_code}")

    resp = client.get("/login")
    if resp.status_code != 200:
        errors.append(f"GET /login failed: status={resp.status_code}")

    with users.patched():
        resp = client.post(
            "/login",
            data={"username": "admin", "password": "wrong-password"},
            follow_redirects=False,
        )
        if resp.status_code != 401:
            errors.append(f"Invalid login expected 401, got {resp.status_code}")

        resp = client.post(
            "/login",
            data={"username": "admin", "password": password},
            follow_redirects=False,
        )
    if resp.status_code not in (302, 303):
        errors.append(f"Valid login expected redirect, got {resp.status_code}")

    with client.session_transaction() as sess:
        if not sess.get("admin_logged_in"):
            errors.append("Session flag admin_logged_in not set after login.")

    resp = client.post("/logout", follow_redirects=False)
    if resp.status_code not in (302, 303):
        errors.append(f"POST /logout expected redirect, got {resp.status_code}")

    with client.session_transaction() as sess:
        if sess.get("admin_logged_in"):
            errors.append("Session flag admin_logged_in still set after logout.")

    return errors


def check_session_revocation(app) -> list:
    """Verify demotion, deletion and password changes take effect on already open sessions."""
    errors = []
    reset_limiters()
    old_password = secrets.token_urlsafe(16)
    new_password = secrets.token_urlsafe(16)
    users = FakeUsersTable()
    boss = users.add("boss", "admin", old_password)
    target = users.add("target", "admin", old_password)

    def login(name, secret):
        client = app.test_client()
        resp = client.post("/login", data={"username": name, "password": secret})
        if resp.status_code != 302:
            errors.append(f"Login as '{name}' failed ({resp.status_code}).")
        return client

    def expect_status(client, url, expected, case):
        status = client.get(url).status_code
        if status != expected:
            errors.append(f"{case}: GET {url} expected {expected}, got {status}.")

    def expect_revoked(client, url, case):
        resp = client.get(url)
        if resp.status_code != 302 or not resp.location.startswith("/login"):
            errors.append(f"{case}: GET {url} was not sent to /login ({resp.status_code}).")
        with client.session_transaction() as sess:
            if "admin_logged_in" in sess or "user_id" in sess:
                errors.append(f"{case}: the stale session was not cleared.")

    with users.patched():
        boss_client = login("boss", old_password)
        target_client = login("target", old_password)
        expect_status(target_client, "/users", 200, "Admin before demotion")

        # Demotion: the old cookie still says admin, but the database role must win.
        role_url = f"/users/{target['user_id']}/role"
        boss_client.post(role_url, data={"role": "viewer"})
        if target["role"] != "viewer":
            errors.append("The admin could not demote another admin.")
        expect_status(target_client, "/users", 403, "Demoted admin")
        with target_client.session_transaction() as sess:
            if sess.get("user_role") != "viewer":
                errors.append("The session role was not refreshed after the demotion.")
        target_client.post(role_url, data={"role": "admin"})
        if target["role"] != "viewer":
            errors.append("A demoted admin restored their own admin role.")

        # Promotion applies to the open session as well.
        boss_client.post(role_url, data={"role": "admin"})
        expect_status(target_client, "/users", 200, "Re-promoted admin")

        # Password change: only the session that made the change survives.
        other_client = login("target", old_password)
        form = {
            "current_password": "wrong-password",
            "new_password": new_password,
            "confirm_password": new_password,
        }
        target_client.post("/profile", data=form)
        expect_status(other_client, "/users", 200, "Other session after a rejected change")
        resp = target_client.post("/profile", data={**form, "current_password": old_password})
        if resp.status_code != 302 or target["session_version"] != 2:
            errors.append(f"The password change failed ({resp.status_code}).")
        expect_status(target_client, "/users", 200, "Session that changed the password")
        expect_revoked(other_client, "/users", "Other session after a password change")
        expect_status(boss_client, "/users", 200, "Another user after a password change")
        expect_status(login("target", new_password), "/users", 200, "Login with the new password")

        # Cookies issued before session_version existed must not be trusted.
        legacy_client = app.test_client()
        open_session(legacy_client, boss)
        with legacy_client.session_transaction() as sess:
            del sess["session_version"]
        expect_revoked(legacy_client, "/users", "Session without a version")

        # An unreachable database must not let a session through.
        with patch.object(auth, "fetch_one", side_effect=psycopg2.OperationalError("down")):
            with patch.object(app.logger, "exception"):
                expect_status(target_client, "/users", 503, "Unreachable database")
        expect_status(target_client, "/users", 200, "Database reachable again")

        # Deletion.
        boss_client.post(f"/users/{target['user_id']}/delete")
        if target in users.rows:
            errors.append("The admin could not delete another user.")
        expect_revoked(target_client, "/users", "Deleted user")

    # The fake table increments the version itself, so check the real statement too.
    if "session_version = session_version + 1" not in auth.UPDATE_USER_PASSWORD_SQL:
        errors.append("The password UPDATE does not increment session_version.")
    schema = (ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8")
    alter_sql = (
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 1;"
    )
    if alter_sql not in schema.splitlines():
        errors.append("sql/schema.sql does not add session_version to existing users tables.")

    return errors


def check_read_access(app) -> list:
    """Verify reads need a login and bulk exports need the admin or staff role."""
    errors = []
    urls = app.url_map.bind("localhost")
    get_urls = {}
    for rule in app.url_map.iter_rules():
        if "GET" in rule.methods and rule.endpoint not in auth.PUBLIC_ENDPOINTS:
            get_urls[rule.endpoint] = urls.build(rule.endpoint, {arg: 1 for arg in rule.arguments})

    for prefix in ("orders.order_invoice", "search.", "analytics."):
        if not any(endpoint.startswith(prefix) for endpoint in get_urls):
            errors.append(f"No GET route found for '{prefix}'.")

    export_paths = ["/export/"] + [
        f"/export/{table}{suffix}"
        for table in export.EXPORT_TABLES
        for suffix in ("", ".csv", ".json")
    ]
    for url in [*get_urls.values(), *export_paths]:
        resp = app.test_client().get(url)
        if resp.status_code != 302 or not resp.location.startswith("/login"):
            errors.append(f"Anonymous GET {url} was not sent to /login ({resp.status_code}).")

    # Fake rows keep these checks independent of a real database.
    fake_db = patch.multiple(
        export, fetch_all=lambda *args: [], fetch_one=lambda *args: {"cnt": 0}
    )
    users = FakeUsersTable()
    with fake_db, users.patched():
        for role, expected in (("viewer", 403), ("staff", 200), ("admin", 200)):
            client = app.test_client()
            open_session(client, users.add(f"{role}_user", role))
            for url in export_paths:
                status = client.get(url).status_code
                if status != expected:
                    errors.append(f"{role} GET {url} expected {expected}, got {status}.")

            with app.test_request_context():
                session.update(admin_logged_in=True, user_role=role)
                html = render_template("partials/_export_button.html", export_table="payments")
            if ("/export/" in html) != (expected == 200):
                errors.append(f"Export buttons have the wrong visibility for {role}.")

    return errors


def is_login_redirect(resp) -> bool:
    """Return whether the response sends the visitor to the login page."""
    return resp.status_code == 302 and resp.location.startswith("/login")


def check_role_matrix(app) -> list:
    """O11: verify what anonymous visitors, viewers, staff and admins may do on every route."""
    errors = []
    if auth.PUBLIC_ENDPOINTS != PUBLIC_ENDPOINTS:
        errors.append(f"Unexpected public endpoints: {auth.PUBLIC_ENDPOINTS ^ PUBLIC_ENDPOINTS}")
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    unknown = endpoints - PUBLIC_ENDPOINTS - set(ENDPOINT_ROLES)
    if unknown:
        errors.append(f"No roles are defined in ENDPOINT_ROLES for {sorted(unknown)}.")
    missing = set(ENDPOINT_ROLES) - endpoints
    if missing:
        errors.append(f"Routes are missing: {sorted(missing)}.")

    class ReachedDatabase(Exception):
        """Raised by the first query of a view, which only runs once access was granted."""

    def access(user, method, url):
        """Return "login", "forbidden", "granted" or an unexpected status code."""
        client = app.test_client()
        if user is not None:
            open_session(client, user)
        try:
            resp = client.open(url, method=method, follow_redirects=False)
        except ReachedDatabase:
            return "granted"
        if is_login_redirect(resp):
            return "login"
        if resp.status_code == 403:
            return "forbidden"
        return "granted" if resp.status_code in (200, 302, 400) else str(resp.status_code)

    users = FakeUsersTable()
    accounts = {role: users.add(f"matrix_{role}", role) for role in ("admin", "staff", "viewer")}
    before = [dict(row) for row in users.rows]

    with users.patched(), patch.object(db, "get_connection", side_effect=ReachedDatabase):
        for rule in app.url_map.iter_rules():
            allowed = ENDPOINT_ROLES.get(rule.endpoint)
            if allowed is None:
                continue  # public, or reported above
            url = re.sub(
                r"<(?:\w+:)?(\w+)>",
                lambda match: "customers" if match[1] == "table_name" else "1",
                rule.rule,
            )
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                got = access(None, method, url)
                if got != "login":
                    errors.append(f"Anonymous {method} {url}: expected login, got {got}.")
                for role, user in accounts.items():
                    expected = "granted" if role in allowed else "forbidden"
                    got = access(user, method, url)
                    if got != expected:
                        errors.append(f"{role} {method} {url}: expected {expected}, got {got}.")

    if users.rows != before:
        errors.append("The role checks changed a user account.")
    return errors


def check_debug_default() -> list:
    """Verify DEBUG is False unless FLASK_DEBUG explicitly enables it."""
    errors = []
    # Skip .env, which may set FLASK_DEBUG and hide the real default.
    code = (
        "import dotenv; dotenv.load_dotenv = lambda *args, **kwargs: False; "
        "from config import Config; print(Config.DEBUG)"
    )
    base_env = {key: value for key, value in os.environ.items() if key != "FLASK_DEBUG"}
    cases = [(None, "False")]
    cases += [(value, "False") for value in ("", "False", "0", "no", "unexpected")]
    cases += [(value, "True") for value in ("True", "1", "yes")]
    for value, expected in cases:
        env = base_env if value is None else {**base_env, "FLASK_DEBUG": value}
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT_DIR, env=env, capture_output=True, text=True
        )
        if result.returncode != 0 or result.stdout.strip() != expected:
            errors.append(
                f"FLASK_DEBUG={value!r}: expected DEBUG={expected}, "
                f"got {result.stdout.strip() or result.stderr.strip()!r}"
            )

    env_example = (ROOT_DIR / ".env.example").read_text(encoding="utf-8")
    if "FLASK_DEBUG=False" not in env_example.splitlines():
        errors.append(".env.example does not set FLASK_DEBUG=False.")
    return errors


def path_leak_re(root) -> re.Pattern:
    """Match root as a path of its own, not as part of a URL.

    In Docker the root is /app, which a plain search also finds in /static/js/app.js.
    """
    return re.compile(rf"(?<![\w.-]){re.escape(str(root))}(?![\w-])")


def check_error_pages() -> list:
    """Verify 404 and 500 responses use the custom pages and leak no internals."""
    errors = []
    # The Docker path must be told apart from the script tag wherever this test runs.
    docker_root = path_leak_re("/app")
    if docker_root.search('<script src="/static/js/app.js"></script>'):
        errors.append("The path check mistakes /static/js/app.js for the project root /app.")
    for leak in ('File "/app/db.py", line 1', "cwd=/app", "in /app."):
        if not docker_root.search(leak):
            errors.append(f"The path check misses the project root in {leak!r}.")
    root_re = path_leak_re(ROOT_DIR)

    # A separate app: TESTING and DEBUG would re-raise the exception instead of rendering 500.
    app = create_app()
    app.config.update(TESTING=False, DEBUG=False)
    marker = "internal-detail-marker"

    @app.route("/_verify_crash")
    def crash():
        raise RuntimeError(marker)

    def expect_page(client, url, status, heading):
        resp = client.get(url)
        html = resp.get_data(as_text=True)
        if resp.status_code != status or heading not in html:
            errors.append(f"GET {url} did not show the custom {status} page ({resp.status_code}).")
        for leak in (marker, "Traceback", "RuntimeError", ".py"):
            if leak in html:
                errors.append(f"The {status} page for {url} exposes {leak!r}.")
        if root_re.search(html):
            errors.append(f"The {status} page for {url} exposes the project path {ROOT_DIR}.")

    users = FakeUsersTable()
    with users.patched():
        client = app.test_client()
        open_session(client, users.add("error_viewer", "viewer"))
        expect_page(client, "/no-such-page", 404, "404 — Page Not Found")
        # /console belongs to the Werkzeug debugger and must not exist.
        expect_page(client, "/console", 404, "404 — Page Not Found")
        # Static files are public, so anonymous visitors can reach the 404 page as well.
        expect_page(app.test_client(), "/static/no-such-file", 404, "404 — Page Not Found")

        with patch.object(app.logger, "error") as log_error:
            expect_page(client, "/_verify_crash", 500, "500 — Something Went Wrong")
        if not log_error.called:
            errors.append("The exception behind the 500 page was not logged.")

    return errors


class FakeStockDb:
    """One order, one line item and one product behind the cursor used by order_items."""

    def __init__(self, quantity=10, stock=100, status="Pending"):
        self.quantity = quantity  # None once the item has been deleted
        self.stock = stock
        self.status = status
        self.queries = []
        self.open = False
        self.deleted_while_waiting = False
        self.duplicate = False  # the order already has a line item for the product
        self.paid = Decimal("0.00")  # active payments of the order, whose total is always 1.00
        self._row = None

    @contextmanager
    def transaction(self):
        saved = (self.quantity, self.stock)
        self.queries.clear()
        self.open = True
        try:
            yield self
        except Exception:
            self.quantity, self.stock = saved
            raise
        finally:
            self.open = False

    def fetchone(self):
        return self._row

    def execute(self, query, params=None):
        if not self.open:
            raise AssertionError(f"Query outside the transaction: {query}")
        self.queries.append(query)
        product = {"product_name": "Mug", "stock_quantity": self.stock}
        self._row = None
        if query in (order_items.LOCK_ORDER_SQL, order_items.LOCK_ORDER_OF_ITEM_SQL):
            if query == order_items.LOCK_ORDER_SQL or self.quantity is not None:
                self._row = {"order_id": 1, "invoice_no": "INV-1", "order_status": self.status}
            if self.deleted_while_waiting:
                self.quantity = None
        elif query == order_items.LOCK_ORDER_ITEM_SQL:
            if self.quantity is not None:
                self._row = {"product_id": 7, "quantity": self.quantity}
        elif query == order_items.GET_PRODUCT_STOCK_SQL:
            self._row = product
        elif query == order_items.DECREMENT_PRODUCT_STOCK_SQL:
            if self.stock >= params[0]:
                self.stock -= params[0]
                self._row = {**product, "stock_quantity": self.stock}
        elif query == order_items.INCREMENT_PRODUCT_STOCK_SQL:
            self.stock += params[0]
            self._row = {**product, "stock_quantity": self.stock}
        elif query == order_items.DELETE_ORDER_ITEM_SQL:
            if self.quantity is not None:
                self._row = {"product_id": 7, "quantity": self.quantity}
            self.quantity = None
        elif query == order_items.UPDATE_ORDER_ITEM_SQL:
            self.quantity = params["quantity"]
            self._row = {"line_total": Decimal("1.00")}
        elif query == order_items.INSERT_ORDER_ITEM_SQL:
            if self.duplicate:
                raise psycopg2.errors.UniqueViolation("duplicate key")
            self._row = {"item_id": 2}
        elif query == order_items.GET_ORDER_TOTAL_SQL:
            self._row = {"total_amount": Decimal("1.00")}
        elif query == order_items.ORDER_ACTIVE_PAYMENTS_SQL:
            self._row = {"paid": self.paid}
        else:
            raise AssertionError(f"Unexpected query: {query}")


def check_order_item_stock(app) -> list:
    """Verify line item changes compute stock only from rows locked in the same transaction."""
    errors = []
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("stock_admin", "admin"))

    add_url = "/order_items/order/1/add"
    edit_url = "/order_items/1/edit"
    delete_url = "/order_items/1/delete"

    def expect(db, url, quantity, status, stock, case):
        form = {"product_id": "7", "quantity": str(quantity), "unit_price": "2.50"}
        # Any read outside the transaction could be stale, so none is allowed here.
        unlocked = AssertionError("Unlocked read")
        with patch.multiple(
            order_items,
            transaction=db.transaction,
            fetch_one=Mock(side_effect=unlocked),
            fetch_all=Mock(side_effect=unlocked),
        ):
            try:
                got = client.post(url, data=form).status_code
            except AssertionError as exc:
                errors.append(f"{case}: {exc}")
                return
        if (got, db.stock) != (status, stock):
            errors.append(f"{case}: expected {status}/stock {stock}, got {got}/stock {db.stock}.")

    with users.patched():
        db = FakeStockDb()
        expect(db, add_url, 30, 302, 70, "Add")
        add_locks = [order_items.LOCK_ORDER_SQL, order_items.GET_PRODUCT_STOCK_SQL]
        if db.queries[:2] != add_locks:
            errors.append("Add does not lock the order and then the product first.")
        expect(FakeStockDb(stock=5), add_url, 6, 302, 5, "Add beyond the stock")

        db = FakeStockDb()
        expect(db, edit_url, 20, 302, 90, "Edit")
        edit_locks = [
            order_items.LOCK_ORDER_OF_ITEM_SQL,
            order_items.LOCK_ORDER_ITEM_SQL,
            order_items.GET_PRODUCT_STOCK_SQL,
        ]
        if db.queries[:3] != edit_locks:
            errors.append("Edit does not lock the order, the item and then the product first.")
        expect(db, edit_url, 20, 302, 90, "Repeated edit")
        expect(db, edit_url, 5, 302, 105, "Edit to a lower quantity")

        db = FakeStockDb()
        expect(db, delete_url, 1, 302, 110, "Delete")
        expect(db, delete_url, 1, 302, 110, "Repeated delete")

        # Active payments must stay covered by the order total.
        db = FakeStockDb()
        db.paid = Decimal("1.01")
        expect(db, delete_url, 1, 302, 100, "Delete below the active payments")
        if db.quantity != 10:
            errors.append("An item needed to cover the active payments was deleted.")

        # The item disappears while this request waits for the lock on the order.
        for url, status in ((delete_url, 302), (edit_url, 404)):
            db = FakeStockDb()
            db.deleted_while_waiting = True
            expect(db, url, 20, status, 100, f"Concurrently deleted item, {url}")

        for url in (add_url, edit_url, delete_url):
            expect(FakeStockDb(status="Delivered"), url, 20, 302, 100, f"Delivered order, {url}")

    for name in (
        "LOCK_ORDER_SQL",
        "LOCK_ORDER_OF_ITEM_SQL",
        "LOCK_ORDER_ITEM_SQL",
        "GET_PRODUCT_STOCK_SQL",
    ):
        if not getattr(order_items, name).endswith("FOR UPDATE"):
            errors.append(f"order_items.{name} does not lock the row.")
    if "RETURNING quantity, product_id" not in order_items.DELETE_ORDER_ITEM_SQL:
        errors.append("The order item DELETE does not return the removed quantity.")

    return errors


class FakeOrderDb:
    """One order with several line items behind the cursor used by orders."""

    def __init__(self, status="Pending", active_shipments=0):
        self.status = status  # None once the order has been deleted
        self.active_shipments = active_shipments
        self.items = [(9, 1), (7, 2), (9, 3)]  # (product_id, quantity)
        self.stock = {7: 31, 9: 50}
        self.payments = {}  # payment_id -> payment_status
        self.queries = []
        self.fail_on = None
        self.open = False
        self._rows = []

    @contextmanager
    def transaction(self):
        saved = (self.status, dict(self.stock), dict(self.payments))
        self.queries.clear()
        self.open = True
        try:
            yield self
        except Exception:
            self.status, self.stock, self.payments = saved
            raise
        finally:
            self.open = False

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def execute(self, query, params=None):
        if not self.open:
            raise AssertionError(f"Query outside the transaction: {query}")
        self.queries.append((query, params))
        self._rows = []
        if query == self.fail_on:
            raise psycopg2.errors.ForeignKeyViolation("still referenced")
        if query == orders.LOCK_ORDER_SQL:
            if self.status is not None:
                self._rows = [{"order_id": 1, "invoice_no": "INV-1", "order_status": self.status}]
        elif query == orders.ACTIVE_SHIPMENT_COUNT_SQL:
            self._rows = [{"total": self.active_shipments}]
        elif query == orders.ORDER_STOCK_TO_RESTORE_SQL:
            # ON DELETE CASCADE removes the items together with the order.
            totals = {}
            for product_id, quantity in self.items if self.status is not None else ():
                totals[product_id] = totals.get(product_id, 0) + quantity
            self._rows = [{"product_id": key, "quantity": totals[key]} for key in sorted(totals)]
        elif query == orders.INCREMENT_PRODUCT_STOCK_SQL:
            self.stock[params[1]] += params[0]
        elif query == orders.UPDATE_ORDER_STATUS_SQL:
            self.status = params[0]
        elif query == orders.CLOSE_ORDER_PAYMENTS_SQL:
            for payment_id, status in self.payments.items():
                if status in ("Completed", "Pending"):
                    closed = "Refunded" if status == "Completed" else "Failed"
                    self.payments[payment_id] = closed
                    self._rows.append({"payment_id": payment_id, "payment_status": closed})
        elif query == orders.DELETE_ORDER_SQL:
            if self.payments:  # ON DELETE RESTRICT
                raise psycopg2.errors.ForeignKeyViolation("still referenced")
            self.status = None
        else:
            raise AssertionError(f"Unexpected query: {query}")


def check_order_stock_restore(app) -> list:
    """Verify cancelling or deleting an order restores its stock exactly once, atomically."""
    errors = []
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("order_admin", "admin"))

    cancel = ("/orders/1/cancel", {})
    status_cancel = ("/orders/1/status", {"order_status": "Cancelled"})
    delete = ("/orders/1/delete", {})
    before = {7: 31, 9: 50}
    restored = {7: 33, 9: 54}

    def expect(db, action, status, stock, case, code=302):
        """Post the action, check its outcome and return the flashed (message, category) pairs."""
        url, form = action
        flash = Mock()
        unlocked = AssertionError("Query outside the transaction")
        # get_order only fills the status page, which is shown again after a rejected change.
        page_order = {
            "order_id": 1,
            "customer_id": 1,
            "invoice_no": "INV-1",
            "order_status": db.status,
            "order_date": datetime(2026, 1, 1),
            "payment_method": "PayPal",
            "total_amount": Decimal("1.00"),
            "first_name": "A",
            "last_name": "B",
        }
        with patch.multiple(
            orders,
            transaction=db.transaction,
            get_order=Mock(return_value=page_order),
            get_order_items=Mock(return_value=[]),
            fetch_one=Mock(side_effect=unlocked),
            execute_query=Mock(side_effect=unlocked),
            flash=flash,
        ):
            try:
                got = client.post(url, data=form).status_code
            except AssertionError as exc:
                errors.append(f"{case}: {exc}")
                return []
        if (got, db.status, db.stock) != (code, status, stock):
            errors.append(
                f"{case}: expected {code}/{status}/{stock}, got {got}/{db.status}/{db.stock}."
            )
        if not db.queries or db.queries[0][0] != orders.LOCK_ORDER_SQL:
            errors.append(f"{case}: the order is not locked first.")
        return [call.args for call in flash.call_args_list]

    with users.patched():
        for name, action in (("Cancel", cancel), ("Cancel via status form", status_cancel)):
            db = FakeOrderDb()
            expect(db, action, "Cancelled", restored, name)
            touched = [p[1] for q, p in db.queries if q == orders.INCREMENT_PRODUCT_STOCK_SQL]
            if touched != [7, 9]:
                errors.append(f"{name}: products are not locked in product_id order: {touched}")
            expect(db, action, "Cancelled", restored, f"Repeated {name}")
            expect(db, delete, None, restored, f"Delete after {name}")

        db = FakeOrderDb()
        expect(db, delete, None, restored, "Delete")
        expect(db, delete, None, restored, "Repeated delete")
        expect(db, cancel, None, restored, "Cancel after delete")
        expect(db, status_cancel, None, restored, "Status form after delete", 404)

        for status in ("Shipped", "Delivered"):
            expect(FakeOrderDb(status), cancel, status, before, f"Cancel {status}")
            expect(FakeOrderDb(status), delete, status, before, f"Delete {status}")
            expect(FakeOrderDb(status), status_cancel, status, before, f"Status form {status}", 200)
        for action, code in ((cancel, 302), (delete, 302), (status_cancel, 200)):
            db = FakeOrderDb(active_shipments=1)
            expect(db, action, "Pending", before, f"Active shipment, {action[0]}", code)

        process = ("/orders/1/status", {"order_status": "Processing"})
        expect(FakeOrderDb(), process, "Processing", before, "Pending to Processing")

        # The stock of a cancelled order was returned, so no other status may follow.
        for target in orders.ORDER_STATUSES:
            if target != "Cancelled":
                db = FakeOrderDb("Cancelled")
                reopen = ("/orders/1/status", {"order_status": target})
                flashed = expect(db, reopen, "Cancelled", before, f"Cancelled to {target}", 200)
                if [category for _, category in flashed] != ["danger"]:
                    errors.append(f"Cancelled to {target} is not refused: {flashed}")

        # Both routes must apply the same cancellation rules in every situation.
        for status in orders.ORDER_STATUSES:
            for shipments in (0, 1):
                case = f"Cancelling {status} with {shipments} active shipment(s)"
                if status == "Cancelled":
                    category, after, stock = "info", status, before
                elif shipments or status in ("Shipped", "Delivered"):
                    category, after, stock = "danger", status, before
                else:
                    category, after, stock = "success", "Cancelled", restored
                results = []
                for action in (cancel, status_cancel):
                    db = FakeOrderDb(status, shipments)
                    # Only the status form shows its page again after a refusal.
                    code = 200 if action is status_cancel and category == "danger" else 302
                    flashed = expect(db, action, after, stock, f"{case}, {action[0]}", code)
                    if [flashed_category for _, flashed_category in flashed] != [category]:
                        errors.append(f"{case}, {action[0]}: expected {category}, got {flashed}")
                    results.append((flashed, db.queries))
                if results[0] != results[1]:
                    errors.append(f"{case}: /cancel and /status behave differently: {results}")

        # The restored stock must be rolled back together with a failed DELETE.
        db = FakeOrderDb()
        db.fail_on = orders.DELETE_ORDER_SQL
        expect(db, delete, "Pending", before, "Failed delete")

    if not orders.LOCK_ORDER_SQL.endswith("FOR UPDATE"):
        errors.append("orders.LOCK_ORDER_SQL does not lock the row.")
    if not orders.ORDER_STOCK_TO_RESTORE_SQL.endswith("ORDER BY product_id"):
        errors.append("The stock to restore is not read in product_id order.")

    return errors


class FakePaymentDb:
    """Orders and payments behind the cursor used by payments."""

    def __init__(self):
        self.orders = {
            1: {"customer_id": 10, "order_status": "Pending", "total_amount": Decimal("117.00")},
            2: {"customer_id": 20, "order_status": "Cancelled", "total_amount": Decimal("50.00")},
        }
        self.payments = {}
        self.queries = []
        self.open = False
        self._row = None

    def add(self, order_id, amount, status):
        """Insert a payment directly, bypassing the route."""
        payment_id = len(self.payments) + 1
        self.payments[payment_id] = {
            "order_id": order_id,
            "customer_id": self.orders[order_id]["customer_id"],
            "amount": Decimal(amount),
            "payment_status": status,
        }
        return payment_id

    @contextmanager
    def transaction(self):
        self.queries.clear()
        self.open = True
        try:
            yield self
        finally:
            self.open = False

    def fetchone(self):
        return self._row

    def execute(self, query, params=None):
        if not self.open:
            raise AssertionError(f"Query outside the transaction: {query}")
        self.queries.append(query)
        self._row = None
        if query == payments.LOCK_ORDER_SQL:
            order = self.orders.get(params[0])
            if order is not None:
                self._row = {"order_id": params[0], "invoice_no": f"INV-{params[0]}", **order}
        elif query == payments.LOCK_PAYMENT_SQL:
            if params[0] in self.payments:
                self._row = {"payment_id": params[0], **self.payments[params[0]]}
        elif query == payments.ACTIVE_PAYMENT_TOTAL_SQL:
            total = sum(
                row["amount"]
                for payment_id, row in self.payments.items()
                if row["order_id"] == params["order_id"]
                and payment_id != params["payment_id"]
                and row["payment_status"] in ("Pending", "Completed")
            )
            self._row = {"total": Decimal(total)}
        elif query in (payments.INSERT_PAYMENT_SQL, payments.UPDATE_PAYMENT_SQL):
            is_insert = query == payments.INSERT_PAYMENT_SQL
            payment_id = len(self.payments) + 1 if is_insert else params["payment_id"]
            self.payments[payment_id] = {
                key: params[key] for key in ("order_id", "customer_id", "amount", "payment_status")
            }
            if is_insert:
                self._row = {"payment_id": payment_id}
        else:
            raise AssertionError(f"Unexpected query: {query}")


def check_payment_consistency(app) -> list:
    """Y8: verify payments match their order's customer, status and total, and outlive it."""
    errors = []
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("payment_admin", "admin"))

    def submit(db, case, error=None, payment_id=None, **fields):
        """Post the payment form; error is the message expected with a 400, None means saved."""
        form = {
            "order_id": "1",
            "transaction_ref": "TXN-Y8",
            "amount": "117.00",
            "currency": "GBP",
            "payment_status": "Completed",
            **fields,
        }
        url = "/payments/new" if payment_id is None else f"/payments/{payment_id}/edit"
        before = {key: dict(row) for key, row in db.payments.items()}
        with patch.multiple(
            payments,
            transaction=db.transaction,
            get_payment=Mock(return_value={"payment_id": payment_id, "order_id": 1}),
            list_order_options=Mock(return_value=[]),
            is_transaction_ref_taken=Mock(return_value=False),
            execute_query=Mock(side_effect=AssertionError("Write outside the transaction")),
        ):
            try:
                resp = client.post(url, data=form)
            except AssertionError as exc:
                errors.append(f"{case}: {exc}")
                return
        if not db.queries or db.queries[0] != payments.LOCK_ORDER_SQL:
            errors.append(f"{case}: the order is not locked first.")
        if error is not None:
            if resp.status_code != 400 or error not in resp.get_data(as_text=True):
                errors.append(f"{case}: not rejected with {error!r} ({resp.status_code}).")
            if db.payments != before:
                errors.append(f"{case}: the rejected payment was saved.")
            return
        saved_id = payment_id or len(before) + 1
        saved = db.payments.get(saved_id)
        expected = {
            "order_id": int(form["order_id"]),
            "customer_id": db.orders[int(form["order_id"])]["customer_id"],
            "amount": Decimal(form["amount"]),
            "payment_status": form["payment_status"],
        }
        if resp.status_code != 302 or saved != expected:
            errors.append(f"{case}: expected {expected}, got {resp.status_code}/{saved}.")

    wrong_customer = "must be the customer of the selected order"
    too_much = "exceeds the remaining balance"
    cancelled = "is cancelled"

    with users.patched():
        # Customer
        submit(FakePaymentDb(), "Customer taken from the order")
        submit(FakePaymentDb(), "Matching customer", customer_id="10")
        submit(FakePaymentDb(), "Other customer", wrong_customer, customer_id="20")
        db = FakePaymentDb()
        payment_id = db.add(1, "117.00", "Completed")
        submit(db, "Edit to another customer", wrong_customer, payment_id, customer_id="20")

        # Amount
        submit(FakePaymentDb(), "Audit scenario", too_much, amount="99999.00")
        submit(FakePaymentDb(), "One penny too much", too_much, amount="117.01")
        for status in ("Pending", "Completed"):
            db = FakePaymentDb()
            db.add(1, "100.00", status)
            submit(db, f"Beyond the rest after {status}", too_much, amount="17.01")
            submit(db, f"Exact rest after {status}", amount="17.00")
            submit(db, f"Fully paid after {status}", too_much, amount="0.01")
        for status in ("Failed", "Refunded"):
            db = FakePaymentDb()
            db.add(1, "117.00", status)
            submit(db, f"Full payment after {status}")
            submit(db, f"{status} payment reactivated", too_much, 1)

        db = FakePaymentDb()
        payment_id = db.add(1, "100.00", "Completed")
        submit(db, "Edit does not count itself", payment_id=payment_id)
        submit(db, "Edit beyond the total", too_much, payment_id, amount="117.01")

        # Cancelled and missing orders
        for status in payments.PAYMENT_STATUSES:
            submit(
                FakePaymentDb(), f"New {status} payment on a cancelled order", cancelled,
                order_id="2", amount="1.00", payment_status=status,
            )
        db = FakePaymentDb()
        payment_id = db.add(1, "10.00", "Refunded")
        submit(
            db, "Move to a cancelled order", cancelled, payment_id,
            order_id="2", amount="10.00", payment_status="Refunded",
        )
        db = FakePaymentDb()
        payment_id = db.add(2, "50.00", "Refunded")
        for status in ("Pending", "Completed"):
            submit(
                db, f"{status} again after the cancellation", cancelled, payment_id,
                order_id="2", amount="50.00", payment_status=status,
            )
        submit(
            db, "Edit a refunded payment of a cancelled order", payment_id=payment_id,
            order_id="2", amount="50.00", payment_status="Refunded",
        )
        submit(FakePaymentDb(), "Missing order", "no longer exists", order_id="99")

        # Cancelling closes the payments, deleting is refused while any payment exists.
        recorded = {1: "Completed", 2: "Pending", 3: "Failed", 4: "Refunded"}
        closed = {1: "Refunded", 2: "Failed", 3: "Failed", 4: "Refunded"}
        for url, form in (
            ("/orders/1/cancel", {}),
            ("/orders/1/status", {"order_status": "Cancelled"}),
        ):
            db = FakeOrderDb()
            db.payments = dict(recorded)
            with patch.object(orders, "transaction", db.transaction):
                client.post(url, data=form)
            if (db.status, db.payments) != ("Cancelled", closed):
                errors.append(f"{url}: payments were not closed: {db.status}, {db.payments}")

        db = FakeOrderDb("Shipped")
        db.payments = dict(recorded)
        with patch.object(orders, "transaction", db.transaction):
            client.post("/orders/1/cancel")
        if db.payments != recorded:
            errors.append("A refused cancellation changed the payments.")

        for status in ("Pending", "Cancelled"):
            db = FakeOrderDb(status)
            db.payments = {1: "Refunded"}
            flash = Mock()
            with patch.multiple(orders, transaction=db.transaction, flash=flash):
                code = client.post("/orders/1/delete").status_code
            if (code, db.status, db.payments) != (302, status, {1: "Refunded"}):
                errors.append(f"Deleting a paid {status} order: got {code}, {db.status}.")
            if db.stock != {7: 31, 9: 50}:
                errors.append(f"Deleting a paid {status} order was not rolled back.")
            flashed = [call.args for call in flash.call_args_list]
            if len(flashed) != 1 or flashed[0][1] != "danger" or "payment" not in flashed[0][0]:
                errors.append(f"Deleting a paid {status} order flashed {flashed}.")

    # The fakes only mirror these rules, so check the real statements too.
    if not payments.LOCK_ORDER_SQL.endswith("FOR UPDATE"):
        errors.append("payments.LOCK_ORDER_SQL does not lock the row.")
    if not payments.LOCK_PAYMENT_SQL.endswith("FOR UPDATE"):
        errors.append("payments.LOCK_PAYMENT_SQL does not lock the row.")
    if "WHEN 'Completed' THEN 'Refunded' ELSE 'Failed'" not in orders.CLOSE_ORDER_PAYMENTS_SQL:
        errors.append("Cancelling an order does not refund its completed payments.")

    schema = " ".join((ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8").split())
    unique_sql = "CONSTRAINT uq_orders_order_customer UNIQUE (order_id, customer_id)"
    key_sql = (
        "CONSTRAINT fk_payments_order_customer FOREIGN KEY (order_id, customer_id) "
        "REFERENCES orders (order_id, customer_id) ON DELETE RESTRICT"
    )
    for sql in (unique_sql, key_sql):
        # Once in CREATE TABLE and once in the upgrade of existing databases.
        if schema.count(sql) != 2 or schema.count(f"ADD {sql}") != 1:
            errors.append(f"sql/schema.sql does not create and upgrade: {sql}")
    if "DROP CONSTRAINT IF EXISTS payments_order_id_fkey" not in schema:
        errors.append("sql/schema.sql keeps the old ON DELETE CASCADE key on payments.")

    return errors


class FakeShipmentDb:
    """Orders and shipments behind the cursor used by shipments."""

    def __init__(self, status="Pending", shipment=None):
        self.orders = {1: status, 2: "Pending", 3: "Cancelled"}
        # shipment_id -> (order_id, shipment_status)
        self.shipments = {} if shipment is None else {5: shipment}
        self.stock = 10
        self.refunded = []  # orders whose completed payments were refunded
        self.queries = []
        self.fail_on = None
        self.on_order_lock = None  # called once, as if another request had committed first
        self.open = False
        self._row = None
        self._rows = []

    @contextmanager
    def transaction(self):
        saved = (dict(self.orders), dict(self.shipments), self.stock, list(self.refunded))
        self.queries.clear()
        self.open = True
        try:
            yield self
        except Exception:
            self.orders, self.shipments, self.stock, self.refunded = saved
            raise
        finally:
            self.open = False

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows

    def execute(self, query, params=None):
        if not self.open:
            raise AssertionError(f"Query outside the transaction: {query}")
        self.queries.append((query, params))
        self._row = None
        if query == self.fail_on:
            raise psycopg2.DataError("failed")
        if query == shipments.LOCK_ORDER_SQL:
            if self.on_order_lock:
                action, self.on_order_lock = self.on_order_lock, None
                action(self)
            if params[0] in self.orders:
                self._row = {
                    "order_id": params[0],
                    "invoice_no": f"INV-{params[0]}",
                    "order_status": self.orders[params[0]],
                }
        elif query in (shipments.GET_SHIPMENT_ORDER_SQL, shipments.LOCK_SHIPMENT_SQL):
            if params[0] in self.shipments:
                self._row = {"order_id": self.shipments[params[0]][0]}
        elif query == shipments.INSERT_SHIPMENT_SQL:
            self.shipments[5] = (params["order_id"], params["shipment_status"])
            self._row = {"shipment_id": 5}
        elif query == shipments.UPDATE_SHIPMENT_SQL:
            self.shipments[params["shipment_id"]] = (params["order_id"], params["shipment_status"])
        elif query == shipments.UPDATE_ORDER_STATUS_SQL:
            self.orders[params[1]] = params[0]
        elif query.startswith("UPDATE payments SET payment_status = 'Refunded' WHERE order_id = %s"):
            self.refunded.append(params[0])
        elif query.startswith("SELECT product_id, quantity FROM order_items WHERE order_id = %s"):
            self._rows = [{"product_id": 7, "quantity": 3}]
        elif query.startswith("UPDATE products SET stock_quantity = stock_quantity + %s"):
            self.stock += params[0]
        else:
            raise AssertionError(f"Unexpected query: {query}")


def check_shipment_order_status(app) -> list:
    """O6: verify shipments move their order's status along and never touch a cancelled order."""
    errors = []
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("shipment_admin", "admin"))
    new_url, edit_url = "/shipments/new", "/shipments/5/edit"

    def submit(db, url, shipment_status, case, code, order_status=None, order_id=1, error=None):
        """Post the form; anything but a 302 must leave orders and shipments unchanged."""
        form = {
            "order_id": str(order_id), "carrier_name": "DHL", "tracking_number": "T-O6",
            "shipping_cost": "5.00", "shipping_date": "2026-01-10",
            "shipment_status": shipment_status,
        }
        before = (dict(db.orders), dict(db.shipments))
        with patch.multiple(
            shipments,
            transaction=db.transaction,
            get_shipment=Mock(return_value={"shipment_id": 5, "order_id": 1}),
            list_order_options=Mock(return_value=[]),
            is_tracking_number_taken=Mock(return_value=False),
            execute_query=Mock(side_effect=AssertionError("Write outside the transaction")),
        ):
            try:
                resp = client.post(url, data=form)
            except AssertionError as exc:
                errors.append(f"{case}: {exc}")
                return
        if resp.status_code != code:
            errors.append(f"{case}: expected {code}, got {resp.status_code}.")
        if error is not None and error not in resp.get_data(as_text=True):
            errors.append(f"{case}: the page does not say {error!r}.")
        if code == 302:
            expected = ({**before[0], order_id: order_status}, {5: (order_id, shipment_status)})
        else:
            expected = before
        if (db.orders, db.shipments) != expected:
            errors.append(f"{case}: expected {expected}, got {(db.orders, db.shipments)}.")
        # Only a returned shipment refunds the order and puts its 3 units back in stock.
        returned = code == 302 and shipment_status == "Returned"
        if (db.refunded, db.stock) != (([order_id], 13) if returned else ([], 10)):
            errors.append(f"{case}: refunded orders {db.refunded}, stock {db.stock}.")

    # Each case runs for a new shipment and for an edited one.
    routes = ((new_url, None), (edit_url, (1, "Preparing")))

    with users.patched():
        for current in ("Pending", "Processing", "Shipped", "Delivered"):
            for target in shipments.SHIPMENT_STATUSES:
                after = current
                if target == "Returned":
                    after = "Cancelled"
                elif target == "Delivered":
                    after = "Delivered"
                elif target == "In Transit" and current != "Delivered":
                    after = "Shipped"
                for url, shipment in routes:
                    db = FakeShipmentDb(current, shipment)
                    submit(db, url, target, f"{url}: {target} on a {current} order", 302, after)

        cancelled = "is cancelled"
        for target in shipments.SHIPMENT_STATUSES:
            for url, shipment in routes:
                db = FakeShipmentDb("Cancelled", shipment)
                case = f"{url}: {target} on a Cancelled order"
                submit(db, url, target, case, 400, error=cancelled)

        # Moving a shipment involves both orders, always locked in the same sequence.
        for source, target in ((1, 2), (2, 1)):
            db = FakeShipmentDb(shipment=(source, "Preparing"))
            submit(db, edit_url, "In Transit", "Move", 302, "Shipped", order_id=target)
            locks = [params[0] for query, params in db.queries if query == shipments.LOCK_ORDER_SQL]
            if locks != [1, 2]:
                errors.append(f"Moving from order {source} to {target} locks {locks}.")
        for source, target in ((1, 3), (3, 1)):
            db = FakeShipmentDb(shipment=(source, "Preparing"))
            submit(
                db, edit_url, "Delivered", f"Move from order {source} to {target}", 400,
                order_id=target, error=cancelled,
            )

        submit(
            FakeShipmentDb(), new_url, "Preparing", "Missing order", 400,
            order_id=9, error="no longer exists",
        )
        submit(FakeShipmentDb(), edit_url, "Preparing", "Missing shipment", 404)

        # Changes committed by other requests while this one waits for the order.
        db = FakeShipmentDb(shipment=(1, "Preparing"))
        db.on_order_lock = lambda fake: fake.shipments.clear()
        submit(db, edit_url, "Delivered", "Concurrently deleted shipment", 404)
        db = FakeShipmentDb(shipment=(1, "Preparing"))
        db.on_order_lock = lambda fake: fake.shipments.update({5: (2, "Preparing")})
        submit(db, edit_url, "Delivered", "Concurrently moved shipment", 400, error="try again")

        # A failure in the last step must undo the shipment as well.
        for url, shipment in routes:
            db = FakeShipmentDb(shipment=shipment)
            db.fail_on = shipments.UPDATE_ORDER_STATUS_SQL
            submit(db, url, "Delivered", f"{url}: failed order update", 400)

    for name in ("LOCK_ORDER_SQL", "LOCK_SHIPMENT_SQL"):
        if not getattr(shipments, name).endswith("FOR UPDATE"):
            errors.append(f"shipments.{name} does not lock the row.")

    return errors


def _node_mentions_request(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id == "request":
            return True
    return False


def check_sql_safety() -> list:
    """Static AST check ensuring SQL calls do not interpolate request data directly."""
    errors = []
    py_files = list((ROOT_DIR / "routes").glob("*.py")) + [
        ROOT_DIR / "db.py",
        ROOT_DIR / "audit.py",
    ]

    for path in py_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            func_name = None
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr

            if func_name not in DB_CALL_NAMES or not node.args:
                continue

            query_arg = node.args[0]

            # Flag .format(...) directly on a SQL string
            if (
                isinstance(query_arg, ast.Call)
                and isinstance(query_arg.func, ast.Attribute)
                and query_arg.func.attr == "format"
            ):
                errors.append(
                    f"{path.relative_to(ROOT_DIR)}:{node.lineno} uses .format() in SQL query"
                )

            # Flag string concatenation or f-strings that directly reference request.*
            if isinstance(query_arg, (ast.JoinedStr, ast.BinOp)) and _node_mentions_request(query_arg):
                errors.append(
                    f"{path.relative_to(ROOT_DIR)}:{node.lineno} interpolates request data into SQL"
                )

    return errors


def check_connection_pool() -> list:
    """Verify borrowers wait for a free connection (Y9) and that failures leak no slot.

    The real pool runs on fake connections, so PostgreSQL is not needed.
    """
    errors = []
    pool_max, thread_count = 5, 20

    def fake_connect(*args, **kwargs):
        conn = Mock(closed=0)
        conn.info.transaction_status = TRANSACTION_STATUS_IDLE
        return conn

    def borrow_all_slots(label):
        """A leaked slot or connection makes the last of these nested borrows time out."""
        try:
            with ExitStack() as stack:
                for _ in range(pool_max):
                    stack.enter_context(db.get_connection())
        except PoolError as exc:
            errors.append(f"The pool lost capacity after {label}: {exc}")

    with patch.multiple(
        Config, DB_POOL_MIN=1, DB_POOL_MAX=pool_max, DB_POOL_TIMEOUT=10
    ), patch.object(db, "_connection_pool", None), patch(
        "psycopg2.connect", side_effect=fake_connect
    ) as connect:
        barrier = threading.Barrier(thread_count)
        lock = threading.Lock()
        in_use, peak, served, failures = set(), 0, 0, []

        def borrow():
            nonlocal peak, served
            try:
                barrier.wait(timeout=10)
                with db.get_connection() as conn:
                    with lock:
                        if id(conn) in in_use:
                            failures.append("a connection was shared by two threads")
                        in_use.add(id(conn))
                        peak = max(peak, len(in_use))
                    time.sleep(0.05)
                    with lock:
                        in_use.discard(id(conn))
                        served += 1
            except Exception as exc:
                failures.append(repr(exc))

        threads = [threading.Thread(target=borrow, daemon=True) for _ in range(thread_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        if failures or served != thread_count:
            errors.append(
                f"Only {served} of {thread_count} concurrent borrowers got a connection: {failures}"
            )
        if peak != pool_max:
            errors.append(f"Expected {pool_max} connections in use at the peak, got {peak}.")

        Config.DB_POOL_TIMEOUT = 0.05  # restored by patch.multiple
        borrow_all_slots("concurrent use")

        for _ in range(pool_max + 1):
            try:
                with db.get_connection():
                    raise ValueError("query failed")
            except ValueError:
                pass
        borrow_all_slots("failed queries")

        # The first connection is idle in the pool; hold it so that getconn() must connect.
        with db.get_connection():
            connect.side_effect = psycopg2.OperationalError("connection refused")
            for _ in range(pool_max + 1):
                try:
                    with db.get_connection():
                        errors.append("A failed connection attempt was not reported.")
                except psycopg2.OperationalError:
                    pass
                except PoolError as exc:
                    errors.append(f"A failed getconn() leaked its slot: {exc}")
                    break
            connect.side_effect = fake_connect
        borrow_all_slots("failed connection attempts")

        with patch.object(db.get_pool(), "putconn", side_effect=PoolError("putconn failed")):
            try:
                with db.get_connection():
                    pass
            except PoolError:
                pass
        if not all(db.get_pool().slots.acquire(blocking=False) for _ in range(pool_max)):
            errors.append("A failed putconn() leaked its slot.")

        # Every slot is taken now, so the next borrower has to give up.
        try:
            with db.get_connection():
                errors.append("An exhausted pool handed out another connection.")
        except PoolError:
            pass

    return errors


def check_audit_log(app) -> list:
    """Y10: verify only the triggers write audit entries and they learn the real user."""
    errors = []
    statement = ("UPDATE customers SET city = %s", ("Leeds",))

    def run_execute_query():
        db.execute_query(*statement)

    def run_transaction():
        with db.transaction() as cur:
            cur.execute(*statement)

    def executed(run):
        """Return the (query, params) pairs that run() sends to a fake connection."""
        cur = Mock(rowcount=1)
        cursor = MagicMock()
        cursor.__enter__.return_value = cur
        cursor.__exit__.return_value = False
        conn = Mock()
        conn.cursor.return_value = cursor

        @contextmanager
        def get_connection():
            yield conn

        with patch.object(db, "get_connection", get_connection):
            run()
        if not conn.commit.called:
            errors.append(f"{run.__name__} did not commit.")
        return [call.args for call in cur.execute.call_args_list]

    # is_local = true: the name must not stay on the pooled connection for the next request.
    set_user = ("SELECT set_config('app.user', %s, true)", ("alice",))
    for run in (run_execute_query, run_transaction):
        with app.test_request_context():
            session["admin_username"] = "alice"
            got = executed(run)
            if got != [set_user, statement]:
                errors.append(f"{run.__name__} with a login executed {got}")
        with app.test_request_context():
            got = executed(run)
            if got != [statement]:
                errors.append(f"{run.__name__} without a login executed {got}")
        got = executed(run)
        if got != [statement]:
            errors.append(f"{run.__name__} outside a request executed {got}")

    # A second entry from Python would duplicate the one from the trigger.
    for path in [*ROOT_DIR.glob("*.py"), *(ROOT_DIR / "routes").glob("*.py")]:
        if re.search(r"INSERT\s+INTO\s+audit_logs", path.read_text(encoding="utf-8"), re.I):
            errors.append(f"{path.name} writes audit_logs although the triggers do.")

    schema = " ".join((ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8").split())
    for table, key in AUDITED_TABLES.items():
        trigger_sql = (
            f"DROP TRIGGER IF EXISTS trg_audit_{table} ON {table}; "
            f"CREATE TRIGGER trg_audit_{table} AFTER INSERT OR UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION fn_audit_log('{key}');"
        )
        if trigger_sql not in schema:
            errors.append(f"sql/schema.sql has no audit trigger on {table}.")
    if "COALESCE(NULLIF(current_setting('app.user', true), ''), session_user)" not in schema:
        errors.append("fn_audit_log() does not fall back to the database role.")
    if "changed_by VARCHAR(50) DEFAULT 'admin'" in schema:
        errors.append("audit_logs.changed_by still defaults to 'admin'.")

    return errors


def check_live_audit_triggers(app) -> list:
    """Y10: exercise the triggers on the live database in transactions that are rolled back."""
    installed = {
        row["table_name"]
        for row in db.fetch_all(
            "SELECT t.tgrelid::regclass::text AS table_name FROM pg_trigger t "
            "JOIN pg_proc p ON p.oid = t.tgfoid WHERE p.proname = 'fn_audit_log'"
        )
    }
    missing = sorted(set(AUDITED_TABLES) - installed)
    if missing:
        return [f"Live audit triggers are missing on {missing}, re-apply sql/schema.sql (Y10)."]

    class Rollback(Exception):
        """Ends the transaction without saving anything."""

    errors = []
    tag = secrets.token_hex(8)

    def insert(cur, query, params):
        """Run an INSERT ... RETURNING <key> AS id and return the new key."""
        cur.execute(query, params)
        return cur.fetchone()["id"]

    def expect(cur, table, operation, record_id, actor, case):
        """Check that this transaction logged the change exactly once; return its details."""
        # changed_at is the start of the transaction, which excludes older entries.
        cur.execute(
            "SELECT changed_by, details FROM audit_logs "
            "WHERE changed_at = CURRENT_TIMESTAMP::timestamp "
            "AND table_name = %s AND operation = %s AND record_id = %s",
            (table, operation, record_id),
        )
        found = [dict(row) for row in cur.fetchall()]
        if [row["changed_by"] for row in found] != [actor]:
            errors.append(f"{case}: expected one {operation} on {table} by {actor}, got {found}")
            return None
        return found[0]["details"]

    actor = "audit_check"
    try:
        with app.test_request_context():
            session["admin_username"] = actor
            with db.transaction() as cur:
                customer_id = insert(
                    cur,
                    "INSERT INTO customers (first_name, last_name, email, country) "
                    "VALUES ('Audit', 'Check', %s, 'Nowhere') RETURNING customer_id AS id",
                    (f"{tag}@example.com",),
                )
                order_id = insert(
                    cur,
                    "INSERT INTO orders (customer_id, invoice_no, payment_method, shipping_address) "
                    "VALUES (%s, %s, 'PayPal', 'Nowhere') RETURNING order_id AS id",
                    (customer_id, tag),
                )
                shipment_id = insert(
                    cur,
                    "INSERT INTO shipments (order_id, carrier_name, tracking_number, shipping_date) "
                    "VALUES (%s, 'DHL', %s, CURRENT_DATE) RETURNING shipment_id AS id",
                    (order_id, tag),
                )
                user_id = insert(
                    cur,
                    "INSERT INTO users (username, email, password_hash) "
                    "VALUES (%s, %s, 'secret-hash') RETURNING user_id AS id",
                    (tag, f"{tag}@example.com"),
                )
                cur.execute(
                    "UPDATE customers SET city = 'Leeds' WHERE customer_id = %s", (customer_id,)
                )
                cur.execute("DELETE FROM orders WHERE order_id = %s", (order_id,))

                expect(cur, "customers", "INSERT", customer_id, actor, "Insert")
                details = expect(cur, "customers", "UPDATE", customer_id, actor, "Update")
                if json.loads(details or "null") != {"city": {"old": None, "new": "Leeds"}}:
                    errors.append(f"Update: wrong details: {details}")
                expect(cur, "orders", "DELETE", order_id, actor, "Delete")
                expect(cur, "shipments", "DELETE", shipment_id, actor, "ON DELETE CASCADE")
                details = expect(cur, "users", "INSERT", user_id, actor, "New user")
                if "secret-hash" in (details or ""):
                    errors.append("The audit log contains password hashes.")
                raise Rollback
    except Rollback:
        pass

    # Without a login the database role is recorded, neither 'admin' nor the previous user.
    try:
        with db.transaction() as cur:
            cur.execute("SELECT current_user::text AS role")
            role = cur.fetchone()["role"]
            category_id = insert(
                cur,
                "INSERT INTO categories (category_name, department) "
                "VALUES (%s, 'Audit') RETURNING category_id AS id",
                (tag,),
            )
            expect(cur, "categories", "INSERT", category_id, role, "Without a login")
            raise Rollback
    except Rollback:
        pass

    return errors


def check_schema_constraints() -> list:
    """O1: verify new and existing databases get the same CHECK constraints."""
    errors = []
    schema = " ".join((ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8").split())
    schema = schema.replace("( ", "(").replace(" )", ")")
    for (table, column), expression in CHECK_CONSTRAINTS.items():
        name = f"ck_{table}_{column}"
        create_table = schema.partition(f"CREATE TABLE IF NOT EXISTS {table} (")[2].partition(";")[0]
        if f"CONSTRAINT {name} CHECK ({expression})" not in create_table:
            errors.append(f"CREATE TABLE {table} lacks {name} CHECK ({expression}).")
        literal = f"$ck${expression}$ck$" if "'" in expression else f"'{expression}'"
        if f"('{table}', '{name}', {literal})" not in schema:
            errors.append(f"The upgrade block does not add {name} CHECK ({expression}).")

    # A constraint missing from CHECK_CONSTRAINTS would not be tested at all.
    known = {f"ck_{table}_{column}" for table, column in CHECK_CONSTRAINTS}
    unknown = set(re.findall(r"\bck_[a-z_]+[a-z]\b", schema)) - known
    if unknown:
        errors.append(f"Untested CHECK constraints in sql/schema.sql: {sorted(unknown)}")
    return errors


def check_live_constraints() -> list:
    """O1: write invalid values with direct SQL in a transaction that is rolled back."""
    names = {f"ck_{table}_{column}" for table, column in CHECK_CONSTRAINTS}
    installed = {
        row["conname"]
        for row in db.fetch_all(
            "SELECT conname FROM pg_constraint WHERE contype = 'c' AND convalidated"
        )
    }
    if names - installed:
        return [
            f"Live CHECK constraints {sorted(names - installed)} are missing, "
            "re-apply sql/schema.sql (O1)."
        ]

    class Rollback(Exception):
        """Ends the transaction without saving anything."""

    errors = []
    tag = secrets.token_hex(8)
    email = f"{tag}@example.com"

    # Everything not listed here is a text column that must not be blank.
    bad_emails = ("x", "", "a@b", "a b@example.com", "a@@example.com", "@example.com")
    invalid = {
        ("categories", "tax_rate"): (-5, "-0.01", "1.01"),
        ("order_items", "discount_rate"): ("9.99", "-0.01", "1.01"),
        ("orders", "total_amount"): ("-0.01",),
        ("payments", "currency"): ("EUR", "USD", "gbp", ""),
        ("shipments", "estimated_delivery"): ("2026-01-09",),
        ("customers", "email"): bad_emails,
        ("suppliers", "contact_email"): bad_emails,
        ("users", "email"): bad_emails,
    }
    valid = {
        ("categories", "tax_rate"): (0, 1),
        ("order_items", "discount_rate"): (0, 1),
        ("orders", "total_amount"): (0,),
        ("payments", "currency"): ("GBP",),
        ("shipments", "estimated_delivery"): ("2026-01-10", "2026-01-11", None),
        ("customers", "email"): (f"o'neil.{tag}+shop@mail.example.co.uk",),
    }

    try:
        with db.transaction() as cur:
            ids = {}

            def insert(table, **values):
                """Insert a valid row and remember its key in ids."""
                key = AUDITED_TABLES[table]
                cur.execute(
                    f"INSERT INTO {table} ({', '.join(values)}) "
                    f"VALUES ({', '.join(['%s'] * len(values))}) RETURNING {key} AS id",
                    tuple(values.values()),
                )
                ids[table] = cur.fetchone()["id"]

            def violated(table, column, value):
                """Set the column and undo it; return the violated constraint, or None."""
                cur.execute("SAVEPOINT o1")
                try:
                    if (table, column) == ("orders", "total_amount"):
                        # The app role may set the total only on INSERT; triggers update it.
                        cur.execute(
                            "INSERT INTO orders (customer_id, invoice_no, payment_method, "
                            "shipping_address, total_amount) VALUES (%s, %s, 'PayPal', 'Nowhere', %s)",
                            (ids["customers"], f"{tag}-T", value),
                        )
                        return None
                    cur.execute(
                        f"UPDATE {table} SET {column} = %s WHERE {AUDITED_TABLES[table]} = %s",
                        (value, ids[table]),
                    )
                    return None
                except psycopg2.errors.CheckViolation as exc:
                    return exc.diag.constraint_name
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT o1")

            insert("customers", first_name="Check", last_name="Test", email=email, country="Nowhere")
            insert("suppliers", company_name=tag, contact_name="Check", contact_email=email,
                   country="Nowhere")
            insert("categories", category_name=tag, department="Check")
            insert("products", category_id=ids["categories"], supplier_id=ids["suppliers"],
                   stock_code=tag, product_name="Check", unit_price=1)
            insert("orders", customer_id=ids["customers"], invoice_no=tag,
                   payment_method="PayPal", shipping_address="Nowhere")
            insert("order_items", order_id=ids["orders"], product_id=ids["products"],
                   quantity=1, unit_price=1)
            insert("shipments", order_id=ids["orders"], carrier_name="DHL", tracking_number=tag,
                   shipping_date="2026-01-10")
            insert("reviews", product_id=ids["products"], customer_id=ids["customers"],
                   rating=5, review_title="Check", review_text="Check")
            insert("payments", order_id=ids["orders"], customer_id=ids["customers"],
                   transaction_ref=tag, amount=1)
            insert("users", username=tag, email=email, password_hash="x")

            for table, column in CHECK_CONSTRAINTS:
                if (table, column) == ("order_items", "line_total"):
                    continue  # generated, so it cannot be written; see check_live_redundant_data()
                name = f"ck_{table}_{column}"
                for value in invalid.get((table, column), ("", "   ")):
                    got = violated(table, column, value)
                    if got != name:
                        errors.append(f"{table}.{column} = {value!r}: expected {name}, got {got}.")
                for value in valid.get((table, column), ()):
                    got = violated(table, column, value)
                    if got is not None:
                        errors.append(f"{table}.{column} = {value!r} was rejected by {got}.")
            raise Rollback
    except Rollback:
        pass

    return errors


def check_duplicate_records(app) -> list:
    """O2: verify the schema forbids duplicates and the routes report them as a flash message."""
    errors = []
    schema = " ".join((ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8").split())
    for table, name, columns in UNIQUE_CONSTRAINTS:
        sql = f"CONSTRAINT {name} UNIQUE ({columns})"
        create_table = schema.partition(f"CREATE TABLE IF NOT EXISTS {table} (")[2].partition(";")[0]
        if sql not in create_table:
            errors.append(f"CREATE TABLE {table} lacks {sql}.")
        if f"ALTER TABLE {table} ADD {sql};" not in schema:
            errors.append(f"sql/schema.sql does not add {name} to an existing {table} table.")
    index_sql = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_lower_email ON customers (LOWER(email));"
    )
    if index_sql not in schema:
        errors.append("sql/schema.sql lacks the unique index on LOWER(email) of customers.")
    if "LOWER(email) = LOWER(%(email)s)" not in customers.EMAIL_TAKEN_SQL:
        errors.append("The customer email lookup is case-sensitive.")

    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("duplicate_admin", "admin"))
    duplicate = psycopg2.errors.UniqueViolation("duplicate key")

    def expect(module, url, form, status, text, case, **patches):
        """Post the form and check that exactly one error containing text is flashed."""
        flash = Mock()
        with patch.multiple(module, flash=flash, **patches):
            try:
                got = client.post(url, data=form).status_code
            except psycopg2.errors.UniqueViolation:
                errors.append(f"{case}: the UniqueViolation was not handled.")
                return
        flashed = [call.args for call in flash.call_args_list]
        if got != status or len(flashed) != 1 or flashed[0][1] != "danger" or text not in flashed[0][0]:
            errors.append(f"{case}: expected {status} and {text!r}, got {got} and {flashed}.")

    review = {
        "product_id": "7", "customer_id": "1", "rating": "5",
        "review_title": "Again", "review_text": "Second review",
    }
    customer = {
        "first_name": "A", "last_name": "B", "email": "Alice@Example.com", "country": "Nowhere",
    }
    with users.patched():
        for url in ("/reviews/new", "/reviews/1/edit"):
            expect(
                reviews, url, review, 400, "already reviewed this product", f"Duplicate review, {url}",
                fetch_one=Mock(return_value={"id": 1}),
                get_review=Mock(return_value={"review_id": 1}),
                list_product_options=Mock(return_value=[]),
                list_customer_options=Mock(return_value=[]),
                execute_query=Mock(side_effect=duplicate),
            )

        stock_db = FakeStockDb()
        stock_db.duplicate = True
        expect(
            order_items, "/order_items/order/1/add",
            {"product_id": "7", "quantity": "3", "unit_price": "2.50"},
            302, "already on the order", "Duplicate order item", transaction=stock_db.transaction,
        )
        if stock_db.stock != 100:
            errors.append(f"A duplicate order item changed the stock to {stock_db.stock}.")

        for url in ("/customers/new", "/customers/1/edit"):
            # Found by the lookup, or inserted concurrently and stopped by the unique index.
            for taken in ({"taken": 1}, None):
                execute = Mock(side_effect=duplicate)
                expect(
                    customers, url, customer, 200, "already uses this email address",
                    f"Duplicate email, {url}, lookup {taken}",
                    fetch_one=Mock(return_value=taken),
                    get_customer=Mock(return_value={"customer_id": 1}),
                    execute_query=execute,
                )
                if execute.called == bool(taken):
                    errors.append(f"{url}: unexpected write behaviour with lookup {taken}.")

    return errors


def check_live_unique_constraints() -> list:
    """O2: write duplicates with direct SQL in a transaction that is rolled back."""
    names = {name for _, name, _ in UNIQUE_CONSTRAINTS} | {"uq_customers_lower_email"}
    installed = {
        row["name"]
        for row in db.fetch_all(
            "SELECT indexrelid::regclass::text AS name FROM pg_index "
            "WHERE indisunique AND indisvalid"
        )
    }
    if names - installed:
        return [
            f"Live unique constraints {sorted(names - installed)} are missing, "
            "re-apply sql/schema.sql (O2)."
        ]

    class Rollback(Exception):
        """Ends the transaction without saving anything."""

    errors = []
    tag = secrets.token_hex(8)
    insert_customer = (
        "INSERT INTO customers (first_name, last_name, email, country) "
        "VALUES ('Check', 'Test', %s, 'Nowhere') RETURNING customer_id AS id"
    )
    insert_product = (
        "INSERT INTO products (category_id, supplier_id, stock_code, product_name, unit_price) "
        "VALUES (%s, %s, %s, 'Check', 1) RETURNING product_id AS id"
    )
    insert_item = (
        "INSERT INTO order_items (order_id, product_id, quantity, unit_price) "
        "VALUES (%s, %s, 1, 1) RETURNING item_id AS id"
    )
    insert_review = (
        "INSERT INTO reviews (product_id, customer_id, rating, review_title, review_text) "
        "VALUES (%s, %s, 5, 'Check', 'Check') RETURNING review_id AS id"
    )

    try:
        with db.transaction() as cur:

            def insert(query, *params):
                cur.execute(query, params)
                return cur.fetchone()["id"]

            def expect_duplicate(name, query, *params):
                cur.execute("SAVEPOINT o2")
                got = None
                try:
                    cur.execute(query, params)
                except psycopg2.errors.UniqueViolation as exc:
                    got = exc.diag.constraint_name
                cur.execute("ROLLBACK TO SAVEPOINT o2")
                if got != name:
                    errors.append(f"Duplicate row: expected {name}, got {got}.")

            customer_id = insert(insert_customer, f"{tag}@example.com")
            other_customer_id = insert(insert_customer, f"other.{tag}@example.com")
            category_id = insert(
                "INSERT INTO categories (category_name, department) "
                "VALUES (%s, 'Check') RETURNING category_id AS id",
                tag,
            )
            supplier_id = insert(
                "INSERT INTO suppliers (company_name, contact_name, contact_email, country) "
                "VALUES (%s, 'Check', %s, 'Nowhere') RETURNING supplier_id AS id",
                tag, f"{tag}@example.com",
            )
            product_id = insert(insert_product, category_id, supplier_id, tag)
            other_product_id = insert(insert_product, category_id, supplier_id, f"{tag}-2")
            order_id = insert(
                "INSERT INTO orders (customer_id, invoice_no, payment_method, shipping_address) "
                "VALUES (%s, %s, 'PayPal', 'Nowhere') RETURNING order_id AS id",
                customer_id, tag,
            )

            # Rows sharing only one of the two columns must stay possible.
            insert(insert_item, order_id, product_id)
            insert(insert_item, order_id, other_product_id)
            insert(insert_review, product_id, customer_id)
            insert(insert_review, product_id, other_customer_id)
            insert(insert_review, other_product_id, customer_id)

            expect_duplicate("uq_order_items_order_product", insert_item, order_id, product_id)
            expect_duplicate("uq_reviews_product_customer", insert_review, product_id, customer_id)
            expect_duplicate("uq_customers_lower_email", insert_customer, f"{tag}@EXAMPLE.com")
            raise Rollback
    except Rollback:
        pass

    return errors


def check_redundant_data(app) -> list:
    """O3: verify line_total is only derived by the database and images live only in product_images."""
    errors = []
    raw_schema = (ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8")
    schema = " ".join(raw_schema.split())

    def create_table(table):
        return schema.partition(f"CREATE TABLE IF NOT EXISTS {table} (")[2].partition(";")[0]

    if LINE_TOTAL_SQL not in create_table("order_items"):
        errors.append("order_items.line_total is not a generated column in CREATE TABLE.")
    upgrade = schema.find(f"ADD COLUMN {LINE_TOTAL_SQL}")
    if upgrade == -1:
        errors.append("sql/schema.sql does not convert line_total of an existing order_items table.")
    elif upgrade > schema.find("('order_items', 'ck_order_items_line_total'"):
        errors.append("line_total is converted after the block that restores its CHECK constraint.")
    if re.search(r"DROP (VIEW|TRIGGER)\b(?! IF EXISTS trg_)|\bCASCADE;", schema):
        errors.append("sql/schema.sql drops dependent objects, which loses their grants.")
    if "image_filename" in create_table("products"):
        errors.append("CREATE TABLE products still has image_filename.")
    if "ALTER TABLE products DROP COLUMN image_filename;" not in schema:
        errors.append("sql/schema.sql does not remove image_filename from an existing products table.")
    if "Deliberate denormalization" not in create_table("orders"):
        errors.append("sql/schema.sql does not explain why orders.total_amount is stored.")

    write_re = re.compile(
        r"INSERT INTO order_items\s*\([^)]*\bline_total\b"
        r"|UPDATE order_items SET (?:(?!WHERE|RETURNING).)*\bline_total\s*=",
        re.IGNORECASE | re.DOTALL,
    )
    for path in [*ROOT_DIR.glob("*.py"), *(ROOT_DIR / "routes").glob("*.py")]:
        # Adjacent string literals are a single constant in the syntax tree.
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            location = f"{path.relative_to(ROOT_DIR)}:{node.lineno}"
            if write_re.search(node.value):
                errors.append(f"{location} writes the generated column line_total.")
            if "image_filename" in node.value:
                errors.append(f"{location} uses the removed column image_filename.")

    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("image_admin", "admin"))
    image = b"\x89PNG fake image"
    product = {
        "product_id": 7, "product_name": "Mug", "category_id": 1,
        "blob_size": 3, "blob_filename": "old.png",
    }

    def submit(url, upload=None, **fields):
        """Post the product form; return the status and the executed (query, params) pairs."""
        form = {
            "stock_code": "MUG", "product_name": "Mug", "category_id": "1", "supplier_id": "1",
            "unit_price": "2.50", "stock_quantity": "5", **fields,
        }
        if upload is not None:
            form["product_image"] = (io.BytesIO(upload), "mug.png")
        execute = Mock(return_value={"product_id": 7})
        with patch.multiple(
            products,
            is_stock_code_taken=Mock(return_value=False),
            get_product=Mock(return_value=product),
            fetch_all=Mock(return_value=[]),
            execute_query=execute,
        ), patch.object(FileStorage, "save", side_effect=AssertionError("Image written to disk")):
            status = client.post(url, data=form, content_type="multipart/form-data").status_code
        return status, [call.args for call in execute.call_args_list]

    with users.patched():
        for url, write_sql in (
            ("/products/new", products.INSERT_PRODUCT_SQL),
            ("/products/7/edit", products.UPDATE_PRODUCT_SQL),
        ):
            try:
                status, calls = submit(url, image)
            except AssertionError as exc:
                errors.append(f"{url}: {exc}")
                continue
            if status != 302 or [c[0] for c in calls] != [write_sql, products.UPSERT_PRODUCT_BLOB_SQL]:
                errors.append(f"{url}: the image was not saved to product_images (status {status}).")
            elif calls[1][1]["product_id"] != 7 or calls[1][1]["image_data"].adapted != image:
                errors.append(f"{url}: product_images received the wrong image.")

            status, calls = submit(url)
            if status != 302 or [c[0] for c in calls] != [write_sql]:
                errors.append(f"{url}: a form without an image changed product_images.")

            # Nothing may be saved if the image would be lost.
            status, calls = submit(url, b"")
            if status != 400 or calls:
                errors.append(f"{url}: an empty image was not rejected (status {status}).")

        status, calls = submit("/products/7/edit", remove_image="1")
        if status != 302 or calls[1:] != [(products.DELETE_PRODUCT_BLOB_SQL, (7,))]:
            errors.append("Removing an image does not delete it from product_images.")

        stored = {"filename": "mug.png", "mime_type": "image/png", "image_data": image}
        for blob, status in ((stored, 200), (None, 404)):
            with patch.object(products, "fetch_one", Mock(return_value=blob)):
                response = client.get("/products/7/image")
            if response.status_code != status or (blob and response.data != image):
                errors.append(f"Image request: expected {status}, got {response.status_code}.")

    return errors


def check_live_redundant_data() -> list:
    """O3: let the live database derive the totals in a transaction that is rolled back."""
    columns = {
        (row["table_name"], row["attname"]): row["attgenerated"]
        for row in db.fetch_all(
            "SELECT attrelid::regclass::text AS table_name, attname, attgenerated::text "
            "FROM pg_attribute WHERE NOT attisdropped "
            "AND attrelid IN ('order_items'::regclass, 'products'::regclass)"
        )
    }
    if columns.get(("order_items", "line_total")) != "s":  # s = STORED
        return ["Live order_items.line_total is not generated, re-apply sql/schema.sql (O3)."]

    errors = []
    if ("products", "image_filename") in columns:
        errors.append(
            "Live products.image_filename still exists, re-apply sql/schema.sql and "
            "follow its warning about images that exist only on disk (O3)."
        )

    class Rollback(Exception):
        """Ends the transaction without saving anything."""

    tag = secrets.token_hex(8)
    try:
        with db.transaction() as cur:

            def run(query, *params):
                """Execute a query returning one value."""
                cur.execute(query, params)
                return next(iter(cur.fetchone().values()))

            def expect(line_total, case):
                got = run("SELECT line_total FROM order_items WHERE item_id = %s", item_id)
                total = run("SELECT total_amount FROM orders WHERE order_id = %s", order_id)
                if (got, total) != (Decimal(line_total), Decimal(line_total)):
                    errors.append(
                        f"{case}: expected line and order total {line_total}, got {got} and {total}."
                    )

            customer_id = run(
                "INSERT INTO customers (first_name, last_name, email, country) "
                "VALUES ('Check', 'Test', %s, 'Nowhere') RETURNING customer_id",
                f"{tag}@example.com",
            )
            category_id = run(
                "INSERT INTO categories (category_name, department) "
                "VALUES (%s, 'Check') RETURNING category_id",
                tag,
            )
            supplier_id = run(
                "INSERT INTO suppliers (company_name, contact_name, contact_email, country) "
                "VALUES (%s, 'Check', %s, 'Nowhere') RETURNING supplier_id",
                tag, f"{tag}@example.com",
            )
            product_id = run(
                "INSERT INTO products (category_id, supplier_id, stock_code, product_name, unit_price) "
                "VALUES (%s, %s, %s, 'Check', 1) RETURNING product_id",
                category_id, supplier_id, tag,
            )
            order_id = run(
                "INSERT INTO orders (customer_id, invoice_no, payment_method, shipping_address) "
                "VALUES (%s, %s, 'PayPal', 'Nowhere') RETURNING order_id",
                customer_id, tag,
            )
            item_id = run(
                "INSERT INTO order_items (order_id, product_id, quantity, unit_price, discount_rate) "
                "VALUES (%s, %s, 3, 9.99, 0.10) RETURNING item_id",
                order_id, product_id,
            )
            expect("26.97", "Insert")
            cur.execute("UPDATE order_items SET quantity = 5 WHERE item_id = %s", (item_id,))
            expect("44.96", "Update")  # 44.955 is rounded half up

            cur.execute("SAVEPOINT o3")
            try:
                cur.execute("UPDATE order_items SET line_total = 1 WHERE item_id = %s", (item_id,))
                errors.append("line_total can still be written by hand.")
            except psycopg2.errors.GeneratedAlways:
                pass
            cur.execute("ROLLBACK TO SAVEPOINT o3")
            raise Rollback
    except Rollback:
        pass

    return errors


def check_single_currency(app) -> list:
    """O4: verify payments are seeded, stored, accepted and shown in GBP only."""
    errors = []

    # Seed: the customer's country must not change the currency of the copied order total.
    order_rows = [
        {
            "order_id": number,
            "customer_id": number,
            "order_date": datetime(2026, 1, 1),
            "order_status": "Delivered",
            "total_amount": Decimal("117.00"),
            "country": country,
        }
        for number, country in enumerate(("United Kingdom", "Germany", "France", "USA", None), 1)
    ]
    statements = seed_data.generate_payment_seed(order_rows)
    if len(statements) != len(order_rows):
        errors.append(f"The seed made {len(statements)} payments for {len(order_rows)} orders.")
    for order, (query, params) in zip(order_rows, statements):
        columns = re.search(r"INSERT INTO payments \(([^)]*)\)", query).group(1).split(", ")
        row = dict(zip(columns, params))
        if (row["currency"], row["amount"]) != ("GBP", 117.0):
            errors.append(
                f"Seed payment for {order['country']}: {row['amount']} {row['currency']}."
            )

    # Schema: check_schema_constraints() covers ck_payments_currency itself.
    schema = " ".join((ROOT_DIR / "sql" / "schema.sql").read_text(encoding="utf-8").split())
    create_table = schema.partition("CREATE TABLE IF NOT EXISTS payments (")[2].partition(";")[0]
    if "currency VARCHAR(10) NOT NULL DEFAULT 'GBP'," not in create_table:
        errors.append("payments.currency does not default to GBP.")
    if re.search(r"'(EUR|USD)'", schema):
        errors.append("sql/schema.sql still accepts EUR or USD.")
    # Existing rows must be corrected after the old rule is gone and before the new one applies.
    steps = [
        schema.find(sql)
        for sql in (
            "conname = 'ck_payments_currency'",
            "ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_currency_check;",
            "ALTER TABLE payments ALTER COLUMN currency SET DEFAULT 'GBP';",
            "UPDATE payments SET currency = 'GBP' WHERE currency <> 'GBP';",
            "ALTER TABLE payments ADD CONSTRAINT ck_payments_currency CHECK (currency = 'GBP');",
            "('payments', 'ck_payments_currency'",
        )
    ]
    if -1 in steps or steps != sorted(steps):
        errors.append(f"sql/schema.sql does not convert existing payments to GBP: {steps}")

    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("currency_admin", "admin"))
    form = {
        "order_id": "1",
        "transaction_ref": "TXN-O4",
        "amount": "10.00",
        "payment_status": "Completed",
    }
    existing = {"payment_id": 1, "order_id": 1, "transaction_ref": "TXN-O4", "currency": "GBP"}

    with users.patched():
        # Form and submission
        for url in ("/payments/new", "/payments/1/edit"):
            save = Mock(return_value=1)
            with patch.multiple(
                payments,
                save_payment=save,
                get_payment=Mock(return_value=existing),
                list_order_options=Mock(return_value=[]),
                is_transaction_ref_taken=Mock(return_value=False),
            ):
                html = client.get(url).get_data(as_text=True)
                if 'value="GBP"' not in html or 'name="currency"' in html:
                    errors.append(f"GET {url} does not show GBP as a fixed currency.")

                for currency in ("EUR", "USD", "usd", "XXX"):
                    resp = client.post(url, data={**form, "currency": currency})
                    message = "Payments can only be recorded in GBP."
                    if resp.status_code != 400 or message not in resp.get_data(as_text=True):
                        errors.append(f"POST {url} did not reject {currency} ({resp.status_code}).")
                if save.called:
                    errors.append(f"POST {url} saved a payment in another currency.")

                for fields in ({}, {"currency": "GBP"}):
                    save.reset_mock()
                    status = client.post(url, data={**form, **fields}).status_code
                    saved = save.call_args.args[0]["currency"] if save.called else None
                    if (status, saved) != (302, "GBP"):
                        errors.append(f"POST {url} with {fields}: got {status}, saved {saved}.")

        # List: one total per status in pounds, and no currency filter
        payment = {
            **existing,
            "customer_id": 1,
            "payment_date": datetime(2026, 1, 1),
            "amount": Decimal("1234.50"),
            "payment_status": "Completed",
            "invoice_no": "INV-1",
            "first_name": "A",
            "last_name": "B",
            "country": "Germany",
        }
        summary = {"payment_status": "Completed", "total_count": 1, "total_amount": Decimal("9876.50")}

        def fetch_all(query, params=None):
            return [summary] if query == payments.PAYMENT_STATUS_SUMMARY_SQL else [payment]

        with patch.multiple(
            payments, fetch_all=fetch_all, fetch_one=Mock(return_value={"total": 1})
        ):
            resp = client.get("/payments/?currency=EUR")
        html = resp.get_data(as_text=True)
        if resp.status_code != 200:
            errors.append(f"GET /payments/ returned {resp.status_code}.")
        for text in ("&pound;1,234.50", "&pound;9,876.50"):
            if text not in html:
                errors.append(f"The payment list does not show {text}.")
        if 'name="currency"' in html or "EUR" in html or "USD" in html:
            errors.append("The payment list still offers other currencies.")

    return errors


def check_invalid_input() -> list:
    """O5: verify values PostgreSQL cannot store are refused with a message, not with a 500."""
    errors = []
    # A separate app: with TESTING an unhandled exception would end this script instead of
    # becoming the 500 response that these checks look for.
    app = create_app()
    app.config.update(TESTING=False, DEBUG=False, CSRF_ENABLED=False)
    reset_limiters()
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("input_admin", "admin"))
    overflow = psycopg2.errors.NumericValueOutOfRange("value out of range")

    row = {
        "id": 1, "product_id": 7, "supplier_id": 7, "category_id": 7, "customer_id": 7,
        "order_id": 7, "shipment_id": 7, "review_id": 7, "product_name": "Mug", "stock_quantity": 5,
    }

    def fetch_one(query, params=None):
        """Every referenced record exists and every unique value is still free."""
        return None if query.startswith("SELECT 1 AS taken") else dict(row)

    # Modules that write in a transaction are faked at their save function.
    writers = {payments: "save_payment", shipments: "save_shipment"}

    def post(module, url, form, **patches):
        """Post the form; return the status and the mock that stands for the database write."""
        write = Mock(return_value=dict(row))
        fakes = {
            "fetch_one": fetch_one,
            "fetch_all": Mock(return_value=[]),
            writers.get(module, "execute_query"): write,
            **patches,
        }
        with patch.multiple(module, **fakes):
            return client.post(url, data=form).status_code, write

    product = {
        "stock_code": "MUG", "product_name": "Mug", "category_id": "1", "supplier_id": "1",
        "unit_price": "2.50", "stock_quantity": "5",
    }
    supplier = {
        "company_name": "Acme", "contact_name": "A", "contact_email": "a@example.com",
        "country": "Nowhere", "lead_time_days": "7",
    }
    shipment = {
        "order_id": "1", "carrier_name": "DHL", "tracking_number": "T1",
        "shipping_cost": "5.00", "shipping_date": "2026-01-10",
    }
    order = {
        "customer_id": "1", "invoice_no": "INV-1", "payment_method": "PayPal",
        "shipping_address": "Nowhere",
    }
    payment = {"order_id": "1", "transaction_ref": "TXN-O5", "amount": "10.00"}
    review = {
        "product_id": "1", "customer_id": "1", "rating": "5",
        "review_title": "Good", "review_text": "Good",
    }
    category = {
        "category_name": "Mugs", "department": "Home", "tax_rate": "0.18", "display_order": "0",
    }
    customer = {
        "first_name": "A", "last_name": "B", "email": "a@example.com", "country": "Nowhere",
    }

    max_id = ("2147483647", "2147483648")
    max_money = ("99999999.99", "100000000")
    # (module, URL, valid form, {field: (largest accepted value, smallest value that is too large)})
    forms = (
        (products, "/products/new", product, {
            "unit_price": max_money, "stock_quantity": max_id,
            "category_id": max_id, "supplier_id": max_id,
        }),
        (products, "/products/7/edit", product, {
            "unit_price": max_money, "stock_adjustment": ("2147483642", "2147483643"),
        }),
        (suppliers, "/suppliers/new", supplier, {"lead_time_days": max_id}),
        (shipments, "/shipments/new", shipment, {
            "shipping_cost": ("999999.99", "1000000"), "order_id": max_id,
        }),
        (orders, "/orders/new", order, {"customer_id": max_id}),
        (payments, "/payments/new", payment, {"amount": max_money, "order_id": max_id}),
        (reviews, "/reviews/new", review, {
            "rating": ("5", "6"), "product_id": max_id, "customer_id": max_id,
        }),
        (categories, "/categories/new", category, {
            "tax_rate": ("1", "1.01"), "display_order": ("9999", "10000"),
        }),
        (customers, "/customers/new", customer, {}),
    )
    garbage = ("²", "٣", "1_0", "NaN", "sNaN", "Infinity", "-1e999999999999999999999", "9" * 5000)

    with users.patched():
        for module, url, form, limits in forms:
            for field, (largest, too_large) in limits.items():
                status, write = post(module, url, {**form, field: largest})
                if status != 302 or not write.called:
                    errors.append(f"POST {url} rejected {field}={largest} ({status}).")
                for value in (too_large, *garbage):
                    status, write = post(module, url, {**form, field: value})
                    if status != 400 or write.called:
                        errors.append(f"POST {url}: {field}={value[:30]!r} gave {status}, not 400.")

            # Whatever the validation misses must not become a 500 either.
            write = writers.get(module, "execute_query")
            status, _ = post(module, url, form, **{write: Mock(side_effect=overflow)})
            if status != 400:
                errors.append(f"POST {url}: a DataError gave {status}, not 400.")

        # Lowercasing "İ" makes the address longer than the column.
        email = "İ" * 100 + "@example.com"
        status, write = post(customers, "/customers/new", {**customer, "email": email})
        if status == 500 or write.called:
            errors.append("An email that is too long in lowercase was not rejected.")

        # Inline stock adjustment, which always returns to the list
        for delta in ("²", "2147483648", "NaN"):
            status, write = post(products, "/products/7/stock", {"delta": delta})
            if status != 302 or write.called:
                errors.append(f"Stock adjustment {delta!r} was not rejected ({status}).")
        status, _ = post(
            products, "/products/7/stock", {"delta": "2147483647"},
            execute_query=Mock(side_effect=overflow),
        )
        if status != 302:
            errors.append(f"A stock adjustment beyond the column limit gave {status}.")

        # Line items: valid fields can still overflow the derived totals.
        class OverflowingStockDb(FakeStockDb):
            def execute(self, query, params=None):
                if query in (order_items.INSERT_ORDER_ITEM_SQL, order_items.UPDATE_ORDER_ITEM_SQL):
                    raise overflow
                super().execute(query, params)

        item = {"product_id": "7", "quantity": "20", "unit_price": "2.50", "discount_rate": "0"}
        page_item = {
            "item_id": 1, "order_id": 1, "product_id": 7, "quantity": 10, "stock_quantity": 100,
            "unit_price": Decimal("2.50"), "discount_rate": Decimal("0.00"), "item_notes": None,
            "invoice_no": "INV-1", "order_status": "Pending", "product_name": "Mug",
            "stock_code": "MUG",
        }

        def post_item(url, stock_db, **fields):
            with patch.multiple(
                order_items,
                transaction=stock_db.transaction,
                get_order_item=Mock(return_value=page_item),
            ):
                return client.post(url, data={**item, **fields}).status_code

        for field, (largest, too_large) in {
            "quantity": ("110", "2147483648"),  # 10 on the item and 100 in stock
            "unit_price": max_money,
            "discount_rate": ("1", "1.01"),
        }.items():
            status = post_item("/order_items/1/edit", FakeStockDb(), **{field: largest})
            if status != 302:
                errors.append(f"Line item {field}={largest} was rejected ({status}).")
            for value in (too_large, *garbage):
                status = post_item("/order_items/1/edit", FakeStockDb(), **{field: value})
                if status != 400:
                    errors.append(f"Line item {field}={value[:30]!r} gave {status}, not 400.")
        for url, expected in (("/order_items/1/edit", 400), ("/order_items/order/1/add", 302)):
            stock_db = OverflowingStockDb()
            status = post_item(url, stock_db)
            if (status, stock_db.stock) != (expected, 100):
                errors.append(f"{url}: an overflowing total gave {status}, stock {stock_db.stock}.")

        # Cancelling and deleting return stock, which can overflow as well.
        page_order = {
            "order_id": 1, "customer_id": 1, "invoice_no": "INV-1", "order_status": "Pending",
            "order_date": datetime(2026, 1, 1), "payment_method": "PayPal",
            "total_amount": Decimal("1.00"), "first_name": "A", "last_name": "B",
        }
        for url, form, expected in (
            ("/orders/1/cancel", {}, 302),
            ("/orders/1/delete", {}, 302),
            ("/orders/1/status", {"order_status": "Cancelled"}, 400),
        ):
            order_db = FakeOrderDb()
            with patch.multiple(
                orders,
                transaction=order_db.transaction,
                _restore_stock=Mock(side_effect=overflow),
                get_order=Mock(return_value=page_order),
                get_order_items=Mock(return_value=[]),
            ):
                status = client.post(url, data=form).status_code
            if (status, order_db.status) != (expected, "Pending"):
                errors.append(f"{url}: a stock overflow gave {status}, order {order_db.status}.")

        # NUL characters must be refused before any query runs.
        with patch.object(db, "get_connection", side_effect=AssertionError("Query executed")):
            urls = [f"/{entity}/?q=a%00b" for entity in MAIN_ENTITIES]
            urls += [
                "/search/?q=a%00b",
                "/suppliers/?country=%00",
                "/categories/?department=%00",
                "/audit/?table_name=%00",
                "/export/customers.csv?q=%00",
            ]
            for url in urls:
                resp = client.get(url)
                if resp.status_code != 400 or b"Invalid Request" not in resp.data:
                    errors.append(f"GET {url} gave {resp.status_code}, not 400.")
            for url, form in (
                ("/products/new", {**product, "product_name": "a\x00b"}),
                ("/login", {"username": "a\x00b", "password": "x"}),
                ("/register", {"username": "alice", "email": "a\x00@example.com"}),
            ):
                status = app.test_client().post(url, data=form).status_code
                if status != 400:
                    errors.append(f"POST {url} with a NUL character gave {status}, not 400.")

        # Non-ASCII credentials
        password = "şifre-ğüı-parola"
        users.add("staff_tr", "staff", password)
        for name, secret, expected in (
            ("yönetici", "admin123", 401),
            ("yönetici", password, 401),
            ("staff_tr", "yanlış-şifre", 401),
            ("staff_tr", password, 302),
        ):
            resp = app.test_client().post("/login", data={"username": name, "password": secret})
            if resp.status_code != expected:
                errors.append(f"Login as {name!r} gave {resp.status_code}, not {expected}.")

    return errors


def check_order_total_not_editable(app) -> list:
    """O7: verify a new order always starts at 0.00, whatever total the client sends."""
    errors = []
    users = FakeUsersTable()
    client = app.test_client()
    open_session(client, users.add("total_admin", "admin"))
    form = {
        "customer_id": "1", "invoice_no": "INV-O7", "payment_method": "PayPal",
        "shipping_address": "Nowhere",
    }

    def fetch_one(query, params=None):
        """The customer exists and the invoice number is still free."""
        return None if query == orders.INVOICE_TAKEN_SQL else {"customer_id": 1}

    insert = Mock(return_value={"order_id": 1})
    with users.patched(), patch.multiple(
        orders, fetch_one=fetch_one, fetch_all=Mock(return_value=[]), execute_query=insert
    ):
        resp = client.get("/orders/new")
        html = resp.get_data(as_text=True)
        if resp.status_code != 200 or 'name="shipping_address"' not in html:
            errors.append(f"GET /orders/new did not show the order form ({resp.status_code}).")
        if 'name="total_amount"' in html:
            errors.append("The new order form still has a total_amount field.")

        for fields in ({}, {"total_amount": "500"}, {"total_amount": "-1"}, {"total_amount": "x"}):
            insert.reset_mock()
            status = client.post("/orders/new", data={**form, **fields}).status_code
            if status != 302 or not insert.called:
                errors.append(f"POST /orders/new with {fields} did not create an order ({status}).")
                continue
            query, params = insert.call_args.args
            if query != orders.INSERT_ORDER_SQL or params["total_amount"] != Decimal("0.00"):
                errors.append(f"POST /orders/new with {fields} saved {params['total_amount']}.")

    return errors


def check_login_security() -> list:
    """O8: verify CSRF tokens, cookie flags, the login rate limit and the password length."""
    errors = []
    # A separate app, because the shared one has CSRF protection turned off.
    app = create_app()
    app.config["TESTING"] = True
    password = secrets.token_urlsafe(16)
    users = FakeUsersTable()
    admin = users.add("csrf_admin", "admin", password)
    credentials = {"username": "csrf_admin", "password": password}

    def expect(resp, status, case):
        if resp.status_code != status:
            errors.append(f"{case}: expected {status}, got {resp.status_code}.")

    def read_token(resp):
        match = re.search(
            r'name="csrf_token" value="([0-9a-f]{64})"', resp.get_data(as_text=True)
        )
        if match is None:
            errors.append(f"No CSRF token found in the page of {resp.request.path}.")
            return ""
        return match.group(1)

    def logged_in(client):
        with client.session_transaction() as sess:
            return bool(sess.get("admin_logged_in"))

    # Every POST form must send the token.
    form_count = 0
    for path in sorted((ROOT_DIR / "templates").rglob("*.html")):
        html = path.read_text(encoding="utf-8")
        for form in re.findall(r"<form\b.*?</form>", html, re.DOTALL | re.IGNORECASE):
            if re.search(r'\bmethod="post"', form, re.IGNORECASE):
                form_count += 1
                if 'name="csrf_token" value="{{ csrf_token() }}"' not in form:
                    errors.append(f"A POST form in {path.name} has no CSRF token.")
    if not form_count:
        errors.append("No POST form was found in the templates.")

    reset_limiters()
    with users.patched():
        client = app.test_client()
        resp = client.get("/login")
        cookie = "; ".join(resp.headers.getlist("Set-Cookie"))
        for flag in ("SameSite=Lax", "HttpOnly"):
            if flag not in cookie:
                errors.append(f"The session cookie lacks {flag}.")
        token = read_token(resp)
        foreign_token = read_token(app.test_client().get("/login"))

        for case, value in (
            ("missing", None), ("empty", ""), ("wrong", "0" * 64),
            ("non-ASCII", "ğ"), ("another session's", foreign_token),
        ):
            form = credentials if value is None else {**credentials, "csrf_token": value}
            expect(client.post("/login", data=form), 400, f"POST /login with {case} token")
        expect(app.test_client().post("/login", data=credentials), 400, "POST without a session")
        for method in ("PUT", "PATCH", "DELETE"):
            expect(client.open("/login", method=method), 400, f"{method} without a token")
        if logged_in(client):
            errors.append("A login without a valid CSRF token succeeded.")

        resp = client.post("/login", data={**credentials, "csrf_token": token})
        expect(resp, 302, "POST /login with a valid token")

        # The login starts a new session, which must not accept the old token.
        expect(client.post("/logout", data={"csrf_token": token}), 400, "Token from before login")
        if not logged_in(client):
            errors.append("A logout without a valid CSRF token succeeded.")
        token = read_token(client.get("/users"))
        expect(client.post("/logout", headers={"X-CSRFToken": token}), 302, "X-CSRFToken header")

        app.config["CSRF_ENABLED"] = False

        # Login limit: 10 attempts per minute and address.
        reset_limiters()
        client = app.test_client()
        wrong = {**credentials, "password": "wrong-password"}
        for attempt in range(1, auth.LOGIN_MAX_ATTEMPTS + 1):
            expect(client.post("/login", data=wrong), 401, f"Login attempt {attempt}")
        resp = client.post("/login", data=credentials)
        expect(resp, 429, "Login attempt beyond the limit")
        if not 1 <= int(resp.headers.get("Retry-After", "0")) <= auth.LOGIN_WINDOW_SECONDS:
            errors.append("The 429 response has no valid Retry-After header.")
        if logged_in(client):
            errors.append("A login beyond the limit succeeded.")
        expect(client.get("/login"), 200, "GET /login while limited")
        resp = client.post("/login", data=wrong, environ_overrides={"REMOTE_ADDR": "203.0.113.9"})
        expect(resp, 401, "Login from another address")
        reset_limiters()

        # Password length on registration and password change
        for length, status in ((7, 400), (8, 302)):
            new_password = "x" * length
            resp = app.test_client().post("/register", data={
                "username": f"user_{length}", "email": f"user_{length}@example.com",
                "password": new_password, "confirm_password": new_password,
            })
            expect(resp, status, f"Registration with {length} characters")

            client = app.test_client()
            open_session(client, admin)
            resp = client.post("/profile", data={
                "current_password": password,
                "new_password": new_password, "confirm_password": new_password,
            })
            expect(resp, status, f"Password change to {length} characters")

    # The window slides: each attempt expires on its own.
    limiter = auth.SlidingWindowRateLimiter(2, 60)
    allowed = [limiter.hit("a", now=now) == 0 for now in (0, 50, 59, 61, 62, 111)]
    if allowed != [True, True, False, True, False, True]:
        errors.append(f"The login limit does not use a sliding window: {allowed}.")

    # Concurrent attempts must not slip past the limit.
    limiter = auth.SlidingWindowRateLimiter(10, 60)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(limiter.hit("a"))) for _ in range(50)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if results.count(0) != 10:
        errors.append(f"{results.count(0)} of 50 concurrent attempts were allowed, not 10.")

    return errors


class SavepointConnection:
    """Wraps a connection so that commit() and rollback() stay inside one open transaction."""

    def __init__(self, conn):
        self._conn = conn
        self._execute("SAVEPOINT verify_request")

    def _execute(self, statement):
        with self._conn.cursor() as cur:
            cur.execute(statement)

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def commit(self):
        self._execute("RELEASE SAVEPOINT verify_request")
        self._execute("SAVEPOINT verify_request")

    def rollback(self):
        self._execute("ROLLBACK TO SAVEPOINT verify_request")


@contextmanager
def rolled_back_database():
    """Run the app on the live database, but undo everything it saves at the end.

    All requests share one transaction, so they see each other's changes and nobody else does.
    """
    with db.get_connection() as conn:
        shared = SavepointConnection(conn)

        @contextmanager
        def get_connection():
            try:
                yield shared
            except Exception:
                shared.rollback()  # the real pool does this when the connection is returned
                raise

        try:
            with patch.object(db, "get_connection", get_connection):
                yield
        finally:
            conn.rollback()


def check_live_roles(app, clients) -> list:
    """O11: verify the exact status of the live pages for every role, without redirects."""
    errors = []
    for url, allowed in LIVE_ENDPOINTS.items():
        # Following the redirect would turn the login page into a 200.
        resp = app.test_client().get(url, follow_redirects=False)
        if not is_login_redirect(resp):
            errors.append(f"Live anonymous GET {url} was not sent to /login ({resp.status_code}).")
        for role, client in clients.items():
            expected = 200 if role in allowed else 403
            got = client.get(url, follow_redirects=False).status_code
            if got != expected:
                errors.append(f"Live {role} GET {url} expected {expected}, got {got}.")
    return errors


def check_live_crud(app, clients) -> list:
    """O11: add, edit and delete a record of every entity and look at the saved rows.

    Staff add and edit, only the admin deletes, and refused requests must change nothing.
    """
    errors = []
    tag = secrets.token_hex(6).upper()  # the routes store codes and references in uppercase
    email = f"{tag.lower()}@example.com"

    class Aborted(Exception):
        """A step failed that the following ones depend on."""

    def rows(table, column, value):
        return db.fetch_all(f"SELECT * FROM {table} WHERE {column} = %s", (value,))

    def record(table, record_id):
        found = rows(table, AUDITED_TABLES[table], record_id)
        return found[0] if found else None

    def request(role, method, url, status, form=None):
        try:
            resp = clients[role].open(url, method=method, data=form, follow_redirects=False)
        except Exception as exc:
            raise Aborted(f"CRUD: {role} {method} {url} raised {exc!r}.") from exc
        if resp.status_code != status or is_login_redirect(resp):
            errors.append(
                f"CRUD: {role} {method} {url} expected {status}, "
                f"got {resp.status_code} {resp.location or ''}".rstrip() + "."
            )

    def create(table, url, form, column, value, page=True):
        """Add a record, found again by a unique column, and return its key."""
        request("viewer", "POST", url, 403, form)
        if rows(table, column, value):
            raise Aborted(f"CRUD: a viewer added a row to {table}.")
        if page:
            request("staff", "GET", url, 200)
        request("staff", "POST", url, 302, form)
        found = rows(table, column, value)
        if len(found) != 1:
            raise Aborted(f"CRUD: POST {url} saved {len(found)} rows in {table}, not 1.")
        return found[0][AUDITED_TABLES[table]]

    def edit(table, record_id, url, form, changes, role="staff", denied=("viewer",), page=True):
        """Change a record and compare the columns in changes with the saved row."""
        before = record(table, record_id)
        for other in denied:
            if page:
                request(other, "GET", url, 403)
            request(other, "POST", url, 403, form)
            if record(table, record_id) != before:
                errors.append(f"CRUD: a {other} changed a row of {table}.")
        if page:
            request(role, "GET", url, 200)
        request(role, "POST", url, 302, form)
        after = record(table, record_id) or {}
        saved = {column: after.get(column) for column in changes}
        if saved != changes:
            errors.append(f"CRUD: POST {url} saved {saved} in {table}, expected {changes}.")

    def delete(table, record_id, url):
        for other in ("viewer", "staff"):
            request(other, "POST", url, 403)
            if record(table, record_id) is None:
                raise Aborted(f"CRUD: a {other} deleted a row of {table}.")
        request("admin", "POST", url, 302)
        if record(table, record_id) is not None:
            raise Aborted(f"CRUD: POST {url} did not delete the row from {table}.")

    def expect_stock(product_id, stock, case):
        got = record("products", product_id)["stock_quantity"]
        if got != stock:
            errors.append(f"CRUD: {case}: expected a stock of {stock}, got {got}.")

    try:
        form = {"first_name": "Crud", "last_name": "Check", "email": email, "country": "Nowhere"}
        customer_id = create("customers", "/customers/new", form, "email", email)
        edit(
            "customers", customer_id, f"/customers/{customer_id}/edit",
            {**form, "city": "Leeds"}, {"city": "Leeds", "email": email},
        )

        form = {
            "company_name": tag, "contact_name": "Crud", "contact_email": email,
            "country": "Nowhere", "lead_time_days": "7",
        }
        supplier_id = create("suppliers", "/suppliers/new", form, "company_name", tag)
        edit(
            "suppliers", supplier_id, f"/suppliers/{supplier_id}/edit",
            {**form, "lead_time_days": "9"}, {"lead_time_days": 9},
        )

        form = {"category_name": tag, "department": "Check", "tax_rate": "0.18"}
        category_id = create("categories", "/categories/new", form, "category_name", tag)
        edit(
            "categories", category_id, f"/categories/{category_id}/edit",
            {**form, "tax_rate": "0.08", "is_active": "1"},
            {"tax_rate": Decimal("0.08"), "is_active": True},
        )

        form = {
            "stock_code": tag, "product_name": "Crud Check", "category_id": category_id,
            "supplier_id": supplier_id, "unit_price": "1.00", "stock_quantity": "5",
        }
        product_id = create("products", "/products/new", form, "stock_code", tag)
        edit(
            "products", product_id, f"/products/{product_id}/edit",
            {**form, "unit_price": "2.50", "stock_quantity": "10"},
            # The edit must not overwrite the stock, which has its own atomic route.
            {"unit_price": Decimal("2.50"), "stock_quantity": 5},
        )
        request("viewer", "POST", f"/products/{product_id}/stock", 403, {"delta": "5"})
        expect_stock(product_id, 5, "Stock adjustment by a viewer")
        request("staff", "POST", f"/products/{product_id}/stock", 302, {"delta": "5"})
        expect_stock(product_id, 10, "Stock adjustment")

        form = {
            "customer_id": customer_id, "invoice_no": tag, "payment_method": "PayPal",
            "shipping_address": "Nowhere",
        }
        order_id = create("orders", "/orders/new", form, "invoice_no", tag)
        edit(
            "orders", order_id, f"/orders/{order_id}/edit",
            {**form, "shipping_address": "Elsewhere"},
            {"shipping_address": "Elsewhere", "invoice_no": tag, "order_status": "Pending"},
        )
        edit(
            "orders", order_id, f"/orders/{order_id}/status",
            {"order_status": "Processing"}, {"order_status": "Processing"},
        )

        form = {"product_id": product_id, "quantity": "3", "unit_price": "2.50"}
        item_id = create(
            "order_items", f"/order_items/order/{order_id}/add", form, "order_id", order_id,
            page=False,
        )
        expect_stock(product_id, 7, "Added line item")
        edit(
            "order_items", item_id, f"/order_items/{item_id}/edit",
            {**form, "quantity": "5"}, {"quantity": 5, "line_total": Decimal("12.50")},
        )
        expect_stock(product_id, 5, "Edited line item")
        total = record("orders", order_id)["total_amount"]
        if total != Decimal("12.50"):
            errors.append(f"CRUD: the order total is {total}, expected 12.50.")

        form = {
            "order_id": order_id, "transaction_ref": tag, "amount": "10.00",
            "payment_status": "Completed",
        }
        payment_id = create("payments", "/payments/new", form, "transaction_ref", tag)
        edit(
            "payments", payment_id, f"/payments/{payment_id}/edit",
            {**form, "amount": "12.00"}, {"amount": Decimal("12.00"), "customer_id": customer_id},
        )

        form = {
            "order_id": order_id, "carrier_name": "DHL", "tracking_number": tag,
            "shipping_cost": "5.00", "shipping_date": "2026-01-10",
            "shipment_status": "Preparing",
        }
        shipment_id = create("shipments", "/shipments/new", form, "tracking_number", tag)
        edit(
            "shipments", shipment_id, f"/shipments/{shipment_id}/edit",
            {**form, "carrier_name": "UPS"}, {"carrier_name": "UPS"},
        )

        form = {
            "product_id": product_id, "customer_id": customer_id, "rating": "5",
            "review_title": "Crud", "review_text": "Check",
        }
        review_id = create("reviews", "/reviews/new", form, "product_id", product_id)
        edit(
            "reviews", review_id, f"/reviews/{review_id}/edit",
            {**form, "rating": "4"}, {"rating": 4},
        )

        for url in (
            f"/customers/{customer_id}", f"/suppliers/{supplier_id}", f"/products/{product_id}",
            f"/orders/{order_id}/invoice", f"/order_items/order/{order_id}",
        ):
            request("viewer", "GET", url, 200)

        # Accounts are created by registering, and only an admin may change or delete them.
        username, password = f"crud_{tag}", secrets.token_urlsafe(16)
        resp = app.test_client().post("/register", data={
            "username": username, "email": email,
            "password": password, "confirm_password": password,
        })
        found = rows("users", "username", username)
        if resp.status_code != 302 or [row["role"] for row in found] != ["viewer"]:
            raise Aborted(f"CRUD: the registration did not create a viewer ({resp.status_code}).")
        user_id = found[0]["user_id"]
        edit(
            "users", user_id, f"/users/{user_id}/role", {"role": "staff"}, {"role": "staff"},
            role="admin", denied=("viewer", "staff"), page=False,
        )
        delete("users", user_id, f"/users/{user_id}/delete")

        # Referencing records first
        delete("reviews", review_id, f"/reviews/{review_id}/delete")
        delete("shipments", shipment_id, f"/shipments/{shipment_id}/delete")
        delete("payments", payment_id, f"/payments/{payment_id}/delete")
        delete("order_items", item_id, f"/order_items/{item_id}/delete")
        expect_stock(product_id, 10, "Deleted line item")
        delete("orders", order_id, f"/orders/{order_id}/delete")
        delete("products", product_id, f"/products/{product_id}/delete")
        delete("categories", category_id, f"/categories/{category_id}/delete")
        delete("suppliers", supplier_id, f"/suppliers/{supplier_id}/delete")
        delete("customers", customer_id, f"/customers/{customer_id}/delete")
    except Aborted as exc:
        errors.append(str(exc))

    return errors


def check_live_access(app) -> list:
    """O11: log in with one real account per role and run the live role and CRUD checks."""
    errors = []
    tag = secrets.token_hex(6)
    password = secrets.token_urlsafe(16)
    clients = {}
    reset_limiters()
    with rolled_back_database():
        for role in ("viewer", "staff", "admin"):
            username = f"verify_{role}_{tag}"
            db.execute_query(auth.INSERT_USER_SQL, {
                "username": username,
                "email": f"{username}@example.com",
                "password_hash": auth.generate_password_hash(password),
                "role": role,
            })
            clients[role] = app.test_client()
            resp = clients[role].post("/login", data={"username": username, "password": password})
            if resp.status_code != 302 or is_login_redirect(resp):
                return [f"Live login as {role} failed ({resp.status_code})."]
        errors.extend(check_live_roles(app, clients))
        errors.extend(check_live_crud(app, clients))

    if db.fetch_all("SELECT 1 FROM users WHERE username LIKE %s", (f"%{tag}",)):
        errors.append("The accounts of the live checks were not rolled back.")
    return errors


def check_live_db_endpoints(app, required: bool = False) -> tuple:
    """Run the checks against PostgreSQL; if it is unreachable, fail if required, else skip."""
    fetch_one = db.fetch_one
    try:
        fetch_one("SELECT 1 AS ok")
    except Exception as exc:
        if required:
            message = f"--live-db was given, but PostgreSQL is not reachable: {exc}"
            return [message], "Live DB checks could not run."
        return [], f"Skipped live DB checks (PostgreSQL not reachable: {exc})"

    errors = []
    try:
        fetch_one(auth.GET_SESSION_USER_SQL, (0,))
    except psycopg2.Error as exc:
        errors.append(f"Live users table is outdated, re-apply sql/schema.sql: {exc}")
    payment_key = fetch_one(
        "SELECT confdeltype FROM pg_constraint WHERE conname = 'fk_payments_order_customer'"
    )
    if payment_key is None or payment_key["confdeltype"] != "r":  # r = RESTRICT
        errors.append("Live payments table is outdated, re-apply sql/schema.sql (Y8).")
    try:
        errors.extend(check_live_audit_triggers(app))
    except psycopg2.Error as exc:
        errors.append(f"Live audit trigger check failed (Y10): {exc}")
    try:
        errors.extend(check_live_constraints())
    except psycopg2.Error as exc:
        errors.append(f"Live CHECK constraint check failed (O1): {exc}")
    try:
        errors.extend(check_live_unique_constraints())
    except psycopg2.Error as exc:
        errors.append(f"Live unique constraint check failed (O2): {exc}")
    try:
        errors.extend(check_live_redundant_data())
    except psycopg2.Error as exc:
        errors.append(f"Live redundant data check failed (O3): {exc}")

    try:
        errors.extend(check_live_access(app))
    except psycopg2.Error as exc:
        errors.append(f"Live role and CRUD check failed (O11): {exc}")

    if errors:
        return errors, "Live DB checks found problems."
    return errors, f"Verified {len(LIVE_ENDPOINTS)} live endpoints against PostgreSQL."


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the application.")
    parser.add_argument(
        "--live-db",
        action="store_true",
        help="fail if PostgreSQL is unreachable instead of skipping the live checks",
    )
    args = parser.parse_args()

    app = create_app()
    # The checks post forms without loading them first; check_login_security() covers CSRF.
    app.config.update(TESTING=True, CSRF_ENABLED=False)

    all_errors = []

    # Checks 1-24 use fakes. An incomplete one must fail instead of changing real data.
    no_database = patch(
        "psycopg2.connect", side_effect=AssertionError("An offline check used the real database")
    )
    no_database.start()

    print("[1/25]Checking blueprint and CRUD route registration...")
    bp_errors = check_blueprints_and_routes(app)
    all_errors.extend(bp_errors)
    print("  PASS" if not bp_errors else f"  FAIL ({len(bp_errors)} issue(s))")

    print("[2/25]Checking /health, /login, and /logout session flow...")
    auth_errors = check_auth_and_health(app)
    all_errors.extend(auth_errors)
    print("  PASS" if not auth_errors else f"  FAIL ({len(auth_errors)} issue(s))")

    print("[3/25]Running static SQL injection safety checks...")
    sql_errors = check_sql_safety()
    all_errors.extend(sql_errors)
    print("  PASS" if not sql_errors else f"  FAIL ({len(sql_errors)} issue(s))")

    print("[4/25]Checking that FLASK_SECRET_KEY is mandatory...")
    key_errors = check_secret_key_required()
    all_errors.extend(key_errors)
    print("  PASS" if not key_errors else f"  FAIL ({len(key_errors)} issue(s))")

    print("[5/25]Checking first-admin bootstrap and absence of default credentials...")
    bootstrap_errors = check_admin_bootstrap(app)
    all_errors.extend(bootstrap_errors)
    print("  PASS" if not bootstrap_errors else f"  FAIL ({len(bootstrap_errors)} issue(s))")

    print("[6/25] Checking login on read pages and role limits on exports...")
    access_errors = check_read_access(app)
    all_errors.extend(access_errors)
    print("  PASS" if not access_errors else f"  FAIL ({len(access_errors)} issue(s))")

    print("[7/25] Checking reserved and duplicate usernames on registration...")
    register_errors = check_registration(app)
    all_errors.extend(register_errors)
    print("  PASS" if not register_errors else f"  FAIL ({len(register_errors)} issue(s))")

    print("[8/25] Checking that open sessions follow role, deletion and password changes...")
    session_errors = check_session_revocation(app)
    all_errors.extend(session_errors)
    print("  PASS" if not session_errors else f"  FAIL ({len(session_errors)} issue(s))")

    print("[9/25] Checking that debug mode is off by default...")
    debug_errors = check_debug_default()
    all_errors.extend(debug_errors)
    print("  PASS" if not debug_errors else f"  FAIL ({len(debug_errors)} issue(s))")

    print("[10/25] Checking the custom 404 and 500 pages...")
    page_errors = check_error_pages()
    all_errors.extend(page_errors)
    print("  PASS" if not page_errors else f"  FAIL ({len(page_errors)} issue(s))")

    print("[11/25] Checking that line item changes keep the stock consistent...")
    stock_errors = check_order_item_stock(app)
    all_errors.extend(stock_errors)
    print("  PASS" if not stock_errors else f"  FAIL ({len(stock_errors)} issue(s))")

    print("[12/25] Checking that cancelled and deleted orders return their stock...")
    restore_errors = check_order_stock_restore(app)
    all_errors.extend(restore_errors)
    print("  PASS" if not restore_errors else f"  FAIL ({len(restore_errors)} issue(s))")

    print("[13/25] Checking that payments stay consistent with their orders (Y8)...")
    payment_errors = check_payment_consistency(app)
    all_errors.extend(payment_errors)
    print("  PASS" if not payment_errors else f"  FAIL ({len(payment_errors)} issue(s))")

    print("[14/25] Checking that requests wait for a free database connection (Y9)...")
    pool_errors = check_connection_pool()
    all_errors.extend(pool_errors)
    print("  PASS" if not pool_errors else f"  FAIL ({len(pool_errors)} issue(s))")

    print("[15/25] Checking that database triggers write the audit log (Y10)...")
    audit_errors = check_audit_log(app)
    all_errors.extend(audit_errors)
    print("  PASS" if not audit_errors else f"  FAIL ({len(audit_errors)} issue(s))")

    print("[16/25] Checking that the schema rejects invalid data (O1)...")
    check_errors = check_schema_constraints()
    all_errors.extend(check_errors)
    print("  PASS" if not check_errors else f"  FAIL ({len(check_errors)} issue(s))")

    print("[17/25] Checking that duplicate records are rejected with a message (O2)...")
    duplicate_errors = check_duplicate_records(app)
    all_errors.extend(duplicate_errors)
    print("  PASS" if not duplicate_errors else f"  FAIL ({len(duplicate_errors)} issue(s))")

    print("[18/25] Checking that derived values and images are stored only once (O3)...")
    redundancy_errors = check_redundant_data(app)
    all_errors.extend(redundancy_errors)
    print("  PASS" if not redundancy_errors else f"  FAIL ({len(redundancy_errors)} issue(s))")

    print("[19/25] Checking that payments use GBP as their only currency (O4)...")
    currency_errors = check_single_currency(app)
    all_errors.extend(currency_errors)
    print("  PASS" if not currency_errors else f"  FAIL ({len(currency_errors)} issue(s))")

    print("[20/25] Checking that invalid input is refused without a server error (O5)...")
    input_errors = check_invalid_input()
    all_errors.extend(input_errors)
    print("  PASS" if not input_errors else f"  FAIL ({len(input_errors)} issue(s))")

    print("[21/25] Checking that shipments and order statuses stay in step (O6)...")
    shipment_errors = check_shipment_order_status(app)
    all_errors.extend(shipment_errors)
    print("  PASS" if not shipment_errors else f"  FAIL ({len(shipment_errors)} issue(s))")

    print("[22/25] Checking that new orders always start with a zero total (O7)...")
    total_errors = check_order_total_not_editable(app)
    all_errors.extend(total_errors)
    print("  PASS" if not total_errors else f"  FAIL ({len(total_errors)} issue(s))")

    print("[23/25] Checking CSRF tokens, the login limit and password length (O8)...")
    login_errors = check_login_security()
    all_errors.extend(login_errors)
    print("  PASS" if not login_errors else f"  FAIL ({len(login_errors)} issue(s))")

    print("[24/25] Checking the permissions of every role on every route (O11)...")
    role_errors = check_role_matrix(app)
    all_errors.extend(role_errors)
    print("  PASS" if not role_errors else f"  FAIL ({len(role_errors)} issue(s))")

    no_database.stop()
    print("[25/25] Checking roles, CRUD and constraints on the live database...")
    live_errors, live_msg = check_live_db_endpoints(app, required=args.live_db)
    all_errors.extend(live_errors)
    print(f"  {live_msg}")
    if live_errors:
        print(f"  FAIL ({len(live_errors)} issue(s))")

    if all_errors:
        print("\nVerification FAILED:")
        for err in all_errors:
            print(f"  - {err}")
        return 1

    print("\nAll verification checks PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
