"""PostgreSQL evidence against an explicitly selected disposable local database only."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytest.importorskip("psycopg")

from psycopg.types.range import Range

from backend import domain
from backend.app import create_app
from backend.pg_config import local_engine, local_url
from backend.postgres import PostgresStore, instant

REAL = 1792575000000
RECEIPT_DAMAGE = ["empty_result", "missing_ticket", "extra_result_field", "malformed_fingerprint",
                  "noncanonical_fingerprint", "duplicate_json_keys", "nonobject_command", "unknown_command",
                  "nonobject_result", "empty_command_result", "transition_ticket_mismatch", "service_mismatch",
                  "missing_receipt_field", "extra_receipt_field", "invalid_key", "impossible_version",
                  "nondict_receipts"]


def damaged_receipt_fixture(damage):
    from backend.postgres import fingerprint

    fixture = domain.initial(real=REAL)
    ticket = fixture["tickets"][0]
    body = {"type": "join", "serviceId": ticket["serviceId"]}
    receipt = {"fingerprint": fingerprint(body), "result": {"ticketId": ticket["id"]}}
    fixture.update(version=1, receipts={"retry": receipt})
    if damage == "empty_result":
        receipt["result"] = {}
    elif damage == "missing_ticket":
        receipt["result"]["ticketId"] = domain.uid()
    elif damage == "extra_result_field":
        receipt["result"]["unexpected"] = True
    elif damage == "malformed_fingerprint":
        receipt["fingerprint"] = "not JSON"
    elif damage == "noncanonical_fingerprint":
        receipt["fingerprint"] = json.dumps(body, indent=2)
    elif damage == "duplicate_json_keys":
        receipt["fingerprint"] = '{"serviceId":"check","serviceId":"tune","type":"join"}'
    elif damage == "nonobject_command":
        receipt["fingerprint"] = "[]"
    elif damage == "unknown_command":
        receipt.update(fingerprint=fingerprint({"type": "reset"}), result={})
    elif damage == "nonobject_result":
        receipt["result"] = []
    elif damage == "empty_command_result":
        receipt["fingerprint"] = fingerprint({"type": "advance", "minutes": 1})
    elif damage == "transition_ticket_mismatch":
        receipt["fingerprint"] = fingerprint({"type": "cancel", "ticketId": fixture["tickets"][1]["id"], "ticketVersion": 1})
    elif damage == "service_mismatch":
        receipt["fingerprint"] = fingerprint({"type": "join", "serviceId": "check"})
    elif damage == "missing_receipt_field":
        del receipt["fingerprint"]
    elif damage == "extra_receipt_field":
        receipt["extra"] = "cannot discard"
    elif damage == "invalid_key":
        fixture["receipts"] = {"": receipt}
    elif damage == "impossible_version":
        fixture["version"] = 0
    elif damage == "nondict_receipts":
        fixture["receipts"] = None
    else:
        raise AssertionError("Unknown test case")
    return fixture


@pytest.mark.parametrize("damage", RECEIPT_DAMAGE)
def test_invalid_receipts_are_rejected_before_opening_a_database(damage):
    class NoDatabase:
        def begin(self):
            raise AssertionError("Malformed receipts must fail before opening a transaction")
    target = object.__new__(PostgresStore)
    target.engine = NoDatabase()
    with pytest.raises(ValueError):
        target.import_fixture(damaged_receipt_fixture(damage))


@pytest.mark.parametrize("damage", RECEIPT_DAMAGE)
def test_invalid_receipt_import_leaves_no_tenant_or_workspace(postgres_url, damage):
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    try:
        with pytest.raises(ValueError):
            target.import_fixture(damaged_receipt_fixture(damage))
        with target.engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM openturn.tenants WHERE tenant_id=:tenant_id"),
                                      target.scope).scalar_one() == 0
            assert connection.execute(text("SELECT count(*) FROM openturn.workspaces WHERE tenant_id=:tenant_id"),
                                      target.scope).scalar_one() == 0
    finally:
        target.close()


@pytest.fixture
def pg(postgres_url):
    store = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    store.import_fixture(domain.initial(real=REAL, seed=False))
    yield store
    with store.atomic() as (connection, _workspace, _real):
        store._purge(connection, configuration=True)
        connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                                "AND workspace_id=:workspace_id"), store.scope)
        connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), store.scope)
    store.close()


def send(store, command, *, key=None, snapshot=None):
    state = snapshot or store.get()
    return store.command(command, key or domain.uid(), state["version"], state["session"])


def booked(store, at=None):
    at = at or store.get()["clockAt"] + 30 * domain.MINUTE
    return send(store, {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": at})["ticketId"]


@contextmanager
def raw_writer(store):
    """Supported direct SQL writer, preserving DB errors for constraint assertions."""
    with store.engine.begin() as connection:
        connection.execute(text("SELECT workspace_id FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                                "AND workspace_id=:workspace_id FOR UPDATE"), store.scope)
        yield connection


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://u:p@db.example.com:5432/openturn_disposable_test",
    "postgresql+psycopg://u:p@127.0.0.1:54322/postgres",
    "postgresql+psycopg://u:p@127.0.0.1/openturn_disposable_test",
    "postgresql+psycopg://u:p@127.0.0.1:55432/openturn_disposable_test?host=db.example.com",
    "sqlite:///data/openturn.sqlite",
])
def test_rejects_implicit_or_remote_targets(url):
    with pytest.raises(ValueError):
        local_url(url)


def test_normalized_schema_and_explicit_migrations(pg):
    with pg.engine.connect() as connection:
        columns = connection.execute(text("SELECT column_name FROM information_schema.columns "
                                          "WHERE table_schema='openturn' AND table_name='workspaces'")).scalars().all()
        assert "data" not in columns
        assert connection.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() == "0020"
        assert connection.execute(text("SELECT extname FROM pg_extension WHERE extname='btree_gist'")).scalar_one()
    with pytest.raises(ValueError, match="populated"):
        pg.import_fixture(domain.initial(real=REAL))


def test_seed_projection_missing_optional_times_and_reopen(pg, postgres_url):
    fixture = pg.reset(True)
    assert "calledAt" not in fixture["tickets"][0]
    assert all(e["at"] == fixture["clockAt"] for e in fixture["events"])
    pg.close()
    reopened = PostgresStore(postgres_url, **pg.scope, clock_source=lambda: REAL)
    try:
        assert reopened.get() == fixture
    finally:
        reopened.close()


def test_sqlite_fictional_snapshot_import_preserves_receipts_and_cutoff(postgres_url, tmp_path, monkeypatch):
    from backend import storage
    monkeypatch.setattr(storage, "timestamp", lambda: REAL)
    source = storage.SQLiteStore(tmp_path / "fictional-import.sqlite")
    before = source.reset(False)
    command = {"type": "join", "serviceId": "check"}
    result = source.command(command, "from-sqlite", before["version"], before["session"])
    fixture = source.get()
    source.close()
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL + 1234)
    try:
        assert target.import_fixture(fixture) == fixture
        assert target.command(command, "from-sqlite", before["version"], before["session"]) == result
        assert target.get() == fixture
        with target.atomic() as (connection, _, _):
            assert target._rows(connection, "command_receipts")[0]["recorded_at"] == instant(REAL + 1234)
        assert target.get()["expiresAt"] == before["expiresAt"]
    finally:
        with target.atomic() as (connection, _, _):
            target._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id"), target.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), target.scope)
        target.close()


@pytest.fixture
def historical_receipts(tmp_path, monkeypatch):
    from backend import storage

    monkeypatch.setattr(storage, "timestamp", lambda: REAL)
    source = storage.SQLiteStore(tmp_path / "all-receipts.sqlite")
    source.reset(False)
    successes = []
    def issue(body):
        state = source.get()
        key = f"receipt-{len(successes)}"
        result = source.command(body, key, state["version"], state["session"])
        successes.append((body, key, state["version"], result))
        return result
    def transition(ticket_id, kind):
        ticket = next(t for t in source.get()["tickets"] if t["id"] == ticket_id)
        return issue({"type": kind, "ticketId": ticket_id, "ticketVersion": ticket["version"]})
    try:
        first = issue({"type": "join", "serviceId": "check"})["ticketId"]
        issue({"type": "call", "laneId": "bay-1"})
        transition(first, "start")
        transition(first, "complete")
        second = issue({"type": "join", "serviceId": "check"})["ticketId"]
        transition(second, "cancel")
        at = source.get()["clockAt"] + 30 * domain.MINUTE
        appointment = issue({"type": "book", "serviceId": "check", "laneId": "bay-1", "at": at})["ticketId"]
        issue({"type": "advance", "minutes": 15})
        transition(appointment, "checkin")
        issue({"type": "advance", "minutes": 15})
        issue({"type": "call", "laneId": "bay-1"})
        transition(appointment, "cancel")
        at = source.get()["clockAt"] + 15 * domain.MINUTE
        missed = issue({"type": "book", "serviceId": "check", "laneId": "bay-2", "at": at})["ticketId"]
        issue({"type": "advance", "minutes": 25})
        transition(missed, "noshow")
        issue({"type": "lane", "laneId": "bay-2", "staffed": False})
        issue({"type": "settings", "serviceId": "check", "name": "Renamed check", "duration": 15, "open": 8, "close": 18})
        fixture = source.get()
    finally:
        source.close()
    assert {body["type"] for body, *_ in successes} == {
        "join", "book", "call", "cancel", "checkin", "start", "complete", "noshow", "lane", "settings", "advance"}
    return fixture, successes


def test_historical_receipts_validate_without_reexecuting_commands(historical_receipts):
    from backend.postgres import validate_receipts

    fixture, _ = historical_receipts
    before = json.dumps(fixture, sort_keys=True)
    validate_receipts(fixture)
    assert json.dumps(fixture, sort_keys=True) == before


def test_all_command_receipts_import_and_replay_after_later_transitions(postgres_url, historical_receipts):
    fixture, successes = historical_receipts
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    try:
        assert target.import_fixture(fixture) == fixture
        for body, key, version, result in successes:
            assert target.command(body, key, version, fixture["session"]) == result
        assert target.get() == fixture  # No duplicated events, tickets or workspace-version increments.
    finally:
        with target.atomic() as (connection, _, _):
            target._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id"), target.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), target.scope)
        target.close()


def test_old_fixture_import_does_not_renew_expiry(postgres_url):
    fixture = domain.initial(real=REAL)
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: fixture["expiresAt"])
    try:
        assert target.import_fixture(fixture) == fixture
        expired = target.get()
        assert expired["expiresAt"] == fixture["expiresAt"]
        assert expired["expired"] and expired["tickets"] == [] and expired["events"] == []
    finally:
        with target.atomic() as (connection, _, _):
            target._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id"), target.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), target.scope)
        target.close()


def test_late_converted_fixture_retains_schedule_without_invented_bay(pg, postgres_url):
    fixture = domain.initial(real=REAL, seed=False)
    at = fixture["clockAt"] + 30 * domain.MINUTE
    ticket = domain.execute(fixture, {"type": "book", "serviceId": "check", "laneId": "bay-2", "at": at}, REAL)
    domain.execute(fixture, {"type": "advance", "minutes": 41}, REAL)
    domain.execute(fixture, {"type": "checkin", "ticketId": ticket["ticketId"], "ticketVersion": 1}, REAL)
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    try:
        assert target.import_fixture(fixture) == fixture
        with target.atomic() as (connection, _, _):
            reservation = target._rows(connection, "reservations")[0]
            assert reservation["resource_id"] is None and not reservation["holds_capacity"]
        assert "scheduledAt" in target.get()["tickets"][0] and "laneId" not in target.get()["tickets"][0]
    finally:
        with target.atomic() as (connection, _, _):
            target._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id"), target.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), target.scope)
        target.close()


@pytest.mark.parametrize("damage", ["duplicate_number", "unknown_field", "bad_event", "counter", "expired_contents"])
def test_invalid_import_is_atomic(pg, postgres_url, damage):
    fixture = domain.initial(real=REAL)
    if damage == "duplicate_number":
        fixture["tickets"][1]["number"] = fixture["tickets"][0]["number"]
    elif damage == "unknown_field":
        fixture["tickets"][0]["unexpected"] = "cannot silently discard"
    elif damage == "bad_event":
        fixture["events"][0]["ticket"] = "OT-999"
    elif damage == "counter":
        fixture["sequence"] = 1
    else:
        fixture["expired"] = True
    target = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    try:
        with pytest.raises(ValueError):
            target.import_fixture(fixture)
        with target.engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM openturn.tenants WHERE tenant_id=:tenant_id"),
                                      target.scope).scalar_one() == 0
    finally:
        target.close()


def test_overlap_constraint_and_adjacent_reservations(pg):
    at = pg.get()["clockAt"] + 30 * domain.MINUTE
    booked(pg, at)
    booked(pg, at + 15 * domain.MINUTE)
    with raw_writer(pg) as connection:
        rows = pg._rows(connection, "reservations", "ORDER BY lower(planned_interval)")
        connection.execute(text("UPDATE openturn.reservations SET planned_interval=:interval "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND reservation_id=:id"),
                           {**pg.scope, "id": rows[1]["reservation_id"],
                            "interval": Range(instant(at + 10 * domain.MINUTE), instant(at + 20 * domain.MINUTE))})
    with pytest.raises(IntegrityError) as caught, raw_writer(pg) as connection:
        connection.execute(text("UPDATE openturn.reservations SET planned_interval=:interval "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND reservation_id=:id"),
                           {**pg.scope, "id": rows[1]["reservation_id"],
                            "interval": Range(instant(at + 5 * domain.MINUTE), instant(at + 15 * domain.MINUTE))})
    assert caught.value.orig.diag.constraint_name == "reservations_no_overlap"


@pytest.mark.parametrize("shape", ["empty", "unbounded", "closed_upper", "open_lower", "wrong_length", "submillisecond"])
def test_invalid_ranges_rejected(pg, shape):
    booked(pg)
    with pg.atomic() as (connection, _, _):
        row = pg._rows(connection, "reservations")[0]
    start, end = row["planned_interval"].lower, row["planned_interval"].upper
    ranges = {"empty": Range(empty=True), "unbounded": Range(None, end),
              "closed_upper": Range(start, end, bounds="[]"), "open_lower": Range(start, end, bounds="()"),
              "wrong_length": Range(start, end + timedelta(minutes=1)),
              "submillisecond": Range(start + timedelta(microseconds=1), end + timedelta(microseconds=1))}
    with pytest.raises(IntegrityError), raw_writer(pg) as connection:
        connection.execute(text("UPDATE openturn.reservations SET planned_interval=:interval "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"),
                           {**pg.scope, "interval": ranges[shape]})


def test_occupancy_unique_and_deferred_consistency(pg):
    first = send(pg, {"type": "join", "serviceId": "check"})["ticketId"]
    second = send(pg, {"type": "join", "serviceId": "check"})["ticketId"]
    send(pg, {"type": "call", "laneId": "bay-1"})
    with pytest.raises(IntegrityError) as caught, raw_writer(pg) as connection:
        connection.execute(text("INSERT INTO openturn.active_sessions "
                                "(tenant_id,workspace_id,active_session_id,ticket_id,resource_id) "
                                "VALUES (:tenant_id,:workspace_id,:id,:ticket,'bay-1')"),
                           {**pg.scope, "id": domain.uid(), "ticket": second})
    assert caught.value.orig.diag.constraint_name == "active_sessions_one_open_per_resource"
    with pytest.raises(IntegrityError), raw_writer(pg) as connection:
        connection.execute(text("UPDATE openturn.tickets SET status='called', lane_id='bay-2', called_at=:at "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND ticket_id=:ticket"),
                           {**pg.scope, "ticket": second, "at": instant(REAL)})
    with pytest.raises(IntegrityError) as caught, raw_writer(pg) as connection:
        connection.execute(text("UPDATE openturn.tickets SET completed_at=:at "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND ticket_id=:ticket"),
                           {**pg.scope, "ticket": second, "at": instant(REAL)})
    assert caught.value.orig.diag.constraint_name == "tickets_completed_at_only_when_completed"
    state = pg.get()
    assert next(t for t in state["tickets"] if t["id"] == first)["status"] == "called"
    assert next(t for t in state["tickets"] if t["id"] == second)["status"] == "waiting"


def test_scoped_foreign_key_and_independent_capacity(pg, postgres_url):
    other = PostgresStore(postgres_url, domain.uid(), domain.uid(), clock_source=lambda: REAL)
    try:
        other.import_fixture(domain.initial(real=REAL, seed=False))
        booked(pg)
        booked(other)  # Same time and local bay identifier in another tenant.
        with raw_writer(other) as connection:
            connection.execute(text("INSERT INTO openturn.resources "
                                    "(tenant_id,workspace_id,resource_id,name,staffed,display_order) "
                                    "VALUES (:tenant_id,:workspace_id,'other-only','Other bay',true,2)"), other.scope)
        with pytest.raises(IntegrityError), raw_writer(pg) as connection:
            connection.execute(text("UPDATE openturn.tickets SET lane_id='other-only' "
                                    "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), pg.scope)
    finally:
        with other.atomic() as (connection, _, _):
            other._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id"), other.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), other.scope)
        other.close()


def test_clock_propagates_through_seed_command_and_api(pg, monkeypatch):
    def forbidden_clock():
        raise AssertionError("Accidental application-clock fallback")
    monkeypatch.setattr(domain, "timestamp", forbidden_clock)
    seeded = pg.reset(True)
    assert all(event["at"] == seeded["clockAt"] for event in seeded["events"])
    pg.reset(False)
    send(pg, {"type": "join", "serviceId": "check"})
    with TestClient(create_app(pg)) as client:
        state = client.get("/api/state").json()
        assert state["now"] == state["tickets"][0]["createdAt"] == state["events"][0]["at"]
        assert state["forecasts"] == domain.forecast(pg.get(), REAL)
        assert client.get("/api/slots").json()["slots"] == domain.slots(pg.get(), "check", REAL)


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_expiry_admission_boundary_and_retry_fence(pg, offset):
    state = pg.get()
    pg.clock_source = lambda: state["expiresAt"] + offset
    if offset < 0:
        send(pg, {"type": "join", "serviceId": "check"}, key="boundary", snapshot=state)
        pg.clock_source = lambda: state["expiresAt"]
    with pytest.raises(domain.RuleError) as caught:
        send(pg, {"type": "join", "serviceId": "check"}, key="boundary", snapshot=state)
    assert caught.value.status == 410
    assert pg.get()["expired"] and pg.get()["receipts"] == {}


def test_admitted_command_can_commit_after_cutoff_and_failed_retry_resamples(pg, monkeypatch):
    state = pg.get()
    now = [state["expiresAt"] - 1]
    pg.clock_source = lambda: now[0]
    original = pg._write
    def delayed_write(connection, value, real, **kwargs):
        original(connection, value, real, **kwargs)
        now[0] = state["expiresAt"] + 1
    monkeypatch.setattr(pg, "_write", delayed_write)
    result = send(pg, {"type": "join", "serviceId": "check"}, key="admitted", snapshot=state)
    with pg.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM openturn.command_receipts WHERE tenant_id=:tenant_id"),
                                  pg.scope).scalar_one() == 1
    assert result["ticketId"]
    assert pg.get()["expired"]
    monkeypatch.setattr(pg, "_write", original)
    pg.clock_source = lambda: REAL
    state = pg.reset(False)
    def broken_write(connection, value, real, **kwargs):
        original(connection, value, real, **kwargs)
        raise domain.RuleError("Injected failure")
    monkeypatch.setattr(pg, "_write", broken_write)
    with pytest.raises(domain.RuleError, match="Injected"):
        send(pg, {"type": "join", "serviceId": "check"}, key="aborted", snapshot=state)
    assert pg.get() == state
    pg.clock_source = lambda: state["expiresAt"]
    with pytest.raises(domain.RuleError) as caught:
        send(pg, {"type": "join", "serviceId": "check"}, key="aborted", snapshot=state)
    assert caught.value.status == 410


def wait_for_workspace_lock(store):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with store.engine.connect() as connection:
            waiting = connection.execute(text("SELECT count(*) FROM pg_stat_activity "
                                              "WHERE datname=current_database() AND wait_event_type='Lock' "
                                              "AND query LIKE '%openturn.workspaces%FOR UPDATE%'")).scalar_one()
        if waiting:
            return
        time.sleep(0.01)
    raise AssertionError("Expected a concurrent writer to wait on the workspace lock")


def test_queued_command_samples_after_lock_wait(pg):
    state = pg.get()
    now = [REAL]
    pg.clock_source = lambda: now[0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with raw_writer(pg):
            future = pool.submit(send, pg, {"type": "join", "serviceId": "check"}, snapshot=state)
            wait_for_workspace_lock(pg)
            now[0] = state["expiresAt"]
        with pytest.raises(domain.RuleError) as caught:
            future.result(timeout=10)
        assert caught.value.status == 410


def test_direct_maintenance_and_store_share_lock(pg):
    state = pg.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with raw_writer(pg) as connection:
            connection.execute(text("UPDATE openturn.resources SET staffed=false "
                                    "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), pg.scope)
            connection.execute(text("UPDATE openturn.workspaces SET version=version+1 "
                                    "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), pg.scope)
            future = pool.submit(booked, pg)
            wait_for_workspace_lock(pg)
        with pytest.raises(domain.RuleError, match="no longer available"):
            future.result(timeout=10)
    assert pg.get()["version"] == state["version"] + 1 and not pg.get()["tickets"]


def test_import_and_cleanup_writers_coordinate_with_commands(pg):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with raw_writer(pg):
            future = pool.submit(pg.import_fixture, domain.initial(real=REAL, seed=False))
            wait_for_workspace_lock(pg)
        with pytest.raises(ValueError, match="populated"):
            future.result(timeout=10)
        state = pg.get()
        with pg.atomic() as (connection, _workspace, _real):
            pg._purge(connection)
            connection.execute(text("UPDATE openturn.workspaces SET expired=true,version=version+1 "
                                    "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), pg.scope)
            future = pool.submit(send, pg, {"type": "join", "serviceId": "check"}, snapshot=state)
            wait_for_workspace_lock(pg)
        with pytest.raises(domain.RuleError) as caught:
            future.result(timeout=10)
        assert caught.value.status == 410


def test_short_service_grid_and_opening_boundaries(pg):
    send(pg, {"type": "settings", "serviceId": "check", "name": "Quick check", "duration": 5, "open": 8, "close": 18})
    at = pg.get()["clockAt"] + 30 * domain.MINUTE
    booked(pg, at)
    booked(pg, at + 15 * domain.MINUTE)
    with pg.atomic() as (connection, _, _):
        assert all(row["reserved_duration_minutes"] == 10 for row in pg._rows(connection, "reservations"))
    midnight = at // (24 * 60 * domain.MINUTE) * 24 * 60 * domain.MINUTE
    booked(pg, midnight + (17 * 60 + 45) * domain.MINUTE)
    with pytest.raises(domain.RuleError):
        booked(pg, midnight + 18 * 60 * domain.MINUTE)


def test_two_fresh_api_processes_preserve_state_and_receipts(pg, postgres_url):
    pg.clock_source = None
    pg.reset(False)
    script = """
