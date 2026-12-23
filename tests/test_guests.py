"""Guest ownership and minimal public projections using actual restricted PostgreSQL roles."""

import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_auth import headers, login
from test_tenant_isolation import choose
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend.auth import digest
from backend.domain import uid
from backend.guests import Guests


def test_guest_bootstrap_does_not_grant_staff_access(restricted):
    _, auth, _ = restricted
    with TestClient(restricted[2].app, base_url=auth.config.origin) as client:
        response = client.get("/guest/csrf")
        assert response.status_code == 200
        assert response.json()["csrf"]
        assert "HttpOnly" in response.headers["set-cookie"]
        assert client.get("/api/state").status_code == 401


@pytest.fixture
def access(tenants, restricted):
    a, b, _, provider, _, _ = tenants
    store, auth, staff = restricted
    entries = []
    for owner in (a, b):
        entry = secrets.token_hex(16)
        entries.append(entry)
        with owner.engine.begin() as c:
            c.execute(
                text("""INSERT INTO openturn_auth.publications
                (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
                VALUES (:tenant_id,:workspace_id,:entry,true,true)"""),
                {**owner.scope, "entry": entry},
            )
    clients = []

    def browser():
        client = TestClient(staff.app, base_url=auth.config.origin)
        clients.append(client)
        response = client.get("/guest/csrf")
        assert response.status_code == 200
        return client

    yield a, b, auth, provider, staff, entries, browser
    for client in clients:
        client.close()
    with a.engine.begin() as c:
        c.execute(text("DELETE FROM openturn_auth.guest_sessions"))


def guest_headers(client):
    return {"Origin": str(client.base_url).rstrip("/"), "x-openturn-csrf": client.get("/guest/session").json()["csrf"]}


def command(client, entry, value, *, key=None, generation=None):
    if generation is None:
        generation = client.get("/public/" + entry + "/catalog").json()["generation"]
    return client.post(
        "/guest/" + entry + "/command",
        headers={**guest_headers(client), "idempotency-key": key or uid()},
        json={"generation": generation, "command": value},
    )


def joined(client, entry, *, key=None):
    response = command(client, entry, {"type": "join", "serviceId": "check"}, key=key)
    assert response.status_code == 200, response.text
    return response.json()["ticketId"]


def own(client, entry):
    r = client.get("/guest/" + entry + "/tickets")
    assert r.status_code == 200, r.text
    assert r.headers["x-openturn-entry"] == entry
    return r.json()


def staff_a(access):
    a, _, auth, _, staff, _, _ = access
    assert login(auth, staff).status_code == 200
    assert choose(auth, staff, a).status_code == 200
    return staff


def test_public_and_guest_projections_never_return_staff_state(access):
    a, _, _, _, _, entries, browser = access
    client = browser()
    entry = entries[0]
    board = client.get("/public/" + entry + "/board")
    assert board.status_code == 200, board.text
    data = board.json()
    assert set(data) == {"brand", "serving", "waitingCount"}
    with a.engine.begin() as c:  # The board carries its own business's name and colour, and nobody else's.
        named = c.execute(text("SELECT name FROM openturn.tenants WHERE tenant_id=:tenant_id"), a.scope).scalar_one()
    assert data["brand"] == {"name": named, "color": None}
    assert data["serving"] == [{"number": "OT-101", "status": "serving", "bay": "Bay 01"}]
    assert "Morgan" not in board.text and "Cycle tune-up" not in board.text
    catalog = client.get("/public/" + entry + "/catalog")
    assert catalog.status_code == 200
    assert set(catalog.json()) == {"brand", "generation", "now", "open", "close", "services", "availability",
                                   "timeZone", "bookingDays", "workspaceExpiresAt"}
    assert catalog.json()["brand"] == data["brand"]
    assert catalog.json()['timeZone'] == 'UTC' and catalog.json()['bookingDays'] == 30
    assert catalog.json()['workspaceExpiresAt'] == a.get()['expiresAt']
    ticket = joined(client, entry)
    mine = own(client, entry)
    assert [t["id"] for t in mine["tickets"]] == [ticket]
    assert "events" not in mine and "receipts" not in mine
    assert "actor" not in mine and "tenant_id" not in mine
    assert a.get()["tickets"][-1]["source"] == "customer"


