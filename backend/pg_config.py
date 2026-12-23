"""Explicit disposable-local PostgreSQL boundary, shared by CLI, migrations and tests."""
from __future__ import annotations

import os

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REVISION = "0020"


def local_url(value: str):
    url = make_url(value)
    if (url.drivername != "postgresql+psycopg" or url.host not in {"127.0.0.1", "localhost", "::1"}
            or not url.port or not url.database or not url.database.startswith("openturn_disposable_")
            or url.query):
        raise ValueError("An explicit loopback postgresql+psycopg URL, port and openturn_disposable_* database are required.")
    return url


def local_engine(value: str):
    return create_engine(local_url(value), isolation_level="READ COMMITTED",
                         pool_size=5, max_overflow=0, pool_timeout=5, pool_pre_ping=True,
                         hide_parameters=True, connect_args={
                             "connect_timeout": 5,
                             "options": "-c timezone=UTC -c lock_timeout=5000 -c statement_timeout=15000",
                         })


def validate_scope_security(connection, label):
    """Reject RLS-bypassing grants, including roles reachable only through SET ROLE."""
    if connection.execute(text("""
        SELECT EXISTS (SELECT FROM pg_roles r JOIN pg_namespace n
            ON n.nspname IN ('openturn','openturn_auth')
            WHERE pg_has_role(current_user,r.oid,'MEMBER')
            AND has_schema_privilege(r.oid,n.oid,'CREATE'))
        OR EXISTS (SELECT FROM pg_roles r CROSS JOIN pg_class t
            JOIN pg_namespace n ON n.oid=t.relnamespace
            WHERE n.nspname IN ('openturn','openturn_auth') AND t.relkind IN ('r','p')
            AND pg_has_role(current_user,r.oid,'MEMBER')
            AND has_table_privilege(r.oid,t.oid,'TRUNCATE'))
        """)).scalar_one():
        raise ValueError(f'{label} must not create application objects or truncate application tables.')
    if connection.execute(text("""
        SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname='openturn' AND t.relname IN
        ('tenants','workspaces','services','resources','tickets','reservations',
         'active_sessions','events','command_receipts')
        AND t.relrowsecurity AND t.relforcerowsecurity
        """)).scalar_one() != 9:
        raise ValueError(f'{label} requires enforced business row security.')


def ticket_retention_days() -> int:
    """How long a business keeps finished tickets. A demo's own deadline is shorter and separate."""
    value = os.environ.get("OPENTURN_TICKET_RETENTION_DAYS") or "90"
    if not value.isascii() or not value.isdigit() or not 2 <= int(value) <= 3650:
        raise ValueError("OPENTURN_TICKET_RETENTION_DAYS must be a whole number from 2 to 3650.")
    return int(value)


def privacy_contact() -> str:
    """One optional line a business gives its customers for questions about their data."""
    value = (os.environ.get("OPENTURN_PRIVACY_CONTACT") or "").strip()
    if len(value) > 200 or not value.isprintable():
        raise ValueError("OPENTURN_PRIVACY_CONTACT must be one line of at most 200 characters.")
    return value
