
import os
import logging

from flask import Flask, render_template, jsonify
from app.config import Config
from app.extensions import limiter, login_manager

logger = logging.getLogger(__name__)


def create_app(config_class=Config):
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static"
    )

    app.config.from_object(config_class)

    secret = os.environ.get("SECRET_KEY", "").strip()
    if not secret or secret == "dev-secret-key":
        raise RuntimeError(
            "Set a strong SECRET_KEY in Vercel Environment Variables."
        )

    app.config["SECRET_KEY"] = secret

    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(os.environ.get("VERCEL") == "1"),
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
    )

    login_manager.init_app(app)
    limiter.init_app(app)

    # Flask-Login compatibility
    @login_manager.user_loader
    def load_user(user_id):
        return None

    # Authentication blueprint
    from app.auth.routes import auth_bp
    app.register_blueprint(auth_bp)

    # Admin blueprint: register only if the module exports it
    try:
        from app.admin.routes import admin_bp
        app.register_blueprint(admin_bp)
    except (ImportError, AttributeError) as exc:
        logger.exception("Admin blueprint could not be registered: %s", exc)

    # Products blueprint: register only if the module exports it
    try:
        from app.products.routes import products_bp
        app.register_blueprint(products_bp)
    except (ImportError, AttributeError) as exc:
        logger.exception("Products blueprint could not be registered: %s", exc)

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/health")
    def health():
        return jsonify({
            "success": True,
            "application": "Bethel Boutique",
            "message": "Backend is running."
        }), 200

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = (
            "strict-origin-when-cross-origin"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