def test_foreign_guest_cannot_read_cancel_checkin_or_recover_another_ticket(access):
    _, _, _, _, _, entries, browser = access
    first, other = browser(), browser()
    entry = entries[0]
    ticket = joined(first, entry)
    assert own(other, entry)["tickets"] == []
    for kind in ("cancel", "checkin"):
        denied = command(other, entry, {"type": kind, "ticketId": ticket, "ticketVersion": 1})
        assert denied.status_code == 404
    denied = other.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(other), json={})
    assert denied.status_code == 404
    assert own(first, entry)["tickets"][0]["status"] == "waiting"


def test_cross_tenant_ticket_and_offer_cannot_be_used_in_another_entry(access):
    a, b, _, _, _, entries, browser = access
    c = browser()
    ticket = joined(c, entries[0])
    before = b.get()
    denied = command(c, entries[1], {"type": "cancel", "ticketId": ticket, "ticketVersion": 1})
    assert denied.status_code == 404
    offers = c.get("/public/" + entries[0] + "/slots?service=check").json()["slots"]
    assert offers and set(offers[0]) == {"at", "offer", "bay"}
    assert command(c, entries[1], {"type": "book", "offer": offers[0]["offer"]}).status_code == 409
    assert b.get() == before
    assert len(a.get()["tickets"]) == 6


def test_guest_booking_checkin_cancel_and_retry_namespace(access):
    a, _, _, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    offer = c.get("/public/" + entry + "/slots?service=check").json()["slots"][0]
    key = uid()
    payload = {"type": "book", "offer": offer["offer"]}
    generation = c.get("/public/" + entry + "/catalog").json()["generation"]
    first = command(c, entry, payload, key=key, generation=generation)
    assert first.status_code == 200, first.text
    assert command(c, entry, payload, key=key, generation=generation).json() == first.json()
    assert command(c, entry, {"type": "join", "serviceId": "check"}, key=key, generation=generation).status_code == 409
    ticket = own(c, entry)["tickets"][0]
    assert ticket["status"] == "booked"
    # Move only the fictional business clock within its workspace to the arrival window.
    with a.atomic() as (conn, workspace, real):
        from backend.postgres import instant

        conn.execute(
            text(
                "UPDATE openturn.workspaces SET clock_at=:at,clock_base=:base "
                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"
            ),
            {**a.scope, "at": instant(offer["at"]), "base": instant(real)},
        )
    assert (
        command(c, entry, {"type": "checkin", "ticketId": ticket["id"], "ticketVersion": ticket["version"]}).status_code
        == 200
    )
    updated = own(c, entry)["tickets"][0]
    assert updated["status"] == "waiting"
    assert (
        command(
            c, entry, {"type": "cancel", "ticketId": updated["id"], "ticketVersion": updated["version"]}
        ).status_code
        == 200
    )
    assert own(c, entry)["tickets"][0]["status"] == "cancelled"


def test_recovery_link_is_ticket_scoped_reusable_rotates_and_is_revocable(access):
    _, _, auth, _, _, entries, browser = access
    first, other, third = browser(), browser(), browser()
    entry = entries[0]
    ticket = joined(first, entry)
    joined(first, entry)
    link = first.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(first), json={}).json()
    secret = link["secret"]
    cookie_name = Guests(auth).cookie
    old_cookie = other.cookies.get(cookie_name)
    for client in (other, third):
        r = client.post("/guest/claim", headers=guest_headers(client), json={"secret": secret})
        assert r.status_code == 200, r.text
        assert [t["id"] for t in own(client, entry)["tickets"]] == [ticket]
    rotated = other.cookies.get(cookie_name) != old_cookie
    assert rotated, "Guest cookie must rotate on claim"
    replacement = first.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(first), json={})
    assert replacement.status_code == 200
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 404
    staff = staff_a(access)
    assert staff.post(f"/api/tickets/{ticket}/revoke-guest", headers=headers(auth, staff), json={}).status_code == 200
    # The first browser retains its other ticket, but the revoked ticket disappears.
    assert ticket not in [t["id"] for t in own(first, entry)["tickets"]]
    assert own(other, entry)["tickets"] == []
    assert (
        other.post(
            "/guest/claim", headers=guest_headers(other), json={"secret": replacement.json()["secret"]}
        ).status_code
        == 404
    )


