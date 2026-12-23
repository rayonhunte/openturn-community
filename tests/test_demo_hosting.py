"""Closed-preview hosting of the sandbox demo: configured origin, loopback-only proxy trust,
the optional shared-password gate and configurable sandbox limits."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import demo_hosting, domain, storage
from backend.app import create_app
from backend.storage import SandboxRegistry

REAL = 1792575000000
ORIGIN = "https://demo.example.com"
HOST = "demo.example.com"
LOOPBACK = ("127.0.0.1", 40000)
REMOTE = ("203.0.113.9", 40000)
PASSWORD = "correct horse battery"
DEMO = {"x-openturn-demo": "local"}
SAMPLE = {"template": "sample", "seed": True}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in ("OPENTURN_DEMO_ORIGIN", "OPENTURN_DEMO_PASSWORD", "OPENTURN_SANDBOX_MAX_ACTIVE",
                "OPENTURN_SANDBOX_PER_PEER_HOUR", "OPENTURN_RUNTIME", "OPENTURN_AUTH_MODE", "OPENTURN_STORE"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(domain, "timestamp", lambda: REAL)
    monkeypatch.setattr(storage, "timestamp", lambda: REAL)
    adapter = SandboxRegistry(tmp_path / "sandboxes.sqlite", max_active=50, per_peer_hour=2)
    yield adapter
    adapter.close()


def proxied(registry, peer=LOOPBACK, visitor="198.51.100.7"):
    """A browser reaching the app through the tunnel: plain HTTP from the peer, public Host."""
    client = TestClient(create_app(registry), client=peer)
    client.headers.update({"host": HOST, "cf-connecting-ip": visitor})
    return client


def write(client, path="/api/sandboxes", body=SAMPLE, **headers):
    return client.post(path, headers={**DEMO, "origin": ORIGIN, **headers}, json=body)


def test_configured_origin_is_accepted_through_the_loopback_proxy(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = proxied(registry)
    assert client.get("/api/sandbox").json() == {"role": "none"}
    response = write(client)
    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()
    assert "httponly" in response.headers["set-cookie"].lower()


def test_wrong_host_or_origin_is_refused(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = proxied(registry)
    assert client.get("/api/sandbox", headers={"host": "evil.example.com"}).status_code == 403
    assert client.get("/api/sandbox", headers={"host": HOST + ":8080"}).status_code == 403
    assert write(client, origin="https://evil.example.com").status_code == 403
    assert write(client, origin="http://demo.example.com").status_code == 403
    missing = client.post("/api/sandboxes", headers=DEMO, json=SAMPLE)
    assert missing.status_code == 403
    assert missing.json()["error"] == "Same-origin request required."


def test_public_host_is_refused_when_no_origin_is_configured(registry):
    client = proxied(registry)
    response = client.get("/api/sandbox")
    assert response.status_code == 403
    assert response.json()["error"] == "Loopback demo host required."


def test_loopback_keeps_working_with_and_without_the_origin(registry, monkeypatch):
    for configured in (False, True):
        if configured:
            monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
        client = TestClient(create_app(registry), client=LOOPBACK)
        response = client.post("/api/sandboxes", headers=DEMO, json=SAMPLE)
        assert response.status_code == 200
        assert "secure" not in response.headers["set-cookie"].lower()
        assert client.get("/api/sandbox").json()["role"] == "owner"


def test_proxy_headers_from_a_non_loopback_peer_are_ignored(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = proxied(registry, peer=REMOTE)
    client.headers.update({"x-forwarded-proto": "https", "x-forwarded-for": "198.51.100.7"})
    assert client.get("/api/sandbox").status_code == 403
    assert write(client).status_code == 403


def test_forwarded_proto_alone_never_marks_the_cookie_secure(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = TestClient(create_app(registry), client=LOOPBACK)
    response = client.post("/api/sandboxes", json=SAMPLE,
                           headers={**DEMO, "x-forwarded-proto": "https", "cf-connecting-ip": "198.51.100.7"})
    assert response.status_code == 200
    assert "secure" not in response.headers["set-cookie"].lower()


def test_proxied_requests_need_a_valid_client_address(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = TestClient(create_app(registry), client=LOOPBACK)
    assert client.get("/api/sandbox", headers={"host": HOST}).status_code == 403
    assert client.get("/api/sandbox", headers={"host": HOST, "cf-connecting-ip": "not-an-ip"}).status_code == 403
    assert client.get("/api/sandbox", headers={"host": HOST, "cf-connecting-ip": "2001:db8::1"}).status_code == 200


def test_creation_limit_is_counted_per_visitor_address(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    first = proxied(registry, visitor="198.51.100.7")
    assert [write(first).status_code for _ in range(3)] == [200, 200, 429]
    second = proxied(registry, visitor="198.51.100.8")
    assert write(second).status_code == 200
    assert write(proxied(registry, visitor="198.51.100.7")).status_code == 429


def test_loopback_limit_ignores_a_spoofed_visitor_address(registry):
    statuses = []
    for index in range(3):
        client = TestClient(create_app(registry), client=LOOPBACK)
        statuses.append(client.post("/api/sandboxes", json=SAMPLE,
                                    headers={**DEMO, "cf-connecting-ip": f"198.51.100.{index}"}).status_code)
    assert statuses == [200, 200, 429]


def gated(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    monkeypatch.setenv("OPENTURN_DEMO_PASSWORD", PASSWORD)
    client = TestClient(create_app(registry), base_url=ORIGIN, client=LOOPBACK, follow_redirects=False)
    client.headers.update({"cf-connecting-ip": "198.51.100.7"})
    return client


def sign_in(client, password=PASSWORD, origin=ORIGIN):
    return client.post("/demo-login", data={"password": password}, headers={"origin": origin})


def test_password_gate_blocks_until_signed_in(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    page = client.get("/?view=overview")
    assert page.status_code == 303 and page.headers["location"] == "/demo-login"
    assert client.get("/api/sandbox").status_code == 401
    assert client.get("/assets/main.js").status_code == 401
    assert write(client).status_code == 401
    assert client.get("/health").status_code == 200
    form = client.get("/demo-login")
    assert form.status_code == 200 and 'type="password"' in form.text and "<script" not in form.text

    done = sign_in(client)
    assert done.status_code == 303 and done.headers["location"] == "/?view=overview"
    cookie = done.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=lax"))
    assert PASSWORD not in done.headers["set-cookie"]
    assert client.get("/api/sandbox").json() == {"role": "none"}
    assert write(client).status_code == 200


def test_sign_in_page_lets_a_browser_form_send_its_real_origin(registry, monkeypatch):
    # A native form post from a no-referrer document carries "Origin: null" and would be refused.
    client = gated(registry, monkeypatch)
    assert client.get("/demo-login").headers["referrer-policy"] == "same-origin"
    assert sign_in(client, "wrong password!").headers["referrer-policy"] == "same-origin"
    assert sign_in(client, origin="null").status_code == 403
    assert client.get("/health").headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/sandbox").headers["referrer-policy"] == "no-referrer"
    sign_in(client)
    assert client.get("/api/sandbox").headers["referrer-policy"] == "no-referrer"


def test_hosted_root_opens_the_welcome_page_first(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = proxied(registry)
    client.follow_redirects = False
    root = client.get("/")
    assert root.status_code == 303 and root.headers["location"] == "/welcome"
    welcome = client.get("/welcome")
    assert welcome.status_code == 200 and "<script" not in welcome.text
    # On the hosted site "Try the demo" must not point back at the bare root, which is the welcome page.
    assert 'href="/"' not in welcome.text and welcome.text.count('href="/?view=overview">Try the demo') >= 3
    app = client.get("/?view=overview")
    assert app.status_code == 200 and 'id="root"' in app.text
    # A visitor who already has a demo org still gets the welcome page at the bare address.
    assert write(client).status_code == 200
    assert client.get("/").headers["location"] == "/welcome"
    assert client.get("/?view=customer").status_code == 200


def test_hosted_root_with_the_password_gate_leads_through_welcome_to_sign_in(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    assert client.get("/").headers["location"] == "/welcome"
    assert client.get("/welcome").status_code == 200
    assert client.get("/?view=overview").headers["location"] == "/demo-login"
    assert sign_in(client).headers["location"] == "/?view=overview"
    assert client.get("/?view=overview").status_code == 200
    assert client.get("/").headers["location"] == "/welcome"


def test_privacy_notice_is_public_while_the_demo_stays_gated(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    page = client.get("/privacy")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "Privacy notice" in page.text and "set-cookie" not in page.headers
    # Only that exact page, and only for reading.
    for path in ("/privacy/", "/Privacy"):
        assert client.get(path).status_code == 303, path
    assert client.post("/privacy", headers={**DEMO, "origin": ORIGIN}, json={}).status_code == 401
    assert client.get("/?view=overview").headers["location"] == "/demo-login"


def test_license_is_public_while_the_demo_stays_gated(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    page = client.get("/license")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/plain")
    assert "Copyright (C) 2026 Rayon Hunte\n" in page.text and "set-cookie" not in page.headers
    for path in ("/license/", "/License"):
        assert client.get(path).status_code == 303, path
    assert client.post("/license", headers={**DEMO, "origin": ORIGIN}, json={}).status_code == 401
    assert client.get("/api/config").status_code == 401


def test_local_demo_root_and_welcome_links_are_unchanged(registry):
    client = TestClient(create_app(registry), client=LOOPBACK, follow_redirects=False)
    root = client.get("/")
    assert root.status_code == 200 and 'id="root"' in root.text
    assert 'href="/">Try the demo' in client.get("/welcome").text


def test_welcome_page_is_public_while_the_demo_stays_gated(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    page = client.get("/welcome")
    assert page.status_code == 200 and "Try the demo" in page.text
    # Same-origin so the page's waitlist form post carries its real Origin; links out are mailto only.
    assert page.headers["referrer-policy"] == "same-origin" and "set-cookie" not in page.headers
    assert client.head("/welcome").status_code == 401
    assert 'href="/welcome"' in client.get("/demo-login").text
    # Only that exact page, and only for reading: everything else still needs the gate cookie.
    for path in ("/", "/welcome/", "/welcome/x", "/Welcome"):
        assert client.get(path).status_code == 303, path
    assert client.post("/welcome", headers={**DEMO, "origin": ORIGIN}, json={}).status_code == 401
    for path in ("/api/sandbox", "/api/state", "/assets/main.js", "/api/config"):
        assert client.get(path).status_code == 401, path
    assert write(client).status_code == 401


def test_longest_allowed_password_fits_the_sign_in_form(registry, monkeypatch):
    # 200 four-byte characters percent-encode to 2,409 bytes; an accepted password must be usable.
    password = "🔑" * demo_hosting.PASSWORD_MAX
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    monkeypatch.setenv("OPENTURN_DEMO_PASSWORD", password)
    client = TestClient(create_app(registry), base_url=ORIGIN, client=LOOPBACK, follow_redirects=False)
    client.headers.update({"cf-connecting-ip": "198.51.100.7"})
    assert sign_in(client, password).status_code == 303
    assert client.get("/api/sandbox").status_code == 200
    oversized = client.post("/demo-login", content=b"password=" + b"a" * demo_hosting.LOGIN_BODY_LIMIT,
                            headers={"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"})
    assert oversized.status_code == 413


def test_password_gate_rejects_forged_cookies_and_cross_site_sign_in(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    client.cookies.set("openturn_demo_gate", "0" * 64)
    assert client.get("/api/sandbox").status_code == 401
    client.cookies.clear()
    assert sign_in(client, origin="https://evil.example.com").status_code == 403
    assert client.post("/demo-login", data={"password": PASSWORD}).status_code == 403
    assert client.get("/api/sandbox").status_code == 401


def test_wrong_passwords_are_rejected_then_rate_limited(registry, monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(demo_hosting, "monotonic", lambda: now["t"])
    client = gated(registry, monkeypatch)
    for _ in range(demo_hosting.LOGIN_ATTEMPTS):
        wrong = sign_in(client, "wrong password!")
        assert wrong.status_code == 401 and "set-cookie" not in wrong.headers
    limited = sign_in(client)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    assert client.get("/api/sandbox").status_code == 401
    other = gated(registry, monkeypatch)
    other.headers.update({"cf-connecting-ip": "198.51.100.99"})
    assert sign_in(other, "wrong password!").status_code == 401
    now["t"] += demo_hosting.LOGIN_WINDOW_SECONDS + 1
    assert sign_in(client).status_code == 303


def test_parallel_guesses_cannot_outrun_the_attempt_limit(monkeypatch):
    monkeypatch.setattr(demo_hosting, "monotonic", lambda: 1000.0)
    limiter = demo_hosting.LoginLimiter()
    admitted = [limiter.admit("198.51.100.7") for _ in range(demo_hosting.LOGIN_ATTEMPTS + 3)]
    assert admitted[:demo_hosting.LOGIN_ATTEMPTS] == [0] * demo_hosting.LOGIN_ATTEMPTS
    assert all(wait > 0 for wait in admitted[demo_hosting.LOGIN_ATTEMPTS:])
    limiter.succeeded("198.51.100.7")
    assert limiter.admit("198.51.100.7") == 0
    assert limiter.admit("198.51.100.8") == 0


def test_gate_covers_every_method_and_near_miss_path(registry, monkeypatch):
    client = gated(registry, monkeypatch)
    assert client.head("/").status_code == 401
    assert client.options("/api/state").status_code == 401
    assert client.get("/health?x=1").status_code == 303
    assert client.head("/health").status_code == 401
    assert client.get("/demo-login/").status_code == 303
    assert client.put("/demo-login", headers={"origin": ORIGIN}).status_code == 405


def test_uppercase_origin_setting_is_normalized(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", "https://Demo.Example.com:443")
    assert write(proxied(registry)).status_code == 200


def test_duplicate_proxy_client_address_is_refused(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = TestClient(create_app(registry), client=LOOPBACK)
    response = client.get("/api/sandbox", headers=[("host", HOST), ("cf-connecting-ip", "198.51.100.7"),
                                                   ("cf-connecting-ip", "198.51.100.8")])
    assert response.status_code == 403


def test_gate_is_off_without_a_password(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    client = proxied(registry)
    assert client.get("/api/sandbox").status_code == 200
    assert client.get("/demo-login").status_code == 404


@pytest.mark.parametrize("value", [
    "http://demo.example.com", "https://demo.example.com/", "https://demo.example.com/path",
    "https://user@demo.example.com", "https://user:pw@demo.example.com", "https://demo.example.com?x=1",
    "https://demo.example.com#x", "demo.example.com", "https://", "https://demo.example.com:notaport",
    "https://127.0.0.1", "https://localhost", "https://[2001:db8::1]", "https://203.0.113.5",
    "https://demo.example.com.", "https://demo.example.com:0", "https://demo.example.com\t", " https://demo.example.com",
    "https://demo", "https://demo_x.example.com",
])
def test_invalid_origin_refuses_to_start(registry, monkeypatch, value):
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", value)
    with pytest.raises(ValueError):
        create_app(registry)


def test_password_needs_an_origin_and_a_minimum_length(registry, monkeypatch):
    monkeypatch.setenv("OPENTURN_DEMO_PASSWORD", PASSWORD)
    with pytest.raises(ValueError):
        create_app(registry)
    monkeypatch.setenv("OPENTURN_DEMO_ORIGIN", ORIGIN)
    monkeypatch.setenv("OPENTURN_DEMO_PASSWORD", "short")
    with pytest.raises(ValueError):
        create_app(registry)


@pytest.mark.parametrize("variable,value", [("OPENTURN_DEMO_ORIGIN", ORIGIN), ("OPENTURN_DEMO_PASSWORD", PASSWORD)])
def test_demo_hosting_variables_are_refused_outside_the_local_demo(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError):
        demo_hosting.DemoHosting.from_environment(auth_mode="secure", hosted=False)
    with pytest.raises(ValueError):
        demo_hosting.DemoHosting.from_environment(auth_mode="demo", hosted=True)
    monkeypatch.setenv("OPENTURN_AUTH_MODE", "secure")
    with pytest.raises(ValueError):
        create_app()


def test_secure_boundary_never_uses_demo_hosting_settings():
    from backend.http_boundary import Boundary
    configured = demo_hosting.DemoHosting("https://demo.example.com", "demo.example.com", 443, PASSWORD)

    class Runtime:
        config = None
    boundary = Boundary(lambda *_: None, auth=Runtime(), demo=configured)
    assert boundary.demo.origin is None and boundary.demo.password is None
    assert not boundary.demo.accepts("demo.example.com", None)


def test_sandbox_limits_come_from_the_environment(tmp_path, monkeypatch):
    assert demo_hosting.sandbox_limits() == {"max_active": 200, "per_peer_hour": 20}
    monkeypatch.setenv("OPENTURN_SANDBOX_MAX_ACTIVE", "25")
    monkeypatch.setenv("OPENTURN_SANDBOX_PER_PEER_HOUR", "3")
    assert demo_hosting.sandbox_limits() == {"max_active": 25, "per_peer_hour": 3}
    monkeypatch.setenv("OPENTURN_DB", str(tmp_path / "limits.sqlite"))
    with TestClient(create_app(), client=LOOPBACK) as client:
        statuses = [TestClient(client.app, client=LOOPBACK).post("/api/sandboxes", headers=DEMO, json=SAMPLE).status_code
                    for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    for bad in ("0", "-1", "many", "1000001"):
        monkeypatch.setenv("OPENTURN_SANDBOX_MAX_ACTIVE", bad)
        with pytest.raises(ValueError):
            demo_hosting.sandbox_limits()


def test_dockerfile_demo_target_leaves_secure_defaults_alone():
    text = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    stages = re.findall(r"^FROM \S+ AS (\w+)$", text, re.M)
    assert stages[-1] == "web", "the default (last) image target must stay the secure web image"
    assert "demo" in stages
    runtime = text.split("AS runtime", 1)[1].split("\nFROM ", 1)[0]
    assert "OPENTURN_RUNTIME=hosted-private" in runtime and "OPENTURN_AUTH_MODE=secure" in runtime
    assert "OPENTURN_STORE=postgres" in runtime and "OPENTURN_DEMO" not in runtime
    # The image serves the static pages itself, so each one must be copied in.
    for page in ("web/index.html", "web/landing.html", "web/privacy.html"):
        assert f"COPY {page} ./{page}" in text, page
    demo = text.split("AS demo", 1)[1].split("\nFROM ", 1)[0]
    for setting in ("OPENTURN_RUNTIME=local", "OPENTURN_AUTH_MODE=demo", "OPENTURN_STORE=sqlite",
                    "OPENTURN_DB=/data/openturn.sqlite", "OPENTURN_HOST=127.0.0.1"):
        assert setting in demo
    assert "0.0.0.0" not in demo
