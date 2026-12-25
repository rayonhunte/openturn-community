"""Optional PostgreSQL tests require an explicit guarded disposable target."""
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.pg_config import local_url


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Keep where a failed test stopped, and the database's own error code. ci/integration.py prints these, and
    never the message."""
    report = yield
    if report.failed:
        error = call.excinfo.value
        ours = [entry for entry in call.excinfo.traceback if Path(entry.path).parent == Path(__file__).parent]
        if ours:
            item.user_properties.append(("stopped", f"{report.when} {Path(ours[-1].path).name}:{ours[-1].lineno+1} "
                                                    f"{type(error).__name__}"))
        code = getattr(getattr(error, "orig", error), "sqlstate", None)
        if code:
            item.user_properties.append(("sqlstate", code))  # Written to the report once the test is torn down.
    return report


@pytest.fixture(scope="session")
def postgres_url(tmp_path_factory):
    url = os.environ.get("OPENTURN_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set OPENTURN_TEST_POSTGRES_URL to an explicit disposable local database.")
    local_url(url)
    from alembic import command
    from alembic.config import Config

    from ci.databases import copy_database, drop_database
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    # Each pytest-xdist worker gets its own copy, so one worker's schema changes (e.g. migration
    # downgrades) are never visible to another. The xdist base temp's parent is shared by all workers.
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker:
        url = copy_database(url, worker, tmp_path_factory.getbasetemp().parent)
    config.attributes["url"] = url
    command.upgrade(config, "head")
    yield url
    if worker:
        drop_database(url)


@pytest.fixture
def window_start(monkeypatch):
    """Budgets count in fixed windows aligned to the epoch, so requests that straddle a boundary would start
    a fresh count. Pin the throttle clock to the start of a window an hour ahead: every request lands in it,
    and the database's own expiry check (real time) never sees it end mid-test."""
    from backend.abuse import Budgets

    ahead = int((datetime.now(UTC) + timedelta(hours=1)).timestamp())
    pinned = datetime.fromtimestamp(ahead - ahead % 3600, UTC)
    monkeypatch.setattr(Budgets, "_now", staticmethod(lambda _c: pinned))
    return pinned
