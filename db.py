# Owner: Çağdaş Candan (littleketto)
# Contributors: Emirhan Ulu (ulue23), Özkan Öztürk (ozturkom22)
import threading
from contextlib import contextmanager
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from audit import set_audit_user
from config import Config


class _ConnectionPool(pool.ThreadedConnectionPool):
    """Connection pool with one semaphore slot per connection.

    getconn() raises PoolError as soon as the pool is exhausted, so borrowers must
    take a slot first and wait there; see get_connection().
    """

    def __init__(self, minconn: int, maxconn: int, **db_params):
        self.slots = threading.BoundedSemaphore(maxconn)
        super().__init__(minconn, maxconn, **db_params)


_connection_pool = None
_pool_lock = threading.Lock()


def get_pool() -> _ConnectionPool:
    """Lazily initialize and return the PostgreSQL connection pool."""
    global _connection_pool
    # Without the lock, concurrent first requests would each create their own pool.
    with _pool_lock:
        if _connection_pool is None:
            params = Config.get_db_params()
            # Guard against runaway queries and stuck transactions (C7).
            params.setdefault(
                "options",
                "-c statement_timeout=10000 -c idle_in_transaction_session_timeout=30000",
            )
            _connection_pool = _ConnectionPool(
                Config.DB_POOL_MIN, Config.DB_POOL_MAX, **params
            )
        return _connection_pool


def close_pool() -> None:
    """Close all connections in the pool on application shutdown."""
    global _connection_pool
    with _pool_lock:
        if _connection_pool is not None:
            _connection_pool.closeall()
            _connection_pool = None


def _is_connection_alive(conn) -> bool:
    """Verify a pooled connection is still usable before handing it to a caller (C6)."""
    if conn is None or conn.closed:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        conn.rollback()
        return True
    except Exception:
        return False


@contextmanager
def get_connection():
    """Borrow a connection from the pool, waiting for a free one, and return it cleanly.

    Raises PoolError if none is free within DB_POOL_TIMEOUT seconds. Do not nest calls in
    one thread: waiting for a second connection while holding the first can deadlock.
    """
    conn_pool = get_pool()
    if not conn_pool.slots.acquire(timeout=Config.DB_POOL_TIMEOUT):
        raise pool.PoolError(
            f"no database connection became free within {Config.DB_POOL_TIMEOUT} seconds"
        )
    # The outer finally frees the slot even if getconn() or putconn() fails.
    try:
        conn = conn_pool.getconn()
        if not _is_connection_alive(conn):
            conn_pool.putconn(conn, close=True)
            conn = conn_pool.getconn()
        try:
            yield conn
        finally:
            conn_pool.putconn(conn, close=bool(conn.closed))
    finally:
        conn_pool.slots.release()


def fetch_all(query: str, params=None) -> list:
    """Execute a SELECT query and return all rows as a list of dicts."""
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            return [dict(row) for row in cur.fetchall()]


def fetch_one(query: str, params=None):
    """Execute a SELECT query and return a single row as a dict, or None."""
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None


def execute_query(query: str, params=None, returning: bool = False):
    """Execute an INSERT, UPDATE, or DELETE statement with auto-commit/rollback.

    Database triggers write the audit log; see audit.py.
    """
    with get_connection() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                set_audit_user(cur)
                cur.execute(query, params)
                result = cur.fetchone() if returning else cur.rowcount
                result_dict = dict(result) if (returning and result is not None) else result
            conn.commit()
            return result_dict
        except Exception:
            conn.rollback()
            raise


@contextmanager
def transaction():
    """Provide a transactional scope around a series of database operations."""
    with get_connection() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                set_audit_user(cur)
                yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
