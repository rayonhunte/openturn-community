"""Phase 2: the real worker, notifier role and callback route driving Resend against a stubbed transport."""

import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

pytest.importorskip("psycopg")
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_outbox import ADDRESS, queued, rows
from test_outbox import ready as ready
from test_outbox import sender as sender
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend.app import create_app
from backend.resend import ResendAdapter

ID = "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794"
STOP_KEY, ORIGIN = b"s" * 32, "https://queue.example.test"


def test_the_worker_sends_through_resend_retries_a_rate_limit_and_records_the_provider_id(ready, sender):
    a, _ = ready
    _, message = queued(a)
    requests, answers = [], [httpx.Response(429, json={"name": "rate_limit_exceeded"}),
                             httpx.Response(200, json={"id": ID})]

    def handler(request):
        requests.append(request)
        return answers.pop(0)

    adapter = ResendAdapter("re_" + "k" * 30, "updates@openturn.example.test", stop_key=STOP_KEY, origin=ORIGIN,
                            allowlist=frozenset({ADDRESS}), transport=httpx.MockTransport(handler))
    worker, _ = sender[0](adapter)
    assert worker.run()["retry"] == 1
    (row,) = rows(a)
    assert (row["status"], row["failure"], row["provider_message_id"]) == ("pending", "rate_limited", None)
    with a.engine.begin() as c:
        c.exec_driver_sql("UPDATE openturn.outbox_messages SET next_attempt_at=clock_timestamp()")
    assert worker.run()["sent"] == 1
    (row,) = rows(a)
    assert (row["status"], row["provider"], row["provider_message_id"]) == ("sent", "resend", ID)
    # Both attempts carried the same key and the same bytes.
    assert {r.headers["idempotency-key"] for r in requests} == {str(message["message_id"])}
    assert requests[0].content == requests[1].content
    sent = json.loads(requests[0].content)
    assert sent["to"] == [ADDRESS] and sent["from"].startswith("Tenant A via OpenTurn <")


def test_test_mode_fails_an_unlisted_customer_without_a_provider_call(ready, sender):
    a, _ = ready
    queued(a)

    def handler(request):
        raise AssertionError("must not be contacted")

    adapter = ResendAdapter("re_" + "k" * 30, "updates@openturn.example.test", stop_key=STOP_KEY, origin=ORIGIN,
                            allowlist=frozenset({"delivered@resend.dev"}), transport=httpx.MockTransport(handler))
    worker, _ = sender[0](adapter)
    assert worker.run()["failed"] == 1
    (row,) = rows(a)
    assert (row["status"], row["failure"]) == ("failed", "not_allowlisted")
    # Found in the owner's manual check on 2026-11-15: a refusal used to be charged against the caps.
    today = worker.status()["today"]
    assert (today["attempts"], today["failed"]) == (0, 1), "a test-mode refusal is not a provider call"


SECRET = "whsec_" + base64.b64encode(b"s" * 24).decode()


def report(kind, email_id, *, secret=SECRET, at=None):
    raw = json.dumps({"type": kind, "created_at": "2026-11-15T10:00:00.000Z",
                      "data": {"email_id": email_id, "to": [ADDRESS], "subject": "x"}}).encode()
    at = int(time.time()) if at is None else at
    value = base64.b64encode(hmac.new(base64.b64decode(secret[6:]), f"msg_1.{at}.".encode() + raw,
                                      hashlib.sha256).digest()).decode()
    return raw, {"svix-id": "msg_1", "svix-timestamp": str(at), "svix-signature": "v1," + value,
                 "content-type": "application/json"}


def stored(owner):
    with owner.engine.begin() as c:
        return c.execute(text("SELECT count(*) FROM openturn.delivery_reports")).scalar_one()


def test_a_signed_resend_report_reaches_the_message_through_the_real_route_and_worker(
        ready, sender, restricted, monkeypatch):
    a, _ = ready
    queued(a)
    adapter = ResendAdapter("re_" + "k" * 30, "updates@openturn.example.test", stop_key=STOP_KEY, origin=ORIGIN, allowlist=frozenset({ADDRESS}),
                            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"id": ID})))
    worker, _ = sender[0](adapter)
    assert worker.run()["sent"] == 1
    store, service, plain = restricted
    raw, headers = report("email.delivered", ID)
    assert plain.post("/hooks/resend", content=raw, headers=headers).status_code == 404  # No secret configured.
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", SECRET)
    with TestClient(create_app(store, auth=service), base_url=service.config.origin) as client:
        try:
            # Refused: wrong secret, stale timestamp, and a request from another site's page.
            bad, bad_headers = report("email.delivered", ID, secret="whsec_" + base64.b64encode(b"t" * 24).decode())
            assert client.post("/hooks/resend", content=bad, headers=bad_headers).status_code == 401
            old, old_headers = report("email.delivered", ID, at=int(time.time()) - 3600)
            assert client.post("/hooks/resend", content=old, headers=old_headers).status_code == 401
            assert client.post("/hooks/resend", content=raw,
                               headers={**headers, "Origin": "https://elsewhere.example.test"}).status_code == 403
            assert stored(a) == 0
            # Acknowledged and ignored: an event that settles nothing.
            ignored, ignored_headers = report("email.delivery_delayed", ID)
            answer = client.post("/hooks/resend", content=ignored, headers=ignored_headers)
            assert (answer.status_code, answer.json(), stored(a)) == (200, {"ok": True}, 0)
            # Accepted, and the same answer for a message nobody knows.
            assert client.post("/hooks/resend", content=raw, headers=headers).json() == {"ok": True}
            unknown, unknown_headers = report("email.bounced", "00000000-0000-4000-8000-000000000000")
            assert client.post("/hooks/resend", content=unknown, headers=unknown_headers).json() == {"ok": True}
            assert stored(a) == 2
            assert worker.run()["reports"] == 1
            (row,) = rows(a)
            assert (row["status"], row["provider"]) == ("delivered", "resend")
            # A later complaint moves it to not delivered; a replay changes nothing.
            complaint, complaint_headers = report("email.complained", ID)
            for _ in range(2):
                assert client.post("/hooks/resend", content=complaint, headers=complaint_headers).status_code == 200
            worker.run()
            assert rows(a)[0]["status"] == "bounced"
        finally:
            with a.engine.begin() as c:
                c.execute(text("DELETE FROM openturn.delivery_reports"))


def test_a_malformed_webhook_secret_stops_the_api_from_starting(restricted, monkeypatch):
    store, service, _ = restricted
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", "whsec_short")
    with pytest.raises(ValueError) as caught:
        create_app(store, auth=service)
    assert "whsec_short" not in str(caught.value)
