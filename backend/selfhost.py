"""Prepare a self-hosted database: apply migrations, then create the app's restricted logins.

    python -m backend.selfhost

Safe to run again: it runs on every start of the Compose stack, so an upgrade or a changed password in the
settings file takes effect. It alone holds the database owner's URL; the web app and jobs never do.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from sqlalchemy import text

from .runtime import engine_factory, self_hosted

# Each running process signs in with one login that belongs to exactly one permission group.
LOGINS = {
    'openturn_web_login': ('openturn_api', 'OPENTURN_WEB_DB_PASSWORD'),
    'openturn_identity_login': ('openturn_identity', 'OPENTURN_IDENTITY_DB_PASSWORD'),
    'openturn_cleanup_login': ('openturn_maintenance', 'OPENTURN_CLEANUP_DB_PASSWORD'),
    'openturn_auth_cleanup_login': ('openturn_auth_cleanup', 'OPENTURN_AUTH_CLEANUP_DB_PASSWORD'),
    'openturn_notifier_login': ('openturn_notifier', 'OPENTURN_NOTIFIER_DB_PASSWORD'),
}
# These values are placed inside database URLs, so only characters that need no escaping are accepted.
PASSWORD = re.compile(r'[A-Za-z0-9_-]{32,200}')
ROOT = Path(__file__).resolve().parent.parent


def passwords():
    values = {login: os.environ.get(key, '') for login, (_, key) in LOGINS.items()}
    for login, (_, key) in LOGINS.items():
        if not PASSWORD.fullmatch(values[login]):
            raise ValueError(f'{key} must be 32 to 200 letters, digits, "-" or "_".')
    if len(set(values.values())) != len(values):
        raise ValueError('Every database login needs its own password.')
    return values


def create_logins(engine, values):
    with engine.begin() as c:
        for login, (group, _) in LOGINS.items():
            if not c.execute(text('SELECT 1 FROM pg_roles WHERE rolname=:name'), {'name': login}).first():
                c.exec_driver_sql(f'CREATE ROLE {login}')
            # Send only the salted verifier, so no password can reach a database log.
            verifier = c.connection.driver_connection.pgconn.encrypt_password(
                values[login].encode(), login.encode(), b'scram-sha-256').decode('ascii')
            c.exec_driver_sql(f"ALTER ROLE {login} LOGIN PASSWORD '{verifier}'")
            # Checked, not corrected: changing these needs a superuser, which an outside database may not give.
            if c.execute(text('SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls '
                              'FROM pg_roles WHERE rolname=:name'), {'name': login}).scalar_one():
                raise ValueError(f'{login} already exists with extra rights.')
            for other in c.execute(text('''SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid
                    JOIN pg_roles r ON r.oid=m.member WHERE r.rolname=:name AND g.rolname<>:kept'''),
                    {'name': login, 'kept': group}).scalars().all():
                c.exec_driver_sql('REVOKE "{}" FROM {}'.format(other.replace('"', '""'), login))
            c.exec_driver_sql(f'GRANT {group} TO {login}')


def main():
    try:
        if not self_hosted():
            raise ValueError('This command is only for OPENTURN_RUNTIME=self-hosted.')
        values = passwords()
        engine = engine_factory(worker=True)(os.environ.get('OPENTURN_MIGRATION_POSTGRES_URL', ''))
    except ValueError as error:
        print(f'Setup could not start: {error}', file=sys.stderr)
        return 1
    try:
        from alembic import command
        from alembic.config import Config
        config = Config(str(ROOT/'alembic.ini'))
        config.set_main_option('script_location', str(ROOT/'migrations'))
        command.upgrade(config, 'head')
        create_logins(engine, values)
    except Exception as error:
        # The class name only: a database message can hold connection details.
        print(f'Setup failed ({type(error).__name__}). Check the database is running, the owner login is right, '
              'and this version is not older than the database.', file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print('Database ready.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
