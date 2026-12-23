"""Issue #12 slice 3: contact capture with consent, the returning-customer fingerprint and the business's view."""

import io
import json
import logging

import pytest

pytest.importorskip("psycopg")
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_guests import access as access
from test_guests import command as guest_command
from test_guests import guest_headers, joined, own, staff_a
from test_outbox import act, call, enable, rows
from test_retention import expire
from test_retention import workers as workers
from test_tenant_isolation import context
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import contacts
from backend.domain import uid

ADDRESS = "Riley.Stone@Example.test"
MASKED = "r•••@example.test"
KEY = b"k" * 32


def add(client, entry, ticket, destination=ADDRESS, version=None):
    version = version or own(client, entry)["contact"]["noticeVersion"]
    return client.post(f"/guest/{entry}/tickets/{ticket}/contact", headers=guest_headers(client),
                       json={"destination": destination, "noticeVersion": version})


def withdraw(client, entry, ticket):
    return client.post(f"/guest/{entry}/tickets/{ticket}/contact/withdraw", headers=guest_headers(client), json={})


def fingerprints(owner):
    return rows(owner, "customer_fingerprints")


@pytest.fixture
def capture(access):
    """Tenant A with real delivery on, free bays and a guest holding one waiting ticket."""
    a, b, auth, _, staff, entries, browser = access
    for ticket in [t for t in a.get()["tickets"] if t["status"] == "serving"]:
        act(a, {"type": "complete", "ticketId": ticket["id"]})
    for ticket in [t for t in a.get()["tickets"] if t["status"] == "waiting"]:
        act(a, {"type": "cancel", "ticketId": ticket["id"]})  # So the guest's ticket is the next one called.
    enable(a)
    guest = browser()
    yield a, b, guest, entries, joined(guest, entries[0]), staff, browser


@pytest.fixture
def keyed(capture):
    capture[5].app.state.guests.fingerprint_key = KEY
    yield capture
    capture[5].app.state.guests.fingerprint_key = None


def serve(store, ticket_id):
    """Call, start and complete the given waiting ticket."""
    assert call(store) == ticket_id
    for kind in ("start", "complete"):
        act(store, {"type": kind, "ticketId": ticket_id})


def test_fingerprints_are_scoped_forced_and_closed_to_guests(access):
    a, _, _, _, _, entries, browser = access
    with a.engine.begin() as c:
        assert c.execute(text("""SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
            WHERE oid='openturn.customer_fingerprints'::regclass""")).scalar_one()
        policies = {r[0] for r in c.execute(text(
            "SELECT policyname FROM pg_policies WHERE schemaname='openturn' AND tablename='customer_fingerprints'"))}
    assert policies == {"api_scope", "maintenance_scope"}


def test_capture_is_off_until_the_operator_switches_delivery_on(access):
    a, _, _, _, _, entries, browser = access
    guest = browser()
    ticket = joined(guest, entries[0])
    view = own(guest, entries[0])
    assert view["contact"]["available"] is False and view["tickets"][0]["contact"] is None
    response = add(guest, entries[0], ticket)
    assert response.status_code == 409 and "not available" in response.json()["error"]
    assert rows(a, "ticket_contacts") == []


def test_a_guest_adds_an_email_with_the_notice_it_saw_and_gets_one_confirmation(capture, caplog):
    a, _, guest, entries, ticket, *_ = capture
    shown = own(guest, entries[0])["contact"]
    assert shown == {"available": True, **contacts.notice(None)} and shown["noticeVersion"] == "draft-1"
    with caplog.at_level(logging.DEBUG):
        response = add(guest, entries[0], ticket)
    assert response.status_code == 200 and response.json() == {"contact": MASKED}
    (contact,) = rows(a, "ticket_contacts")
    assert contact["destination"] == ADDRESS.lower() and contact["notice_version"] == "draft-1"
    assert contact["consent_at"] is not None and contact["fingerprint"] is None
    # The gap left by slice 1: the customer hears about the ticket they already hold.
    (message,) = rows(a)
    assert (message["kind"], message["status"], str(message["ticket_id"])) == ("joined", "pending", ticket)
    assert "Updates are simulated" not in message["body"]
    view = own(guest, entries[0])
    assert view["tickets"][0]["contact"] == MASKED
    # The address is never sent back or logged.
    assert ADDRESS.lower() not in json.dumps(view) and ADDRESS.lower() not in response.text
    assert ADDRESS.lower() not in caplog.text.lower()


