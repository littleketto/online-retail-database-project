# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23)
import os
from dotenv import load_dotenv

# Load environment variables from .env file if present
load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def _require_secret_key() -> str:
    """Return FLASK_SECRET_KEY, refusing to start without one.

    There is deliberately no fallback: anyone who knows the key can forge an
    admin session cookie.
    """
    secret_key = os.getenv("FLASK_SECRET_KEY", "").strip()
    if not secret_key:
        raise RuntimeError(
            "FLASK_SECRET_KEY is not set. Generate one with "
            "`python -c \"import secrets; print(secrets.token_hex(32))\"` "
            "and add it to .env (see .env.example)."
        )
    return secret_key


def _require_db_password() -> str:
    """Return APP_DB_PASSWORD, refusing to start without one."""
    password = os.getenv("APP_DB_PASSWORD", "")
    if not password.strip():
        raise RuntimeError(
            "APP_DB_PASSWORD is not set. Add the password of the application's "
            "database role to .env (see .env.example)."
        )
    return password


def _positive_int(name: str, default: int) -> int:
    """Return the environment variable as an integer >= 1, or default if it is unset or blank."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise RuntimeError(f"{name} must be a positive integer, got {raw!r}.")
    return value


class Config:
    """Application and PostgreSQL database configuration."""

    SECRET_KEY = _require_secret_key()
    # Off unless explicitly enabled: the Werkzeug debugger exposes source code and a console.
    DEBUG = os.getenv("FLASK_DEBUG", "False").strip().lower() in ("true", "1", "yes")

    # Browsers must not attach the session cookie to cross-site POSTs or expose it to scripts
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_HTTPONLY = True
    # Enable when serving over HTTPS (e.g. behind a TLS-terminating reverse proxy)
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "False").strip().lower() in ("true", "1", "yes")
    # Number of trusted reverse proxies in front of Flask (0 when accessed directly on localhost)
    TRUSTED_PROXY_COUNT = max(0, int(os.getenv("TRUSTED_PROXY_COUNT", "0") or "0"))
    # Only the tests turn this off
    CSRF_ENABLED = True

    # PostgreSQL Connection Settings
    DB_HOST = os.getenv("POSTGRES_HOST", "localhost")
    DB_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
    DB_NAME = os.getenv("POSTGRES_DB", "retail_db")
    # The app's own non-superuser role; POSTGRES_USER is the superuser and is not used here
    DB_USER = os.getenv("APP_DB_USER", "retail_app")
    DB_PASSWORD = _require_db_password()

    # Connection pool: requests beyond DB_POOL_MAX wait up to DB_POOL_TIMEOUT seconds
    DB_POOL_MIN = _positive_int("DB_POOL_MIN", 1)
    DB_POOL_MAX = _positive_int("DB_POOL_MAX", 10)
    DB_POOL_TIMEOUT = _positive_int("DB_POOL_TIMEOUT", 30)
    if DB_POOL_MIN > DB_POOL_MAX:
        raise RuntimeError("DB_POOL_MIN must not be greater than DB_POOL_MAX.")

    # File Upload Settings (product images are stored in the product_images table)
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB max upload size
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

    @classmethod
    def get_db_params(cls) -> dict:
        """Return connection parameters dictionary for psycopg2."""
        return {
            "host": cls.DB_HOST,
            "port": cls.DB_PORT,
            "dbname": cls.DB_NAME,
            "user": cls.DB_USER,
            "password": cls.DB_PASSWORD,
        }
