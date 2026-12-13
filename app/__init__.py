import os
from flask import Flask, render_template, jsonify, request

from app.config import Config
from app.extensions import db, limiter, login_manager


def create_app(config_class=Config):
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(config_class)

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if os.environ.get("VERCEL") == "1" and not database_url:
        raise RuntimeError("Set DATABASE_URL to a managed PostgreSQL connection string in Vercel.")
    if database_url.startswith("postgres://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgres://"):]
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgresql://"):]
    if database_url:
        app.config["SQLALCHEMY_DATABASE_URI"] = database_url

    secret = os.environ.get("SECRET_KEY", "").strip()
    if not secret or secret == "dev-secret-key":
        raise RuntimeError("Set a strong SECRET_KEY in Vercel Environment Variables.")
    app.config["SECRET_KEY"] = secret
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(os.environ.get("VERCEL") == "1"),
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
    )

    db.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return None

    from app.auth.routes import auth_bp
    from app.admin.routes import admin_bp
    from app.products.routes import products_bp
    from app.customer_routes import customer_bp
    from app.staff_routes import staff_bp
    from app.setup_routes import setup_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(customer_bp)
    app.register_blueprint(staff_bp)
    app.register_blueprint(setup_bp)

    with app.app_context():
        db.create_all()

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/health")
    def health():
        return jsonify({"success": True, "application": "Bethel Boutique", "message": "Backend is running."}), 200

    @app.errorhandler(404)
    def api_not_found(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "API endpoint not found.", "path": request.path}), 404
        return render_template("index.html")

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
