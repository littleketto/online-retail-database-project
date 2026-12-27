# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23)
import atexit
import hmac
import secrets

from flask import Flask, abort, current_app, jsonify, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from db import close_pool

CSRF_SESSION_KEY = "_csrf_token"
CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def register_blueprints(app: Flask) -> None:
    """Register feature blueprints as they are implemented."""
    # Blueprint modules will be added sequentially in Phases 4-12:
    # customers, orders, categories, products, suppliers,
    # shipments, order_items, reviews, dashboard
    blueprint_specs = (
        ("routes.auth", "auth_bp"),
        ("routes.audit", "audit_bp"),
        ("routes.export", "export_bp"),
        ("routes.dashboard", "dashboard_bp"),
        ("routes.analytics", "analytics_bp"),
        ("routes.search", "search_bp"),
        ("routes.customers", "customers_bp"),
        ("routes.orders", "orders_bp"),
        ("routes.categories", "categories_bp"),
        ("routes.products", "products_bp"),
        ("routes.suppliers", "suppliers_bp"),
        ("routes.shipments", "shipments_bp"),
        ("routes.order_items", "order_items_bp"),
        ("routes.reviews", "reviews_bp"),
        ("routes.payments", "payments_bp"),
    )
    for module_name, attr_name in blueprint_specs:
        try:
            module = __import__(module_name, fromlist=[attr_name])
            blueprint = getattr(module, attr_name, None)
            if blueprint is not None:
                app.register_blueprint(blueprint)
        except ModuleNotFoundError as exc:
            # Skip blueprint modules that have not been created yet
            if exc.name not in (module_name, "routes"):
                raise


def reject_nul_characters() -> None:
    """Answer 400 to NUL characters, which PostgreSQL text cannot store or compare.

    Browsers never send them, so no route has to handle them itself.
    """
    for values in (request.args, request.form):
        for key, items in values.lists():
            if any("\x00" in text for text in (key, *items)):
                abort(400)


def csrf_token() -> str:
    """Return the CSRF token of the current session, creating it on first use."""
    if CSRF_SESSION_KEY not in session:
        session[CSRF_SESSION_KEY] = secrets.token_hex(32)
    return session[CSRF_SESSION_KEY]


def verify_csrf_token() -> None:
    """Answer 400 to state-changing requests that do not carry the session's CSRF token."""
    if request.method not in CSRF_PROTECTED_METHODS:
        return
    if not current_app.config.get("CSRF_ENABLED", True):
        return
    expected = session.get(CSRF_SESSION_KEY, "")
    submitted = request.form.get("csrf_token") or request.headers.get("X-CSRFToken", "")
    # Compare bytes: compare_digest raises TypeError for non-ASCII strings.
    if not expected or not hmac.compare_digest(expected.encode(), submitted.encode()):
        abort(400)


def register_error_handlers(app: Flask) -> None:
    """Serve error pages that reveal nothing about the code or the server."""

    @app.errorhandler(400)
    def bad_request(error):
        return render_template("errors/400.html"), 400

    @app.errorhandler(404)
    def not_found(error):
        return render_template("errors/404.html"), 404

    @app.errorhandler(500)
    def internal_error(error):
        # Flask has already logged the traceback; never pass the error to the template.
        return render_template("errors/500.html"), 500


def add_security_headers(response):
    """Attach baseline HTTP security headers to every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "font-src 'self' https://cdn.jsdelivr.net; "
        "img-src 'self' data: blob:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'",
    )
    return response


def create_app(config_class=Config) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    proxy_count = app.config.get("TRUSTED_PROXY_COUNT", 0)
    if proxy_count > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count, x_host=proxy_count)

    atexit.register(close_pool)

    app.jinja_env.globals["csrf_token"] = csrf_token

    # Registered first, so they run before the login check of the auth blueprint.
    app.before_request(reject_nul_characters)
    app.before_request(verify_csrf_token)
    app.after_request(add_security_headers)
    register_blueprints(app)
    register_error_handlers(app)

    if not any(rule.rule == "/" for rule in app.url_map.iter_rules()):
        @app.route("/")
        def index():
            return jsonify(
                {
                    "app": "Online Retail II Database Management System",
                    "status": "running",
                    "health": "/health",
                }
            )

    @app.route("/health")
    def health():
        return jsonify({"status": "ok"}), 200

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=Config.DEBUG)
