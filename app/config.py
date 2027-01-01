import os
import secrets
import warnings


class Config:
    """
    All secrets are read from environment variables, never hardcoded.
    Load a real .env file (see .env.example) before running the app.
    """

    SECRET_KEY = os.environ.get("SECRET_KEY")
    if not SECRET_KEY:
        warnings.warn(
            "SECRET_KEY not set - using a temporary generated key for this "
            "run only. Set SECRET_KEY in your .env before production."
        )
        SECRET_KEY = secrets.token_hex(32)

    # Prefer PostgreSQL in production. SQLite is only for local demo.
    # Example production: postgresql://user:pass@host:5432/bethel_boutique
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", "sqlite:///boutique_demo.db"
    )
    # Handle Heroku/Vercel style postgres:// → postgresql://
    if SQLALCHEMY_DATABASE_URI.startswith("postgres://"):
        SQLALCHEMY_DATABASE_URI = SQLALCHEMY_DATABASE_URI.replace(
            "postgres://", "postgresql://", 1
        )

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
    }

    # Payment mock mode – MUST be false in production
    PAYMENT_MOCK_MODE = os.environ.get("PAYMENT_MOCK_MODE", "true").lower() == "true"

    # Server-side only keys
    ADMIN_API_KEY = os.environ.get("ADMIN_API_KEY") or secrets.token_hex(32)
    PUBLIC_API_KEY = os.environ.get("PUBLIC_API_KEY") or secrets.token_hex(16)

    # Google OAuth (staff/customer)
    GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")

    # Mobile Money providers
    MTN_MOMO_BASE_URL = os.environ.get("MTN_MOMO_BASE_URL", "https://sandbox.momodeveloper.mtn.com")
    MTN_MOMO_SUBSCRIPTION_KEY = os.environ.get("MTN_MOMO_SUBSCRIPTION_KEY", "")
    MTN_MOMO_API_USER = os.environ.get("MTN_MOMO_API_USER", "")
    MTN_MOMO_API_KEY = os.environ.get("MTN_MOMO_API_KEY", "")
    MTN_MOMO_TARGET_ENVIRONMENT = os.environ.get("MTN_MOMO_TARGET_ENVIRONMENT", "sandbox")

    AIRTEL_BASE_URL = os.environ.get("AIRTEL_BASE_URL", "https://openapiuat.airtel.africa")
    AIRTEL_CLIENT_ID = os.environ.get("AIRTEL_CLIENT_ID", "")
    AIRTEL_CLIENT_SECRET = os.environ.get("AIRTEL_CLIENT_SECRET", "")

    MPESA_BASE_URL = os.environ.get("MPESA_BASE_URL", "https://sandbox.safaricom.co.ke")
    MPESA_CONSUMER_KEY = os.environ.get("MPESA_CONSUMER_KEY", "")
    MPESA_CONSUMER_SECRET = os.environ.get("MPESA_CONSUMER_SECRET", "")
    MPESA_SHORTCODE = os.environ.get("MPESA_SHORTCODE", "")
    MPESA_PASSKEY = os.environ.get("MPESA_PASSKEY", "")
    MPESA_CALLBACK_URL = os.environ.get("MPESA_CALLBACK_URL", "")

    # SMS provider (Africa's Talking recommended for Uganda)
    AT_USERNAME = os.environ.get("AT_USERNAME", "")
    AT_API_KEY = os.environ.get("AT_API_KEY", "")
    AT_ENVIRONMENT = os.environ.get("AT_ENVIRONMENT", "sandbox")  # sandbox | production
    AT_SENDER_ID = os.environ.get("AT_SENDER_ID", "")  # optional approved sender / shortcode

    # Business rules
    LOYALTY_MIN_PURCHASE_UGX = int(os.environ.get("LOYALTY_MIN_PURCHASE_UGX", 20000))
    LOYALTY_MIN_POINTS_AWARDED = int(os.environ.get("LOYALTY_MIN_POINTS_AWARDED", 4000))
    STOCK_RESERVATION_MINUTES = int(os.environ.get("STOCK_RESERVATION_MINUTES", 45))
    RETURN_WINDOW_DAYS = int(os.environ.get("RETURN_WINDOW_DAYS", 2))

    # Session / cookie hardening
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 8  # 8 hours

    # Rate limit storage (use Redis in production)
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True
