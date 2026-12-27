# Owner: Emirhan Ulu (ulue23)
"""Tells the database who is behind a change.

The audit_logs entries themselves are written by the fn_audit_log() triggers in
sql/schema.sql. Do not insert them from Python as well, or changes are logged twice.
"""
from flask import has_request_context, session


def get_current_actor():
    """Return the logged-in username, or None outside a request or without a login."""
    if has_request_context():
        return session.get("admin_username") or None
    return None


def set_audit_user(cur) -> None:
    """Pass the logged-in user to the audit triggers for the current transaction only.

    Without a user nothing is set and the triggers record the database role.
    """
    actor = get_current_actor()
    if actor is not None:
        cur.execute("SELECT set_config('app.user', %s, true)", (actor,))