def test_desk_claim_is_single_use_and_works_without_public_opt_in(access):
    a, _, auth, _, _, entries, browser = access
    staff = staff_a(access)
    ticket = a.get()["tickets"][1]["id"]
    entry = entries[0]
    assert (
        staff.post(
            "/api/access", headers=headers(auth, staff), json={"guestEnabled": False, "boardEnabled": False}
        ).status_code
        == 403
    )
    # Explicit operator fixture disables entry; ordinary staff cannot publish.
    with a.engine.begin() as c:
        c.execute(
            text(
                "UPDATE openturn_auth.publications SET guest_enabled=false,board_enabled=false "
                "WHERE tenant_id=:tenant_id"
            ),
            a.scope,
        )
    issued = staff.post(f"/api/tickets/{ticket}/guest-link", headers=headers(auth, staff), json={})
    assert issued.status_code == 200, issued.text
    client, other = browser(), browser()
    assert client.get("/public/" + entry + "/catalog").status_code == 404
    secret = issued.json()["secret"]
    response = client.post("/guest/claim", headers=guest_headers(client), json={"secret": secret})
    assert response.status_code == 200, response.text
    info = own(client, entry)
    assert [t["id"] for t in info["tickets"]] == [ticket]
    assert info["expiresAt"] - info["serverNow"] > 15 * 60 * 1000
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 404
    assert (
        command(
            client, entry, {"type": "cancel", "ticketId": ticket, "ticketVersion": 1}, generation=info["generation"]
        ).status_code
        == 200
    )


@pytest.mark.parametrize("expiry", ["workspace", "session", "link"])
def test_expired_credentials_and_workspace_reveal_no_ticket(access, expiry):
    a, _, auth, _, _, entries, browser = access
    client, other = browser(), browser()
    entry = entries[0]
    ticket = joined(client, entry)
    secret = client.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(client), json={}).json()[
        "secret"
    ]
    with a.engine.begin() as c:
        if expiry == "link":
            c.execute(
                text(
                    "UPDATE openturn_auth.guest_links SET expires_at=clock_timestamp()-interval '1 second' WHERE digest=:d"
                ),
                {"d": digest(secret)},
            )
        elif expiry == "workspace":
            c.execute(
                text(
                    "UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval '1 second' WHERE tenant_id=:tenant_id"
                ),
                a.scope,
            )
        else:
            # Keep CHECK(created<expires) valid while expiring only this disposable guest.
            c.execute(
                text(
                    "UPDATE openturn_auth.guest_sessions SET created_at=clock_timestamp()-interval '2 days',expires_at=clock_timestamp()-interval '1 second' WHERE digest=:d"
                ),
                {"d": digest(client.cookies.get(Guests(auth).cookie))},
            )
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == (
        200 if expiry == "session" else 404
    )
    if expiry == "workspace":
        assert client.get("/public/" + entry + "/board").status_code == 404
        assert client.get("/guest/" + entry + "/tickets").status_code == 404
    if expiry == "session":
        assert client.get("/guest/" + entry + "/tickets").status_code == 401


