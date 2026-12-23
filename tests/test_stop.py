"""Phase 2 slice 3: the signed stop link in every email, through the real restricted API role."""


import pytest

pytest.importorskip("psycopg")
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_contacts import add
from test_contacts import capture as capture
from test_guests import access as access
from test_guests import joined
from test_outbox import rows
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import stop
from backend.app import create_app
from backend.domain import uid

KEY = b"s" * 32
FORM = {"content-type": "application/x-www-form-urlencoded"}
ONE_CLICK = "List-Unsubscribe=One-Click"


def link(owner, ticket, key=KEY):
    return "/stop/" + stop.token(key, owner.scope["tenant_id"], owner.scope["workspace_id"], ticket)


@pytest.fixture
def site(capture, restricted, monkeypatch):
    """The secure app with stop links configured, and one ticket whose guest has added an email."""
    a, b, guest, entries, ticket, _, browser = capture
    assert add(guest, entries[0], ticket).status_code == 200
    store, service, _ = restricted
    monkeypatch.setenv("OPENTURN_STOP_KEY", KEY.decode())
    with TestClient(create_app(store, auth=service), base_url=service.config.origin) as client:
        yield a, b, client, ticket, entries, browser, service
    with a.engine.begin() as c:
        c.execute(text("DELETE FROM openturn_auth.throttles"))


def test_a_token_names_one_ticket_is_stable_and_cannot_be_altered_or_forged():
    ids = (uid(), uid(), uid())
    value = stop.token(KEY, *ids)
    assert value == stop.token(KEY, *ids) and stop.TOKEN.fullmatch(value) and stop.PATH.fullmatch("/stop/" + value)
    assert stop.read(KEY, value) == dict(zip(stop.FIELDS, ids, strict=True))
    assert stop.read(b"t" * 32, value) is None
    assert stop.token(KEY, ids[0], ids[1], uid()) != value
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    for position in (0, 30, 63, 65, 100, len(value) - 1):
        # Every other character at this position, including ones that differ only in a signature's unused bits.
        for other in alphabet.replace(value[position], ""):
            assert stop.read(KEY, value[:position] + other + value[position + 1:]) is None, (position, other)
    for bad in ("", ".", value[:-1], value + "A", value.replace(".", ""), value.replace(".", "/"), None, 7,
                "A" * 64 + "." + "A" * 43):
        assert stop.read(KEY, bad) is None
    with pytest.raises(ValueError):
        stop.token(KEY, ids[0], ids[1], "not-a-uuid")


def test_the_key_is_optional_but_never_short(monkeypatch):
    monkeypatch.delenv("OPENTURN_STOP_KEY", raising=False)
    assert stop.key_from_environment() is None
    monkeypatch.setenv("OPENTURN_STOP_KEY", "short")
    with pytest.raises(ValueError) as caught:
        stop.key_from_environment()
    assert "short" not in str(caught.value)


def test_opening_the_link_shows_one_button_changes_nothing_and_reveals_nothing(site):
    a, _, client, ticket, *_ = site
    response = client.get(link(a, ticket))
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert response.headers["referrer-policy"] == "same-origin" and "no-store" in response.headers["cache-control"]
    assert '<form method="post">' in response.text and "<script" not in response.text
    assert ticket not in response.text and "example.test" not in response.text
    forged = client.get(link(a, ticket, b"t" * 32))
    assert (forged.status_code, forged.text) == (200, response.text)
    assert len(rows(a, "ticket_contacts")) == 1


def test_a_mail_apps_one_click_request_deletes_that_tickets_address_and_messages_only(site):
    a, _, client, ticket, entries, browser, _ = site
    other_guest = browser()
    other = joined(other_guest, entries[0])
    assert add(other_guest, entries[0], other, "other@example.test").status_code == 200
    assert len(rows(a, "ticket_contacts")) == 2 and len(rows(a)) == 2
    response = client.post(link(a, ticket), content=ONE_CLICK, headers=FORM)  # No Origin, no cookie.
    assert response.status_code == 200 and "Email updates stopped" in response.text
    (contact,) = rows(a, "ticket_contacts")
    (message,) = rows(a)
    assert str(contact["ticket_id"]) == other and str(message["ticket_id"]) == other
    # Used again, forged, or for a ticket that never existed: the same answer and nothing else changes.
    for path in (link(a, ticket), link(a, other, b"t" * 32), link(a, uid())):
        again = client.post(path, content=ONE_CLICK, headers=FORM)
        assert (again.status_code, again.text) == (200, response.text)
    assert len(rows(a, "ticket_contacts")) == 1


