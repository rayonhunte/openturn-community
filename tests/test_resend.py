"""Phase 2 slice 1: the Resend adapter, its configuration and test mode. Nothing here contacts Resend."""

import base64
import hashlib
import hmac
import json
import logging

import httpx
import pytest

from backend import email_message, resend, stop
from backend.providers import Accepted, DeliveryReport, InvalidCallback, Message, PermanentFailure, TemporaryFailure
from backend.resend import ResendAdapter, ResendReports

KEY = "re_" + "k" * 30
SENDER = "updates@openturn.example.test"
ADDRESS = "riley@example.test"
ID = "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794"
STOP_KEY, ORIGIN = b"s" * 32, "https://queue.example.test"
TICKET = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
          "33333333-3333-4333-8333-333333333333")
MESSAGE = Message("0d5d1f0e-52e4-4a3b-9b9a-0b3a6f0f3c11", "email", "called", ADDRESS, "Harbor Cycle",
                  "A-012: please go to Bay 01.", *TICKET)
LINK = f"{ORIGIN}/stop/" + stop.token(STOP_KEY, *TICKET)


def adapter(handler, allowlist=None, **options):
    return ResendAdapter(KEY, SENDER, stop_key=STOP_KEY, origin=ORIGIN, allowlist=allowlist,
                         transport=httpx.MockTransport(handler), **options)


def answer(status, body=None, headers=None):
    return lambda request: httpx.Response(status, json=body if body is not None else {}, headers=headers)


def test_send_makes_exactly_the_documented_request_and_returns_the_provider_id():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": ID})

    assert adapter(handler).send(MESSAGE) == Accepted(ID)
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", "https://api.resend.com/emails")
    assert request.headers["authorization"] == "Bearer " + KEY
    assert request.headers["idempotency-key"] == MESSAGE.message_id
    assert request.headers["user-agent"].startswith("openturn/") and "@" not in request.headers["user-agent"]
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "from": f"Harbor Cycle via OpenTurn <{SENDER}>", "to": [ADDRESS],
        "subject": "Harbor Cycle: it is your turn",
        "text": ("Harbor Cycle\n\nA-012: please go to Bay 01.\n\n"
                 "This message is only about your ticket. Replies to it are not read.\n"
                 f"Stop these emails: {LINK}\n\nSent by OpenTurn for Harbor Cycle.\n"),
        "headers": {"List-Unsubscribe": f"<{LINK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}}
    assert stop.read(STOP_KEY, LINK.rsplit("/", 1)[1]) == dict(zip(stop.FIELDS, TICKET, strict=True))


@pytest.mark.parametrize("kind,subject", [
    ("joined", "you are in the queue"), ("booked", "your booking"), ("rescheduled", "your booking"),
    ("called", "it is your turn"), ("cancelled", "update on your ticket"), ("late", "update on your ticket"),
    ("no-show", "update on your ticket"), ("something-new", "update on your ticket")])
def test_each_kind_of_update_has_its_subject(kind, subject):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"id": ID})

    adapter(handler).send(Message(MESSAGE.message_id, "email", kind, ADDRESS, "Harbor Cycle", "x", *TICKET))
    assert seen[0]["subject"] == "Harbor Cycle: " + subject


@pytest.mark.parametrize("ids", [("", "", ""), (TICKET[0], TICKET[1], "not-a-uuid"), (TICKET[0], "", TICKET[2])])
def test_no_email_leaves_without_a_working_stop_link(ids):
    def handler(request):
        raise AssertionError("must not be contacted")

    with pytest.raises(PermanentFailure) as caught:
        adapter(handler).send(Message(MESSAGE.message_id, "email", "called", ADDRESS, "Harbor Cycle", "x", *ids))
    assert caught.value.category == "rejected"


def test_a_retry_sends_identical_bytes_so_the_idempotency_key_holds():
    bodies = []

    def handler(request):
        bodies.append(request.content)
        return httpx.Response(200, json={"id": ID})

    sender = adapter(handler)
    sender.send(MESSAGE)
    sender.send(MESSAGE)
    assert bodies[0] == bodies[1]


