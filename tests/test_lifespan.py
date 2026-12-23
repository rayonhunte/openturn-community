"""In-process lifecycle regressions; never opens a database or a listening service."""
import asyncio
import logging

import pytest
from sqlalchemy.exc import DBAPIError

from backend import app as app_module
from backend.domain import RuleError


class StubStore:
    storage_description = "lifecycle test stub"

    def __init__(self, error=None):
        self.error = error
        self.calls = 0
        self.closed = 0

    def get(self):
        self.calls += 1
        if self.error and self.calls == 1:
            raise self.error
        return {}

    def close(self):
        self.closed += 1


def owned_app(monkeypatch, store):
    monkeypatch.setenv("OPENTURN_STORE", "sqlite")
    class Factory:  # A type, so create_app's isinstance check still works; returns the stub.
        def __new__(cls, *_args, **_kwargs):
            return store
    monkeypatch.setattr(app_module, "SandboxRegistry", Factory)
    return app_module.create_app()


@pytest.mark.parametrize("error", [
    RuleError("retryable", 503),
    DBAPIError("test statement", {}, Exception("lost connection"), connection_invalidated=True),
])
def test_expiry_worker_retries_and_shutdown_closes_owned_store(monkeypatch, caplog, error):
    store = StubStore(error)
    app = owned_app(monkeypatch, store)
    monkeypatch.setattr(app_module, "EXPIRY_INTERVAL_SECONDS", 0)
    caplog.set_level(logging.WARNING, logger="backend.app")

    async def run():
        recovered = asyncio.Event()
        loop = asyncio.get_running_loop()
        get = store.get
        def recover():
            result = get()
            loop.call_soon_threadsafe(recovered.set)
            return result
        store.get = recover
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(recovered.wait(), timeout=2)
            assert store.calls >= 2
            assert store.closed == 0
    asyncio.run(run())
    assert store.closed == 1
    assert "will retry" in caplog.text


@pytest.mark.parametrize("error", [RuleError("unexpected rule failure", 409), ValueError("unexpected worker failure")])
def test_failed_expiry_worker_still_closes_owned_store(monkeypatch, error):
    store = StubStore(error)
    app = owned_app(monkeypatch, store)
    monkeypatch.setattr(app_module, "EXPIRY_INTERVAL_SECONDS", 0)
    tasks = []
    create_task = asyncio.create_task
    def capture(coro):
        task = create_task(coro)
        tasks.append(task)
        return task
    monkeypatch.setattr(app_module.asyncio, "create_task", capture)

    async def run():
        with pytest.raises(type(error), match=str(error)):
            async with app.router.lifespan_context(app):
                done, _ = await asyncio.wait(tasks, timeout=2)
                assert done  # Let the task fail before exiting the application's lifespan.
    asyncio.run(run())
    assert store.calls == 1 and store.closed == 1


@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("body_failure", [False, True])
def test_lifespan_cancellation_and_body_failure_respect_store_ownership(monkeypatch, owned, body_failure):
    store = StubStore()
    app = owned_app(monkeypatch, store) if owned else app_module.create_app(store)

    async def run():
        async with app.router.lifespan_context(app):
            if body_failure:
                raise RuntimeError("lifespan body failed")
    if body_failure:
        with pytest.raises(RuntimeError, match="lifespan body failed"):
            asyncio.run(run())
    else:
        asyncio.run(run())
    assert store.closed == int(owned)
