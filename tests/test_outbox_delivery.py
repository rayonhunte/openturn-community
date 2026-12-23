"""Issue #12 slice 2: signed delivery callbacks, per-business counts, sending caps and operator commands."""

import hashlib
import hmac
import json
from datetime import timedelta

import pytest

pytest.importorskip("psycopg")
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_outbox import ADDRESS, add_contact, call, enable, queued, rows, two_queued, waiting
from test_outbox import ready as ready
from test_outbox import sender as sender
from test_tenant_isolation import context
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import notify_admin
from backend.app import create_app
from backend.providers import DeliveryReport, FakeAdapter, InvalidCallback, SimulatedAdapter, TemporaryFailure

SECRET = "callback-test-secret"


def usage(owner, scope=None):
    with owner.engine.begin() as c:
        found = c.execute(text("""SELECT attempts,sent,delivered,bounced,failed,expired,undeliverable,capped
            FROM openturn.message_usage WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""),
                          scope or owner.scope).mappings().all()
    assert len(found) <= 1
    return dict(found[0]) if found else {}


def reports(owner):
    with owner.engine.begin() as c:
        return c.execute(text("SELECT count(*) FROM openturn.delivery_reports")).scalar_one()


def signed(body):
    raw = json.dumps(body).encode()
    return raw, {"content-type": "application/json",
                 "x-fake-signature": hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()}


@pytest.fixture
def hooks(restricted):
    """The restricted secure runtime with one provider's callbacks configured."""
    store, service, _ = restricted
    adapter = FakeAdapter(secret=SECRET)
    client = TestClient(create_app(store, auth=service, callbacks={"fake": adapter}), base_url=service.config.origin)
    yield client, adapter
    client.close()


@pytest.fixture(autouse=True)
def clean_reports(tenants):
    yield
    with tenants[0].engine.begin() as c:
        c.execute(text("DELETE FROM openturn.delivery_reports"))


def post(client, body, headers=None, provider="fake"):
    raw, good = signed(body)
    return client.post(f"/hooks/{provider}", content=raw, headers=headers if headers is not None else good)


def sent(a, sender, **options):
    """One message sent through the fake provider; returns (worker, adapter, row)."""
    queued(a)
    worker, adapter = sender[0](**options)
    assert worker.run()["sent"] == 1
    return worker, adapter, rows(a)[0]


def test_schema_adds_counts_reports_and_a_default_cap(tenants):
    a = tenants[0]
    with a.engine.begin() as c:
        secured = c.execute(text("""SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
            WHERE n.nspname='openturn' AND t.relname IN ('message_usage','delivery_reports')
            AND t.relrowsecurity AND t.relforcerowsecurity""")).scalar_one()
        cap = c.execute(text("SELECT notification_daily_cap FROM openturn.workspaces "
                             "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), a.scope).scalar_one()
    assert secured == 2 and cap == 500


def test_worker_counts_each_outcome_per_business(ready, sender):
    a, b = ready
    worker, adapter, _ = sent(a, sender)
    assert usage(a) == {"attempts": 1, "sent": 1, "delivered": 0, "bounced": 0, "failed": 0, "expired": 0,
                        "undeliverable": 0, "capped": 0}
    assert usage(b) == {}, "counts are per business"
    second = waiting(a)
    add_contact(a, second["id"], destination="second@example.test")
    call(a)
    adapter.script.append(TemporaryFailure("timeout"))
    assert worker.run()["retry"] == 1
    assert (usage(a)["attempts"], usage(a)["sent"], usage(a)["failed"]) == (2, 1, 0), "a retry is not a final outcome"


def test_valid_callback_is_recorded_then_applied_once_by_the_worker(ready, sender, hooks):
    a, _ = ready
    client, _ = hooks
    worker, _, message = sent(a, sender)
    body = {"reports": [{"id": message["provider_message_id"], "outcome": "delivered"}]}
    response = post(client, body)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert rows(a)[0]["status"] == "sent", "the API records the report; only the worker changes delivery state"
    assert post(client, body).status_code == 200, "a provider may repeat a report"
    assert reports(a) == 2
    assert worker.run()["reports"] == 2
    assert rows(a)[0]["status"] == "delivered" and reports(a) == 0
    assert usage(a)["delivered"] == 1, "a duplicate report is counted once"


def test_delivery_never_overwrites_a_bounce_but_a_later_bounce_replaces_delivery(ready, sender, hooks):
    a, _ = ready
    client, _ = hooks
    worker, _, message = sent(a, sender)
    for outcome in ("bounced", "delivered"):
        assert post(client, {"reports": [{"id": message["provider_message_id"], "outcome": outcome}]}).status_code == 200
        worker.run()
    assert rows(a)[0]["status"] == "bounced"
    assert (usage(a)["bounced"], usage(a)["delivered"]) == (1, 0)
    second = waiting(a)
    add_contact(a, second["id"], destination="second@example.test")
    call(a)
    assert worker.run()["sent"] == 1
    later = next(r for r in rows(a) if r["status"] == "sent")
    for outcome in ("delivered", "bounced"):
        assert post(client, {"reports": [{"id": later["provider_message_id"], "outcome": outcome}]}).status_code == 200
        worker.run()
    assert sorted(r["status"] for r in rows(a)) == ["bounced", "bounced"]


def test_callback_answers_the_same_for_known_and_unknown_messages(ready, sender, hooks):
    a, _ = ready
    client, _ = hooks
    worker, _, message = sent(a, sender)
    known = post(client, {"reports": [{"id": message["provider_message_id"], "outcome": "delivered"}]})
    unknown = post(client, {"reports": [{"id": "fake-does-not-exist", "outcome": "delivered"}]})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (200, {"ok": True})
    assert known.headers.get("content-length") == unknown.headers.get("content-length")
    worker.run()
    assert rows(a)[0]["status"] == "delivered"
    assert reports(a) == 1, "an unmatched report waits briefly in case the send has not been recorded yet"
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn.delivery_reports SET received_at=received_at-interval '2 hours'"))
    worker.run()
    assert reports(a) == 0, "and is dropped once it is clearly not ours"


@pytest.mark.parametrize("case", ["no-signature", "wrong-signature", "tampered-body", "unknown-provider",
                                  "unconfigured-default", "not-json", "bad-outcome", "too-many", "get"])
def test_callback_rejects_anything_unverified_and_records_nothing(ready, hooks, restricted, case):
    a, _ = ready
    client, _ = hooks
    body = {"reports": [{"id": "fake-x", "outcome": "delivered"}]}
    raw, good = signed(body)
    if case == "no-signature":
        response = client.post("/hooks/fake", content=raw, headers={"content-type": "application/json"})
    elif case == "wrong-signature":
        response = client.post("/hooks/fake", content=raw, headers={**good, "x-fake-signature": "0" * 64})
    elif case == "tampered-body":
        response = client.post("/hooks/fake", content=raw.replace(b"delivered", b"bounced  "), headers=good)
    elif case == "unknown-provider":
        response = client.post("/hooks/other", content=raw, headers=good)
    elif case == "unconfigured-default":
        response = restricted[2].post("/hooks/fake", content=raw, headers=good)  # No callbacks configured.
    elif case == "not-json":
        response = client.post("/hooks/fake", content=b"reports=1", headers={**good, "content-type": "text/plain"})
    elif case == "bad-outcome":
        response = post(client, {"reports": [{"id": "fake-x", "outcome": "opened"}]})
    elif case == "too-many":
        response = post(client, {"reports": [{"id": f"fake-{i}", "outcome": "delivered"} for i in range(101)]})
    else:
        response = client.get("/hooks/fake")
    assert response.status_code in {401, 404, 405, 415}, (case, response.status_code)
    assert "fake-x" not in response.text and reports(a) == 0


def test_callback_needs_no_session_origin_or_csrf_but_other_routes_still_do(hooks):
    client, _ = hooks
    raw, good = signed({"reports": []})
    assert client.post("/hooks/fake", content=raw, headers=good).status_code == 200
    assert client.post("/api/command", content=raw, headers=good).status_code == 403


def test_api_role_can_only_add_reports_and_cannot_read_or_change_them_or_the_counts(ready, sender, restricted):
    a, _ = ready
    sent(a, sender)
    store, _, _ = restricted
    with a.engine.begin() as c:
        actor = str(c.execute(text("SELECT actor_id FROM openturn_auth.memberships WHERE tenant_id=:tenant_id LIMIT 1"),
                              a.scope).scalar_one())
        c.execute(text("INSERT INTO openturn.delivery_reports(provider,provider_message_id,outcome) "
                       "VALUES ('fake','fake-x','delivered')"))
    for statement in ("SELECT 1 FROM openturn.delivery_reports", "DELETE FROM openturn.delivery_reports",
                      "UPDATE openturn.delivery_reports SET outcome='bounced'",
                      "UPDATE openturn.message_usage SET sent=0", "DELETE FROM openturn.message_usage",
                      "INSERT INTO openturn.message_usage(tenant_id,workspace_id,day,channel) "
                      "SELECT tenant_id,workspace_id,current_date,'whatsapp' FROM openturn.workspaces LIMIT 1"):
        with pytest.raises(DBAPIError), store.engine.begin() as c:
            context(c, a.scope, actor)
            c.execute(text(statement)).all()
    with store.engine.begin() as c:
        context(c, a.scope, actor)
        assert c.execute(text("SELECT sent FROM openturn.message_usage")).scalars().all() == [1]
    with store.engine.begin() as c:
        context(c, tenants_scope_b(a), actor)
        assert c.execute(text("SELECT count(*) FROM openturn.message_usage")).scalar_one() == 0


def tenants_scope_b(a):
    with a.engine.begin() as c:
        other = c.execute(text("SELECT tenant_id FROM openturn.workspaces WHERE workspace_id=:workspace_id "
                               "AND tenant_id!=:tenant_id LIMIT 1"), a.scope).scalar_one()
    return {"tenant_id": str(other), "workspace_id": a.scope["workspace_id"]}


def test_business_daily_cap_stops_sending_and_is_counted(ready, sender):
    a, _ = ready
    notify_admin.set_delivery(a.engine, a.scope, enabled=True, cap=1)
    two_queued(a)
    worker, adapter = sender[0]()
    counts = worker.run()
    assert (counts["sent"], counts["failed"]) == (1, 1) and adapter.attempts == 1
    statuses = sorted((r["status"], r["failure"]) for r in rows(a))
    assert statuses == [("failed", "capped"), ("sent", None)]
    assert (usage(a)["attempts"], usage(a)["sent"], usage(a)["capped"], usage(a)["failed"]) == (1, 1, 1, 0)
    assert worker.run()["claimed"] == 0, "nothing is queued for tomorrow"


def test_deployment_daily_cap_applies_across_businesses(ready, sender):
    a, b = ready
    enable(b)
    queued(a)
    ticket = waiting(b)
    add_contact(b, ticket["id"])
    assert call(b) == ticket["id"]
    worker, adapter = sender[0](daily_cap=1)
    counts = worker.run()
    assert (counts["sent"], counts["failed"]) == (1, 1) and adapter.attempts == 1
    assert sorted([rows(a)[0]["status"], rows(b)[0]["status"]]) == ["failed", "sent"]


def test_switching_a_business_off_stops_messages_already_queued(ready, sender):
    a, _ = ready
    queued(a)
    notify_admin.set_delivery(a.engine, a.scope, enabled=False)
    worker, adapter = sender[0]()
    assert worker.run()["failed"] == 1 and adapter.attempts == 0
    assert (rows(a)[0]["status"], rows(a)[0]["failure"]) == ("failed", "disabled")


def test_operator_switch_requires_the_owner_and_validates_its_input(ready, restricted):
    a, _ = ready
    notify_admin.set_delivery(a.engine, a.scope, enabled=True, cap=250)
    with a.engine.begin() as c:
        assert c.execute(text("SELECT notifications_enabled,notification_daily_cap FROM openturn.workspaces "
                              "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), a.scope).one() == (True, 250)
    for bad in (-1, 100001, True, "10"):
        with pytest.raises(ValueError):
            notify_admin.set_delivery(a.engine, a.scope, enabled=True, cap=bad)
    with pytest.raises(ValueError, match="No such workspace"):
        notify_admin.set_delivery(a.engine, {**a.scope, "workspace_id": "00000000-0000-4000-8000-000000000000"},
                                  enabled=True)
    with pytest.raises(ValueError, match="owner"):
        notify_admin.set_delivery(restricted[0].engine, a.scope, enabled=True)


def test_operator_can_list_undeliverable_messages_and_retry_one(ready, sender):
    a, _ = ready
    _, message = queued(a)
    now = {"at": message["created_at"]}
    worker, adapter = sender[0](FakeAdapter([TemporaryFailure("timeout")] * 5), clock=lambda: now["at"],
                                jitter=lambda: 1.0)
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn.outbox_messages SET expires_at=created_at+interval '1 day'"))
    for _ in range(5):
        worker.run()
        now["at"] += timedelta(minutes=20)
    listed = worker.undeliverable()
    assert listed == [{"message_id": str(message["message_id"]), "tenant_id": a.scope["tenant_id"],
                       "workspace_id": a.scope["workspace_id"], "channel": "email", "kind": "called",
                       "status": "undeliverable", "failure": "timeout", "attempts": 5}]
    assert ADDRESS not in json.dumps(listed) and message["body"] not in json.dumps(listed)
    assert worker.retry("00000000-0000-4000-8000-000000000000") is False
    assert worker.retry(str(message["message_id"])) is True
    assert worker.run()["sent"] == 1 and rows(a)[0]["status"] == "sent"
    assert worker.retry(str(message["message_id"])) is False, "a sent message is never resent"
    assert worker.status()["by_status"] == {"sent": 1}


def test_an_expired_message_cannot_be_retried(ready, sender):
    a, _ = ready
    _, message = queued(a)
    late = message["expires_at"] + timedelta(seconds=1)
    worker, _ = sender[0](clock=lambda: late)
    worker.run()
    assert rows(a)[0]["status"] == "expired" and worker.retry(str(message["message_id"])) is False


def test_counts_survive_expiry_cleanup_and_carry_no_personal_data(ready, sender):
    a, _ = ready
    _, _, message = sent(a, sender)
    with a.engine.begin() as c:
        c.execute(text("DELETE FROM openturn.outbox_messages"))
        c.execute(text("DELETE FROM openturn.ticket_contacts"))
        columns = c.execute(text("""SELECT column_name FROM information_schema.columns
            WHERE table_schema='openturn' AND table_name='message_usage'""")).scalars().all()
    assert usage(a)["sent"] == 1
    assert set(columns) == {"tenant_id", "workspace_id", "day", "channel", "attempts", "sent", "delivered",
                            "bounced", "failed", "expired", "undeliverable", "capped"}
    assert message["body"] not in json.dumps(usage(a))


def test_adapters_verify_callbacks():
    adapter = FakeAdapter(secret=SECRET)
    raw, headers = signed({"reports": [{"id": "fake-1", "outcome": "delivered"}, {"id": "fake-2", "outcome": "bounced"}]})
    assert adapter.parse_callback(headers, raw) == [DeliveryReport("fake-1", "delivered"), DeliveryReport("fake-2", "bounced")]
    for bad_headers, bad_raw in (({}, raw), ({"x-fake-signature": "bad"}, raw), (headers, raw + b" ")):
        with pytest.raises(InvalidCallback):
            adapter.parse_callback(bad_headers, bad_raw)
    with pytest.raises(InvalidCallback):
        FakeAdapter().parse_callback(headers, raw)  # No secret configured: nothing can be verified.
    with pytest.raises(InvalidCallback):
        SimulatedAdapter().parse_callback(headers, raw)


def test_command_lines_fail_closed_without_configuration_or_with_bad_arguments(monkeypatch, capsys):
    from backend import notify
    monkeypatch.delenv("OPENTURN_NOTIFIER_URL", raising=False)
    monkeypatch.delenv("OPENTURN_OPERATOR_POSTGRES_URL", raising=False)
    assert notify.main(["status"]) == 2
    for bad in (["retry"], ["status", "some-id"], ["delete"]):
        with pytest.raises(SystemExit):
            notify.main(bad)
    monkeypatch.setenv("OPENTURN_NOTIFIER_URL", "postgresql+psycopg://user:hunter2@127.0.0.1:1/openturn_disposable_none")
    assert notify.main(["run"]) == 1
    arguments = ["--tenant", "00000000-0000-4000-8000-000000000000", "--workspace", "00000000-0000-4000-8000-000000000000"]
    assert notify_admin.main(["enable", *arguments]) == 1
    with pytest.raises(SystemExit):
        notify_admin.main(["disable", *arguments, "--cap", "5"])
    assert "hunter2" not in capsys.readouterr().err


def test_business_cap_is_shared_by_all_channels(ready, sender):
    a, _ = ready
    notify_admin.set_delivery(a.engine, a.scope, enabled=True, cap=1)
    ticket = waiting(a)
    add_contact(a, ticket["id"])
    add_contact(a, ticket["id"], channel="whatsapp", destination="+5926000000")
    assert call(a) == ticket["id"]
    assert sorted(r["channel"] for r in rows(a)) == ["email", "whatsapp"]
    worker, adapter = sender[0]()
    worker.adapters["whatsapp"] = adapter
    counts = worker.run()
    assert (counts["sent"], counts["failed"]) == (1, 1) and adapter.attempts == 1, "one cap for the business, not one per channel"
    assert sorted((r["status"], r["failure"]) for r in rows(a)) == [("failed", "capped"), ("sent", None)]
    with a.engine.begin() as c:
        totals = c.execute(text("""SELECT sum(attempts),sum(sent),sum(capped),count(*) FROM openturn.message_usage
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), a.scope).one()
    assert tuple(int(v) for v in totals) == (1, 1, 1, 2), "counts stay per channel"


def test_unmatched_reports_do_not_hold_up_real_ones(ready, sender, hooks):
    a, _ = ready
    client, _ = hooks
    worker, _, message = sent(a, sender)
    with a.engine.begin() as c:  # More fresh, unmatched reports than one batch, all received before the real one.
        c.execute(text("""INSERT INTO openturn.delivery_reports(provider,provider_message_id,outcome,received_at)
            SELECT 'fake','fake-unknown-'||n,'delivered',clock_timestamp()-interval '1 minute'
            FROM generate_series(1,250) n"""))
    assert post(client, {"reports": [{"id": message["provider_message_id"], "outcome": "delivered"}]}).status_code == 200
    assert worker.run()["reports"] == 1
    assert rows(a)[0]["status"] == "delivered"
    assert reports(a) == 250, "unmatched reports wait their hour without blocking the queue"
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn.delivery_reports SET received_at=received_at-interval '2 hours'"))
    assert worker.run()["reports"] == 250 and reports(a) == 0