@pytest.mark.parametrize("status,body,kind,category", [
    (500, {"name": "application_error"}, TemporaryFailure, "provider_unavailable"),
    (503, {"name": "service_unavailable"}, TemporaryFailure, "provider_unavailable"),
    (502, None, TemporaryFailure, "provider_unavailable"),
    (429, {"name": "rate_limit_exceeded"}, TemporaryFailure, "rate_limited"),
    (429, {"name": "daily_quota_exceeded"}, TemporaryFailure, "provider_quota"),
    (429, {"name": "monthly_quota_exceeded"}, TemporaryFailure, "provider_quota"),
    (429, None, TemporaryFailure, "rate_limited"),
    (409, {"name": "concurrent_idempotent_requests"}, TemporaryFailure, "rate_limited"),
    (409, {"name": "invalid_idempotent_request"}, PermanentFailure, "rejected"),
    (401, {"name": "missing_api_key"}, TemporaryFailure, "provider_config"),
    (403, {"name": "validation_error", "message": "The domain is not verified."}, TemporaryFailure, "provider_config"),
    (400, {"name": "validation_error"}, PermanentFailure, "rejected"),
    (422, {"name": "missing_required_field"}, PermanentFailure, "rejected"),
    (404, {"name": "not_found"}, PermanentFailure, "rejected"),
    (302, None, PermanentFailure, "rejected"),
])
def test_each_answer_maps_to_retry_or_never_with_a_fixed_category(status, body, kind, category):
    with pytest.raises(kind) as caught:
        adapter(answer(status, body)).send(MESSAGE)
    assert caught.value.category == category and category.isidentifier()


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"), httpx.ConnectError("c"),
                                   httpx.RemoteProtocolError("p")])
def test_network_failures_are_retried_later(error):
    def handler(request):
        raise error

    with pytest.raises(TemporaryFailure) as caught:
        adapter(handler).send(MESSAGE)
    assert caught.value.category == "provider_unavailable"


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={}), httpx.Response(200, json={"id": ""}), httpx.Response(200, json={"id": 7}),
    httpx.Response(200, json={"id": "x" * 201}), httpx.Response(200, json=["id"]),
    httpx.Response(200, content=b"not json"), httpx.Response(200, content=b"x" * 70_000)])
def test_a_success_without_a_usable_id_is_not_trusted(response):
    with pytest.raises(TemporaryFailure) as caught:
        adapter(lambda request: response).send(MESSAGE)
    assert caught.value.category == "bad_response"


def test_nothing_about_the_customer_or_the_key_leaks_from_a_failure(caplog):
    detail = {"name": "validation_error", "message": f"Invalid `to` field: {ADDRESS}"}
    with caplog.at_level(logging.DEBUG):
        for status in (422, 500, 403):
            with pytest.raises((PermanentFailure, TemporaryFailure)) as caught:
                adapter(answer(status, detail)).send(MESSAGE)
            error = caught.value
            text = " ".join(map(str, (error, repr(error), error.args, error.__cause__, error.__context__)))
            assert ADDRESS not in text and KEY not in text and MESSAGE.body not in text
    logged = caplog.text
    assert ADDRESS not in logged and KEY not in logged and MESSAGE.body not in logged
    sender = adapter(answer(200, {"id": ID}))
    assert KEY not in repr(sender) and KEY not in str(vars(sender).get("sender", ""))


def test_test_mode_refuses_other_addresses_without_contacting_resend():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"id": ID})

    sender = adapter(handler, allowlist=frozenset({"delivered@resend.dev", ADDRESS}))
    assert sender.send(MESSAGE) == Accepted(ID) and len(calls) == 1
    other = Message(MESSAGE.message_id, "email", "called", "someone@example.test", "Harbor Cycle", "x", *TICKET)
    with pytest.raises(PermanentFailure) as caught:
        sender.send(other)
    assert caught.value.category == "not_allowlisted" and len(calls) == 1
    with pytest.raises(PermanentFailure):
        adapter(handler, allowlist=frozenset()).send(MESSAGE)
    assert len(calls) == 1


@pytest.mark.parametrize("business,shown", [
    ("Harbor Cycle", "Harbor Cycle"), ("  Dr. O'Neil & Sons - Clinic  ", "Dr. O'Neil & Sons - Clinic"),
    ('Evil" <attacker@example.test>', "Evil attackerexample.test"), ("Line\r\nBcc: x@example.test", "Line Bcc xexample.test"),
    ("Café Ünïcode", "Café Ünïcode"), ("<>", "OpenTurn"), ("", "OpenTurn"), ("x" * 200, "x" * 60)])
def test_the_business_name_cannot_forge_the_sender_or_add_headers(business, shown):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"id": ID})

    adapter(handler).send(Message(MESSAGE.message_id, "email", "called", ADDRESS, business, "x", *TICKET))
    sender, subject = seen[0]["from"], seen[0]["subject"]
    assert sender == (f"{shown} via OpenTurn <{SENDER}>" if shown != "OpenTurn" else f"OpenTurn <{SENDER}>")
    assert sender.count("<") == 1 and sender.count("@") == 1
    assert not any(c in sender + subject for c in '\r\n"')
    assert "@" not in seen[0]["text"].replace(ADDRESS, "") and "\r" not in seen[0]["text"]


