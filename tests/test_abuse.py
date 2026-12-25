"""Issue #7: actual database roles, concurrent quotas and untrusted HTTP inputs."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.domain import uid
from backend.http_boundary import Boundary
from backend.storage import SQLiteStore


@pytest.fixture(autouse=True)
def one_window(window_start):
    """Every test here counts requests up to a limit. Limits count in fixed clock windows, so without a pinned
    clock a test fails whenever a window happens to end part-way through it."""
    return window_start


@pytest.fixture
def local(tmp_path):
    store = SQLiteStore(tmp_path / "boundary.sqlite")
    client = TestClient(create_app(store))
    yield client, store
    client.close()
    store.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "join", "serviceId": True},
        {"type": "join", "serviceId": "check", "tenantId": "foreign"},
        {"type": "join", "serviceId": "check", "source": "admin"},
        {"type": "join", "serviceId": "x" * 101},
        {"type": "lane", "laneId": "bay-1", "staffed": 1},
        {"type": "advance", "minutes": "1"},
        {"type": "advance", "minutes": 1.5},
        {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": True},
        {"type": "book", "serviceId": "check", "laneId": "bay-1", "at": 0, "source": "admin"},
        {"type": "cancel", "ticketId": "not-a-ticket", "ticketVersion": 1},
        {"type": "cancel", "ticketId": "00000000-0000-0000-0000-000000000001", "ticketVersion": False},
        {"type": "join", "serviceId": "check\u0000"},
        {"type": "unsupported"},
    ],
)
def test_strict_commands_reject_before_mutating(local, payload):
    client, store = local
    before = store.get()
    response = client.post(
        "/api/command",
        headers={"x-openturn-demo": "local", "idempotency-key": uid()},
        json={"command": payload, "version": before["version"], "session": before["session"]},
    )
    assert response.status_code == 422
    assert response.json() == {"error": "Invalid request fields."}
    assert store.get() == before
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "headers,body,status",
    [
        ([(b"host", b"testserver"), (b"host", b"evil")], b"", 400),
        ([(b"origin", b"null")], b"{}", 403),
        ([(b"idempotency-key", b"one"), (b"idempotency-key", b"two")], b"{}", 400),
        ([(b"content-length", b"0"), (b"content-length", b"0")], b"", 400),
        ([(b"content-length", b"-1")], b"", 400),
        ([(b"content-length", b"2"), (b"transfer-encoding", b"chunked")], b"{}", 400),
        ([(b"content-length", b"1")], b"{}", 400),
        ([(b"content-encoding", b"gzip")], b"{}", 415),
        ([], b'{"type":"join","type":"cancel"}', 400),
        ([], b'{"value":NaN}', 400),
        ([], b"\xff", 400),
        ([], b'{"secret":"private-fixture",}', 400),
        ([], b'{"nested":' + b"[" * 1500, 400),
        ([], b"x" * 16385, 413),
        ([(b"x-openturn-csrf", b"bad\x00value")], b"{}", 400),
        ([(b"cookie", b"x" * 4097)], b"{}", 431),
    ],
)
def test_raw_asgi_boundary_is_bounded_and_redacted(headers, body, status):
    async def app(scope, receive, send):
        raise AssertionError("Malformed input reached the application")

    result = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        result.append(message)

    base = [(b"host", b"testserver"), (b"x-openturn-demo", b"local"), (b"content-type", b"application/json")]
    # A supplied host is deliberate, including duplicate-host test cases.
    if any(k == b"host" for k, _ in headers):
        base = [v for v in base if v[0] != b"host"]
    scope = {
        "type": "http",
        "method": "POST",
        "scheme": "http",
        "path": "/api/command",
        "raw_path": b"/api/command",
        "query_string": b"",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 1),
        "headers": base + headers,
    }
    asyncio.run(Boundary(app)(scope, receive, send))
    assert result[0]["status"] == status
    values = dict(result[0]["headers"])
    assert values[b"cache-control"] == b"no-store" and values[b"referrer-policy"] == b"no-referrer"
    assert b"private-fixture" not in result[-1]["body"] and b"Traceback" not in result[-1]["body"]


def test_body_deadline_and_unhandled_errors_are_safe(monkeypatch):
    import backend.http_boundary as boundary

    monkeypatch.setattr(boundary, "BODY_SECONDS", 0.01)

    async def app(scope, receive, send):
        raise RuntimeError("private-driver-password")

    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": "/health",
        "query_string": b"",
        "server": ("testserver", 80),
        "headers": [(b"host", b"testserver")],
    }

    async def run(slow):
        result = []

        async def receive():
            if slow:
                await asyncio.sleep(0.1)
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            result.append(message)

        await Boundary(app)(scope, receive, send)
        return result

    for slow, status in [(True, 408), (False, 500)]:
        result = asyncio.run(run(slow))
        assert result[0]["status"] == status
        assert b"private-driver-password" not in result[-1]["body"]


def test_unknown_queries_and_host_ports_are_rejected(local):
    client, _ = local
    for url in ("/api/state?tenant=foreign", "/api/slots?service=check&service=tune", "/api/slots?unknown=yes"):
        assert client.get(url).status_code == 422
    assert client.get("/api/state", headers={"host": "testserver:9000"}).status_code == 403
    assert client.get("/api/state", headers={"host": "[broken"}).status_code == 400
    assert client.get("/api/state?" + "x" * 2049).status_code == 414
    assert client.get("/api/state", headers={"x-forwarded-for": "203.0.113.1"}).status_code == 200


# Optional database tests use the same guarded fixtures as the existing guest suite.
try:
    import psycopg  # noqa: F401
except ImportError:
    psycopg = None
else:
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from test_guests import access as access
    from test_guests import command, guest_headers, joined, own, staff_a
    from test_tenant_isolation import restricted as restricted
    from test_tenant_isolation import tenants as tenants

    from backend.abuse import Budgets, Limited
    from backend.guests import Guests


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_rate_bursts_are_shared_atomic_capped_and_expire(tenants):
    a, _, auth, *_ = tenants
    key = "concurrent:" + uid()

    def attempt(_):
        try:
            Budgets(auth).consume([(key, 5, 60)])
            return True
        except Limited:
            return False

    with ThreadPoolExecutor(12) as pool:
        assert sum(pool.map(attempt, range(30))) == 5
    with a.engine.begin() as c:
        assert c.execute(text("SELECT max(attempts) FROM openturn_auth.throttles")).scalar_one() <= 6
        c.execute(text("UPDATE openturn_auth.throttles SET until_at=clock_timestamp()-interval '1 second'"))
    Budgets(auth).consume([(key, 5, 60)])


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_actor_tenant_peer_budgets_do_not_store_raw_identities(tenants):
    a, b, auth, *_ = tenants
    identity = uid()
    for _ in range(12):
        auth.budgets.scoped("slots", a.scope, identity)
    with pytest.raises(Limited):
        auth.budgets.scoped("slots", b.scope, identity)
    auth.budgets.scoped("slots", b.scope, uid())
    with a.engine.begin() as c:
        keys = c.execute(text("SELECT bucket FROM openturn_auth.throttles")).scalars().all()
        assert all(len(k) == 64 and identity not in k and "127.0.0.1" not in k for k in keys)


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_guest_cap_replay_cancel_and_original_creation_identity(access):
    a, _, auth, _, _, entries, browser = access
    client, other = browser(), browser()
    entry = entries[0]
    ids = [joined(client, entry, key="create-" + str(i)) for i in range(3)]
    denied = command(client, entry, {"type": "join", "serviceId": "check"})
    assert denied.status_code == 409 and "staff" in denied.json()["error"]
    # Replay remains legal even at the hoarding and new-command limits.
    generation = a.get()["session"]
    request_headers = {**guest_headers(client), "idempotency-key": "create-0"}
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn_auth.throttles SET attempts=100000"))
    response = client.post(
        "/guest/" + entry + "/command",
        headers=request_headers,
        json={"generation": generation, "command": {"type": "join", "serviceId": "check"}},
    )
    # Coarse HTTP budgets still apply; expire only those attempt counters to test the receipt path directly.
    assert response.status_code == 429
    token = client.cookies.get(Guests(auth).cookie)
    generation = a.get()["session"]
    assert Guests(auth).command(
        token, auth.csrf(token), entry, {"type": "join", "serviceId": "check"}, generation, "create-0"
    ) == {"ticketId": ids[0]}
    with a.engine.begin() as c:
        c.execute(text("DELETE FROM openturn_auth.throttles"))
    secret = client.post(f"/guest/{entry}/tickets/{ids[0]}/recovery", headers=guest_headers(client), json={}).json()[
        "secret"
    ]
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 200
    assert command(client, entry, {"type": "join", "serviceId": "check"}).status_code == 409
    assert command(client, entry, {"type": "cancel", "ticketId": ids[0], "ticketVersion": 1}).status_code == 200
    assert joined(client, entry) not in ids
    assert len(own(client, entry)["tickets"]) == 4


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_future_booking_cap_and_staff_assisted_group_issue(access):
    _, _, _, _, _, entries, browser = access
    client, entry = browser(), entries[0]
    for _ in range(2):
        offer = client.get(f"/public/{entry}/slots?service=check").json()["slots"][-1]["offer"]
        assert command(client, entry, {"type": "book", "offer": offer}).status_code == 200
    offer = client.get(f"/public/{entry}/slots?service=check").json()["slots"][-1]["offer"]
    assert command(client, entry, {"type": "book", "offer": offer}).status_code == 409
    assert joined(client, entry)
    staff = staff_a(access)
    state = staff.get("/api/state").json()
    response = staff.post(
        "/api/command",
        headers={**guest_headers_for_staff(access), "idempotency-key": uid()},
        json={
            "command": {"type": "join", "serviceId": "check", "source": "desk"},
            "version": state["version"],
            "session": state["session"],
        },
    )
    assert response.status_code == 200


def guest_headers_for_staff(access):
    from test_auth import headers

    return headers(access[2], access[4])


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_simultaneous_guest_creations_cannot_cross_the_active_cap(access):
    a, _, auth, _, _, entries, browser = access
    client, entry = browser(), entries[0]
    token = client.cookies.get(Guests(auth).cookie)
    generation = a.get()["session"]

    def create(_):
        try:
            Guests(auth).command(
                token, auth.csrf(token), entry, {"type": "join", "serviceId": "check"}, generation, uid()
            )
            return True
        except Exception as e:
            from backend.domain import RuleError

            assert isinstance(e, RuleError) and e.status == 409
            return False

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(create, range(5))) == 3


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
@pytest.mark.parametrize("table,ceiling", [("sessions", 10000), ("guest_sessions", 20000), ("throttles", 20000)])
def test_actual_role_cannot_allocate_past_global_storage_ceiling(access, table, ceiling):
    a, _, auth, *_ = access
    role = auth.store.engine.url.username
    # Owner-only bulk fixture, rolled back after the actual API role exercises the trigger.
    with pytest.raises(DBAPIError) as exc, a.engine.begin() as c:
        c.exec_driver_sql("SET LOCAL session_replication_role='replica'")
        if table == "throttles":
            c.execute(
                text("""INSERT INTO openturn_auth.throttles(bucket,attempts,until_at)
                SELECT md5(:prefix||i::text)||md5(i::text||:prefix),1,clock_timestamp()+interval '1 minute'
                FROM generate_series(1,:n) AS g(i)"""),
                {"prefix": uid(), "n": ceiling},
            )
            sql = "INSERT INTO openturn_auth.throttles VALUES (repeat('f',64),1,clock_timestamp()+interval '1 minute')"
        elif table == "guest_sessions":
            c.execute(
                text("""INSERT INTO openturn_auth.guest_sessions(guest_id,digest,expires_at)
                SELECT md5(:prefix||i::text)::uuid,md5(:prefix||i::text)||md5(i::text||:prefix),
                clock_timestamp()+interval '1 hour' FROM generate_series(1,:n) AS g(i)"""),
                {"prefix": uid(), "n": ceiling},
            )
            sql = f"INSERT INTO openturn_auth.guest_sessions(guest_id,digest,expires_at) VALUES ('{uid()}',repeat('f',64),clock_timestamp()+interval '1 hour')"
        else:
            c.execute(
                text("""INSERT INTO openturn_auth.sessions(digest,csrf_digest,expires_at)
                SELECT md5(:prefix||i::text)||md5(i::text||:prefix),repeat('a',64),
                clock_timestamp()+interval '1 minute' FROM generate_series(1,:n) AS g(i)"""),
                {"prefix": uid(), "n": ceiling},
            )
            sql = "INSERT INTO openturn_auth.sessions(digest,csrf_digest,expires_at) VALUES (repeat('f',64),repeat('a',64),clock_timestamp()+interval '1 minute')"
        c.exec_driver_sql("SET LOCAL session_replication_role='origin'")
        c.exec_driver_sql(f"SET LOCAL ROLE {role}")
        c.exec_driver_sql(sql)
    if exc.value.orig.sqlstate != "53000":
        raise exc.value  # As it is, so that a hosted run can report its code.


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_receipt_reserve_and_legacy_omitted_source_replay(access, monkeypatch):
    import backend.abuse as abuse

    a, _, _, _, _, _, _ = access
    staff = staff_a(access)
    state = staff.get("/api/state").json()
    payload = {
        "command": {"type": "join", "serviceId": "check"},
        "version": state["version"],
        "session": state["session"],
    }
    h = {**guest_headers_for_staff(access), "idempotency-key": uid()}
    response = staff.post("/api/command", headers=h, json=payload)
    assert response.status_code == 200
    monkeypatch.setattr(abuse, "GENERAL_RECEIPTS", 1)
    state = staff.get("/api/state").json()
    assert staff.post("/api/command", headers=h, json=payload).json() == response.json()
    assert (
        staff.post(
            "/api/command", headers={**h, "idempotency-key": uid()}, json={**payload, "version": state["version"]}
        ).status_code
        == 503
    )
    ticket = response.json()["ticketId"]
    result = staff.post(
        "/api/command",
        headers={**h, "idempotency-key": uid()},
        json={
            **payload,
            "version": state["version"],
            "command": {"type": "cancel", "ticketId": ticket, "ticketVersion": 1},
        },
    )
    assert result.status_code == 200
    with a.engine.begin() as c:
        assert (
            c.execute(
                text("""SELECT count(*) FROM openturn.command_receipts
            WHERE tenant_id=:tenant_id AND pool='lifecycle'"""),
                a.scope,
            ).scalar_one()
            == 1
        )


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_history_is_paginated_authorized_and_fenced_to_generation(access):
    a, _, _, _, _, entries, browser = access
    guest = browser()
    joined(guest, entries[0])
    staff = staff_a(access)
    state = staff.get("/api/state").json()
    assert state["events"] == [] and len(state["tickets"]) == len(a.get()["tickets"])
    first = staff.get("/api/events?limit=1").json()
    assert len(first["events"]) == 1 and first["nextCursor"]
    second = staff.get("/api/events", params={"limit": 1, "cursor": first["nextCursor"]}).json()
    assert second["events"][0]["id"] != first["events"][0]["id"]
    assert guest.get("/api/events").status_code == 401
    assert staff.get("/api/events?limit=101").status_code == 422
    a.reset(False)
    assert staff.get("/api/events", params={"cursor": first["nextCursor"]}).status_code == 409


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_guest_receipt_reserve_survives_general_exhaustion_and_preserves_replay(access, monkeypatch):
    import backend.abuse as abuse

    _, _, _, _, _, entries, browser = access
    client, entry = browser(), entries[0]
    ticket = joined(client, entry, key="original")
    monkeypatch.setattr(abuse, "GENERAL_RECEIPTS", 0)
    assert command(client, entry, {"type": "join", "serviceId": "check"}, key="original").status_code == 200
    assert command(client, entry, {"type": "join", "serviceId": "check"}).status_code == 503
    assert command(client, entry, {"type": "cancel", "ticketId": ticket, "ticketVersion": 1}).status_code == 200


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_guest_creation_hourly_quota_counts_only_committed_tickets(access):
    a, _, auth, _, _, entries, browser = access
    client, entry = browser(), entries[0]
    token, generation = client.cookies.get(Guests(auth).cookie), a.get()["session"]
    service = Guests(auth)
    for i in range(10):
        ticket = service.command(
            token, auth.csrf(token), entry, {"type": "join", "serviceId": "check"}, generation, "join-" + str(i)
        )["ticketId"]
        service.command(
            token,
            auth.csrf(token),
            entry,
            {"type": "cancel", "ticketId": ticket, "ticketVersion": 1},
            generation,
            "cancel-" + str(i),
        )
    from backend.domain import RuleError

    with pytest.raises(Limited) as error:
        service.command(token, auth.csrf(token), entry, {"type": "join", "serviceId": "check"}, generation, uid())
    assert 1 <= error.value.retry_after <= 3600
    # A lost acknowledgement remains resolvable even with creation/general command quotas exhausted.
    assert service.command(
        token, auth.csrf(token), entry, {"type": "join", "serviceId": "check"}, generation, "join-0"
    )["ticketId"]
    with a.engine.begin() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM openturn_auth.guest_creations WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == 10
        )
    assert issubclass(Limited, RuleError)


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_guest_grant_capacity_preserves_existing_rights_logout_and_revocation(access, monkeypatch):
    a, _, auth, *_ = access
    client, entry = access[-1](), access[-2][0]
    ticket = joined(client, entry)
    import backend.guests as guests

    monkeypatch.setattr(guests, "MAX_GRANTS", 1)
    secret = client.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(client), json={}).json()[
        "secret"
    ]
    other = access[-1]()
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 503
    assert own(client, entry)["tickets"][0]["id"] == ticket
    assert client.post("/guest/logout", headers=guest_headers(client), json={}).status_code == 200
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 200
    with a.engine.begin() as c:
        assert (
            c.execute(
                text("""SELECT count(*) FROM openturn_auth.guest_creations
            WHERE tenant_id=:tenant_id AND ticket_id=:ticket"""),
                {**a.scope, "ticket": ticket},
            ).scalar_one()
            == 1
        )
    # Creator accounting is still retained; logout does not modify the ticket or the owning workspace.
    assert any(t["id"] == ticket for t in a.get()["tickets"])
    assert client.get("/guest/session").status_code == 401
    with pytest.raises(DBAPIError), auth.store.engine.begin() as c:
        c.execute(text("UPDATE openturn_auth.guest_creations SET guest_id=:guest"), {"guest": uid()})


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_independent_processes_share_one_restricted_role_budget(access):
    import os
    import subprocess
    import sys

    _, _, auth, *_ = access
    key = uid()
    code = """
