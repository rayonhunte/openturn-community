"""Issue #12 slice 1: transactional outbox, restricted sending worker, retries and time limits."""

import logging
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

pytest.importorskip("psycopg")
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import headers
from test_guests import access as access
from test_guests import command as guest_command
from test_guests import joined, staff_a
from test_retention import expire
from test_retention import workers as workers
from test_tenant_isolation import context
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import outbox
from backend.domain import uid
from backend.notify import DELAYS, MAX_ATTEMPTS, Notifier
from backend.pg_config import local_url
from backend.providers import Accepted, FakeAdapter, Message, PermanentFailure, TemporaryFailure

ADDRESS = "customer@example.test"


def rows(owner, table="outbox_messages", scope=None):
    with owner.engine.begin() as c:
        return [dict(r) for r in c.execute(text(
            f"SELECT * FROM openturn.{table} WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"),
            scope or owner.scope).mappings()]


def enable(owner, on=True):
    with owner.engine.begin() as c:
        c.execute(text("UPDATE openturn.workspaces SET notifications_enabled=:on "
                       "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), {**owner.scope, "on": on})


def add_contact(owner, ticket_id, channel="email", destination=ADDRESS):
    with owner.engine.begin() as c:
        c.execute(text("""INSERT INTO openturn.ticket_contacts
            (tenant_id,workspace_id,ticket_id,channel,destination,consent_at,notice_version)
            VALUES (:tenant_id,:workspace_id,:ticket,:channel,:destination,clock_timestamp(),'test-1')"""),
                  {**owner.scope, "ticket": ticket_id, "channel": channel, "destination": destination})


def waiting(store):
    return next(t for t in store.get()["tickets"] if t["status"] == "waiting")


def act(store, body, key=None):
    state = store.get()
    if "ticketId" in body:
        body = {**body, "ticketVersion": next(t["version"] for t in state["tickets"] if t["id"] == body["ticketId"])}
    return store.command(body, key or uid(), state["version"], state["session"])


def call(store, key=None):
    """Call the next eligible walk-in on a free bay; returns the called ticket."""
    state = store.get()
    busy = {t.get("laneId") for t in state["tickets"] if t["status"] in ("called", "serving")}
    lane = next(lane["id"] for lane in state["lanes"] if lane["id"] not in busy)
    result = store.command({"type": "call", "laneId": lane}, key or uid(), state["version"], state["session"])
    return result["ticketId"]


@pytest.fixture
def ready(tenants):
    """Tenant A with real delivery switched on, its fixture bays cleared and one contactable waiting ticket."""
    a, b, *_ = tenants
    for ticket in [t for t in a.get()["tickets"] if t["status"] == "serving"]:
        act(a, {"type": "complete", "ticketId": ticket["id"]})
    enable(a)
    yield a, b


@pytest.fixture
def sender(tenants, postgres_url):
    owner = tenants[0]
    role, password = "openturn_notify_" + uid().replace("-", ""), secrets.token_hex(24)
    with owner.engine.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        c.exec_driver_sql(f"GRANT openturn_notifier TO {role}")
    url = local_url(postgres_url).set(username=role, password=password).render_as_string(hide_password=False)
    made = []

    def build(adapter=None, **options):
        adapter = adapter or FakeAdapter()
        worker = Notifier(url, {"email": adapter}, **options)
        made.append(worker)
        return worker, adapter

    yield build, url
    for worker in made:
        worker.close()
    with owner.engine.begin() as c:
        c.exec_driver_sql(f"DROP ROLE {role}")


def queued(a):
    """One pending 'called' message for a contactable ticket in tenant A."""
    ticket = waiting(a)
    add_contact(a, ticket["id"])
    assert call(a) == ticket["id"]
    (message,) = rows(a)
    return ticket, message


def test_schema_adds_scoped_tables_and_an_unprivileged_notifier_group(tenants):
    a = tenants[0]
    with a.engine.begin() as c:
        secured = c.execute(text("""SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
            WHERE n.nspname='openturn' AND t.relname IN ('ticket_contacts','outbox_messages')
            AND t.relrowsecurity AND t.relforcerowsecurity""")).scalar_one()
        role = c.execute(text("""SELECT rolcanlogin,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb
            FROM pg_roles WHERE rolname='openturn_notifier'""")).one()
        default = c.execute(text("SELECT notifications_enabled FROM openturn.workspaces "
                                 "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), a.scope).scalar_one()
    assert secured == 2 and not any(role) and default is False


def test_command_and_its_message_commit_together_and_a_replay_adds_nothing(ready):
    a, _ = ready
    ticket = waiting(a)
    add_contact(a, ticket["id"])
    assert rows(a) == []
    called = call(a, key="call-once")
    assert called == ticket["id"]
    (message,) = rows(a)
    assert (message["status"], message["kind"], message["channel"], message["attempts"]) == ("pending", "called", "email", 0)
    assert str(message["ticket_id"]) == ticket["id"] and ticket["number"] in message["body"]
    assert message["expires_at"] - message["created_at"] == timedelta(minutes=outbox.SENDS["called"][1])
    assert message["next_attempt_at"] == message["created_at"] and message["provider_message_id"] is None
    # The simulated inbox is unchanged, and the address is stored only on the contact.
    assert {e["delivery"] for e in a.get()["events"]} == {"simulated"}
    assert ADDRESS not in message["body"] and "destination" not in message
    state = a.get()
    assert a.command({"type": "call", "laneId": state["lanes"][0]["id"]}, "call-once", 0, state["session"]) == {"ticketId": called}
    assert len(rows(a)) == 1


def test_a_rejected_command_leaves_no_message(ready):
    a, _ = ready
    ticket = waiting(a)
    add_contact(a, ticket["id"])
    state = a.get()
    with pytest.raises(Exception):
        a.command({"type": "call", "laneId": "no-such-bay"}, uid(), state["version"], state["session"])
    assert rows(a) == []


def test_nothing_is_queued_without_consent_when_switched_off_or_for_silent_events(ready):
    a, _ = ready
    first = waiting(a)
    assert call(a) == first["id"]
    assert rows(a) == [], "no contact was given for this ticket"
    add_contact(a, first["id"])
    act(a, {"type": "start", "ticketId": first["id"]})
    act(a, {"type": "complete", "ticketId": first["id"]})
    assert rows(a) == [], "started and completed are not sent: the customer is at the counter"
    enable(a, False)
    act(a, {"type": "join", "serviceId": "check"})
    second = waiting(a)
    add_contact(a, second["id"])
    call(a)
    assert rows(a) == [], "real delivery is off for the workspace"


def test_withdrawing_a_contact_removes_its_messages_and_address(ready):
    a, _ = ready
    ticket, _ = queued(a)
    with a.engine.begin() as c:
        c.execute(text("DELETE FROM openturn.ticket_contacts WHERE tenant_id=:tenant_id AND ticket_id=:ticket"),
                  {**a.scope, "ticket": ticket["id"]})
    assert rows(a) == [] and rows(a, "ticket_contacts") == []


def test_one_business_never_queues_or_reads_for_another(ready, restricted):
    a, b = ready
    enable(b)
    ticket_a, _ = queued(a)
    assert rows(b) == [], "tenant B shares the workspace id but not the scope"
    store, _, _ = restricted
    actor = None
    with a.engine.begin() as c:
        actor = str(c.execute(text("SELECT actor_id FROM openturn_auth.memberships WHERE tenant_id=:tenant_id LIMIT 1"),
                              a.scope).scalar_one())
    for table in ("outbox_messages", "ticket_contacts"):
        with store.engine.begin() as c:
            context(c, b.scope, actor)
            assert c.execute(text(f"SELECT count(*) FROM openturn.{table} WHERE tenant_id=:tenant_id"),
                             a.scope).scalar_one() == 0
            context(c, a.scope, actor)
            assert c.execute(text(f"SELECT count(*) FROM openturn.{table}")).scalar_one() == 1
        with pytest.raises(DBAPIError), store.engine.begin() as c:
            context(c, b.scope, actor)
            c.execute(text(f"UPDATE openturn.{table} SET tenant_id=:other WHERE tenant_id=:tenant_id RETURNING 1"),
                      {**a.scope, "other": b.scope["tenant_id"]}).one()


def test_guest_action_queues_through_the_restricted_runtime(access):
    a, _, _, _, _, entries, browser = access
    enable(a)
    client = browser()
    ticket = joined(client, entries[0])
    add_contact(a, ticket)
    cancel = {"type": "cancel", "ticketId": ticket, "ticketVersion": 1}
    assert guest_command(client, entries[0], cancel).status_code == 200
    (message,) = rows(a)
    assert (message["kind"], message["status"], str(message["ticket_id"])) == ("cancelled", "pending", ticket)


def test_staff_action_queues_through_the_restricted_runtime(access):
    a, _, auth, *_ = access
    enable(a)
    ticket = waiting(a)
    add_contact(a, ticket["id"])
    staff = staff_a(access)
    state = staff.get("/api/state").json()
    busy = {t.get("laneId") for t in state["tickets"] if t["status"] in ("called", "serving")}
    lane = next(lane["id"] for lane in state["lanes"] if lane["id"] not in busy)
    response = staff.post("/api/command", headers={**headers(auth, staff), "idempotency-key": uid()},
                          json={"command": {"type": "call", "laneId": lane}, "version": state["version"],
                                "session": state["session"]})
    assert response.status_code == 200, response.text
    (message,) = rows(a)
    assert (message["kind"], message["status"]) == ("called", "pending")
    assert str(message["ticket_id"]) == response.json()["ticketId"]
    # Delivery state belongs to the worker: the API role cannot rewrite a message.
    with pytest.raises(DBAPIError), auth.store.engine.begin() as c:
        c.execute(text("UPDATE openturn.outbox_messages SET status='sent'"))


def test_worker_sends_once_and_records_the_provider_id(ready, sender):
    a, _ = ready
    ticket, message = queued(a)
    worker, adapter = sender[0]()
    assert worker.run() == {"claimed": 1, "sent": 1, "retry": 0, "failed": 0, "expired": 0, "undeliverable": 0, "skipped": 0,
                            "reports": 0}
    (sent,) = adapter.sent
    assert sent == Message(str(message["message_id"]), "email", "called", ADDRESS, "Tenant A", message["body"],
                           a.scope["tenant_id"], a.scope["workspace_id"], ticket["id"])
    (after,) = rows(a)
    assert (after["status"], after["attempts"], after["provider"]) == ("sent", 1, "fake")
    assert after["provider_message_id"] == "fake-" + str(message["message_id"]) and after["lease_until"] is None
    assert after["sent_at"] is not None
    assert worker.run()["claimed"] == 0 and len(adapter.sent) == 1


def test_a_finished_run_is_noted_for_the_health_check(ready, sender):
    a, _ = ready

    def noted():
        with a.engine.begin() as c:
            return c.execute(text("SELECT at FROM openturn.job_successes WHERE job='messages'")).scalar_one_or_none()
    before, (worker, _adapter) = noted(), sender[0]()
    worker.run()
    first = noted()
    worker.run()
    assert first is not None and (before is None or before < first) and first < noted()


def test_temporary_failures_back_off_then_give_up(ready, sender):
    a, _ = ready
    _, message = queued(a)
    now = {"at": message["created_at"]}
    adapter = FakeAdapter([TemporaryFailure("timeout")] * MAX_ATTEMPTS)
    worker, _ = sender[0](adapter, clock=lambda: now["at"], jitter=lambda: 1.0)
    # A long time limit so the attempt count, not staleness, ends this message.
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn.outbox_messages SET expires_at=created_at+interval '1 day'"))
    for attempt in range(1, MAX_ATTEMPTS):
        assert worker.run()["retry"] == 1
        (row,) = rows(a)
        assert (row["status"], row["attempts"], row["failure"]) == ("pending", attempt, "timeout")
        assert row["next_attempt_at"] == now["at"] + timedelta(seconds=DELAYS[attempt - 1])
        assert worker.run()["claimed"] == 0, "not due yet"
        now["at"] = row["next_attempt_at"]
    assert worker.run()["undeliverable"] == 1
    (row,) = rows(a)
    assert (row["status"], row["attempts"]) == ("undeliverable", MAX_ATTEMPTS)
    assert worker.run()["claimed"] == 0 and adapter.attempts == MAX_ATTEMPTS and adapter.sent == []


def test_permanent_failure_is_not_retried(ready, sender):
    a, _ = ready
    queued(a)
    worker, adapter = sender[0](FakeAdapter([PermanentFailure("invalid_destination")]))
    assert worker.run()["failed"] == 1
    (row,) = rows(a)
    assert (row["status"], row["attempts"], row["failure"]) == ("failed", 1, "invalid_destination")
    assert worker.run()["claimed"] == 0 and adapter.attempts == 1


def test_stale_messages_expire_without_being_sent(ready, sender):
    a, _ = ready
    _, message = queued(a)
    late = message["expires_at"] + timedelta(seconds=1)
    worker, adapter = sender[0](clock=lambda: late)
    assert worker.run() == {"claimed": 0, "sent": 0, "retry": 0, "failed": 0, "expired": 1, "undeliverable": 0, "skipped": 0,
                            "reports": 0}
    assert rows(a)[0]["status"] == "expired" and adapter.attempts == 0


def test_a_retry_that_would_pass_the_time_limit_expires_instead(ready, sender):
    a, _ = ready
    _, message = queued(a)
    almost = message["expires_at"] - timedelta(seconds=5)
    worker, _ = sender[0](FakeAdapter([TemporaryFailure("timeout")]), clock=lambda: almost, jitter=lambda: 1.0)
    assert worker.run()["expired"] == 1
    assert rows(a)[0]["status"] == "expired"


def test_crash_after_claim_is_recovered_with_the_same_idempotency_key(ready, sender):
    a, _ = ready
    _, message = queued(a)
    now = {"at": message["created_at"]}

    class Crash(FakeAdapter):
        def send(self, outgoing):
            self.attempts += 1
            raise SystemExit("worker died mid-send")

    crashing, _ = sender[0](Crash(), clock=lambda: now["at"], lease_seconds=30)
    with pytest.raises(SystemExit):
        crashing.run()
    (row,) = rows(a)
    assert (row["status"], row["attempts"]) == ("sending", 1) and row["lease_until"] == now["at"] + timedelta(seconds=30)
    healthy, adapter = sender[0](clock=lambda: now["at"], lease_seconds=30)
    assert healthy.run()["claimed"] == 0, "the lease still protects the in-flight send"
    now["at"] += timedelta(seconds=31)
    assert healthy.run()["sent"] == 1
    assert [m.message_id for m in adapter.sent] == [str(message["message_id"])]
    assert rows(a)[0]["attempts"] == 2


def two_queued(a):
    """Two due messages for two tickets, claimed together in one batch; returns them in send order."""
    first, _ = queued(a)
    second = waiting(a)
    add_contact(a, second["id"], destination="second@example.test")
    assert call(a) == second["id"]
    ordered = sorted(rows(a), key=lambda r: r["next_attempt_at"])
    assert [str(r["ticket_id"]) for r in ordered] == [first["id"], second["id"]]
    return ordered


def test_a_contact_withdrawn_after_the_batch_is_claimed_is_not_sent(ready, sender):
    a, _ = ready
    _, later = two_queued(a)

    class WithdrawsNext(FakeAdapter):
        def send(self, outgoing):
            with a.engine.begin() as c:  # The second customer withdraws while the first message is in flight.
                c.execute(text("DELETE FROM openturn.ticket_contacts WHERE tenant_id=:tenant_id AND ticket_id=:t"),
                          {**a.scope, "t": later["ticket_id"]})
            return super().send(outgoing)

    worker, adapter = sender[0](WithdrawsNext())
    counts = worker.run()
    assert (counts["claimed"], counts["sent"], counts["skipped"]) == (2, 1, 1)
    assert [m.destination for m in adapter.sent] == [ADDRESS] and adapter.attempts == 1
    assert len(rows(a)) == 1 and rows(a)[0]["status"] == "sent"


def test_a_message_that_goes_stale_while_the_batch_runs_is_not_sent(ready, sender):
    a, _ = ready
    _, later = two_queued(a)
    now = {"at": later["created_at"]}

    class Slow(FakeAdapter):
        def send(self, outgoing):
            now["at"] = later["expires_at"] + timedelta(seconds=1)  # The first send outlasts the time limit.
            return super().send(outgoing)

    worker, adapter = sender[0](Slow(), clock=lambda: now["at"], lease_seconds=600)
    counts = worker.run()
    assert (counts["sent"], counts["skipped"]) == (1, 1) and adapter.attempts == 1
    assert worker.run()["expired"] == 1 and adapter.attempts == 1
    assert sorted(r["status"] for r in rows(a)) == ["expired", "sent"]


def test_a_message_whose_lease_ran_out_during_the_batch_is_left_for_a_fresh_claim(ready, sender):
    a, _ = ready
    _, later = two_queued(a)
    now = {"at": later["created_at"]}

    class Slow(FakeAdapter):
        def send(self, outgoing):
            if not self.sent:
                now["at"] += timedelta(seconds=31)  # Longer than the lease: another worker may now hold the rest.
            return super().send(outgoing)

    worker, adapter = sender[0](Slow(), clock=lambda: now["at"], lease_seconds=30)
    counts = worker.run()
    assert (counts["sent"], counts["skipped"]) == (1, 1) and adapter.attempts == 1
    assert worker.run()["sent"] == 1
    assert [m.message_id for m in adapter.sent].count(str(later["message_id"])) == 1
    assert {r["status"] for r in rows(a)} == {"sent"}


def test_two_workers_never_send_the_same_message(ready, sender):
    a, _ = ready
    _, first = queued(a)
    for _ in range(3):
        act(a, {"type": "join", "serviceId": "check"})
    with a.engine.begin() as c:  # Several due messages for one contact, without needing more bays.
        for _ in range(7):
            event = c.execute(text("SELECT event_id FROM openturn.events WHERE tenant_id=:tenant_id "
                                   "AND event_id NOT IN (SELECT event_id FROM openturn.outbox_messages) LIMIT 1"),
                              a.scope).scalar_one()
            c.execute(text("""INSERT INTO openturn.outbox_messages (tenant_id,workspace_id,message_id,ticket_id,
                event_id,channel,kind,body,status,next_attempt_at,expires_at,created_at)
                VALUES (:tenant_id,:workspace_id,gen_random_uuid(),:ticket,:event,'email','called','x','pending',
                :at,:until,:at)"""), {**a.scope, "ticket": first["ticket_id"], "event": event,
                                      "at": first["created_at"], "until": first["expires_at"]})
    barrier = Barrier(2)

    class Slow(FakeAdapter):
        def send(self, outgoing):
            return super().send(outgoing)

    built = [sender[0](Slow(), batch=3) for _ in range(2)]

    def drain(pair):
        worker, _ = pair
        barrier.wait(timeout=5)
        return sum(worker.run()["sent"] for _ in range(6))

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(drain, built)) == 8
    ids = [m.message_id for _, adapter in built for m in adapter.sent]
    assert len(ids) == 8 and len(set(ids)) == 8
    assert {r["status"] for r in rows(a)} == {"sent"}


def test_unexpected_adapter_errors_retry_without_leaking_details(ready, sender, caplog):
    a, _ = ready
    queued(a)

    class Broken(FakeAdapter):
        def send(self, outgoing):
            self.attempts += 1
            raise RuntimeError(f"provider said no to {outgoing.destination} with key sk_live_secret")

    worker, _ = sender[0](Broken())
    with caplog.at_level(logging.DEBUG):
        assert worker.run()["retry"] == 1
    (row,) = rows(a)
    assert (row["status"], row["failure"]) == ("pending", "error")
    assert ADDRESS not in caplog.text and "sk_live_secret" not in caplog.text and row["body"] not in caplog.text


def test_missing_adapter_for_a_channel_is_a_configuration_failure(ready, sender):
    a, _ = ready
    ticket = waiting(a)
    add_contact(a, ticket["id"], channel="whatsapp", destination="+5926000000")
    call(a)
    worker, adapter = sender[0]()
    assert worker.run()["failed"] == 1
    assert (rows(a)[0]["status"], rows(a)[0]["failure"]) == ("failed", "unconfigured") and adapter.attempts == 0


def test_notifier_role_reads_only_what_it_sends_and_cannot_change_business_data(ready, sender):
    a, _ = ready
    queued(a)
    worker, _ = sender[0]()
    for statement in ("SELECT 1 FROM openturn.tickets LIMIT 1", "SELECT 1 FROM openturn.events LIMIT 1",
                      "SELECT 1 FROM openturn_auth.actors LIMIT 1",
                      "UPDATE openturn.ticket_contacts SET destination='x@example.test'",
                      "DELETE FROM openturn.outbox_messages", "UPDATE openturn.outbox_messages SET body='changed'",
                      "UPDATE openturn.workspaces SET notifications_enabled=true",
                      "INSERT INTO openturn.outbox_messages SELECT * FROM openturn.outbox_messages"):
        with pytest.raises(DBAPIError), worker.engine.begin() as c:
            c.execute(text(statement))
    with worker.engine.begin() as c:
        assert c.execute(text("SELECT count(*) FROM openturn.outbox_messages")).scalar_one() == 1


def test_worker_refuses_a_privileged_or_wrong_role(tenants, postgres_url, restricted):
    with pytest.raises(ValueError, match="separate unprivileged"):
        Notifier(postgres_url, {"email": FakeAdapter()})
    store, _, _ = restricted
    with pytest.raises(ValueError, match="separate unprivileged"):
        Notifier(store.engine.url.render_as_string(hide_password=False), {"email": FakeAdapter()})


def test_expiry_cleanup_removes_contacts_and_messages(ready, workers):
    a, b = ready
    queued(a)
    enable(b)
    ticket_b = waiting(b)
    add_contact(b, ticket_b["id"])
    business = workers[0]
    expire(a)
    business.run()
    assert rows(a) == [] and rows(a, "ticket_contacts") == []
    assert len(rows(b, "ticket_contacts")) == 1, "the unexpired neighbour keeps its contact"


def test_staff_snapshot_scrub_of_an_expired_workspace_removes_them_too(ready):
    a, _ = ready
    queued(a)
    expire(a)
    assert a.get()["expired"] is True
    assert rows(a) == [] and rows(a, "ticket_contacts") == []


def test_fake_adapter_scripts_outcomes_in_order():
    adapter = FakeAdapter([TemporaryFailure("timeout"), None])
    message = Message("m-1", "email", "called", ADDRESS, "Tenant A", "body")
    with pytest.raises(TemporaryFailure):
        adapter.send(message)
    assert adapter.send(message) == Accepted("fake-m-1")
    assert adapter.attempts == 2 and adapter.sent == [message]
    assert datetime.now(UTC).tzinfo is UTC
