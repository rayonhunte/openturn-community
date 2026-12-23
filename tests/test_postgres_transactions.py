"""Repeatable transaction/failure proof on an explicitly selected disposable PostgreSQL."""
import pytest
from sqlalchemy import text

pytest.importorskip("psycopg")

from pg_workers import CONTEXT, Worker, begin_race, race, wait_for_blocker

from backend import domain
from backend.postgres import PostgresStore

REAL = 1792575000000


@pytest.fixture
def workspace_factory(postgres_url):
    stores = []
    def create():
        store = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
        stores.append(store)
        store.import_fixture(domain.initial(real=REAL, seed=False))
        return store
    yield create
    for store in stores:
        try:
            with store.atomic() as (connection, _, _):
                store._purge(connection, configuration=True)
                connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                                        "AND workspace_id=:workspace_id"), store.scope)
                connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), store.scope)
        finally:
            store.close()


@pytest.fixture
def pg(workspace_factory):
    return workspace_factory()


@pytest.fixture
def worker_factory(postgres_url, workspace_factory):
    actors = []
    real = CONTEXT.Value("q", REAL)
    def create(store):
        worker = Worker(postgres_url, store.scope, real)
        actors.append(worker)
        return worker
    create.real = real
    yield create
    errors = []
    for worker in actors:
        try:
            worker.close()
        except Exception as error:
            errors.append(error)
    if errors:
        raise ExceptionGroup("Failed to close test workers", errors)


@pytest.fixture
def pair(pg, worker_factory):
    workers = [worker_factory(pg), worker_factory(pg)]
    assert workers[0].pid != workers[1].pid
    assert workers[0].backend_pid != workers[1].backend_pid
    return workers


def command(state, body, key=None, **options):
    return {"op": "command", "key": key or domain.uid(), "json": {
        "command": body, "version": state["version"], "session": state["session"]}, **options}


def issue(store, body, key=None):
    state = store.get()
    return store.command(body, key or domain.uid(), state["version"], state["session"])


def transition(store, ticket_id, kind):
    ticket = next(t for t in store.get()["tickets"] if t["id"] == ticket_id)
    return {"type": kind, "ticketId": ticket_id, "ticketVersion": ticket["version"]}


def rows(store, table):
    with store.engine.connect() as connection:
        return store._rows(connection, table)


def assert_capacity(store, open_sessions=0, holds=0):
    sessions = [r for r in rows(store, "active_sessions") if r["released_at"] is None]
    assert len(sessions) == open_sessions
    assert len({r["ticket_id"] for r in sessions}) == len({r["resource_id"] for r in sessions}) == open_sessions
    assert sum(r["holds_capacity"] for r in rows(store, "reservations")) == holds


