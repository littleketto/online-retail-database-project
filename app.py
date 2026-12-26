import atexit
import os

from flask import Flask, jsonify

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


def create_app(config_class=Config) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    atexit.register(close_pool)

    register_blueprints(app)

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
