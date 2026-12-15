import atexit

from flask import Flask, abort, jsonify, render_template, request

from config import Config
from db import close_pool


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


def create_app(config_class=Config) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    atexit.register(close_pool)

    # Registered first, so it runs before the login check of the auth blueprint.
    app.before_request(reject_nul_characters)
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
