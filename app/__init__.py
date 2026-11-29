
import os

from flask import Flask, render_template, jsonify
from app.config import Config
from app.extensions import limiter, login_manager


def create_app(config_class=Config):
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static"
    )

    # Load application configuration
    app.config.from_object(config_class)

    # Require a secure production secret
    secret = os.environ.get("SECRET_KEY", "").strip()

    if not secret or secret == "dev-secret-key":
        raise RuntimeError(
            "Set a strong SECRET_KEY in Vercel Environment Variables."
        )

    app.config["SECRET_KEY"] = secret

    # Secure session configuration
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(os.environ.get("VERCEL") == "1"),
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
    )

    # Initialize extensions
    login_manager.init_app(app)
    limiter.init_app(app)

    # Flask-Login compatibility
    @login_manager.user_loader
    def load_user(user_id):
        return None

    # Register authentication blueprint
    from app.auth.routes import auth_bp

    # Register Google Sheets-backed admin blueprint
    from app.admin.routes import admin_bp

    # Register Google Sheets-backed products blueprint
    from app.products.routes import products_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(products_bp)

    # Homepage
    @app.route("/", methods=["GET"])
    def home():
        return render_template("index.html")

    # Health check
    @app.route("/health", methods=["GET"])
    def health():
        return jsonify({
            "success": True,
            "application": "Bethel Boutique",
            "message": "Backend is running."
        }), 200

    # Security headers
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
