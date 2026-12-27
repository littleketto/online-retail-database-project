# Owner: Emirhan Ulu (ulue23)
from flask import Blueprint, render_template, request

from db import fetch_all
from routes.auth import role_required

audit_bp = Blueprint("audit", __name__, url_prefix="/audit")

ALLOWED_OPERATIONS = ("INSERT", "UPDATE", "DELETE")


@audit_bp.route("/")
@role_required("admin")
def list_audit_logs():
    """Display recent audit_logs entries with optional table and operation filters."""
    table_filter = (request.args.get("table_name") or "").strip().lower()
    operation_filter = (request.args.get("operation") or "").strip().upper()

    clauses = []
    params = []

    if table_filter:
        clauses.append("table_name = %s")
        params.append(table_filter)
    if operation_filter in ALLOWED_OPERATIONS:
        clauses.append("operation = %s")
        params.append(operation_filter)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    logs = fetch_all(
        f"""
        SELECT log_id, table_name, operation, record_id, changed_by, changed_at, details
        FROM audit_logs
        {where_sql}
        ORDER BY changed_at DESC, log_id DESC
        LIMIT 200
        """,
        tuple(params) if params else None,
    )

    tables = fetch_all(
        "SELECT DISTINCT table_name FROM audit_logs ORDER BY table_name ASC"
    )

    return render_template(
        "audit/list.html",
        logs=logs,
        tables=[row["table_name"] for row in tables],
        table_filter=table_filter,
        operation_filter=operation_filter,
        operations=ALLOWED_OPERATIONS,
    )