def test_security_boundary_rejects_forged_fields_origin_and_number_recovery(access):
    _, _, _, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    generation = c.get("/public/" + entry + "/catalog").json()["generation"]
    bad = {"type": "join", "serviceId": "check", "source": "desk", "tenant_id": uid()}
    assert command(c, entry, bad, generation=generation).status_code == 422
    assert c.post("/guest/claim", headers=guest_headers(c), json={"secret": "OT-101"}).status_code == 422
    body = {"generation": generation, "command": {"type": "join", "serviceId": "check"}}
    assert (
        c.post(
            "/guest/" + entry + "/command",
            headers={"idempotency-key": uid(), "Origin": "https://foreign.test"},
            json=body,
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/guest/" + entry + "/command",
            headers={"idempotency-key": uid(), "Origin": str(c.base_url).rstrip("/")},
            json=body,
        ).status_code
        == 403
    )


def test_concurrent_claims_consume_a_desk_link_once(access):
    a, _, auth, _, _, entries, browser = access
    staff = staff_a(access)
    ticket = a.get()["tickets"][1]["id"]
    issued = staff.post(f"/api/tickets/{ticket}/guest-link", headers=headers(auth, staff), json={}).json()
    clients = [browser(), browser()]
    hs = [guest_headers(c) for c in clients]

    def claim(i):
        return clients[i].post("/guest/claim", headers=hs[i], json={"secret": issued["secret"]}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, range(2))) == [200, 404]


def test_legacy_workspaces_are_opted_out_and_only_admin_can_publish(access):
    a, _, auth, provider, staff, entries, browser = access
    c = browser()
    ticket = joined(c, entries[0])
    with a.engine.begin() as conn:
        conn.execute(text("DELETE FROM openturn_auth.publications WHERE tenant_id=:tenant_id"), a.scope)
    staff = staff_a(access)
    assert staff.get("/api/access").json() == {"entry": None, "guestEnabled": False, "boardEnabled": False}
    assert (
        staff.post(
            "/api/access", headers=headers(auth, staff), json={"guestEnabled": True, "boardEnabled": True}
        ).status_code
        == 403
    )
    from backend.auth import Auth

    Auth(a, auth.config, provider).provision(provider.subject, "admin")
    provider.aal, provider.factors = "aal2", (provider.factor,)
    assert login(auth, staff).status_code == 200
    assert choose(auth, staff, a).status_code == 200
    response = staff.post(
        "/api/access", headers=headers(auth, staff), json={"guestEnabled": True, "boardEnabled": False}
    )
    assert response.status_code == 200, response.text
    entry = response.json()["entry"]
    assert c.get("/public/" + entry + "/catalog").status_code == 200
    assert c.get("/public/" + entry + "/board").status_code == 404
    assert [t["id"] for t in own(c, entry)["tickets"]] == [ticket]
    assert (
        staff.post(
            "/api/access", headers=headers(auth, staff), json={"guestEnabled": False, "boardEnabled": True}
        ).status_code
        == 200
    )
    assert c.get("/public/" + entry + "/catalog").status_code == 404
    assert c.get("/public/" + entry + "/board").status_code == 200
    assert [t["id"] for t in own(c, entry)["tickets"]] == [ticket]


def test_revocation_precedes_guest_receipt_replay(access):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    key = uid()
    generation = c.get("/public/" + entry + "/catalog").json()["generation"]
    ticket = joined(c, entry, key=key)
    staff = staff_a(access)
    assert staff.post(f"/api/tickets/{ticket}/revoke-guest", headers=headers(auth, staff), json={}).status_code == 200
    before = a.get()
    assert command(c, entry, {"type": "join", "serviceId": "check"}, key=key, generation=generation).status_code == 404
    assert a.get() == before


