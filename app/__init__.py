import os
from flask import Flask, render_template, jsonify, request, send_from_directory

from app.config import Config
from app.extensions import db, limiter, login_manager, migrate


def create_app(config_class=Config):
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/static",
    )
    app.config.from_object(config_class)

    # Enforce strong secret in real deployments
    if os.environ.get("VERCEL") or os.environ.get("FLASK_ENV") == "production":
        secret = os.environ.get("SECRET_KEY", "").strip()
        if not secret or secret == "dev-secret-key":
            raise RuntimeError(
                "Set a strong SECRET_KEY in environment variables before production."
            )

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    limiter.init_app(app)

    # Apply rate-limit storage from config
    if app.config.get("RATELIMIT_STORAGE_URI"):
        app.config["RATELIMIT_STORAGE_URI"] = app.config["RATELIMIT_STORAGE_URI"]

    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE=app.config.get("SESSION_COOKIE_SAMESITE", "Lax"),
        SESSION_COOKIE_SECURE=app.config.get("SESSION_COOKIE_SECURE", False),
        PERMANENT_SESSION_LIFETIME=app.config.get("PERMANENT_SESSION_LIFETIME", 28800),
    )

    @login_manager.user_loader
    def load_user(user_id):
        from app.models import User
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    login_manager.login_view = None  # API style – return 401 JSON

    # Blueprints
    from app.auth.routes import auth_bp
    from app.products.routes import products_bp
    from app.cart.routes import cart_bp
    from app.orders.routes import orders_bp
    from app.payments.routes import payments_bp
    from app.admin.routes import admin_bp
    from app.loyalty.routes import loyalty_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(cart_bp)
    app.register_blueprint(orders_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(loyalty_bp)

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/health")
    def health():
        return jsonify({
            "success": True,
            "application": "Bethel Boutique",
            "message": "Backend is running.",
            "payment_mock_mode": app.config.get("PAYMENT_MOCK_MODE", True),
        }), 200

    @app.get("/static/manifest.webmanifest")
    def manifest():
        return send_from_directory(app.static_folder, "manifest.webmanifest")

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "API endpoint not found.", "path": request.path}), 404
        # SPA fallback – serve the frontend for client-side routes
        return render_template("index.html")

    @app.errorhandler(429)
    def ratelimit_handler(e):
        return jsonify({"error": "rate limit exceeded", "message": str(e.description)}), 429

    @app.after_request
    def set_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not app.debug:
            response.headers["Strict-Transport-Security"] = (
                "max-age=63072000; includeSubDomains; preload"
            )
        response.headers["Cache-Control"] = "no-store"
        return response

    # Background job for releasing expired stock reservations
    try:
        from app.jobs.scheduler import init_scheduler
        init_scheduler(app)
    except Exception:
        # Scheduler is best-effort; do not prevent app start
        pass

    return app
