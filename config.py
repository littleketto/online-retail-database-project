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


class Config:
    """Application and PostgreSQL database configuration."""

    SECRET_KEY = _require_secret_key()
    DEBUG = os.getenv("FLASK_DEBUG", "True").lower() in ("true", "1", "yes")

    # Admin Authentication Settings
    ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

    # PostgreSQL Connection Settings
    DB_HOST = os.getenv("POSTGRES_HOST", "localhost")
    DB_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
    DB_NAME = os.getenv("POSTGRES_DB", "retail_db")
    DB_USER = os.getenv("POSTGRES_USER", "postgres")
    DB_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres123")

    # File Upload Settings (for product images)
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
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