def test_guest_cookies_links_and_receipts_do_not_store_raw_credentials(access):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    ticket = joined(c, entries[0])
    link = c.post(f"/guest/{entries[0]}/tickets/{ticket}/recovery", headers=guest_headers(c), json={}).json()
    cookie = c.cookies.get(Guests(auth).cookie)
    with a.engine.begin() as conn:
        for table in ("guest_sessions", "guest_links", "guest_receipts", "guest_grants"):
            raw = str(conn.execute(text(f"SELECT * FROM openturn_auth.{table}")).all())
            contains_secret = cookie in raw or link["secret"] in raw
            assert not contains_secret, "Raw bearer material persisted"
        g = conn.execute(
            text("SELECT digest FROM openturn_auth.guest_sessions WHERE digest=:d"), {"d": digest(cookie)}
        ).scalar_one()
        assert len(g) == 64


@pytest.mark.parametrize("principal", ["public", "guest"])
def test_rls_context_blocks_foreign_scope_and_service_administration(access, principal):
    a, b, auth, _, _, entries, browser = access
    c = browser()
    mine = joined(c, entries[0])
    cookie = c.cookies.get(Guests(auth).cookie)
    with a.engine.begin() as conn:
        guest = conn.execute(
            text("SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:d"), {"d": digest(cookie)}
        ).scalar_one()
    with (
        auth.store.engine.begin() as conn,
        auth.store.authorized(
            conn,
            None,
            scope=a.scope,
            guest_id=guest if principal == "guest" else None,
            public_id=entries[0] if principal == "public" else None,
        ),
    ):
        assert {str(x) for x in conn.execute(text("SELECT tenant_id FROM openturn.tickets")).scalars()} == {
            a.scope["tenant_id"]
        }
        assert conn.execute(text("UPDATE openturn.resources SET staffed=false")).rowcount == 0
        assert conn.execute(text("UPDATE openturn.services SET name='forbidden'")).rowcount == 0
        assert (
            conn.execute(
                text("UPDATE openturn.tickets SET version=version+1 WHERE ticket_id!=:mine"), {"mine": mine}
            ).rowcount
            == 0
        )
        assert (
            conn.execute(
                text("UPDATE openturn.workspaces SET version=version+1 WHERE tenant_id=:tenant"),
                {"tenant": b.scope["tenant_id"]},
            ).rowcount
            == 0
        )
        if principal == "public":
            assert conn.execute(text("UPDATE openturn.workspaces SET version=version+1")).rowcount == 0
        assert conn.execute(text("SELECT count(*) FROM openturn.command_receipts")).scalar_one() == 0


def test_guest_direct_context_cannot_change_workspace_lifetime_or_hours(access):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    joined(c, entries[0])
    with a.engine.begin() as conn:
        guest = conn.execute(
            text("SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:d"),
            {"d": digest(c.cookies.get(Guests(auth).cookie))},
        ).scalar_one()
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError) as error:
        with auth.store.engine.begin() as conn, auth.store.authorized(conn, None, scope=a.scope, guest_id=guest):
            conn.execute(text("UPDATE openturn.workspaces SET expires_at=expires_at+interval '1 day'"))
    assert error.value.orig.sqlstate == "23514"


def test_competing_guest_bookings_only_one_commits(access):
    _, _, _, _, _, entries, browser = access
    clients = [browser(), browser()]
    entry = entries[0]
    offer = clients[0].get("/public/" + entry + "/slots?service=check").json()["slots"][0]["offer"]
    generation = clients[0].get("/public/" + entry + "/catalog").json()["generation"]
    hs = [guest_headers(c) for c in clients]

    def book(i):
        return (
            clients[i]
            .post(
                "/guest/" + entry + "/command",
                headers={**hs[i], "idempotency-key": uid()},
                json={"generation": generation, "command": {"type": "book", "offer": offer}},
            )
            .status_code
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(book, range(2))) == [200, 409]


def test_guest_offer_tampering_and_expiry_rejected(access):
    _, _, auth, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    offer = c.get("/public/" + entry + "/slots?service=check").json()["slots"][0]["offer"]
    import json

    raw = auth.cipher.decrypt(offer.encode())
    payload = json.loads(raw)
    payload["issued"] -= 301000
    payload["until"] -= 301000
    expired = auth.cipher.encrypt(json.dumps(payload).encode()).decode()
    for bad in [expired, "not-an-offer"]:
        assert command(c, entry, {"type": "book", "offer": bad}).status_code == 409
    # Fernet metadata follows the web host's clock; authorization follows PostgreSQL time.
    skewed = auth.cipher.encrypt_at_time(raw, 1).decode()
    assert command(c, entry, {"type": "book", "offer": skewed}).status_code == 200