def test_the_pages_own_button_works_and_another_sites_form_does_not(site):
    a, _, client, ticket, _, _, service = site
    for headers in ({"Origin": "https://elsewhere.example.test"}, {"Origin": "null"},
                    {"Origin": service.config.origin, "sec-fetch-site": "cross-site"}):
        assert client.post(link(a, ticket), headers={**FORM, **headers}).status_code == 403
    assert len(rows(a, "ticket_contacts")) == 1
    assert client.post(link(a, ticket), headers={**FORM, "Origin": service.config.origin}).status_code == 200
    assert rows(a, "ticket_contacts") == []


def test_only_a_small_form_body_is_accepted(site):
    a, _, client, ticket, *_ = site
    assert client.post(link(a, ticket), content='{"a":1}', headers={"content-type": "application/json"}).status_code == 415
    assert client.post(link(a, ticket), content="x" * 513, headers=FORM).status_code == 415
    assert client.post(link(a, ticket), content="x" * 20_000, headers=FORM).status_code == 413
    assert len(rows(a, "ticket_contacts")) == 1
    assert client.post(link(a, ticket)).status_code == 200  # An empty body is fine.


def test_anything_that_is_not_a_well_formed_link_is_not_exempt(site):
    a, _, client, ticket, *_ = site
    whole = link(a, ticket)
    assert client.post(whole[:-1], content=ONE_CLICK, headers=FORM).status_code == 403
    assert client.post(whole + "/extra", content=ONE_CLICK, headers=FORM).status_code == 403
    assert client.post("/api/command", content=ONE_CLICK, headers=FORM).status_code == 403
    assert client.get("/stop/short").text == client.get(whole).text  # Opening any link shows the same page.
    assert len(rows(a, "ticket_contacts")) == 1


def test_without_a_key_there_is_no_stop_route(capture, restricted):
    a, _, guest, entries, ticket, *_ = capture
    assert add(guest, entries[0], ticket).status_code == 200
    plain = restricted[2]
    assert plain.get(link(a, ticket)).status_code == 404
    assert plain.post(link(a, ticket), content=ONE_CLICK, headers=FORM).status_code == 404
    assert len(rows(a, "ticket_contacts")) == 1


def test_one_network_peer_can_try_only_so_many_links(site, window_start):
    a, _, client, ticket, *_ = site
    codes = [client.post(link(a, uid()), content=ONE_CLICK, headers=FORM).status_code for _ in range(31)]
    assert codes == [200] * 30 + [429]
    assert len(rows(a, "ticket_contacts")) == 1


def test_the_database_lets_a_stop_reach_only_the_named_ticket(site, restricted):
    a, b, _, ticket, entries, browser, _ = site
    other_guest = browser()
    other = joined(other_guest, entries[0])
    assert add(other_guest, entries[0], other, "other@example.test").status_code == 200
    store = restricted[0]

    def attempt(scope, named):
        with store.engine.begin() as c:
            c.execute(text("""SELECT set_config('openturn.tenant_id',:tenant_id,true),
                set_config('openturn.workspace_id',:workspace_id,true),
                set_config('openturn.stop_ticket',:ticket,true)"""), {**scope, "ticket": named})
            seen = c.execute(text("SELECT count(*) FROM openturn.ticket_contacts")).scalar_one()
            gone = c.execute(text("DELETE FROM openturn.ticket_contacts")).rowcount  # No filter at all.
            messages = c.execute(text("SELECT count(*) FROM openturn.outbox_messages")).scalar_one()
        return seen, gone, messages

    assert attempt(a.scope, "") == (0, 0, 0)
    assert attempt(b.scope, ticket) == (0, 0, 0), "another business's scope"
    assert attempt(a.scope, uid()) == (0, 0, 0)
    assert len(rows(a, "ticket_contacts")) == 2
    assert attempt(a.scope, ticket) == (1, 1, 0), "exactly the named row, and no way to read its messages"
    (left,) = rows(a, "ticket_contacts")
    assert str(left["ticket_id"]) == other
