from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from backend import domain, storage
from backend.app import create_app
from backend.storage import SQLiteStore

REAL = 1792575000000  # 21 Oct 2026 09:30 UTC
HEADERS = {"x-openturn-demo": "local"}


@pytest.fixture(params=["sqlite", "postgres"])
def store(tmp_path, monkeypatch, request):
    monkeypatch.setattr(domain, "timestamp", lambda: REAL)
    monkeypatch.setattr(storage, "timestamp", lambda: REAL)
    if request.param == "postgres":
        url = request.getfixturevalue("postgres_url")
        from backend.postgres import PostgresStore
        adapter = PostgresStore(url, domain.uid(), domain.uid(),
                                clock_source=lambda: storage.timestamp())
        adapter.import_fixture(domain.initial(real=REAL, seed=False))
    else:
        adapter = SQLiteStore(tmp_path / "test.sqlite")
    adapter.reset(False)
    yield adapter
    if request.param == "postgres":
        from sqlalchemy import text
        with adapter.atomic() as (connection, _workspace, _real):
            adapter._purge(connection, configuration=True)
            connection.execute(text("DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                                    "AND workspace_id=:workspace_id"), adapter.scope)
            connection.execute(text("DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id"), adapter.scope)
    adapter.close()


@pytest.fixture
def client(store):
    with TestClient(create_app(store)) as client:
        yield client


def send(client, command, key=None, snapshot=None):
    s = snapshot or client.get("/api/state").json()
    return client.post("/api/command", headers={**HEADERS, "idempotency-key": key or domain.uid()},
                       json={"command": command, "version": s["version"], "session": s["session"]})


def join(client, service="check"):
    r = send(client, {"type": "join", "serviceId": service})
    assert r.status_code == 200, r.text
    return r.json()["ticketId"]


def ticket(client, ticket_id):
    return next(t for t in client.get("/api/state").json()["tickets"] if t["id"] == ticket_id)


def transition(client, ticket_id, kind):
    t = ticket(client, ticket_id)
    return send(client, {"type": kind, "ticketId": ticket_id, "ticketVersion": t["version"]})


def test_simultaneous_slot_booking(client):
    slot = client.get("/api/slots?service=check").json()["slots"][0]
    s = client.get("/api/state").json()
    barrier = Barrier(2)

    def attempt():
        barrier.wait()
        return send(client, {"type": "book", "serviceId": "check", **slot}, snapshot=s)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    state = client.get("/api/state").json()
    assert len(state["tickets"]) == 1
    assert len([e for e in state["events"] if e["type"] == "booked"]) == 1
    # A fresh-version retry still cannot consume an occupied slot.
    assert send(client, {"type": "book", "serviceId": "check", **slot}).status_code == 409


def test_simultaneous_call_next(client):
    first, second = join(client), join(client)
    s, barrier = client.get("/api/state").json(), Barrier(2)

    def attempt():
        barrier.wait()
        return send(client, {"type": "call", "laneId": "bay-1"}, snapshot=s)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert ticket(client, first)["status"] == "called"
    assert ticket(client, second)["status"] == "waiting"
    assert send(client, {"type": "call", "laneId": "bay-1"}).status_code == 409
    assert send(client, {"type": "call", "laneId": "bay-2"}).status_code == 200
    state = client.get("/api/state").json()
    assigned = [t for t in state["tickets"] if t["status"] in domain.ACTIVE]
    assert len({t["id"] for t in assigned}) == len({t["laneId"] for t in assigned}) == 2


def test_idempotent_concurrent_retry_and_wrong_reuse(client):
    s, key, barrier = client.get("/api/state").json(), domain.uid(), Barrier(2)

    def attempt():
        barrier.wait()
        return send(client, {"type": "join", "serviceId": "check"}, key, s)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert all(r.status_code == 200 for r in results)
    assert results[0].json() == results[1].json()
    assert len(client.get("/api/state").json()["tickets"]) == 1
    assert send(client, {"type": "join", "serviceId": "fit"}, key, s).status_code == 409


def test_transition_rules_and_optimistic_version(client):
    tid = join(client)
    assert transition(client, tid, "complete").status_code == 409
    assert send(client, {"type": "call", "laneId": "bay-1"}).status_code == 200
    assert send(client, {"type": "start", "ticketId": tid, "ticketVersion": 1}).status_code == 409
    assert transition(client, tid, "start").status_code == 200
    assert transition(client, tid, "cancel").status_code == 409
    assert "completedAt" not in ticket(client, tid)
    assert transition(client, tid, "complete").status_code == 200
    assert transition(client, tid, "start").status_code == 409
    done = ticket(client, tid)
    assert done["status"] == "completed"
    assert done["completedAt"] == client.get("/api/state").json()["clockAt"]  # Recorded once, on the workspace clock.
    other = join(client)
    assert transition(client, other, "cancel").status_code == 200
    assert transition(client, other, "cancel").status_code == 409


def test_reserved_capacity_priority_and_cancellation(client):
    walk_id = join(client, "fit")
    s = client.get("/api/state").json()
    at = s["clockAt"] + 15 * domain.MINUTE
    r = send(client, {"type": "book", "serviceId": "check", "at": at, "laneId": "bay-1"})
    assert r.status_code == 200
    appointment = r.json()["ticketId"]
    assert send(client, {"type": "call", "laneId": "bay-1"}).status_code == 409
    assert transition(client, appointment, "checkin").status_code == 200
    assert send(client, {"type": "advance", "minutes": 15}).status_code == 200
    assert send(client, {"type": "call", "laneId": "bay-1"}).json()["ticketId"] == appointment
    assert ticket(client, walk_id)["status"] == "waiting"
    # Called appointments may cancel, releasing the bay.
    assert transition(client, appointment, "cancel").status_code == 200
    assert send(client, {"type": "call", "laneId": "bay-1"}).json()["ticketId"] == walk_id


def test_cancel_booking_releases_slot(client):
    slot = client.get("/api/slots?service=fit").json()["slots"][0]
    r = send(client, {"type": "book", "serviceId": "fit", **slot})
    assert transition(client, r.json()["ticketId"], "cancel").status_code == 200
    assert send(client, {"type": "book", "serviceId": "fit", **slot}).status_code == 200


def reschedule(client, ticket_id, slot, version=None):
    t = ticket(client, ticket_id)
    return send(client, {"type": "reschedule", "ticketId": ticket_id,
                         "ticketVersion": t["version"] if version is None else version, **slot})


def test_waiting_ticket_moves_to_a_booked_time_keeping_its_number(client):
    walk_id = join(client, "fit")
    before = ticket(client, walk_id)
    slot = client.get("/api/slots?service=fit").json()["slots"][0]
    r = reschedule(client, walk_id, {"laneId": slot["laneId"], "at": slot["at"]})
    assert r.status_code == 200, r.text
    s = client.get("/api/state").json()
    t = next(x for x in s["tickets"] if x["id"] == walk_id)
    assert [t["number"], t["kind"], t["status"], t["scheduledAt"], t["laneId"], t["version"]] == \
        [before["number"], "appointment", "booked", slot["at"], slot["laneId"], before["version"] + 1]
    assert len(s["tickets"]) == 1 and walk_id not in s["forecasts"]
    assert s["events"][-1]["type"] == "rescheduled"
    assert slot not in client.get("/api/slots?service=fit").json()["slots"]
    # The booking behaves like any other: the first slot is within 15 minutes, so it can check in on time.
    assert transition(client, walk_id, "checkin").status_code == 200
    t = ticket(client, walk_id)
    assert [t["kind"], t["status"], t["laneId"]] == ["appointment", "waiting", slot["laneId"]]


def test_booked_ticket_moves_to_a_new_time_over_its_own_slot(client):
    s = client.get("/api/state").json()
    at = s["clockAt"] + 30 * domain.MINUTE
    tid = send(client, {"type": "book", "serviceId": "fit", "at": at, "laneId": "bay-1"}).json()["ticketId"]
    number = ticket(client, tid)["number"]
    # Fifteen minutes later overlaps the ticket's own 30-minute reservation, which must not block it.
    assert reschedule(client, tid, {"laneId": "bay-1", "at": at + 15 * domain.MINUTE}).status_code == 200
    t = ticket(client, tid)
    assert [t["number"], t["status"], t["scheduledAt"]] == [number, "booked", at + 15 * domain.MINUTE]
    # Its old start is free again: a 10-minute check there ends before the moved booking begins.
    assert send(client, {"type": "book", "serviceId": "check", "at": at, "laneId": "bay-1"}).status_code == 200


def test_slots_for_changing_a_booked_time_ignore_its_own_booking(client):
    s = client.get("/api/state").json()
    at = s["clockAt"] + 30 * domain.MINUTE
    tid = send(client, {"type": "book", "serviceId": "fit", "at": at, "laneId": "bay-1"}).json()["ticketId"]
    later = {"at": at + 15 * domain.MINUTE, "laneId": "bay-1"}
    assert later not in client.get("/api/slots?service=fit").json()["slots"]
    moving = client.get(f"/api/slots?service=fit&ignore={tid}").json()["slots"]
    # Times overlapping its own booking are offered; its current time is not, since that would change nothing.
    assert later in moving and {"at": at, "laneId": "bay-1"} not in moving
    assert reschedule(client, tid, later).status_code == 200
    assert client.get("/api/slots?service=fit&ignore=not-a-uuid").status_code == 422


def test_late_arrival_can_move_back_to_a_booked_time(client):
    s = client.get("/api/state").json()
    at = s["clockAt"] + 30 * domain.MINUTE
    tid = send(client, {"type": "book", "serviceId": "fit", "at": at, "laneId": "bay-1"}).json()["ticketId"]
    send(client, {"type": "advance", "minutes": 41})
    assert transition(client, tid, "checkin").status_code == 200  # over 10 minutes late: now a walk-in
    slot = client.get("/api/slots?service=fit").json()["slots"][0]
    assert reschedule(client, tid, slot).status_code == 200
    t = ticket(client, tid)
    assert [t["kind"], t["status"], t["scheduledAt"], t["laneId"]] == ["appointment", "booked", slot["at"], slot["laneId"]]
    assert "arrivedAt" not in t and slot not in client.get("/api/slots?service=fit").json()["slots"]


def test_reschedule_rejections(client):
    s = client.get("/api/state").json()
    at = s["clockAt"] + 30 * domain.MINUTE
    booked = send(client, {"type": "book", "serviceId": "check", "at": at, "laneId": "bay-1"}).json()["ticketId"]
    walk = join(client, "check")
    assert reschedule(client, booked, {"laneId": "bay-1", "at": at}).status_code == 409  # same time
    assert reschedule(client, walk, {"laneId": "bay-1", "at": at}).status_code == 409  # taken
    assert reschedule(client, walk, {"laneId": "bay-1", "at": s["clockAt"]}).status_code == 409  # too soon
    assert reschedule(client, walk, {"laneId": "bay-2", "at": at}, version=99).status_code == 409  # stale
    assert send(client, {"type": "reschedule", "ticketId": domain.uid(), "ticketVersion": 1,
                         "laneId": "bay-1", "at": at}).status_code == 404
    called = send(client, {"type": "call", "laneId": "bay-2"}).json()["ticketId"]
    assert called == walk
    assert reschedule(client, walk, {"laneId": "bay-2", "at": at + 60 * domain.MINUTE}).status_code == 409
    assert transition(client, booked, "cancel").status_code == 200
    assert reschedule(client, booked, {"laneId": "bay-1", "at": at + 60 * domain.MINUTE}).status_code == 409
    assert ticket(client, walk)["status"] == "called" and ticket(client, booked)["status"] == "cancelled"


def test_early_and_late_arrival_and_no_show(client):
    s = client.get("/api/state").json()
    at = s["clockAt"] + 30 * domain.MINUTE
    tid = send(client, {"type": "book", "serviceId": "fit", "at": at, "laneId": "bay-1"}).json()["ticketId"]
    assert transition(client, tid, "checkin").status_code == 409
    assert transition(client, tid, "noshow").status_code == 409
    send(client, {"type": "advance", "minutes": 41})
    assert transition(client, tid, "checkin").status_code == 200
    t = ticket(client, tid)
    assert t["kind"] == "walkin" and t["status"] == "waiting" and "laneId" not in t
    assert any(e["type"] == "late" for e in client.get("/api/state").json()["events"])


def test_pausing_busy_or_reserved_lane_rejected_and_overrun_uncertain(client):
    assert send(client, {"type": "lane", "laneId": "bay-2", "staffed": False}).status_code == 200
    tid = join(client)
    send(client, {"type": "call", "laneId": "bay-1"})
    transition(client, tid, "start")
    assert send(client, {"type": "lane", "laneId": "bay-1", "staffed": False}).status_code == 409
    next_id = join(client)
    send(client, {"type": "advance", "minutes": 15})
    s = client.get("/api/state").json()
    assert s["forecasts"][next_id]["uncertain"] is True
    assert ticket(client, tid)["status"] == "serving"


def test_settings_preserve_existing_duration_and_reject_conflicting_hours(client):
    tid = join(client)
    command = {"type": "settings", "serviceId": "check", "name": "Quick check", "duration": 15, "open": 8, "close": 18}
    assert send(client, command).status_code == 200
    assert ticket(client, tid)["duration"] == 10
    new_id = join(client)
    assert ticket(client, new_id)["duration"] == 15
    at = client.get("/api/state").json()["clockAt"] + 30 * domain.MINUTE
    send(client, {"type": "book", "serviceId": "check", "at": at, "laneId": "bay-1"})
    assert send(client, {**command, "open": 12}).status_code == 409
    assert send(client, {**command, "duration": -1}).status_code == 422


def test_persistence_reopen_reset_and_old_session_fenced(store, tmp_path):
    s = store.get()
    tid = store.command({"type": "join", "serviceId": "check"}, "persistent", s["version"], s["session"])["ticketId"]
    store.close()
    if isinstance(store, SQLiteStore):
        reopened = SQLiteStore(tmp_path / "test.sqlite")
    else:
        from backend.postgres import PostgresStore
        reopened = PostgresStore(store.engine.url.render_as_string(hide_password=False),
                                 **store.scope, clock_source=store.clock_source)
    assert reopened.get()["tickets"][0]["id"] == tid
    assert reopened.command({"type": "join", "serviceId": "check"}, "persistent", s["version"], s["session"])["ticketId"] == tid
    new = reopened.reset(False)
    assert new["session"] != s["session"] and new["tickets"] == [] and new["events"] == []
    with pytest.raises(domain.RuleError, match="session changed|was reset"):
        reopened.command({"type": "join", "serviceId": "check"}, "old", 0, s["session"])
    assert len(reopened.reset(True)["tickets"]) == 4
    reopened.close()


def test_expiry_cutoff_and_deletion(client, store, monkeypatch):
    join(client)
    monkeypatch.setattr(storage, "timestamp", lambda: REAL + 48 * 60 * domain.MINUTE + 1)
    assert send(client, {"type": "join", "serviceId": "check"}).status_code == 410
    s = client.get("/api/state").json()
    assert s["expired"] and s["tickets"] == [] and s["events"] == []
    assert store.get()["receipts"] == {}
    assert client.get("/api/slots").json()["slots"] == []


def test_expire_and_reset_controls(client, store):
    join(client)
    assert client.post("/api/expire", headers=HEADERS).status_code == 200
    assert store.get()["expired"] and store.get()["tickets"] == []
    assert client.post("/api/reset", headers=HEADERS, json={"seed": True}).status_code == 200
    assert len(store.get()["tickets"]) == 4 and not store.get()["expired"]


def test_landing_page_is_served_with_security_headers(client):
    r = client.get("/welcome")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    from backend.http_boundary import HEADERS as SECURITY
    assert all(r.headers[k] == v for k, v in SECURITY.items() if k != "referrer-policy")
    assert r.headers["referrer-policy"] == "same-origin"  # The waitlist form post must keep its real Origin.
    page = r.text
    for text in ["Try the demo", 'href="/"', "mailto:", "Join the hosted waitlist", "AGPL-3.0",
                 '<meta property="og:title"', "$10.99", "$109.90", "About the demo",
                 "Deleted after 48 hours", '<a class="btn light" href="https://github.com/rayonhunte/openturn-community">Source code</a>',
                 '>help@hunteinvest.com</a>', "WhatsApp updates for your customers", "provider-neutral interface"]:
        assert text in page, text
    assert "<script" not in page  # Static page: nothing to execute under the CSP.
    assert "noindex" not in page  # The project's front page: search engines may list it.
    # Monthly/yearly is a CSS-only radio toggle: monthly by default, no script.
    assert '<input class="sr-only" type="radio" name="billing" id="bill-month" checked>' in page
    assert '<input class="sr-only" type="radio" name="billing" id="bill-year">' in page
    import re as expression
    # The one address that leaves the site is the public source.
    assert set(expression.findall(r'href="(http[^"]*)"', page)) == {"https://github.com/rayonhunte/openturn-community"}
    # Messaging copy must match the product: no SMS channel, and WhatsApp is still simulated.
    assert "SMS" not in page and "WhatsApp is simulated for now" in page
    # The source page holds a plain same-origin waitlist form with consent and a honeypot. This
    # single-store app keeps no waitlist, so it is served without the form and with the email link.
    source = (Path(__file__).resolve().parents[1] / "web" / "landing.html").read_text()
    for text in ['<section id="waitlist">', '<form method="post" action="/waitlist">', 'name="email" type="email"',
                 'name="consent" value="yes" required', 'name="website"', 'href="#waitlist">Join the hosted waitlist']:
        assert text in source, text
    assert 'action="/waitlist"' not in page and "waitlist:start" not in page
    assert page.count("subject=OpenTurn%20hosted%20waitlist") == 2
    # The brand mark is a drawn robot, not typed characters, and the page has an inline favicon.
    assert '<svg viewBox="0 0 64 64" class="mark"' in page and "o<span>↗</span>" not in page
    assert page.count('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,') == 1
    app = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text()
    assert '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in app
    # Without :has() the toggle cannot switch prices, so it and the hidden yearly price must depend on it.
    import re
    style = page.split("<style>", 1)[1].split("</style>", 1)[0]
    gated = re.search(r"@supports selector\(:has\(\*\)\)\{\n(.*?)\n\}\n", style, re.S)
    assert gated, "toggle CSS must sit in an @supports selector(:has(*)) block"
    outside = style.replace(gated.group(0), "")
    assert ".yearly{display:none}" in gated.group(1) and ".yearly{display:none}" not in outside
    assert ".billing{display:none}" in outside
    license_text = (Path(__file__).resolve().parents[1] / "LICENSE").read_text()
    assert license_text.lstrip().startswith("GNU AFFERO GENERAL PUBLIC LICENSE")


def test_privacy_notice_states_what_the_hosted_demo_keeps(client):
    r = client.get("/privacy")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    from backend.http_boundary import HEADERS as SECURITY
    assert all(r.headers[k] == v for k, v in SECURITY.items() if k != "referrer-policy")
    page = r.text
    assert "<script" not in page and 'href="http' not in page  # Static page under the CSP; no links out.
    from backend.demo_hosting import GATE_COOKIE
    from backend.storage import SANDBOX_COOKIE
    # Every first-party cookie the demo can set is named, and nothing claims a single cookie.
    assert "one cookie" not in page and "for up to an hour" not in page
    for text in [GATE_COOKIE, "7 days", "ticket numbers", "cleared when the server restarts"]:
        assert text in page, text
    for text in ["HunteInvest", ">help@hunteinvest.com</a>", SANDBOX_COOKIE, "48 hours", "12 months",
                 "Cloudflare Web Analytics", "Google Cloud", "United States", "email address",
                 "business name", "made-up", "Last updated", 'href="/welcome"']:
        assert text in page, text
    # The landing page links to it from the waitlist form and the footer.
    landing = client.get("/welcome").text
    source = (Path(__file__).resolve().parents[1] / "web" / "landing.html").read_text()
    section = source.split('<section id="waitlist">', 1)[1].split("</section>", 1)[0]
    footer = landing.split("<footer>", 1)[1]
    assert 'href="/privacy"' in section and 'href="/privacy"' in footer


def test_retention_policy_of_the_demo_states_its_deadline(client):
    text = client.get('/retention-policy').text
    assert 'demo' in text and '48-hour deadline' in text


@pytest.mark.parametrize('expires,advice', [(None, 'Finish or cancel some'), (1, 'Reset the demo')])
def test_the_ticket_limit_tells_a_business_nothing_about_a_demo(expires, advice):
    state = {'expiresAt': expires, 'tickets': [{'status': 'waiting'}]*500,
             'services': [{'id': 'a', 'name': 'Visit', 'duration': 15, 'enabled': True}]}
    with pytest.raises(domain.RuleError) as refused:
        domain.create_ticket(state, 'a', 'walkin', 'staff')
    assert advice in str(refused.value) and ('demo' in str(refused.value)) == (expires is not None)


def test_cloudflare_analytics_is_allowed_in_the_csp_only_when_opted_in(store, monkeypatch):
    def csp():
        with TestClient(create_app(store)) as c:
            return {path: c.get(path).headers["content-security-policy"] for path in ("/welcome", "/api/state")}

    monkeypatch.delenv("OPENTURN_CSP_CLOUDFLARE_ANALYTICS", raising=False)
    for policy in csp().values():
        assert "cloudflareinsights" not in policy and "script-src" not in policy
    monkeypatch.setenv("OPENTURN_CSP_CLOUDFLARE_ANALYTICS", "1")
    for policy in csp().values():
        directives = dict(d.strip().split(" ", 1) for d in policy.split(";"))
        assert directives["script-src"] == "'self' https://static.cloudflareinsights.com"
        assert directives["connect-src"] == "'self' https://cloudflareinsights.com"
        assert directives["default-src"] == "'self'" and directives["frame-ancestors"] == "'none'"
    for bad in ("yes", "true", "2"):
        monkeypatch.setenv("OPENTURN_CSP_CLOUDFLARE_ANALYTICS", bad)
        with pytest.raises(ValueError, match="OPENTURN_CSP_CLOUDFLARE_ANALYTICS"):
            create_app(store)


def test_local_boundary_and_validation(client):
    assert client.post("/api/reset", json={"seed": False}).status_code == 403
    assert client.post("/api/reset", headers={**HEADERS, "origin": "https://example.com"}, json={"seed": False}).status_code == 403
    assert client.get("/api/state", headers={"host": "external.example"}).status_code == 403
    assert send(client, {"type": "join", "serviceId": "unknown"}).status_code == 400
    assert send(client, {"type": "unknown"}).status_code == 422
    assert client.get("/health").json()["runtime"] == "Python / FastAPI"
