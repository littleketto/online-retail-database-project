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

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# config.py refuses to load without a key; use a throwaway one for this run.
os.environ["FLASK_SECRET_KEY"] = secrets.token_hex(32)

from app import create_app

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


def check_auth_and_health(app) -> list:
    """Verify /health, /login, and /logout work without requiring a live DB."""
    errors = []
    client = app.test_client()

    resp = client.get("/health")
    if resp.status_code != 200 or resp.get_json() != {"status": "ok"}:
        errors.append(f"/health check failed: status={resp.status_code}")

    resp = client.get("/login")
    if resp.status_code != 200:
        errors.append(f"GET /login failed: status={resp.status_code}")

    resp = client.post(
        "/login",
        data={"username": "admin", "password": "wrong-password"},
        follow_redirects=False,
    )
    if resp.status_code != 401:
        errors.append(f"Invalid login expected 401, got {resp.status_code}")

    resp = client.post(
        "/login",
        data={
            "username": app.config["ADMIN_USERNAME"],
            "password": app.config["ADMIN_PASSWORD"],
        },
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

    print("[1/5] Checking blueprint and CRUD route registration...")
    bp_errors = check_blueprints_and_routes(app)
    all_errors.extend(bp_errors)
    print("  PASS" if not bp_errors else f"  FAIL ({len(bp_errors)} issue(s))")

    print("[2/5] Checking /health, /login, and /logout session flow...")
    auth_errors = check_auth_and_health(app)
    all_errors.extend(auth_errors)
    print("  PASS" if not auth_errors else f"  FAIL ({len(auth_errors)} issue(s))")

    print("[3/5] Running static SQL injection safety checks...")
    sql_errors = check_sql_safety()
    all_errors.extend(sql_errors)
    print("  PASS" if not sql_errors else f"  FAIL ({len(sql_errors)} issue(s))")

    print("[4/5] Checking that FLASK_SECRET_KEY is mandatory...")
    key_errors = check_secret_key_required()
    all_errors.extend(key_errors)
    print("  PASS" if not key_errors else f"  FAIL ({len(key_errors)} issue(s))")

    print("[5/5] Checking live database endpoints (if PostgreSQL is running)...")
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