@pytest.mark.parametrize("destination", ["no-at-sign", "a@b", "two@@example.test", "line\n@example.test",
                                         "x@example.test\r\nBcc: other@example.test", "a b@example.test"])
def test_an_invalid_address_is_refused_and_stores_nothing(capture, destination):
    a, _, guest, entries, ticket, *_ = capture
    assert add(guest, entries[0], ticket, destination).status_code == 422
    assert rows(a, "ticket_contacts") == [] and rows(a) == []


def test_consent_must_name_the_notice_currently_shown(capture):
    a, _, guest, entries, ticket, *_ = capture
    response = add(guest, entries[0], ticket, version="draft-0")
    assert response.status_code == 409 and "notice changed" in response.json()["error"]
    assert rows(a, "ticket_contacts") == []


def test_a_finished_ticket_takes_no_contact(capture):
    a, _, guest, entries, ticket, *_ = capture
    version = own(guest, entries[0])["tickets"][0]["version"]
    assert guest_command(guest, entries[0], {"type": "cancel", "ticketId": ticket,
                                             "ticketVersion": version}).status_code == 200
    assert add(guest, entries[0], ticket).status_code == 409
    assert rows(a, "ticket_contacts") == []


def test_another_browser_cannot_add_read_or_withdraw_a_ticket_contact(capture):
    a, _, guest, entries, ticket, _, browser = capture
    assert add(guest, entries[0], ticket).status_code == 200
    other = browser()
    assert add(other, entries[0], ticket, "intruder@example.test").status_code == 404
    assert withdraw(other, entries[0], ticket).status_code == 404
    assert own(other, entries[0])["tickets"] == []
    # Nor through another business's entry.
    assert add(guest, entries[1], ticket).status_code == 404
    (contact,) = rows(a, "ticket_contacts")
    assert contact["destination"] == ADDRESS.lower()


def test_replacing_the_address_keeps_one_contact_and_one_confirmation(capture):
    a, _, guest, entries, ticket, *_ = capture
    assert add(guest, entries[0], ticket).status_code == 200
    first = rows(a)[0]["message_id"]
    assert add(guest, entries[0], ticket, "new@example.test").json() == {"contact": "n•••@example.test"}
    (contact,) = rows(a, "ticket_contacts")
    (message,) = rows(a)
    assert contact["destination"] == "new@example.test" and message["message_id"] != first


def test_withdrawing_deletes_the_address_and_its_messages_and_stops_later_ones(capture):
    a, _, guest, entries, ticket, *_ = capture
    assert add(guest, entries[0], ticket).status_code == 200
    response = withdraw(guest, entries[0], ticket)
    assert response.status_code == 200 and response.json() == {"contact": None}
    assert rows(a, "ticket_contacts") == [] and rows(a) == []
    assert call(a) == ticket
    assert rows(a) == [] and own(guest, entries[0])["tickets"][0]["contact"] is None
    assert withdraw(guest, entries[0], ticket).status_code == 200  # Idempotent.


def test_later_ticket_changes_reach_the_captured_address(capture):
    a, _, guest, entries, ticket, *_ = capture
    assert add(guest, entries[0], ticket).status_code == 200
    assert call(a) == ticket
    assert sorted(m["kind"] for m in rows(a)) == ["called", "joined"]


def test_a_browser_can_enrol_only_a_few_addresses_an_hour(capture):
    a, _, guest, entries, ticket, *_ = capture
    codes = [add(guest, entries[0], ticket, f"person{i}@example.test").status_code for i in range(6)]
    assert codes == [200] * 5 + [429]
    assert rows(a, "ticket_contacts")[0]["destination"] == "person4@example.test"