@pytest.mark.parametrize("repeat", range(3))
def test_separate_workers_cannot_double_book(pg, pair, repeat):
    before = pg.get()
    body = {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": before["clockAt"] + 30 * domain.MINUTE}
    results = race(pair, [command(before, body), command(before, body)])
    assert sorted(r["status"] for r in results) == [200, 409]
    after = pg.get()
    assert len(after["tickets"]) == len(after["receipts"]) == 1
    assert len(after["events"]) == 2 and after["version"] == before["version"] + 1
    assert pair[1].request(command(after, body))["status"] == 409  # Capacity conflict, even with a fresh version.
    assert pg.get() == after
    assert_capacity(pg, holds=1)


@pytest.mark.parametrize("lane", ["bay-1", "bay-2"])
@pytest.mark.parametrize("ticket_count", [1, 2])
def test_separate_workers_dispatch_each_ticket_and_resource_once(pg, pair, lane, ticket_count):
    ids = [issue(pg, {"type": "join", "serviceId": "check"})["ticketId"] for _ in range(ticket_count)]
    before = pg.get()  # Equal createdAt values exercise the ticket-number tie break.
    requests = [command(before, {"type": "call", "laneId": target}) for target in ["bay-1", lane]]
    results = race(pair, requests)
    assert sorted(r["status"] for r in results) == [200, 409]
    assert next(r for r in results if r["status"] == 200)["body"]["ticketId"] == ids[0]
    loser = next(i for i, r in enumerate(results) if r["status"] == 409)
    refreshed = command(pg.get(), requests[loser]["json"]["command"], requests[loser]["key"])
    result = pair[loser].request(refreshed)
    more = lane == "bay-2" and ticket_count == 2
    assert result["status"] == (200 if more else 409)
    if more:
        assert result["body"]["ticketId"] == ids[1]
    assert_capacity(pg, open_sessions=2 if more else 1)
    assert len([e for e in pg.get()["events"] if e["type"] == "called"]) == (2 if more else 1)


@pytest.mark.parametrize("repeat", range(3))
def test_separate_workers_duplicate_retries_commit_one_success(pg, pair, repeat):
    before = pg.get()
    request = command(before, {"type": "join", "serviceId": "check"}, "same-key")
    results = race(pair, [request, request])
    assert [r["status"] for r in results] == [200, 200]
    assert results[0]["body"] == results[1]["body"]
    after = pg.get()
    assert len(after["tickets"]) == len(after["events"]) == len(after["receipts"]) == after["version"] == 1
    wrong = command(before, {"type": "join", "serviceId": "tune"}, "same-key")
    conflict = pair[1].request(wrong)
    assert conflict["status"] == 409 and "different command" in conflict["body"]["error"]
    assert pg.get() == after


def test_concurrent_changed_payload_key_reuse_is_rejected(pg, pair):
    before = pg.get()
    requests = [command(before, {"type": "join", "serviceId": service}, "collision") for service in ["check", "tune"]]
    results = race(pair, requests)
    assert sorted(r["status"] for r in results) == [200, 409]
    assert "different command" in next(r for r in results if r["status"] == 409)["body"]["error"]
    assert len(pg.get()["tickets"]) == len(pg.get()["receipts"]) == 1


def test_committed_success_survives_worker_loss_before_response(pg, pair, worker_factory):
    before = pg.get()
    request = command(before, {"type": "book", "serviceId": "check", "laneId": "bay-1",
                               "at": before["clockAt"] + 30 * domain.MINUTE}, "lost-response")
    pair[0].prepare({**request, "fault": "after_commit"})
    pair[0].start()
    original = pair[0].receive("committed")["result"]
    pair[0].kill()  # Commit succeeded, but the API process never returned its response.
    issue(pg, {"type": "join", "serviceId": "check"})  # Later writes must not prevent receipt replay.
    committed = pg.get()
    fresh = worker_factory(pg)
    replay = fresh.request(request)
    assert replay["status"] == 200 and replay["body"] == original
    assert pg.get() == committed
    assert_capacity(pg, holds=1)
    assert fresh.request(command(before, {"type": "join", "serviceId": "check"}, "lost-response"))["status"] == 409


@pytest.mark.parametrize("operation", ["book", "call", "complete"])
def test_worker_loss_before_commit_rolls_back_and_unblocks_retry(pg, pair, operation):
    if operation == "book":
        body = {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": pg.get()["clockAt"] + 30 * domain.MINUTE}
    else:
        ticket_id = issue(pg, {"type": "join", "serviceId": "check"})["ticketId"]
        body = {"type": "call", "laneId": "bay-1"}
        if operation == "complete":
            issue(pg, body)
            issue(pg, transition(pg, ticket_id, "start"))
            body = transition(pg, ticket_id, "complete")
    before = pg.get()
    request = command(before, body, "retry-after-crash")
    pair[0].prepare({**request, "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    pair[1].prepare(request)
    pair[1].start()
    wait_for_blocker(pg, pair[1], pair[0].backend_pid)
    pair[0].kill()
    result = pair[1].receive()
    assert result["status"] == 200
    after = pg.get()
    assert after["version"] == before["version"] + 1
    assert len(after["receipts"]) == len(before["receipts"]) + 1
    assert len(after["events"]) == len(before["events"]) + (2 if operation == "book" else 1)
    assert_capacity(pg, open_sessions=int(operation == "call"), holds=int(operation == "book"))


@pytest.mark.parametrize("fault", ["statement_timeout", "serialization"])
def test_database_abort_rolls_back_all_writes_and_same_key_retries(pg, pair, fault):
    before = pg.get()
    request = command(before, {"type": "book", "serviceId": "check", "laneId": "bay-1",
                               "at": before["clockAt"] + 30 * domain.MINUTE}, "abort")
    result = pair[0].request({**request, "fault": fault})
    assert result["status"] == 503 and result["retry_after"] == "1"
    assert result["sqlstates"] == [{"statement_timeout": "57014", "serialization": "40001"}[fault]]
    assert pg.get() == before
    assert_capacity(pg)
    retry = pair[1].request(request)
    assert retry["status"] == 200
    assert pg.get()["version"] == before["version"] + 1
    assert_capacity(pg, holds=1)


def test_real_lock_timeout_is_actionable_and_does_not_leave_a_receipt(pg, pair):
    before = pg.get()
    request = command(before, {"type": "join", "serviceId": "check"}, "lock-retry")
    pair[0].prepare({**command(before, {"type": "join", "serviceId": "tune"}), "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    result = pair[1].request({**request, "fault": "short_lock"})
    assert result["status"] == 503 and result["retry_after"] == "1"
    assert result["sqlstates"] == ["55P03"]
    assert rows(pg, "command_receipts") == []  # Uncommitted winner and aborted waiter are both invisible.
    pair[0].kill()
    assert pg.get() == before
    assert pair[1].request(request)["status"] == 200
    assert len(pg.get()["tickets"]) == len(pg.get()["receipts"]) == 1


def test_real_deadlock_rolls_back_victim_and_retries_whole_command(pg, workspace_factory, worker_factory):
    other = workspace_factory()
    actors = [worker_factory(pg), worker_factory(other)]
    stores = [pg, other]
    requests = [command(store.get(), {"type": "join", "serviceId": "check"}, "deadlock-retry") for store in stores]
    begin_race(actors, [{**request, "fault": "deadlock", "other_scope": stores[1-i].scope}
                        for i, request in enumerate(requests)])
    for actor in actors:
        actor.receive("written")
    for actor in actors:
        actor.resume()
    results = [actor.receive() for actor in actors]
    assert sorted(r["status"] for r in results) == [200, 503]
    loser = next(i for i, r in enumerate(results) if r["status"] == 503)
    assert stores[loser].get()["tickets"] == [] and stores[loser].get()["receipts"] == {}
    assert results[loser]["retry_after"] == "1"
    assert results[loser]["sqlstates"] == ["40P01"]  # The actual request was a deadlock victim, not another 503.
    assert actors[loser].request(requests[loser])["status"] == 200
    assert all(len(store.get()["tickets"]) == len(store.get()["events"]) == store.get()["version"] == 1 for store in stores)


def test_connection_termination_rolls_back_and_reconnects_for_retry(pg, pair):
    before = pg.get()
    request = command(before, {"type": "join", "serviceId": "check"}, "disconnect-retry")
    pair[0].prepare({**request, "fault": "disconnect"})
    pair[0].start()
    pair[0].receive("written")
    with pg.engine.connect() as connection:
        assert connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pair[0].backend_pid}).scalar_one()
    pair[0].resume()
    result = pair[0].receive()
    assert result["status"] == 503 and result["retry_after"] == "1"
    assert pg.get() == before
    assert pair[0].request(request)["status"] == 200
    assert len(pg.get()["tickets"]) == len(pg.get()["receipts"]) == 1


def test_late_checkin_and_no_show_race_releases_capacity_once(pg, pair):
    appointment = issue(pg, {"type": "book", "serviceId": "check", "laneId": "bay-1",
                             "at": pg.get()["clockAt"] + 30 * domain.MINUTE})["ticketId"]
    issue(pg, {"type": "advance", "minutes": 41})
    before = pg.get()
    requests = [command(before, transition(pg, appointment, kind)) for kind in ["checkin", "noshow"]]
    results = race(pair, requests)
    assert sorted(r["status"] for r in results) == [200, 409]
    after = pg.get()
    assert after["version"] == before["version"] + 1
    assert len(after["receipts"]) == len(before["receipts"]) + 1
    won_checkin = results[0]["status"] == 200
    events = [e["type"] for e in after["events"][len(before["events"]):]]
    assert events == (["late", "arrived"] if won_checkin else ["no-show"])
    loser = 1 if won_checkin else 0
    refreshed = command(after, transition(pg, appointment, "noshow" if won_checkin else "checkin"))
    assert pair[loser].request(refreshed)["status"] == 409
    assert pg.get() == after
    assert_capacity(pg)


def test_cancel_and_competing_booking_release_then_reuse_slot(pg, pair):
    body = {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": pg.get()["clockAt"] + 30 * domain.MINUTE}
    appointment = issue(pg, body)["ticketId"]
    before = pg.get()
    requests = [command(before, transition(pg, appointment, "cancel")), command(before, body)]
    results = race(pair, requests)
    assert [r["status"] for r in results] == [200, 409]
    assert pair[1].request(command(pg.get(), body, requests[1]["key"]))["status"] == 200
    assert len(pg.get()["tickets"]) == 2 and pg.get()["version"] == before["version"] + 2
    assert_capacity(pg, holds=1)


def test_completion_and_dispatch_race_retains_overrun_until_release(pg, pair):
    first = issue(pg, {"type": "join", "serviceId": "check"})["ticketId"]
    issue(pg, {"type": "call", "laneId": "bay-1"})
    issue(pg, transition(pg, first, "start"))
    second = issue(pg, {"type": "join", "serviceId": "check"})["ticketId"]
    issue(pg, {"type": "advance", "minutes": 15})
    before = pg.get()
    assert_capacity(pg, open_sessions=1)
    requests = [command(before, transition(pg, first, "complete")), command(before, {"type": "call", "laneId": "bay-1"})]
    results = race(pair, requests)
    assert [r["status"] for r in results] == [200, 409]
    called = pair[1].request(command(pg.get(), requests[1]["json"]["command"], requests[1]["key"]))
    assert called["status"] == 200 and called["body"]["ticketId"] == second
    sessions = rows(pg, "active_sessions")
    assert len(sessions) == 2 and sum(r["release_reason"] == "completed" for r in sessions) == 1
    assert_capacity(pg, open_sessions=1)


def test_oldest_eligible_fits_reservation_and_due_arrival_has_priority(pg, pair):
    oldest = issue(pg, {"type": "join", "serviceId": "fit"})["ticketId"]
    fitting = issue(pg, {"type": "join", "serviceId": "check"})["ticketId"]
    appointment = issue(pg, {"type": "book", "serviceId": "check", "laneId": "bay-1",
                             "at": pg.get()["clockAt"] + 15 * domain.MINUTE})["ticketId"]
    result = pair[0].request(command(pg.get(), {"type": "call", "laneId": "bay-1"}))
    assert result["status"] == 200 and result["body"]["ticketId"] == fitting
    assert pair[1].request(command(pg.get(), {"type": "lane", "laneId": "bay-1", "staffed": False}))["status"] == 409
    issue(pg, transition(pg, fitting, "cancel"))
    issue(pg, transition(pg, appointment, "checkin"))
    issue(pg, {"type": "advance", "minutes": 15})
    requests = [command(pg.get(), {"type": "call", "laneId": lane}) for lane in ["bay-1", "bay-2"]]
    results = race(pair, requests)
    for i, result in enumerate(results):
        if result["status"] == 409:
            result = pair[i].request(command(pg.get(), requests[i]["json"]["command"], requests[i]["key"]))
        assert result["status"] == 200 and result["body"]["ticketId"] == [appointment, oldest][i]
    assert_capacity(pg, open_sessions=2)


@pytest.mark.parametrize("operation,status", [("reset", 409), ("expire", 410)])
def test_reset_and_expiry_fence_queued_commands_and_old_receipts(pg, pair, operation, status):
    first = pg.get()
    old = command(first, {"type": "join", "serviceId": "check"}, "old-receipt")
    assert pair[1].request(old)["status"] == 200
    before = pg.get()
    pair[0].prepare({"op": operation, "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    pair[1].prepare(command(before, {"type": "join", "serviceId": "check"}, "queued"))
    pair[1].start()
    wait_for_blocker(pg, pair[1], pair[0].backend_pid)
    pair[0].resume()
    assert pair[0].receive()["status"] == 200
    refused = pair[1].receive()
    assert refused["status"] == status and "demo" not in refused["body"]["error"].lower()
    assert "reset" in refused["body"]["error"]
    assert pair[1].request(old)["status"] == status
    after = pg.get()
    assert after["tickets"] == after["events"] == [] and after["receipts"] == {}
    assert after["expired"] == (operation == "expire")
    assert_capacity(pg)


def test_worker_queued_across_cutoff_samples_time_after_workspace_lock(pg, pair, worker_factory):
    before = pg.get()
    worker_factory.real.value = before["expiresAt"] - 1
    request = command(before, {"type": "join", "serviceId": "check"}, "cutoff")
    with pg.atomic() as (connection, _, _):
        blocker = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        pair[0].prepare(request)
        pair[0].start()
        wait_for_blocker(pg, pair[0], blocker)
        worker_factory.real.value = before["expiresAt"]
    assert pair[0].receive()["status"] == 410
    assert pg.get() == before  # Rejected command wrote no ticket/event/receipt/version.
    assert_capacity(pg)


def test_a_blocked_workspace_does_not_block_an_independent_workspace(pg, pair, workspace_factory, worker_factory):
    other = workspace_factory()
    independent = worker_factory(other)
    before = pg.get()
    with pg.atomic() as (connection, _, _):
        blocker = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        pair[0].prepare(command(before, {"type": "join", "serviceId": "check"}))
        pair[0].start()
        wait_for_blocker(pg, pair[0], blocker)
        assert independent.request(command(other.get(), {"type": "join", "serviceId": "check"}))["status"] == 200
        assert not pair[0].pipe.poll(0), "Blocked worker must not have returned success"
    assert pair[0].receive()["status"] == 200
    assert len(pg.get()["tickets"]) == len(other.get()["tickets"]) == 1


def test_admitted_worker_can_commit_after_cutoff_but_receipt_retry_is_expired(pg, pair, worker_factory):
    before = pg.get()
    worker_factory.real.value = before["expiresAt"] - 1
    request = command(before, {"type": "join", "serviceId": "check"}, "admitted-before-cutoff")
    pair[0].prepare({**request, "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    worker_factory.real.value = before["expiresAt"]
    pair[0].resume()
    assert pair[0].receive()["status"] == 200  # The operation was admitted before real expiry.
    assert len(rows(pg, "tickets")) == len(rows(pg, "events")) == len(rows(pg, "command_receipts")) == 1
    assert pair[1].request(request)["status"] == 410  # A new attempt is admitted after expiry, even with a receipt.
    pg.clock_source = lambda: before["expiresAt"]
    expired = pg.get()
    assert expired["expired"] and expired["tickets"] == expired["events"] == [] and expired["receipts"] == {}


@pytest.mark.parametrize("operation,status", [("reset", 409), ("expire", 410)])
def test_reset_or_expiry_waits_for_admitted_command_then_removes_its_receipt(pg, pair, operation, status):
    before = pg.get()
    request = command(before, {"type": "join", "serviceId": "check"}, "before-fence")
    pair[0].prepare({**request, "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    pair[1].prepare({"op": operation})
    pair[1].start()
    wait_for_blocker(pg, pair[1], pair[0].backend_pid)
    pair[0].resume()
    assert pair[0].receive()["status"] == pair[1].receive()["status"] == 200
    assert pair[0].request(request)["status"] == status
    after = pg.get()
    assert after["tickets"] == after["events"] == [] and after["receipts"] == {}
    if operation == "reset":
        assert after["session"] != before["session"]
    else:
        assert after["expired"]
    assert_capacity(pg)


def test_unclassified_database_errors_remain_failures_and_roll_back(pg, pair):
    before = pg.get()
    request = command(before, {"type": "join", "serviceId": "check"}, "programming-error")
    result = pair[0].request({**request, "fault": "nonretryable"})
    assert result["status"] == 500 and result["retry_after"] is None
    assert "division by zero" not in result["body"]
    assert pg.get() == before
    assert pair[1].request(request)["status"] == 200


def test_harness_tracks_reconnected_backend_before_observing_locks(pg, pair):
    actor = pair[0]
    original = actor.backend_pid
    with pg.engine.connect() as connection:
        assert connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": original}).scalar_one()
    request = command(pg.get(), {"type": "join", "serviceId": "check"}, "after-reconnect")
    actor.prepare(request)
    assert actor.backend_pid != original  # The next request must not observe a dead backend's locks.
    with pg.atomic() as (connection, _, _):
        blocker = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        actor.start()
        wait_for_blocker(pg, actor, blocker)
    assert actor.receive()["status"] == 200


def test_harness_rejects_an_unexpected_child_exit(pg, worker_factory):
    actor = worker_factory(pg)
    actor.process.kill()  # Not the harness's deliberate crash operation.
    actor.process.join(5)
    assert not actor.process.is_alive()
    with pytest.raises(AssertionError, match="unexpected.*exit"):
        actor.close()


@pytest.mark.parametrize("operation", ["join", "book"])
def test_lost_database_commit_ack_returns_503_then_replays_durable_success(pg, pair, operation):
    before = pg.get()
    body = {"type": operation, "serviceId": "check"}
    if operation == "book":
        body.update(laneId="bay-1", at=before["clockAt"] + 30 * domain.MINUTE)
    request = command(before, body, "lost-db-ack")
    failed = pair[0].request({**request, "fault": "lost_commit_ack"})
    assert failed["status"] == 503 and failed["retry_after"] == "1"
    committed = pg.get()
    assert committed["version"] == before["version"] + 1
    assert len(committed["tickets"]) == len(committed["receipts"]) == 1
    assert len(committed["events"]) == (2 if operation == "book" else 1)
    original = committed["receipts"][request["key"]]["result"]
    replay = pair[1].request(request)
    assert replay["status"] == 200 and replay["body"] == original
    assert pair[0].request(request)["body"] == original  # The affected process reconnects too.
    assert pg.get() == committed
    assert_capacity(pg, holds=int(operation == "book"))


def test_expiry_capable_read_fences_a_queued_command(pg, pair, worker_factory):
    before = pg.get()
    worker_factory.real.value = before["expiresAt"]
    pair[0].prepare({"op": "state", "fault": "before_commit"})
    pair[0].start()
    pair[0].receive("written")
    pair[1].prepare(command(before, {"type": "join", "serviceId": "check"}, "after-expiring-read"))
    pair[1].start()
    wait_for_blocker(pg, pair[1], pair[0].backend_pid)
    pair[0].resume()
    expired = pair[0].receive()
    assert expired["status"] == 200 and expired["body"]["expired"]
    assert pair[1].receive()["status"] == 410
    after = pg.get()
    assert after["expired"] and after["tickets"] == after["events"] == [] and after["receipts"] == {}
