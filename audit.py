import re

from flask import has_request_context, session

_MUTATION_RE = re.compile(
    r"^\s*(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([a-zA-Z_][a-zA-Z0-9_]*)",
    re.IGNORECASE,
)

_OP_MAP = {
    "INSERT": "INSERT",
    "UPDATE": "UPDATE",
    "DELETE": "DELETE",
}


def parse_mutation(query: str):
    """Extract (operation, table_name) from an INSERT/UPDATE/DELETE SQL statement."""
    if not query:
        return None, None
    match = _MUTATION_RE.match(query)
    if not match:
        return None, None
    op_keyword = match.group(1).split()[0].upper()
    table_name = match.group(2).lower()
    return _OP_MAP.get(op_keyword), table_name


def get_current_actor() -> str:
    """Return the logged-in admin username if inside a request context, else 'admin'."""
    if has_request_context():
        return session.get("admin_username") or "admin"
    return "admin"


def extract_record_id(result):
    """Best-effort extraction of an integer primary key from a RETURNING row dict."""
    if not isinstance(result, dict):
        return None
    for key, value in result.items():
        if key.endswith("_id") and isinstance(value, int):
            return value
    return None


def write_audit_log(cur, table_name: str, operation: str, record_id=None, details: str = None, changed_by: str = None) -> None:
    """Insert an audit entry using an existing cursor."""
    if not table_name or table_name == "audit_logs" or operation not in ("INSERT", "UPDATE", "DELETE"):
        return
    actor = changed_by or get_current_actor()
    cur.execute(
        """
        INSERT INTO audit_logs (table_name, operation, record_id, changed_by, details)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (table_name, operation, record_id, actor, details),
    )