def test_the_fingerprint_is_stable_per_business_and_useless_without_the_key():
    tenant, other = uid(), uid()
    value = contacts.fingerprint(KEY, tenant, "riley@example.test")
    assert len(value) == 64 and value == contacts.fingerprint(KEY, tenant, contacts.normalize(" Riley@Example.test "))
    assert value != contacts.fingerprint(KEY, other, "riley@example.test")
    assert value != contacts.fingerprint(b"z" * 32, tenant, "riley@example.test")
    assert value != contacts.fingerprint(KEY, tenant, "rileY2@example.test")
    assert "riley" not in value


def test_the_fingerprint_key_is_optional_but_never_short(monkeypatch):
    monkeypatch.delenv("OPENTURN_FINGERPRINT_KEY", raising=False)
    assert contacts.key_from_environment() is None
    monkeypatch.setenv("OPENTURN_FINGERPRINT_KEY", "short")
    with pytest.raises(ValueError):
        contacts.key_from_environment()
    monkeypatch.setenv("OPENTURN_FINGERPRINT_KEY", "k" * 32)
    assert contacts.key_from_environment() == KEY


def test_with_a_key_the_notice_says_so_and_the_contact_carries_the_fingerprint(keyed):
    a, _, guest, entries, ticket, *_ = keyed
    shown = own(guest, entries[0])["contact"]
    assert shown["noticeVersion"] == "draft-1-returning" and "returning customer" in shown["notice"]
    assert add(guest, entries[0], ticket).status_code == 200
    (contact,) = rows(a, "ticket_contacts")
    assert contact["fingerprint"] == contacts.fingerprint(KEY, a.scope["tenant_id"], ADDRESS.lower())
    assert fingerprints(a) == []  # Nothing is remembered until the ticket's data is deleted.


def test_cleanup_remembers_a_completed_visit_and_deletes_the_address(keyed, workers):
    a, b, guest, entries, ticket, *_ = keyed
    assert add(guest, entries[0], ticket).status_code == 200
    serve(a, ticket)
    expire(a)
    assert workers[0].run()["complete"]
    assert rows(a, "ticket_contacts") == [] and rows(a) == []
    (record,) = fingerprints(a)
    assert record["fingerprint"] == contacts.fingerprint(KEY, a.scope["tenant_id"], ADDRESS.lower())
    assert record["visits"] == 1 and record["services"] == ["check"]
    assert record["first_seen"] == record["last_seen"]
    assert ADDRESS.lower() not in json.dumps(record, default=str) and fingerprints(b) == []


def test_the_staff_expiry_scrub_remembers_visits_and_adds_to_an_earlier_record(keyed):
    a, _, guest, entries, ticket, *_ = keyed
    value = contacts.fingerprint(KEY, a.scope["tenant_id"], ADDRESS.lower())
    with a.engine.begin() as c:
        c.execute(text("""INSERT INTO openturn.customer_fingerprints
            (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits,services)
            VALUES (:tenant_id,:workspace_id,:value,'2026-01-01Z','2026-01-02Z',2,ARRAY['tune'])"""),
                  {**a.scope, "value": value})
    assert add(guest, entries[0], ticket).status_code == 200
    serve(a, ticket)
    a.expire()
    (record,) = fingerprints(a)
    assert record["visits"] == 3 and record["services"] == ["check", "tune"]
    assert record["first_seen"].year == 2026 and record["first_seen"] < record["last_seen"]
    assert rows(a, "ticket_contacts") == []


def test_no_visit_is_remembered_without_a_key_after_withdrawal_or_for_an_unserved_ticket(keyed, capture):
    a, _, guest, entries, ticket, staff, browser = keyed
    # Withdrawn before service.
    assert add(guest, entries[0], ticket).status_code == 200
    assert withdraw(guest, entries[0], ticket).status_code == 200
    # Captured but cancelled.
    second = joined(guest, entries[0])
    assert add(guest, entries[0], second, "second@example.test").status_code == 200
    version = next(t["version"] for t in own(guest, entries[0])["tickets"] if t["id"] == second)
    assert guest_command(guest, entries[0], {"type": "cancel", "ticketId": second,
                                             "ticketVersion": version}).status_code == 200
    # Served, but captured while the deployment kept no fingerprints.
    staff.app.state.guests.fingerprint_key = None
    other = browser()
    third = joined(other, entries[0])
    assert add(other, entries[0], third, "third@example.test").status_code == 200
    serve(a, ticket)
    serve(a, third)
    a.expire()
    assert fingerprints(a) == []


