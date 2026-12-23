"""Hosted-service waitlist: its own store, a plain same-origin form post, abuse limits and the operator CLI."""
import pytest
from fastapi.testclient import TestClient

from backend import domain, storage, waitlist
from backend.app import create_app
from backend.storage import SandboxRegistry
from backend.waitlist import WaitlistStore, cell, clean

REAL = 1792575000000
ORIGIN = "https://demo.example.com"
LOOPBACK = ("127.0.0.1", 40000)
PASSWORD = "correct horse battery"
GOOD = {"email": " Ada@Example.COM ", "business": "  Harbor   Cycle ", "interest": "hosted-yearly", "consent": "yes"}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in ("OPENTURN_DEMO_ORIGIN", "OPENTURN_DEMO_PASSWORD", "OPENTURN_RUNTIME", "OPENTURN_AUTH_MODE",
                "OPENTURN_STORE", "OPENTURN_WAITLIST_DB", "OPENTURN_DB"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(domain, "timestamp", lambda: REAL)
    monkeypatch.setattr(storage, "timestamp", lambda: REAL)
    monkeypatch.setattr(waitlist, "timestamp", lambda: REAL)
    adapter = SandboxRegistry(tmp_path / "sandboxes.sqlite", max_active=50, per_peer_hour=20)
    yield adapter
    adapter.close()


def listed(registry):
    store = WaitlistStore(registry.path.parent / "waitlist.sqlite")
    try:
        return store.rows()
    finally:
        store.close()


def hosted(registry, monkeypatch, *, password=None, visitor="198.51.100.7"):
    """A browser on the public origin, through the same-machine tunnel."""
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    if password:
        monkeypatch.setenv("OPENTURN_DEMO_PASSWORD", password)
    client = TestClient(create_app(registry), base_url=ORIGIN, client=LOOPBACK, follow_redirects=False)
    client.headers.update({"cf-connecting-ip": visitor})
    return client


def join(client, data=GOOD, origin=ORIGIN, **headers):
    return client.post("/waitlist", data=data, headers={"origin": origin, **headers})


# Store and validation

def test_clean_normalizes_and_requires_consent():
    assert clean(GOOD) == ("ada@example.com", "Harbor Cycle", "hosted-yearly")
    for broken, message in [({"email": "not-an-email"}, "valid email"), ({"email": "a@b"}, "valid email"),
                            ({"email": "a b@example.com"}, "valid email"), ({"email": "x" * 250 + "@example.com"}, "valid email"),
                            ({"business": "x" * 81}, "business name"), ({"business": "a\x07b"}, "business name"),
                            ({"interest": "lifetime"}, "interested"), ({"consent": ""}, "Tick the box")]:
        with pytest.raises(waitlist.Invalid, match=message):
            clean({**GOOD, **broken})


def test_store_updates_a_repeat_address_and_caps_the_list(tmp_path):
    store = WaitlistStore(tmp_path / "w.sqlite", max_rows=2)
    try:
        store.join("a@example.com", "", "setup")
        store.join("a@example.com", "Shop", "hosted-monthly")  # Same outcome as a first sign-up.
        assert [(r["email"], r["business"], r["interest"]) for r in store.rows()] == [("a@example.com", "Shop", "hosted-monthly")]
        store.join("b@example.com", "", "setup")
        with pytest.raises(domain.RuleError) as full:
            store.join("c@example.com", "", "setup")
        assert full.value.status == 503
        store.join("b@example.com", "", "hosted-yearly")  # A listed address can still update when full.
        assert store.remove(" A@Example.com ") and not store.remove("a@example.com")
        assert [r["email"] for r in store.rows()] == ["b@example.com"]
    finally:
        store.close()


def test_export_keeps_spreadsheet_formulas_inert(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENTURN_WAITLIST_DB", str(tmp_path / "w.sqlite"))
    store = WaitlistStore(tmp_path / "w.sqlite")
    store.join("=cmd@example.com", "=HYPERLINK(\"http://x\")", "setup")
    store.close()
    assert waitlist.main(["export"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "email,business,interest,created_at,consented_at"
    assert out[1].startswith("'=cmd@example.com,\"'=HYPERLINK(") and cell("+1") == "'+1" and cell("ok") == "ok"
    assert waitlist.main(["remove", "=CMD@example.com"]) == 0 and waitlist.main(["remove", "=cmd@example.com"]) == 1
    with pytest.raises(SystemExit):
        waitlist.main(["remove"])


def test_cli_default_path_sits_next_to_the_demo_database(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENTURN_DB", str(tmp_path / "data" / "openturn.sqlite"))
    assert waitlist.default_path() == tmp_path / "data" / "waitlist.sqlite"
    monkeypatch.setenv("OPENTURN_WAITLIST_DB", str(tmp_path / "elsewhere.sqlite"))
    assert waitlist.default_path() == tmp_path / "elsewhere.sqlite"


# The form post

def test_hosted_visitor_joins_and_sees_the_thank_you_page(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    done = join(client)
    assert done.status_code == 200 and "You're on the list" in done.text and "<script" not in done.text
    assert done.headers["referrer-policy"] == "same-origin" and "set-cookie" not in done.headers
    assert 'href="/privacy"' in done.text  # The notice that says how the sign-up is kept.
    assert [(r["email"], r["business"], r["interest"]) for r in listed(registry)] == [
        ("ada@example.com", "Harbor Cycle", "hosted-yearly")]
    assert client.get("/waitlist").headers["location"] == "/welcome#waitlist"
    assert client.head("/waitlist").status_code == 303
    assert client.put("/waitlist", headers={"origin": ORIGIN}).status_code == 405


def test_local_loopback_form_post_works(registry):
    client = TestClient(create_app(registry), client=LOOPBACK)
    assert client.post("/waitlist", data=GOOD, headers={"origin": "http://testserver"}).status_code == 200
    assert len(listed(registry)) == 1


def test_signups_survive_demo_expiry_and_sandbox_deletion(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    join(client)
    monkeypatch.setattr(storage, "timestamp", lambda: REAL + storage.SANDBOX_LIFETIME + 1)
    registry.delete_expired()
    assert len(listed(registry)) == 1


def test_only_a_same_origin_form_post_is_accepted(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    assert join(client, origin="null").status_code == 403  # A no-referrer document's form post.
    assert join(client, origin="https://evil.example").status_code == 403
    assert client.post("/waitlist", data=GOOD).status_code == 403  # No Origin at all.
    assert join(client, **{"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post("/waitlist", json=GOOD, headers={"origin": ORIGIN}).status_code == 415
    assert client.post("/waitlist?x=1", data=GOOD, headers={"origin": ORIGIN}).status_code == 400
    big = "email=a%40example.com&business=" + "x" * waitlist.BODY_LIMIT
    assert client.post("/waitlist", content=big.encode(), headers={
        "origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}).status_code == 413
    assert join(client, data={**GOOD, "extra": "1"}).status_code == 400
    assert client.post("/waitlist", content=b"email=a&email=b", headers={
        "origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}).status_code == 400
    assert listed(registry) == []


def test_invalid_input_returns_the_form_with_values_kept_and_escaped(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    page = join(client, data={**GOOD, "consent": "", "business": '<b>"Shop"</b>'})
    assert page.status_code == 400 and "Tick the box" in page.text and "<script" not in page.text
    assert 'value="ada@example.com"' not in page.text and 'value=" Ada@Example.COM "' in page.text
    assert "&lt;b&gt;&quot;Shop&quot;&lt;/b&gt;" in page.text and "<b>" not in page.text
    assert 'value="hosted-yearly" checked' in page.text
    assert listed(registry) == []


def test_a_filled_honeypot_looks_successful_but_stores_nothing(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    page = join(client, data={**GOOD, "website": "spam.example"})
    assert page.status_code == 200 and "You're on the list" in page.text
    assert listed(registry) == []


def test_signups_are_limited_per_visitor_address(registry, monkeypatch):
    client = hosted(registry, monkeypatch)
    for n in range(waitlist.PER_PEER):
        assert join(client, data={**GOOD, "email": f"p{n}@example.com"}).status_code == 200
    blocked = join(client, data={**GOOD, "email": "late@example.com"})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0 and "<script" not in blocked.text
    other = hosted(registry, monkeypatch, visitor="198.51.100.8")
    assert join(other, data={**GOOD, "email": "other@example.com"}).status_code == 200
    assert len(listed(registry)) == waitlist.PER_PEER + 1


def test_a_full_list_asks_visitors_to_email_instead(registry, monkeypatch):
    monkeypatch.setattr(waitlist, "MAX_ROWS", 1)
    client = hosted(registry, monkeypatch)
    assert join(client).status_code == 200
    full = join(client, data={**GOOD, "email": "second@example.com"})
    assert full.status_code == 503 and "help@hunteinvest.com" in full.text
    assert [r["email"] for r in listed(registry)] == ["ada@example.com"]


def test_the_password_gate_does_not_block_the_waitlist(registry, monkeypatch):
    client = hosted(registry, monkeypatch, password=PASSWORD)
    assert client.get("/?view=overview").headers["location"] == "/demo-login"
    assert join(client).status_code == 200 and len(listed(registry)) == 1
    assert client.get("/welcome").headers["referrer-policy"] == "same-origin"


def test_no_waitlist_without_the_sandbox_demo(tmp_path, monkeypatch):
    # A single explicit store (not the sandbox registry) has nowhere to keep sign-ups,
    # so the welcome page offers the email link instead of a form that cannot work.
    from backend.storage import SQLiteStore
    store = SQLiteStore(tmp_path / "single.sqlite")
    try:
        client = TestClient(create_app(store), client=LOOPBACK)
        assert client.post("/waitlist", data=GOOD, headers={"origin": "http://testserver"}).status_code == 404
        assert not (tmp_path / "waitlist.sqlite").exists()
        page = client.get("/welcome").text
        assert 'action="/waitlist"' not in page and 'id="waitlist"' not in page and 'href="#waitlist"' not in page
        assert page.count('href="mailto:help@hunteinvest.com?subject=OpenTurn%20hosted%20waitlist">Join the hosted waitlist') == 2
        assert "waitlist:start" not in page and "<script" not in page
    finally:
        store.close()


def test_the_welcome_page_offers_the_form_beside_the_sandbox_demo(registry, monkeypatch):
    for client in (TestClient(create_app(registry), client=LOOPBACK), hosted(registry, monkeypatch)):
        page = client.get("/welcome").text
        assert 'action="/waitlist"' in page and page.count('href="#waitlist"') == 2
        assert "subject=OpenTurn%20hosted%20waitlist" not in page


def test_email_refuses_control_characters():
    for bad in ("a\x00b@example.com", "a\x01b@example.com", "a\x7fb@example.com", "a\x1f@example.com"):
        with pytest.raises(waitlist.Invalid, match="valid email"):
            clean({**GOOD, "email": bad})
