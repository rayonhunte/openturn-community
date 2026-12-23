"""Per-run copies of the migrated disposable test database, so parallel test work never shares one."""
import fcntl
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text

from backend.pg_config import local_url


@contextmanager
def _maintenance(url):
    # Administrative statements run from the server's maintenance database, never the template:
    # PostgreSQL refuses to copy a template while any other session is connected to it.
    engine = create_engine(local_url(url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()


def copy_database(url, suffix, lock_dir):
    """Create `<database>_<suffix>` from the migrated database at `url` and return its URL.

    Copies are made one at a time across processes (a file lock in `lock_dir`), because concurrent
    template copies conflict. Any stale copy with the same name is replaced."""
    base = local_url(url)
    if not suffix.replace("_", "").isalnum():
        raise ValueError("Database copy suffix must be alphanumeric.")
    name = f"{base.database}_{suffix}"
    copy = local_url(base.set(database=name).render_as_string(hide_password=False))
    with open(Path(lock_dir) / "postgres-template.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with _maintenance(url) as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{base.database}"'))
    return copy.render_as_string(hide_password=False)


def drop_database(url):
    copy = local_url(url)
    with _maintenance(url) as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{copy.database}" WITH (FORCE)'))