def test_generation_reset_cascades_rights_and_old_links(access):
    a, _, _, _, _, entries, browser = access
    c, other = browser(), browser()
    entry = entries[0]
    key = uid()
    ticket = joined(c, entry, key=key)
    generation = own(c, entry)["generation"]
    link = c.post(f"/guest/{entry}/tickets/{ticket}/recovery", headers=guest_headers(c), json={}).json()["secret"]
    a.reset(False)
    assert c.get("/guest/" + entry + "/tickets").status_code == 404
    assert command(c, entry, {"type": "join", "serviceId": "check"}, key=key, generation=generation).status_code == 404
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": link}).status_code == 404


def test_private_guest_cleanup_is_bounded_and_expiry_cascades_leave_neighbor_untouched(access):
    a, b, auth, _, _, entries, browser = access
    c = browser()
    ticket = joined(c, entries[0])
    before = b.get()
    link = c.post(f"/guest/{entries[0]}/tickets/{ticket}/recovery", headers=guest_headers(c), json={}).json()["secret"]
    a.expire()
    assert b.get() == before
    with a.engine.begin() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.guest_grants WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.guest_links WHERE digest=:d"), {"d": digest(link)}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.guest_receipts WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == 0
        )
    auth.sweep()


def test_durable_guest_receipt_resolves_a_real_lost_commit_ack(access, monkeypatch):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    key = uid()
    generation = c.get("/public/" + entry + "/catalog").json()["generation"]
    request_headers = {**guest_headers(c), "idempotency-key": key}
    body = {"generation": generation, "command": {"type": "join", "serviceId": "check"}}
    from psycopg import OperationalError
    from sqlalchemy import event

    original = auth.store.engine.dialect.do_commit
    written = False

    def track(_c, _cursor, statement, *_):
        nonlocal written
        if "INSERT INTO openturn_auth.guest_receipts" in statement:
            written = True

    def commit(connection):
        nonlocal written
        original(connection)
        if written:
            written = False
            raw = getattr(connection, "driver_connection", connection)
            raw.close()
            raise OperationalError("fictional lost acknowledgement")

    event.listen(auth.store.engine, "before_cursor_execute", track)
    before = len(a.get()["tickets"])
    try:
        with monkeypatch.context() as m:
            m.setattr(auth.store.engine.dialect, "do_commit", commit)
            response = c.post("/guest/" + entry + "/command", headers=request_headers, json=body)
            assert response.status_code == 503, response.text
            assert response.headers["retry-after"] == "1"
    finally:
        event.remove(auth.store.engine, "before_cursor_execute", track)
    retry = c.post("/guest/" + entry + "/command", headers=request_headers, json=body)
    assert retry.status_code == 200, retry.text
    assert len(a.get()["tickets"]) == before + 1
    assert [t["id"] for t in own(c, entry)["tickets"]] == [retry.json()["ticketId"]]


def test_revocation_while_guest_waits_for_workspace_prevents_mutation(access):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    entry = entries[0]
    ticket = joined(c, entry)
    generation = own(c, entry)["generation"]
    hs = {**guest_headers(c), "idempotency-key": uid()}
    from threading import Event

    from sqlalchemy import event

    waiting = Event()

    def track(_c, _cursor, statement, *_):
        if "FROM openturn.workspaces" in statement and "FOR UPDATE" in statement:
            waiting.set()

    event.listen(auth.store.engine, "before_cursor_execute", track)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with a.atomic() as (conn, _, _):
                future = pool.submit(
                    c.post,
                    "/guest/" + entry + "/command",
                    headers=hs,
                    json={
                        "generation": generation,
                        "command": {"type": "cancel", "ticketId": ticket, "ticketVersion": 1},
                    },
                )
                assert waiting.wait(5)
                conn.execute(
                    text(
                        "DELETE FROM openturn_auth.guest_grants WHERE tenant_id=:tenant_id "
                        "AND workspace_id=:workspace_id AND ticket_id=:ticket"
                    ),
                    {**a.scope, "ticket": ticket},
                )
            assert future.result(10).status_code == 404
    finally:
        event.remove(auth.store.engine, "before_cursor_execute", track)
    assert next(t for t in a.get()["tickets"] if t["id"] == ticket)["status"] == "waiting"


