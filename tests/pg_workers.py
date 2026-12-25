"""Test-owned spawned FastAPI workers: no listening ports or inherited database pools."""
from __future__ import annotations

import multiprocessing
import os
import time

from fastapi.testclient import TestClient
from sqlalchemy import event, text

from backend import app as app_module
from backend.postgres import PostgresStore

CONTEXT = multiprocessing.get_context("spawn")


def api_worker(pipe, url, scope, real):
    store = None
    try:
        # These clock-controlled races drive expiry through explicit GET requests, not a periodic timer.
        app_module.EXPIRY_INTERVAL_SECONDS = 3600
        store = PostgresStore(url, **scope, clock_source=lambda: real.value)
        with store.engine.connect() as connection:
            backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        with TestClient(app_module.create_app(store), raise_server_exceptions=False) as client:
            pipe.send({"phase": "started", "pid": os.getpid(), "backend_pid": backend_pid})
            while True:
                request = pipe.recv()
                if request["op"] == "stop":
                    return
                # Pre-ping can replace a terminated connection; never observe locks using a stale PID.
                with store.engine.connect() as connection:
                    backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                pipe.send({"phase": "ready", "backend_pid": backend_pid})
                signal = pipe.recv()
                if signal == {"op": "stop"}:
                    return
                assert signal == "go"
                fault = request.get("fault")
                original_command = store.command
                original_commit = store.engine.dialect.do_commit
                sqlstates = []

                def on_error(context):
                    code = getattr(context.original_exception, "sqlstate", None)
                    if code:
                        sqlstates.append(code)

                def lost_commit_ack(connection):
                    from psycopg import OperationalError

                    original_commit(connection)  # PostgreSQL durably committed the transaction.
                    raw = getattr(connection, "driver_connection", connection)
                    raw.close()
                    raise OperationalError("test lost commit acknowledgement")

                def on_begin(connection):
                    connection.exec_driver_sql("SET LOCAL lock_timeout = '100ms'")

                def on_commit(connection):
                    if fault in {"before_commit", "deadlock", "disconnect"}:
                        pipe.send({"phase": "written"})
                        assert pipe.recv() == "continue"
                    if fault == "deadlock":
                        connection.execute(text("SELECT workspace_id FROM openturn.workspaces "
                                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id "
                                                "FOR UPDATE"), request["other_scope"])
                    elif fault == "statement_timeout":
                        connection.exec_driver_sql("SET LOCAL statement_timeout = '50ms'")
                        connection.exec_driver_sql("SELECT pg_sleep(1)")
                    elif fault == "serialization":
                        # Server-side SQLSTATE injection; READ COMMITTED does not normally raise 40001.
                        connection.exec_driver_sql("DO $$ BEGIN RAISE EXCEPTION 'test serialization abort' "
                                                   "USING ERRCODE='40001'; END $$")
                    elif fault == "disconnect":
                        connection.exec_driver_sql("SELECT 1")
                    elif fault == "nonretryable":
                        connection.exec_driver_sql("SELECT 1/0")

                def lost_response(*args, **kwargs):
                    result = original_command(*args, **kwargs)
                    pipe.send({"phase": "committed", "result": result})
                    assert pipe.recv() == "continue"
                    return result

                event.listen(store.engine, "handle_error", on_error)
                if fault == "lost_commit_ack":
                    store.engine.dialect.do_commit = lost_commit_ack
                if fault == "short_lock":
                    event.listen(store.engine, "begin", on_begin)
                if fault in {"before_commit", "deadlock", "disconnect", "statement_timeout", "serialization", "nonretryable"}:
                    event.listen(store.engine, "commit", on_commit)
                if fault == "after_commit":
                    store.command = lost_response
                try:
                    if request["op"] == "command":
                        response = client.post("/api/command", headers={"x-openturn-demo": "local",
                                               "idempotency-key": request["key"]}, json=request["json"])
                    elif request["op"] == "reset":
                        response = client.post("/api/reset", headers={"x-openturn-demo": "local"}, json={"seed": False})
                    elif request["op"] == "expire":
                        response = client.post("/api/expire", headers={"x-openturn-demo": "local"})
                    elif request["op"] == "state":
                        response = client.get("/api/state")
                    else:
                        raise AssertionError("Unknown test operation")
                    pipe.send({"phase": "response", "status": response.status_code,
                               "body": response.json() if response.headers.get("content-type", "").startswith(
                                   "application/json") else response.text,
                               "retry_after": response.headers.get("retry-after"), "sqlstates": sqlstates})
                finally:
                    store.command = original_command
                    store.engine.dialect.do_commit = original_commit
                    event.remove(store.engine, "handle_error", on_error)
                    if fault == "short_lock":
                        event.remove(store.engine, "begin", on_begin)
                    if fault in {"before_commit", "deadlock", "disconnect", "statement_timeout", "serialization", "nonretryable"}:
                        event.remove(store.engine, "commit", on_commit)
    except (EOFError, BrokenPipeError):
        pass
    except BaseException as error:
        pipe.send({"phase": "fatal", "error": f"{type(error).__name__}: {error}"})
        raise
    finally:
        if store:
            store.close()
        pipe.close()


class Worker:
    def __init__(self, url, scope, real):
        self.closed = False
        self.expected_termination = False
        self.pipe, child = CONTEXT.Pipe()
        self.process = CONTEXT.Process(target=api_worker, args=(child, url, scope, real))
        self.process.start()
        child.close()
        try:
            info = self.receive("started")
            self.pid, self.backend_pid = info["pid"], info["backend_pid"]
        except BaseException:
            self.close(check_exit=False)
            raise

    def receive(self, phase="response", timeout=20):
        assert self.pipe.poll(timeout), f"Test worker {self.process.pid} timed out waiting for {phase}"
        result = self.pipe.recv()
        assert result["phase"] == phase, result
        return result

    def prepare(self, request):
        self.pipe.send(request)
        self.backend_pid = self.receive("ready")["backend_pid"]

    def start(self):
        self.pipe.send("go")

    def resume(self):
        self.pipe.send("continue")

    def request(self, request):
        self.prepare(request)
        self.start()
        return self.receive()

    def kill(self):
        self.expected_termination = True
        self.process.terminate()
        self.process.join(5)
        assert not self.process.is_alive(), "Test worker did not terminate"

    def close(self, *, check_exit=True):
        if self.closed:
            return
        try:
            if self.process.is_alive():
                try:
                    self.pipe.send({"op": "stop"})
                except (EOFError, BrokenPipeError):
                    pass
                self.process.join(20)  # As long as it may take to start. A busy machine can pause for seconds.
                if self.process.is_alive():
                    self.kill()
                    if check_exit:
                        raise AssertionError("Test worker hung during shutdown")
            if check_exit and not self.expected_termination:
                assert self.process.exitcode == 0, f"Test worker had an unexpected child exit: {self.process.exitcode}"
        finally:
            self.pipe.close()
            self.closed = True


def begin_race(workers, requests):
    assert len(workers) == len(requests)
    for worker, request in zip(workers, requests, strict=True):
        worker.prepare(request)
    for worker in workers:
        worker.start()


def race(workers, requests):
    begin_race(workers, requests)
    return [worker.receive() for worker in workers]


def wait_for_blocker(store, worker, blocker_pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with store.engine.connect() as connection:
            blockers = connection.execute(text("SELECT pg_blocking_pids(:pid)"),
                                          {"pid": worker.backend_pid}).scalar_one()
        if blocker_pid in blockers:
            return
        time.sleep(0.01)
    raise AssertionError(f"Worker {worker.pid} did not wait on the expected PostgreSQL backend")
