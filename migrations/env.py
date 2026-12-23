"""Explicit migrations only; never imported/run by API startup."""
import os

from alembic import context

from backend.pg_config import local_engine, local_url
from backend.runtime import engine_factory, hosted, self_hosted

if hosted():
    expected = os.environ.get('OPENTURN_DB_HOST', '')+'/'+os.environ.get('OPENTURN_DB_NAME', '')
    if context.get_x_argument(as_dictionary=True).get('openturn-hosted') != expected:
        raise ValueError('Hosted migrations require explicit -x openturn-hosted=host/database confirmation.')
    url = os.environ.get('OPENTURN_MIGRATION_POSTGRES_URL', '')
    engine = engine_factory(worker=True)(url)
elif self_hosted():
    # One install, one database: its target is the stack's own configuration, checked by the engine.
    url = os.environ.get('OPENTURN_MIGRATION_POSTGRES_URL', '')
    engine = engine_factory(worker=True)(url)
else:
    url = context.config.attributes.get("url") or os.environ.get("OPENTURN_POSTGRES_URL", "")
    local_url(url)
    engine = None
if context.is_offline_mode():
    context.configure(url=url, literal_binds=True, version_table_schema="openturn",
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.execute("CREATE SCHEMA IF NOT EXISTS openturn")
        context.run_migrations()
else:
    engine = engine or local_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS openturn")
            context.configure(connection=connection, version_table_schema="openturn")
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
