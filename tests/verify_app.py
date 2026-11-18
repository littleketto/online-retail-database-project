"""Verification script for all 8 CRUD endpoints, auth/export/dashboard routes, and SQL safety.

Usage:
    python tests/verify_app.py
    python tests/verify_app.py --live-db
"""

import ast
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import psycopg2
import psycopg2.errors
from dotenv import load_dotenv
from flask import render_template, session

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# config.py refuses to load without a key; use a throwaway one for this run.
os.environ["FLASK_SECRET_KEY"] = secrets.token_hex(32)
# It also requires a database password; keep the real one from .env for the live checks.
load_dotenv(ROOT_DIR / ".env")
if not os.environ.get("APP_DB_PASSWORD", "").strip():
    os.environ["APP_DB_PASSWORD"] = secrets.token_hex(24)

from app import create_app
from routes import auth, export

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

EXTRA_BLUEPRINTS = ("auth", "audit", "export", "dashboard")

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


class FakeUsersTable:
    """In-memory stand-in for the users table, so auth checks never touch a real database."""

    def __init__(self):
        self.rows = []

    def fetch_one(self, query, params=None):
        if query == auth.COUNT_ADMINS_SQL:
            return {"total": sum(row["role"] == "admin" for row in self.rows)}
        if query == auth.GET_USER_BY_USERNAME_SQL:
            name = params[0].lower()
            return next((row for row in self.rows if row["username"].lower() == name), None)
        raise AssertionError(f"Unexpected query: {query}")

    def execute_query(self, query, params=None, returning=False):
        if query != auth.INSERT_USER_SQL:
            raise AssertionError(f"Unexpected query: {query}")
        # Mirrors uq_users_lower_username and the UNIQUE constraint on email.
        for existing in self.rows:
            if (
                existing["username"].lower() == params["username"].lower()
                or existing.get("email") == params["email"]
            ):
                raise psycopg2.errors.UniqueViolation("duplicate key")
        row = {"user_id": len(self.rows) + 1, **params}
        self.rows.append(row)
        return row

    def patched(self):
        return patch.multiple(auth, fetch_one=self.fetch_one, execute_query=self.execute_query)


def check_admin_bootstrap(app) -> list:
    """Verify admins come only from create-admin and login never creates or recreates one."""
    errors = []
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
    client = app.test_client()
    password = secrets.token_urlsafe(16)
    users = FakeUsersTable()
    users.rows.append(
        {
            "user_id": 1,
            "username": "admin",
            "password_hash": auth.generate_password_hash(password),
            "role": "admin",
        }
    )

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
    with fake_db:
        for role, expected in (("viewer", 403), ("staff", 200), ("admin", 200)):
            client = app.test_client()
            with client.session_transaction() as sess:
                sess["admin_logged_in"] = True
                sess["user_role"] = role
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


def check_live_db_endpoints(app) -> tuple:
    """Optionally test live GET endpoints if PostgreSQL is reachable."""
    try:
        from db import fetch_one

        fetch_one("SELECT 1 AS ok")
    except Exception as exc:
        return [], f"Skipped live DB checks (PostgreSQL not reachable: {exc})"

    errors = []
    client = app.test_client()
    # Without a session every endpoint redirects to /login, which would pass as a 200.
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["user_role"] = "admin"

    endpoints = [
        "/",
        "/api/analytics",
        "/audit/",
        "/export/",
        "/export/customers.csv",
    ] + [f"/{entity}/" for entity in MAIN_ENTITIES]

    for ep in endpoints:
        resp = client.get(ep, follow_redirects=True)
        if resp.status_code != 200:
            errors.append(f"Live GET {ep} returned {resp.status_code}")

    return errors, f"Verified {len(endpoints)} live endpoints against PostgreSQL."


def main() -> int:
    app = create_app()
    app.config["TESTING"] = True

    all_errors = []

    print("[1/8]Checking blueprint and CRUD route registration...")
    bp_errors = check_blueprints_and_routes(app)
    all_errors.extend(bp_errors)
    print("  PASS" if not bp_errors else f"  FAIL ({len(bp_errors)} issue(s))")

    print("[2/8]Checking /health, /login, and /logout session flow...")
    auth_errors = check_auth_and_health(app)
    all_errors.extend(auth_errors)
    print("  PASS" if not auth_errors else f"  FAIL ({len(auth_errors)} issue(s))")

    print("[3/8]Running static SQL injection safety checks...")
    sql_errors = check_sql_safety()
    all_errors.extend(sql_errors)
    print("  PASS" if not sql_errors else f"  FAIL ({len(sql_errors)} issue(s))")

    print("[4/8]Checking that FLASK_SECRET_KEY is mandatory...")
    key_errors = check_secret_key_required()
    all_errors.extend(key_errors)
    print("  PASS" if not key_errors else f"  FAIL ({len(key_errors)} issue(s))")

    print("[5/8]Checking first-admin bootstrap and absence of default credentials...")
    bootstrap_errors = check_admin_bootstrap(app)
    all_errors.extend(bootstrap_errors)
    print("  PASS" if not bootstrap_errors else f"  FAIL ({len(bootstrap_errors)} issue(s))")

    print("[6/8] Checking login on read pages and role limits on exports...")
    access_errors = check_read_access(app)
    all_errors.extend(access_errors)
    print("  PASS" if not access_errors else f"  FAIL ({len(access_errors)} issue(s))")

    print("[7/8] Checking reserved and duplicate usernames on registration...")
    register_errors = check_registration(app)
    all_errors.extend(register_errors)
    print("  PASS" if not register_errors else f"  FAIL ({len(register_errors)} issue(s))")

    print("[8/8] Checking live database endpoints (if PostgreSQL is running)...")
    live_errors, live_msg = check_live_db_endpoints(app)
    all_errors.extend(live_errors)
    print(f"  {live_msg}")

    if all_errors:
        print("\nVerification FAILED:")
        for err in all_errors:
            print(f"  - {err}")
        return 1

    print("\nAll verification checks PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