def test_removal_on_request_deletes_the_record_and_any_current_contact_only_for_that_business(keyed, workers):
    a, b, guest, entries, ticket, *_ = keyed
    value = contacts.fingerprint(KEY, a.scope["tenant_id"], ADDRESS.lower())
    for owner in (a, b):
        with owner.engine.begin() as c:
            c.execute(text("""INSERT INTO openturn.customer_fingerprints
                (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits)
                VALUES (:tenant_id,:workspace_id,:value,clock_timestamp(),clock_timestamp(),1)"""),
                      {**owner.scope, "value": value})
    assert add(guest, entries[0], ticket).status_code == 200
    result = workers[0].forget(a.scope["tenant_id"], a.scope["workspace_id"], value)
    assert result == {"contactsRemoved": 1, "recordsRemoved": 1}
    assert fingerprints(a) == [] and rows(a, "ticket_contacts") == [] and rows(a) == []
    assert len(fingerprints(b)) == 1
    assert workers[0].forget(a.scope["tenant_id"], a.scope["workspace_id"], value) == {
        "contactsRemoved": 0, "recordsRemoved": 0}


def test_the_removal_command_reads_the_address_from_input_and_never_prints_it(keyed, workers, monkeypatch, capsys):
    a, _, guest, entries, ticket, *_ = keyed
    assert add(guest, entries[0], ticket).status_code == 200
    arguments = ["forget", "--tenant", a.scope["tenant_id"], "--workspace", a.scope["workspace_id"]]
    monkeypatch.setenv("OPENTURN_MAINTENANCE_POSTGRES_URL", workers[2])
    monkeypatch.setenv("OPENTURN_FINGERPRINT_KEY", KEY.decode())
    monkeypatch.setattr("sys.stdin", io.StringIO(f" {ADDRESS} \n"))
    assert contacts.main(arguments) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "contactsRemoved": 1, "recordsRemoved": 0}
    assert rows(a, "ticket_contacts") == []
    for stdin, key in (("not an address\n", KEY.decode()), (ADDRESS + "\n", None)):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        monkeypatch.delenv("OPENTURN_FINGERPRINT_KEY") if key is None else None
        assert contacts.main(arguments) == 1
        out = capsys.readouterr().out
        assert json.loads(out)["ok"] is False and ADDRESS.lower() not in out.lower() and "address\n" not in out