def test_guest_transaction_cannot_rebind_to_public_or_another_guest(access):
    a, _, auth, _, _, entries, browser = access
    c = browser()
    joined(c, entries[0])
    with a.engine.begin() as conn:
        guest = conn.execute(
            text("SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:d"),
            {"d": digest(c.cookies.get(Guests(auth).cookie))},
        ).scalar_one()
    with auth.store.engine.begin() as conn:
        with auth.store.authorized(conn, None, scope=a.scope, guest_id=guest):
            pass
        for values in ({"guest_id": uid()}, {"public_id": entries[0]}):
            with pytest.raises(ValueError, match="cannot change"):
                with auth.store.authorized(conn, None, scope=a.scope, **values):
                    pass


def test_admin_cannot_publish_after_real_workspace_cutoff(access):
    a, _, auth, provider, staff, _, _ = access
    from backend.auth import Auth

    Auth(a, auth.config, provider).provision(provider.subject, "admin")
    provider.aal, provider.factors = "aal2", (provider.factor,)
    assert login(auth, staff).status_code == 200
    assert choose(auth, staff, a).status_code == 200
    a.expire()
    response = staff.post(
        "/api/access", headers=headers(auth, staff), json={"guestEnabled": True, "boardEnabled": True}
    )
    assert response.status_code == 404


@pytest.mark.parametrize("principal", ["guest", "public"])
@pytest.mark.parametrize("rollback", [False, True])
def test_new_admission_settings_do_not_survive_pool_transaction_boundaries(access, principal, rollback):
    a, _, auth, _, _, entries, browser = access
    client = browser()
    joined(client, entries[0])
    with a.engine.begin() as c:
        guest = c.execute(
            text("SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:d"),
            {"d": digest(client.cookies.get(Guests(auth).cookie))},
        ).scalar_one()
    with auth.store.engine.connect() as c:
        transaction = c.begin()
        with auth.store.authorized(
            c,
            None,
            scope=a.scope,
            guest_id=guest if principal == "guest" else None,
            public_id=entries[0] if principal == "public" else None,
        ):
            assert c.execute(text("SELECT count(*) FROM openturn.tickets")).scalar_one() > 0
        transaction.rollback() if rollback else transaction.commit()
        with c.begin():
            assert c.execute(text("SELECT count(*) FROM openturn.tickets")).scalar_one() == 0
            for key in ("guest_id", "public_id", "claim_digest"):
                assert not c.execute(text("SELECT current_setting(:key,true)"), {"key": "openturn." + key}).scalar_one()


def test_https_guest_cookie_is_secure_host_only_and_not_a_staff_cookie(restricted):
    from dataclasses import replace

    from backend.app import create_app
    from backend.auth import Auth

    store, original, _ = restricted
    auth = Auth(store, replace(original.config, origin="https://testserver"), original.provider)
    with TestClient(create_app(store, auth=auth), base_url="https://testserver") as client:
        response = client.get("/guest/csrf")
        assert response.status_code == 200
        cookie = response.headers["set-cookie"]
        assert cookie.startswith("__Host-openturn-guest=") and "Secure" in cookie and "HttpOnly" in cookie
        assert "Path=/" in cookie and "Domain=" not in cookie
        assert client.get("/auth/session").status_code == 401
        assert client.get("/api/state").status_code == 401
