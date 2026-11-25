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


class Config:
    """Application and PostgreSQL database configuration."""

    SECRET_KEY = _require_secret_key()
    # Off unless explicitly enabled: the Werkzeug debugger exposes source code and a console.
    DEBUG = os.getenv("FLASK_DEBUG", "False").strip().lower() in ("true", "1", "yes")

    # PostgreSQL Connection Settings
    DB_HOST = os.getenv("POSTGRES_HOST", "localhost")
    DB_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
    DB_NAME = os.getenv("POSTGRES_DB", "retail_db")
    # The app's own non-superuser role; POSTGRES_USER is the superuser and is not used here
    DB_USER = os.getenv("APP_DB_USER", "retail_app")
    DB_PASSWORD = _require_db_password()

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