@pytest.mark.parametrize("destination", ["no-at", "a@b\r\nBcc: x@example.test", "two@x.test, three@x.test", ""])
def test_a_malformed_destination_is_never_sent(destination):
    def handler(request):
        raise AssertionError("must not be contacted")

    with pytest.raises(PermanentFailure) as caught:
        adapter(handler).send(Message(MESSAGE.message_id, "email", "called", destination, "Harbor Cycle", "x", *TICKET))
    assert caught.value.category == "rejected"


def test_the_sending_adapter_never_verifies_reports():
    with pytest.raises(InvalidCallback):
        adapter(answer(200, {"id": ID})).parse_callback({}, b"{}")


# Svix's published example (docs.svix.com, "Verifying Webhooks Manually", read 2026-11-15).
SVIX_SECRET = "whsec_plJ3nmyCDGBKInavdOK15jsl"  # gitleaks:allow (published example key)
SVIX_BODY = b'{"event_type":"ping","data":{"success":true}}'
SVIX_ID, SVIX_AT = "msg_loFOjxBNrRLzqYUf", 1731705121
SVIX_SIGNATURE = "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="
SECRET = "whsec_" + base64.b64encode(b"s" * 24).decode()
NOW = 1_800_000_000


def reports(secret=SECRET, now=NOW):
    return ResendReports(secret, clock=lambda: now)


def signed(event, *, secret=SECRET, at=NOW, identifier="msg_1"):
    raw = event if isinstance(event, bytes) else json.dumps(event).encode()
    key = base64.b64decode(secret.split("_", 1)[1])
    value = base64.b64encode(hmac.new(key, f"{identifier}.{at}.".encode() + raw, hashlib.sha256).digest()).decode()
    return raw, {"svix-id": identifier, "svix-timestamp": str(at), "svix-signature": "v1," + value}


def event(kind, email_id=ID, **data):
    return {"type": kind, "created_at": "2026-11-15T10:00:00.000Z",
            "data": {"email_id": email_id, "to": [ADDRESS], "subject": "x", **data}}


def test_the_published_svix_example_verifies_and_a_ping_reports_nothing():
    headers = {"svix-id": SVIX_ID, "svix-timestamp": str(SVIX_AT), "svix-signature": SVIX_SIGNATURE}
    assert reports(SVIX_SECRET, SVIX_AT).parse_callback(headers, SVIX_BODY) == []
    with pytest.raises(InvalidCallback):
        reports(SVIX_SECRET, SVIX_AT).parse_callback(headers, SVIX_BODY + b" ")


@pytest.mark.parametrize("kind,outcome", [
    ("email.delivered", "delivered"), ("email.bounced", "bounced"), ("email.complained", "bounced"),
    ("email.failed", "bounced"), ("email.suppressed", "bounced")])
def test_settling_events_become_one_report_for_the_sent_email(kind, outcome):
    raw, headers = signed(event(kind, bounce={"type": "Permanent", "subType": "Suppressed", "message": "x"}))
    assert reports().parse_callback(headers, raw) == [DeliveryReport(ID, outcome)]


@pytest.mark.parametrize("body", [
    event("email.sent"), event("email.delivery_delayed"), event("email.opened"), event("email.clicked"),
    event("email.scheduled"), event("email.received"), {"type": "domain.updated", "data": {"id": "d"}},
    {"type": "email.delivered"}, {"type": "email.delivered", "data": {}}, event("email.delivered", email_id=7),
    event("email.delivered", email_id=""), event("email.delivered", email_id="x" * 201),
    {"type": ["email.delivered"], "data": {"email_id": ID}}, ["email.delivered"], b"not json", b""])
def test_verified_events_we_do_not_act_on_are_acknowledged_with_no_report(body):
    raw, headers = signed(body)
    assert reports().parse_callback(headers, raw) == []


def test_header_names_are_case_insensitive_and_any_listed_v1_signature_may_match():
    raw, headers = signed(event("email.delivered"))
    good = headers["svix-signature"]
    mixed = {"Svix-Id": headers["svix-id"], "SVIX-TIMESTAMP": headers["svix-timestamp"],
             "Svix-Signature": f"v1,{base64.b64encode(b'x' * 32).decode()} v2,{good[3:]} {good}"}
    assert reports().parse_callback(mixed, raw) == [DeliveryReport(ID, "delivered")]


