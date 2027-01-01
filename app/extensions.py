"""
Shared Flask extensions.

All extensions are created here in an unbound state and then initialized
inside create_app(). This pattern keeps the application factory clean and
avoids circular imports.
"""

from flask_login import LoginManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate

db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()

# Real rate limiter. In production behind a reverse proxy, configure
# RATELIMIT_STORAGE_URI (Redis) so limits are shared across workers.
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["200 per hour", "30 per minute"],
    storage_uri="memory://",  # override with Redis in production
)