def test_staff_see_a_masked_address_a_plain_delivery_state_and_earlier_visits(keyed):
    a, b, guest, entries, ticket, staff, _ = keyed
    auth = staff.app.state.guests.auth
    value = contacts.fingerprint(KEY, a.scope["tenant_id"], ADDRESS.lower())
    with a.engine.begin() as c:
        c.execute(text("""INSERT INTO openturn.customer_fingerprints
            (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits,services)
            VALUES (:tenant_id,:workspace_id,:value,'2026-01-01Z','2026-01-02Z',2,ARRAY['tune'])"""),
                  {**a.scope, "value": value})
    assert add(guest, entries[0], ticket).status_code == 200
    staff_a(keyed[:2] + (auth, None, staff, entries, None))
    response = staff.get("/api/notifications")
    assert response.status_code == 200
    view = response.json()
    assert (view["enabled"], view["dailyCap"], view["usedToday"], view["cappedToday"]) == (True, 500, 0, 0)
    (row,) = view["tickets"]
    assert row["ticketId"] == ticket and row["destination"] == MASKED and row["delivery"] == "queued"
    assert row["returning"] == {"visits": 2, "firstVisit": 1767225600000, "lastVisit": 1767312000000,
                                "services": ["tune"]}
    assert ADDRESS.lower() not in response.text and value not in response.text

    def state(status, failure=None):
        with a.engine.begin() as c:
            c.execute(text("""UPDATE openturn.outbox_messages SET status=:status,failure=:failure
                WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""),
                      {**a.scope, "status": status, "failure": failure})
        return staff.get("/api/notifications").json()["tickets"][0]["delivery"]

    assert [state("sent"), state("delivered"), state("bounced"), state("undeliverable", "attempts"),
            state("expired"), state("failed", "capped")] == [
        "sent", "delivered", "not delivered", "not delivered", "not delivered", "not sent: daily limit"]
    # Today's use against the cap, from the worker's counts.
    with a.engine.begin() as c:
        c.execute(text("""INSERT INTO openturn.message_usage (tenant_id,workspace_id,day,channel,attempts,capped)
            VALUES (:tenant_id,:workspace_id,(clock_timestamp() AT TIME ZONE 'UTC')::date,'email',480,3),
                   (:tenant_id,:workspace_id,(clock_timestamp() AT TIME ZONE 'UTC')::date-1,'email',400,9)"""),
                  a.scope)
    view = staff.get("/api/notifications").json()
    assert (view["usedToday"], view["cappedToday"]) == (480, 3)


def test_the_delivery_view_shows_no_ticket_after_the_cutoff_even_before_cleanup(keyed):
    a, _, guest, entries, ticket, staff, _ = keyed
    auth = staff.app.state.guests.auth
    assert add(guest, entries[0], ticket).status_code == 200
    staff_a(keyed[:2] + (auth, None, staff, entries, None))
    assert len(staff.get("/api/notifications").json()["tickets"]) == 1
    expire(a)
    assert len(rows(a, "ticket_contacts")) == 1  # Cleanup has not run.
    response = staff.get("/api/notifications")
    assert response.status_code == 200 and response.json()["tickets"] == []
    assert MASKED not in response.text and ticket not in response.text


def test_the_delivery_view_needs_a_staff_session(capture):
    _, _, guest, entries, ticket, staff, browser = capture
    assert add(guest, entries[0], ticket).status_code == 200
    assert guest.get("/api/notifications").status_code == 401
    assert browser().get("/api/notifications").status_code == 401


def test_a_guest_database_context_cannot_touch_fingerprints(keyed, restricted):
    a, _, guest, entries, ticket, *_ = keyed
    store = restricted[0]
    with a.engine.begin() as c:
        guest_id = c.execute(text("SELECT guest_id FROM openturn_auth.guest_grants WHERE ticket_id=:t"),
                             {"t": ticket}).scalar_one()
        c.execute(text("""INSERT INTO openturn.customer_fingerprints
            (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits)
            VALUES (:tenant_id,:workspace_id,:value,clock_timestamp(),clock_timestamp(),1)"""),
                  {**a.scope, "value": "a" * 64})
    with store.engine.begin() as c, store.authorized(c, None, scope=a.scope, guest_id=guest_id):
        assert c.execute(text("SELECT count(*) FROM openturn.customer_fingerprints")).scalar_one() == 0
        with pytest.raises(DBAPIError, match="row-level security"), c.begin_nested():
            c.execute(text("""INSERT INTO openturn.customer_fingerprints
                (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits)
                VALUES (:tenant_id,:workspace_id,:value,clock_timestamp(),clock_timestamp(),1)"""),
                      {**a.scope, "value": "b" * 64})


def test_a_foreign_staff_context_reads_no_fingerprints(keyed, restricted, tenants):
    a, b, *_ = keyed
    store, actor = restricted[0], tenants[4]
    with a.engine.begin() as c:
        c.execute(text("""INSERT INTO openturn.customer_fingerprints
            (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits)
            VALUES (:tenant_id,:workspace_id,:value,clock_timestamp(),clock_timestamp(),1)"""),
                  {**a.scope, "value": "a" * 64})
    with store.engine.begin() as c:
        context(c, b.scope, actor)
        assert c.execute(text("SELECT count(*) FROM openturn.customer_fingerprints")).scalar_one() == 0
        context(c, a.scope, actor)
        assert c.execute(text("SELECT count(*) FROM openturn.customer_fingerprints")).scalar_one() == 1