@pytest.mark.parametrize("change", [
    {"svix-signature": "v1," + base64.b64encode(b"x" * 32).decode()}, {"svix-signature": ""},
    {"svix-signature": "v2,{good}"}, {"svix-signature": "{good}"}, {"svix-signature": None},
    {"svix-id": "msg_2"}, {"svix-id": None}, {"svix-id": ""},
    {"svix-timestamp": None}, {"svix-timestamp": "soon"}, {"svix-timestamp": "-1"}, {"svix-timestamp": "1.5"},
    {"svix-timestamp": str(NOW + 1)}, {"svix-timestamp": "١٢٣"}, {"svix-timestamp": "9" * 30}])
def test_a_report_with_a_wrong_or_missing_header_is_refused(change):
    raw, headers = signed(event("email.delivered"))
    good = headers["svix-signature"][3:]
    for name, value in change.items():
        if value is None:
            del headers[name]
        else:
            headers[name] = value.replace("{good}", good)
    with pytest.raises(InvalidCallback):
        reports().parse_callback(headers, raw)


@pytest.mark.parametrize("drift,accepted", [(0, True), (300, True), (-300, True), (301, False), (-301, False),
                                             (86_400, False)])
def test_a_report_outside_five_minutes_is_refused_so_a_capture_cannot_be_replayed(drift, accepted):
    raw, headers = signed(event("email.delivered"), at=NOW + drift)
    if accepted:
        assert len(reports().parse_callback(headers, raw)) == 1
    else:
        with pytest.raises(InvalidCallback):
            reports().parse_callback(headers, raw)


def test_a_changed_body_or_another_endpoints_secret_is_refused():
    raw, headers = signed(event("email.delivered"))
    with pytest.raises(InvalidCallback):
        reports().parse_callback(headers, raw.replace(ID.encode(), b"00000000-0000-4000-8000-000000000000"))
    with pytest.raises(InvalidCallback):
        reports().parse_callback(headers, json.dumps(json.loads(raw), indent=1).encode())  # Re-encoded.
    other = "whsec_" + base64.b64encode(b"t" * 24).decode()
    with pytest.raises(InvalidCallback):
        reports(other).parse_callback(headers, raw)


@pytest.mark.parametrize("secret", ["", "whsec_", "whsec_short", "secret_" + "A" * 32, "whsec_" + "!" * 32,
                                    "whsec_" + "A" * 31 + "\n", " whsec_" + "A" * 32, "whsec_" + "A" * 17])
def test_a_malformed_signing_secret_refuses_to_start_without_echoing_it(monkeypatch, secret):
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", secret)
    with pytest.raises(ValueError) as caught:
        resend.reports_from_environment()
    assert secret not in str(caught.value) or not secret
    assert SECRET not in repr(reports())


def test_no_signing_secret_means_no_resend_callback(monkeypatch):
    monkeypatch.delenv("RESEND_WEBHOOK_SECRET", raising=False)
    assert resend.reports_from_environment() is None
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", SECRET)
    assert isinstance(resend.reports_from_environment(), ResendReports)