import os
from types import SimpleNamespace
from backend.abuse import Budgets,Limited
from backend.pg_config import local_engine
engine=local_engine(os.environ['OPENTURN_TEST_RATE_URL'])
budget=Budgets(SimpleNamespace(csrf_key=b'fictional-process-key',counter_database=engine.begin))
success=0
for _ in range(5):
    try:
        budget.consume([(os.environ['OPENTURN_TEST_RATE_KEY'],5,60)])
        success+=1
    except Limited:
        pass
print(success)
engine.dispose()
"""
    env = {
        **os.environ,
        "OPENTURN_TEST_RATE_URL": auth.store.engine.url.render_as_string(hide_password=False),
        "OPENTURN_TEST_RATE_KEY": key,
    }

    def run(_):
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, "Disposable budget child failed"
        return int(result.stdout)

    with ThreadPoolExecutor(3) as pool:
        assert sum(pool.map(run, range(3))) == 5


def test_python_entrypoint_explicitly_disables_forwarded_header_trust(monkeypatch):
    import runpy

    import uvicorn

    kwargs = {}
    monkeypatch.setattr(uvicorn, "run", lambda *args, **values: kwargs.update(values))
    runpy.run_module("backend", run_name="__main__")
    assert kwargs["proxy_headers"] is False


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_public_slots_meter_a_verified_guest_but_do_not_trust_arbitrary_cookie_values(access):
    _, _, _, _, _, entries, browser = access
    client, entry = browser(), entries[0]
    for _ in range(12):
        assert client.get(f"/public/{entry}/slots?service=check").status_code == 200
    denied = client.get(f"/public/{entry}/slots?service=check")
    assert denied.status_code == 429 and int(denied.headers["retry-after"]) > 0
    other = browser()
    assert other.get(f"/public/{entry}/slots?service=check").status_code == 200


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_window_rollover_rotates_pseudonyms_without_extending_old_bucket_retention(tenants, monkeypatch):
    from datetime import timedelta

    a, _, auth, *_ = tenants
    with a.engine.begin() as c:
        real = c.execute(text("SELECT clock_timestamp()")).scalar_one()
    now = [real.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=10)]
    monkeypatch.setattr(Budgets, "_now", staticmethod(lambda _c: now[0]))
    key = "window:" + uid()
    for _ in range(5):
        auth.budgets.consume([(key, 5, 3600)])
    with pytest.raises(Limited):
        auth.budgets.consume([(key, 5, 3600)])
    with a.engine.begin() as c:
        old = c.execute(text("SELECT bucket,until_at FROM openturn_auth.throttles")).one()
    now[0] += timedelta(hours=1)
    for _ in range(5):
        auth.budgets.consume([(key, 5, 3600)])
    with a.engine.begin() as c:
        rows = c.execute(text("SELECT bucket,until_at FROM openturn_auth.throttles ORDER BY until_at")).all()
    assert len(rows) == 2 and rows[0] == old
    assert rows[0].bucket != rows[1].bucket
    assert 0 < (rows[1].until_at - now[0]).total_seconds() <= 3600


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_confirmed_capacity_rejection_is_distinct_from_an_uncertain_commit(access, monkeypatch):
    import backend.abuse as abuse

    client, entry = access[-1](), access[-2][0]
    ticket = joined(client, entry)
    monkeypatch.setattr(abuse, "GENERAL_RECEIPTS", 0)
    response = command(client, entry, {"type": "join", "serviceId": "check"})
    assert response.status_code == 503 and response.headers["x-openturn-outcome"] == "rejected"
    assert command(client, entry, {"type": "cancel", "ticketId": ticket, "ticketVersion": 1}).status_code == 200

@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_all_workspace_connections_can_wait_for_budgets_without_pool_starvation(access):
    from threading import Barrier

    from backend.domain import RuleError

    auth = access[2]
    barrier = Barrier(5)
    def attempt(_):
        try:
            with auth.database():
                barrier.wait(timeout=10)
                auth.budgets.consume([("pool-progress:" + uid(), 1, 60)])
            return True
        except RuleError:
            return False
    with ThreadPoolExecutor(5) as pool:
        assert all(pool.map(attempt, range(5))), "Counter consumption starved behind held workspace connections"
    assert auth.store.budget_engine.pool is not auth.store.engine.pool


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
@pytest.mark.parametrize("source", [None, "desk"])
def test_staff_booking_accepts_ui_source_and_preserves_receipt_replay(access, source):
    a, _, _, _, _, _, _ = access
    staff = staff_a(access)
    slot = staff.get("/api/slots?service=check").json()["slots"][-1]
    state = staff.get("/api/state").json()
    value = {"type": "book", "serviceId": "check", "laneId": slot["laneId"], "at": slot["at"]}
    if source is not None:
        value["source"] = source
    payload = {"command": value, "version": state["version"], "session": state["session"]}
    headers = {**guest_headers_for_staff(access), "idempotency-key": uid()}
    response = staff.post("/api/command", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    assert staff.post("/api/command", headers=headers, json=payload).json() == response.json()
    from backend.postgres import fingerprint
    with a.engine.begin() as c:
        assert c.execute(text("""SELECT fingerprint FROM openturn.command_receipts
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND idempotency_key=:key"""),
            {**a.scope, "key": headers["idempotency-key"]}).scalar_one() == fingerprint(value)
    assert len([t for t in a.get()["tickets"] if t["id"] == response.json()["ticketId"]]) == 1


@pytest.mark.skipif(psycopg is None, reason="Optional PostgreSQL dependency")
def test_staff_slots_also_obey_the_shared_read_budget(access):
    a, _, auth, _, _, _, _ = access
    staff = staff_a(access)
    # Fill only the verified workspace read budget; coarse and slot budgets remain available.
    import hashlib
    import hmac
    key = f"read:workspace:{a.scope['tenant_id']}:{a.scope['workspace_id']}"
    with a.engine.begin() as c:
        window = int(auth.budgets._now(c).timestamp()) // 60
        bucket = hmac.new(auth.csrf_key, f"budget:{key}:60:{window}".encode(), hashlib.sha256).hexdigest()
        c.execute(text("""INSERT INTO openturn_auth.throttles VALUES (:key,1200,to_timestamp(:end))
            ON CONFLICT(bucket) DO UPDATE SET attempts=1200,until_at=excluded.until_at"""),
            {"key": bucket, "end": (window + 1) * 60})
    response = staff.get("/api/slots?service=check")
    assert response.status_code == 429
    assert 1 <= int(response.headers["retry-after"]) <= 60
