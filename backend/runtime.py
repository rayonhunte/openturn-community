"""Explicit hosted and self-hosted boundaries; local database and operator guards stay unchanged."""
from __future__ import annotations

import os
from functools import partial
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

# The Compose stack's own database. Its one-word name resolves only on that stack's internal network.
BUNDLED_DATABASE = 'db'


def profile():
    value = os.environ.get('OPENTURN_RUNTIME', 'local')
    if value not in {'local', 'hosted-private', 'self-hosted'}:
        raise ValueError('Unknown runtime profile.')
    if (os.environ.get('K_SERVICE') or os.environ.get('CLOUD_RUN_JOB')) and value != 'hosted-private':
        raise ValueError('Cloud execution requires the explicit hosted-private profile.')
    return value


def hosted():
    return profile() == 'hosted-private'


def self_hosted():
    return profile() == 'self-hosted'


def trusted_proxy():
    """The one address allowed to say who a visitor is, in self-hosted mode only."""
    if not self_hosted():
        return None
    try:
        address = ip_address(os.environ.get('OPENTURN_TRUSTED_PROXY', ''))
        if address.is_unspecified or address.is_multicast:
            raise ValueError
    except ValueError:
        raise ValueError('Self-hosted execution requires OPENTURN_TRUSTED_PROXY, the proxy container address.') from None
    return str(address)


def validate_web():
    if profile() == 'local':
        return
    if os.environ.get('OPENTURN_AUTH_MODE') != 'secure' or os.environ.get('OPENTURN_STORE') != 'postgres':
        raise ValueError('Hosted execution requires secure PostgreSQL authentication.')
    trusted_proxy()
    built_in = self_hosted() and os.environ.get('OPENTURN_AUTH_PROVIDER') == 'local'
    for key in ('OPENTURN_AUTH_ORIGIN', *(() if built_in else ('OPENTURN_AUTH_URL', 'OPENTURN_AUTH_ISSUER'))):
        value = os.environ.get(key, '')
        parsed = urlsplit(value)
        if parsed.scheme != 'https' or not parsed.hostname:
            raise ValueError('Hosted authentication requires explicit HTTPS URLs.')
    if os.environ.get('OPENTURN_TENANT_ID') or os.environ.get('OPENTURN_WORKSPACE_ID'):
        raise ValueError('Hosted web scope must come from verified memberships.')


def hosted_engine(value, *, budget=False, worker=False):
    """Session-pooler/direct mode only; callers explicitly choose this instead of local_url."""
    try:
        url = make_url(value)
        expected = (os.environ['OPENTURN_DB_HOST'], os.environ['OPENTURN_DB_NAME'])
        certificate = Path(os.environ['OPENTURN_DB_CA']).resolve(strict=True)
        if (url.drivername != 'postgresql+psycopg' or (url.host, url.database) != expected
                or not url.host or not url.database or not url.username or not url.password
                or url.port != 5432 or url.query or not certificate.is_file()
                or not certificate.read_bytes() or len(certificate.read_bytes()) > 65536):
            raise ValueError
    except Exception:
        raise ValueError('Hosted database target or certificate configuration is unsafe.') from None
    return _engine(url, {'sslmode': 'verify-full', 'sslrootcert': str(certificate)}, budget=budget, worker=worker)


def self_hosted_engine(value, *, budget=False, worker=False):
    """The bundled database on its internal network, or any other PostgreSQL over verified TLS."""
    if os.environ.get('OPENTURN_DB_HOST') != BUNDLED_DATABASE or os.environ.get('OPENTURN_DB_CA'):
        return hosted_engine(value, budget=budget, worker=worker)
    try:
        url = make_url(value)
        if (url.drivername != 'postgresql+psycopg' or url.host != BUNDLED_DATABASE
                or url.database != os.environ['OPENTURN_DB_NAME'] or not url.database
                or not url.username or not url.password or url.port != 5432 or url.query):
            raise ValueError
    except Exception:
        raise ValueError('Bundled database target is unsafe.') from None
    return _engine(url, {'sslmode': 'disable'}, budget=budget, worker=worker)


def engine_factory(*, worker=False):
    """The configured profile's connection rules. None means the guarded disposable local database."""
    current = profile()
    if current == 'local':
        return None
    factory = hosted_engine if current == 'hosted-private' else self_hosted_engine
    return partial(factory, worker=True) if worker else factory


def _engine(url, tls, *, budget, worker):
    return create_engine(url, isolation_level='READ COMMITTED', pool_size=1 if worker else 2 if budget else 3,
                         max_overflow=0, pool_timeout=2, pool_pre_ping=True, hide_parameters=True,
                         connect_args={**tls, 'connect_timeout': 3, 'keepalives': 1, 'keepalives_idle': 5,
                                       'keepalives_interval': 1, 'keepalives_count': 3, 'tcp_user_timeout': 5000,
                                       'options': '-c timezone=UTC -c lock_timeout=2000 '
                                       '-c statement_timeout=5000 -c idle_in_transaction_session_timeout=30000'})


def readiness(store, auth=None):
    """No workspace access, session renewal, provider calls, or expiry side effects."""
    from .pg_config import REVISION
    if not hasattr(store, 'engine'):
        return True
    if store.engine.dialect.name != 'postgresql':
        with store.engine.connect() as connection:
            return connection.execute(text('SELECT 1')).scalar_one() == 1
    for engine in (store.engine, store.budget_engine):
        with engine.connect() as connection:
            if connection.execute(text('SELECT version_num FROM openturn.alembic_version')).scalar_one() != REVISION:
                return False
    if auth:
        auth.validate_runtime()
    return True