def configure(monkeypatch, **values):
    for name in ("OPENTURN_EMAIL_PROVIDER", "RESEND_API_KEY", "OPENTURN_EMAIL_FROM", "OPENTURN_EMAIL_ALLOWLIST",
                 "OPENTURN_STOP_KEY", "OPENTURN_PUBLIC_ORIGIN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


GOOD = {"OPENTURN_EMAIL_PROVIDER": "resend", "RESEND_API_KEY": KEY, "OPENTURN_EMAIL_FROM": SENDER,
        "OPENTURN_EMAIL_ALLOWLIST": "delivered@resend.dev, Riley@Example.test",
        "OPENTURN_STOP_KEY": "s" * 32, "OPENTURN_PUBLIC_ORIGIN": ORIGIN}


def test_no_provider_selected_means_simulated_even_if_a_key_is_present(monkeypatch):
    configure(monkeypatch, RESEND_API_KEY=KEY)
    assert email_message.from_environment() is None


def test_a_complete_configuration_builds_the_adapter_in_test_mode(monkeypatch):
    configure(monkeypatch, **GOOD)
    built = email_message.from_environment()
    assert isinstance(built, ResendAdapter) and built.name == "resend"
    assert built.allowlist == frozenset({"delivered@resend.dev", "riley@example.test"}) and built.origin == ORIGIN
    configure(monkeypatch, **{**GOOD, "OPENTURN_EMAIL_ALLOWLIST": "everyone"})
    assert email_message.from_environment().allowlist is None


@pytest.mark.parametrize("change", [
    {"OPENTURN_EMAIL_PROVIDER": "sendgrid"}, {"OPENTURN_EMAIL_PROVIDER": "Resend"},
    {"RESEND_API_KEY": None}, {"RESEND_API_KEY": "short"}, {"RESEND_API_KEY": "sk_" + "k" * 30},
    {"RESEND_API_KEY": KEY + " "}, {"RESEND_API_KEY": KEY + "\nX: y"},
    {"OPENTURN_EMAIL_FROM": None}, {"OPENTURN_EMAIL_FROM": "Name <a@example.test>"}, {"OPENTURN_EMAIL_FROM": "nope"},
    {"OPENTURN_EMAIL_ALLOWLIST": None}, {"OPENTURN_EMAIL_ALLOWLIST": ""}, {"OPENTURN_EMAIL_ALLOWLIST": "not-an-address"},
    {"OPENTURN_EMAIL_ALLOWLIST": "everyone,a@example.test"},
    {"OPENTURN_EMAIL_ALLOWLIST": ",".join(f"a{i}@example.test" for i in range(51))},
    {"OPENTURN_STOP_KEY": None}, {"OPENTURN_STOP_KEY": "short"},
    {"OPENTURN_PUBLIC_ORIGIN": None}, {"OPENTURN_PUBLIC_ORIGIN": "http://queue.example.test"},
    {"OPENTURN_PUBLIC_ORIGIN": ORIGIN + "/"}, {"OPENTURN_PUBLIC_ORIGIN": ORIGIN + "/path"},
    {"OPENTURN_PUBLIC_ORIGIN": "https://user@queue.example.test"}, {"OPENTURN_PUBLIC_ORIGIN": "https://QUEUE.example.test"},
    {"OPENTURN_PUBLIC_ORIGIN": "https://queue.example.test:notaport"}, {"OPENTURN_PUBLIC_ORIGIN": "queue.example.test"}])
def test_an_incomplete_or_unsafe_configuration_refuses_to_start_without_echoing_secrets(monkeypatch, change):
    values = {**GOOD, **change}
    configure(monkeypatch, **{k: v for k, v in values.items() if v is not None})
    with pytest.raises(ValueError) as caught:
        email_message.from_environment()
    assert KEY not in str(caught.value) and "k" * 10 not in str(caught.value)


def test_the_worker_command_uses_resend_only_when_configured_and_fails_closed(monkeypatch, capsys):
    from backend import notify
    made, made_options = [], []

    class Stub:
        def __init__(self, url, adapters, **options):
            made.append(adapters)
            made_options.append(options)

        def status(self):
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(notify, "Notifier", Stub)
    for name in ("OPENTURN_RUNTIME", "OPENTURN_DB_HOST", "OPENTURN_DB_NAME", "OPENTURN_DB_CA", "K_SERVICE", "CLOUD_RUN_JOB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENTURN_NOTIFIER_URL", "postgresql+psycopg://user:hunter2@127.0.0.1:1/openturn_disposable_none")
    configure(monkeypatch)
    assert notify.main(["status"]) == 0
    assert {k: v.name for k, v in made[-1].items()} == {"email": "simulated", "whatsapp": "simulated"}
    configure(monkeypatch, **GOOD)
    assert notify.main(["status"]) == 0
    assert {k: v.name for k, v in made[-1].items()} == {"email": "resend", "whatsapp": "simulated"}
    assert made_options[-1]["engine_factory"] is None, "local profile keeps the local database rules"
    monkeypatch.setenv("OPENTURN_RUNTIME", "hosted-private")
    assert notify.main(["status"]) == 0
    factory = made_options[-1]["engine_factory"]
    with pytest.raises(ValueError):  # Hosted rules refuse a loopback URL without the exact target and certificate.
        factory("postgresql+psycopg://user:hunter2@127.0.0.1:5432/openturn_disposable_none")
    # A self-hosted install has real customers, so it must never record a pretend delivery.
    monkeypatch.setenv("OPENTURN_RUNTIME", "self-hosted")
    configure(monkeypatch)
    assert notify.main(["status"]) == 0 and made[-1] == {}
    monkeypatch.delenv("OPENTURN_RUNTIME")
    configure(monkeypatch, **{**GOOD, "RESEND_API_KEY": "short"})
    count = len(made)
    assert notify.main(["status"]) == 1 and len(made) == count
    err = capsys.readouterr().err
    assert "hunter2" not in err and "short" not in err