import json, os
from fastapi.testclient import TestClient
from backend.app import create_app
from backend.postgres import PostgresStore
store = PostgresStore.from_environment()
with TestClient(create_app(store)) as client:
    state = client.get('/api/state').json()
    response = client.post('/api/command', headers={'x-openturn-demo':'local','idempotency-key':'restart'},
        json={'command':{'type':'join','serviceId':'check'},'version':state['version'],'session':state['session']})
    assert response.status_code == 200, response.text
    print(json.dumps({'result':response.json(),'state':store.get()}))
store.close()
"""
    env = {**os.environ, "OPENTURN_POSTGRES_URL": postgres_url,
           "OPENTURN_TENANT_ID": pg.scope["tenant_id"], "OPENTURN_WORKSPACE_ID": pg.scope["workspace_id"]}
    first = subprocess.run([sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True)
    second = subprocess.run([sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True)
    assert json.loads(first.stdout) == json.loads(second.stdout)
    assert len(json.loads(second.stdout)["state"]["tickets"]) == 1


@pytest.mark.server_roles
def test_migrations_upgrade_downgrade_and_bad_revision(postgres_url, tmp_path):
    import shutil

    from alembic import command
    from alembic.config import Config
    name = "openturn_disposable_migrations_" + domain.uid().replace("-", "")
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {name}")
    engine = local_engine(url)
    try:
        config = Config("alembic.ini")
        config.attributes["url"] = url
        with pytest.raises(ValueError, match="schema unavailable"):
            PostgresStore(url, domain.uid(), domain.uid())
        copied = tmp_path / "migrations"
        shutil.copytree("migrations", copied)
        revision = copied / "versions" / "0003_receipts_events.py"
        revision.write_text(revision.read_text().replace("op.execute(SQL)", 'op.execute(SQL + "\\nSELECT 1/0;")'))
        config.set_main_option("script_location", str(copied))
        from sqlalchemy.exc import DBAPIError
        with pytest.raises(DBAPIError):
            command.upgrade(config, "head")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT to_regnamespace('openturn')")).scalar_one() is None
        config.set_main_option("script_location", "migrations")
        command.upgrade(config, "head")
        command.downgrade(config, "base")  # Empty, test-owned disposable database only.
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("UPDATE openturn.alembic_version SET version_num='wrong'"))
        with pytest.raises(ValueError, match="revision mismatch"):
            PostgresStore(url, domain.uid(), domain.uid())
    finally:
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


def test_runtime_role_needs_no_schema_ownership_or_ddl(pg, postgres_url):
    from sqlalchemy.exc import DBAPIError
    role = "openturn_runtime_" + domain.uid().replace("-", "")
    actor = domain.uid()
    runtime = None
    with pg.engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD 'openturn-runtime-test'")
        connection.exec_driver_sql(f"GRANT openturn_api TO {role}")
        connection.execute(text("INSERT INTO openturn_auth.actors(actor_id,issuer,subject) VALUES (:id,'test',:id)"),
                           {'id': actor})
        connection.execute(text("""INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
            VALUES (:actor,:tenant_id,:workspace_id,'staff')"""), {**pg.scope, 'actor': actor})
    try:
        url = local_url(postgres_url).set(username=role, password="openturn-runtime-test").render_as_string(hide_password=False)
        runtime = PostgresStore(url, **pg.scope, clock_source=lambda: REAL)
        with runtime.engine.begin() as connection, runtime.authorized(connection, actor):
            result = send(runtime, {"type": "join", "serviceId": "check"})
            assert result["ticketId"]
            send(runtime, {"type": "call", "laneId": "bay-1"})
            runtime.reset(False)
        for sql in ("CREATE TABLE openturn.forbidden_runtime_ddl (id integer)",
                    "TRUNCATE openturn.tickets", "UPDATE openturn.alembic_version SET version_num='bad'"):
            with pytest.raises(DBAPIError), runtime.engine.begin() as connection:
                connection.exec_driver_sql(sql)
    finally:
        if runtime:
            runtime.close()
        with pg.engine.begin() as connection:
            connection.execute(text('DELETE FROM openturn_auth.memberships WHERE actor_id=:actor'), {'actor': actor})
            connection.execute(text('DELETE FROM openturn_auth.actors WHERE actor_id=:actor'), {'actor': actor})
            connection.exec_driver_sql(f"DROP ROLE {role}")


def assert_retryable_command_response(client, state, key):
    response = client.post("/api/command", headers={"x-openturn-demo": "local", "idempotency-key": key},
                           json={"command": {"type": "join", "serviceId": "check"},
                                 "version": state["version"], "session": state["session"]})
    assert response.status_code == 503, response.text
    assert response.headers.get("x-openturn-outcome") != "rejected"
    assert response.headers["retry-after"] == "1"
    return response


def test_pool_exhaustion_returns_503_without_mutation(pg, monkeypatch):
    before = pg.get()
    monkeypatch.setattr(pg.engine.pool, "_timeout", 0.05)
    held = [pg.engine.connect() for _ in range(pg.engine.pool.size())]
    try:
        with TestClient(create_app(pg), raise_server_exceptions=False) as client:
            assert_retryable_command_response(client, before, "pool-retry")
    finally:
        for connection in held:
            connection.close()
    assert pg.get() == before
    assert send(pg, {"type": "join", "serviceId": "check"}, key="pool-retry", snapshot=before)["ticketId"]


def test_new_connection_failure_returns_503_without_driver_details(pg):
    from psycopg import OperationalError
    from sqlalchemy import event

    before = pg.get()
    def unavailable(*_args):
        raise OperationalError("internal unavailable connection detail")
    pg.engine.dispose()
    event.listen(pg.engine, "do_connect", unavailable)
    try:
        with TestClient(create_app(pg), raise_server_exceptions=False) as client:
            response = assert_retryable_command_response(client, before, "connect-retry")
            assert "internal unavailable" not in response.text
    finally:
        event.remove(pg.engine, "do_connect", unavailable)
    assert pg.get() == before
    assert send(pg, {"type": "join", "serviceId": "check"}, key="connect-retry", snapshot=before)["ticketId"]


def test_connection_lost_after_writes_returns_503_and_rolls_back(pg, monkeypatch):
    before = pg.get()
    original = pg._write
    def disconnected(connection, state, real, **kwargs):
        original(connection, state, real, **kwargs)
        pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        with pg.engine.connect() as killer:
            assert killer.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}).scalar_one()
        connection.exec_driver_sql("SELECT 1")
    monkeypatch.setattr(pg, "_write", disconnected)
    with TestClient(create_app(pg), raise_server_exceptions=False) as client:
        assert_retryable_command_response(client, before, "disconnect-retry")
    monkeypatch.setattr(pg, "_write", original)
    assert pg.get() == before
    assert send(pg, {"type": "join", "serviceId": "check"}, key="disconnect-retry", snapshot=before)["ticketId"]


def test_engine_uses_read_committed_even_when_connection_default_differs(postgres_url, monkeypatch):
    from sqlalchemy import create_engine

    from backend import pg_config

    def nondefault_server(*args, **kwargs):
        kwargs["connect_args"]["options"] += " -c default_transaction_isolation=repeatable\\ read"
        return create_engine(*args, **kwargs)
    monkeypatch.setattr(pg_config, "create_engine", nondefault_server)
    engine = pg_config.local_engine(postgres_url)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SHOW default_transaction_isolation")).scalar_one() == "repeatable read"
            assert connection.execute(text("SHOW transaction_isolation")).scalar_one() == "read committed"
    finally:
        engine.dispose()
