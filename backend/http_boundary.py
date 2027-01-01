"""ASGI request limits and uniform redacted errors, including early rejection paths."""

import asyncio
import ipaddress
import json
import os
import re
from urllib.parse import parse_qs, parse_qsl, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, Response

from .abuse import PEER
from .demo_hosting import (
    DEMO_ENTRY,
    LOGIN_BODY_LIMIT,
    LOGIN_PATH,
    LOOPBACK_HOSTS,
    PUBLIC_PAGES,
    WELCOME_PATH,
    DemoHosting,
    client_address,
    is_loopback,
    login_page,
)
from .domain import RuleError
from .stop import PATH as STOP
from .text import say
from .waitlist import ANCHOR as WAITLIST_ANCHOR
from .waitlist import BODY_LIMIT as WAITLIST_BODY_LIMIT
from .waitlist import FIELDS as WAITLIST_FIELDS
from .waitlist import PATH as WAITLIST_PATH
from .waitlist import Invalid
from .waitlist import Limiter as WaitlistLimiter
from .waitlist import clean as clean_waitlist
from .waitlist import page as waitlist_page

BODY_LIMIT = 16_384
AGENTS = "/mcp"  # Where outside agents connect; see mcp.py.
# Where an app that signs in is approved, introduces itself and gets its tokens; see connect.py.
CONNECT, REGISTER, TOKENS = "/connect", "/connect/register", "/connect/token"
HOOK = re.compile(r"/hooks/[a-z0-9_-]{1,40}")
STOP_BODY_LIMIT = 512
BODY_SECONDS = 5
HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
}
# Cloudflare Web Analytics injects its beacon at the edge. Opt-in only, so a self-hosted install
# never allows a third-party script unless its operator chooses to.
CLOUDFLARE_ANALYTICS = "OPENTURN_CSP_CLOUDFLARE_ANALYTICS"


def security_headers():
    value = os.environ.get(CLOUDFLARE_ANALYTICS, "0")
    if value not in {"0", "1"}:
        raise ValueError(f"{CLOUDFLARE_ANALYTICS} must be 0 or 1.")
    if value == "0":
        return dict(HEADERS)
    csp = HEADERS["content-security-policy"].replace(
        "connect-src 'self'", "script-src 'self' https://static.cloudflareinsights.com; "
        "connect-src 'self' https://cloudflareinsights.com")
    return {**HEADERS, "content-security-policy": csp}
SINGLE = {
    "host",
    "origin",
    "content-length",
    "content-type",
    "content-encoding",
    "transfer-encoding",
    "authorization",
    "idempotency-key",
    "x-openturn-csrf",
    "x-openturn-demo",
    "cookie",
    "sec-fetch-site",
    "x-openturn-client",
    "mcp-protocol-version",
    "mcp-method",
    "mcp-name",
}
# Set by the self-hosted proxy on every request, replacing anything a visitor sent under this name.
VISITOR = "x-openturn-client"


def visitor(value):
    """One visitor for rate limits. An IPv6 network counts once: its holder can pick any address inside it."""
    address = client_address(value)
    if address is None or ":" not in address:
        return address
    parsed = ipaddress.ip_address(address.partition("%")[0])
    return str(parsed.ipv4_mapped or ipaddress.ip_network((parsed, 64), strict=False))


def reject(message=None, status=400):
    raise RuleError(say("request.malformed") if message is None else message, status)


def object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            reject()
        result[key] = value
    return result


def authority(value):
    try:
        u = urlsplit("//" + value)
        port = u.port
        if not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
            reject()
        return u.hostname.lower(), port
    except ValueError:
        reject()


class Boundary:
    def __init__(self, app, auth=None, demo=None, waitlist=None, headers=None):
        self.app, self.auth = app, auth
        # Closed-preview demo hosting; never consulted when an auth adapter is present.
        self.demo = (demo or DemoHosting()) if auth is None else DemoHosting()
        # Hosted-service waitlist: local demo runtime only, never beside an auth adapter.
        self.waitlist = waitlist if auth is None else None
        self.waitlist_limiter = WaitlistLimiter()
        self.headers = headers if headers is not None else security_headers()
        from .runtime import profile, trusted_proxy
        self.hosted = profile() != "local"  # TLS ends in front of this process.
        self.proxy = trusted_proxy()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False
        overrides = {}

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.decode().lower() not in HEADERS]
                message = {**message, "headers": headers + [(k.encode(), v.encode())
                                                             for k, v in {**self.headers, **overrides}.items()]}
            await send(message)

        # Until public ingress provenance is verified, do not assign peer identity from proxy headers.
        # Self-hosted mode has exactly one verified proxy, whose header replaces this address below.
        peer = (scope.get("client") or ("unknown", 0))[0]
        if self.hosted and not self.proxy:
            peer = 'hosted-private'
            scope = {**scope, 'client': (peer, 0)}
        context = PEER.set(peer)
        proxied = False
        try:
            headers = {}
            raw = scope.get("headers", [])
            if len(raw) > 64 or sum(len(k) + len(v) for k, v in raw) > 16_384:
                reject(say("request.headers.large"), 431)
            for key, value in raw:
                k = key.decode("latin1").lower()
                if len(value) > 4096:
                    reject(say("request.headers.large"), 431)
                if any(x < 32 or x == 127 for x in value) or k in SINGLE and k in headers:
                    reject()
                headers[k] = value.decode("latin1")
            host = headers.get("host", "")
            hostname, port = authority(host)
            probe = (scope['method'] == 'GET' and scope['path'] in {'/health', '/ready'}
                     and not scope.get('query_string'))
            if self.auth:
                expected = self.auth.config.origin
                target = urlsplit(expected)
                expected_port = target.port or (443 if target.scheme == "https" else 80)
                scheme = target.scheme if self.hosted else scope['scheme']
                probe_host = probe and hostname in {'127.0.0.1', 'localhost', '::1'} and (
                    port or 80) == (scope.get('server') or ('', 80))[1]
                if not probe_host and (hostname, port or (443 if scheme == "https" else 80)) != (target.hostname, expected_port):
                    reject(say("request.host.configured"), 403)
                if self.proxy and not (probe_host and is_loopback(peer)):
                    if client_address(peer) != self.proxy:
                        reject(say("request.proxy.required"), 403)
                    peer = visitor(headers.get(VISITOR))
                    if not peer:
                        reject(say("request.proxy.address"), 403)
                    scope = {**scope, "client": (peer, 0)}
                    PEER.set(peer)
                # Local validation stays loopback-only; the hosted origin requires private ingress/IAM.
                if not self.hosted and hostname not in {"127.0.0.1", "localhost", "::1", "testserver"}:
                    reject(say("request.host.loopback_validation"), 403)
            elif hostname in LOOPBACK_HOSTS:
                server_port = (scope.get("server") or ("", 80))[1]
                if (port or 80) != server_port:
                    reject(say("request.port.configured"), 403)
                expected = scope["scheme"] + "://" + host
            elif self.demo.accepts(hostname, port) and is_loopback(peer):
                # Same-machine tunnel on the configured origin: the only place proxy headers are trusted.
                peer = client_address(headers.get("cf-connecting-ip"))
                if not peer or sum(key.lower() == b"cf-connecting-ip" for key, _ in raw) != 1:
                    reject(say("request.proxy.address"), 403)
                scope = {**scope, "client": (peer, 0), "scheme": "https"}
                PEER.set(peer)
                expected, proxied = self.demo.origin, True
            else:
                reject(say("request.host.loopback_demo"), 403)
            path, query = scope["path"], scope.get("query_string", b"")
            # An app's ID is its own signed description, so the approval page's address is longer than others.
            if len(scope.get("raw_path", path.encode())) + len(query) > (8192 if path == CONNECT else 2048):
                reject(say("request.target.large"), 414)
            if b"%" in query and re.search(rb"%(?![0-9a-fA-F]{2})", query):
                reject()
            if path.startswith(("/api/", "/guest/", "/auth/", "/public/")):
                try:
                    pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, errors="strict")
                except (ValueError, UnicodeError):
                    reject()
                allowed = (
                    {"service", "ignore", 'day'} if path == "/api/slots" else {"service", "day"} if path.startswith('/public/') and path.endswith("/slots")
                    else {'year', 'month'} if path=='/api/calendar' or path.startswith('/public/') and path.endswith('/calendar')
                    else {"cursor", "limit"} if path == "/api/events" else set()
                )
                if len({k for k, _ in pairs}) != len(pairs) or any(k not in allowed or len(v) > 512 for k, v in pairs):
                    reject(say("request.query.invalid"), 422)
            if path.startswith(("/guest/", "/public/")):
                part = path.split("/")[2]
                if part not in {"csrf", "session", "logout", "claim"} and not re.fullmatch("[a-f0-9]{32}", part):
                    reject(say("guest.unavailable"), 404)
            method = scope["method"]
            # An emailed stop link: a signed capability checked in its route. Its page posts a plain form,
            # and a mail app's one-click request has no browser origin at all.
            stop = bool(self.auth and STOP.fullmatch(path))
            if stop:
                overrides["referrer-policy"] = "same-origin"  # So the page's own form post keeps its Origin.
            if self.demo.origin and method == "GET" and path == "/" and not query:
                # Hosted preview: the bare address is the welcome page. The demo is entered from there.
                return await Response(status_code=303, headers={"Location": WELCOME_PATH})(scope, receive, safe_send)
            if path in {WELCOME_PATH, WAITLIST_PATH}:
                # The welcome page posts a plain waitlist form; same-origin keeps that post's real Origin.
                overrides["referrer-policy"] = "same-origin"
            if path == WAITLIST_PATH:
                # Public like /welcome, before the password gate: a plain form cannot send the demo header.
                if self.waitlist is None:
                    reject(say("request.not_found"), 404)
                return await self.join_waitlist(scope, receive, safe_send, headers, expected, peer, query)
            if self.demo.password and not probe and not (method == "GET" and path in PUBLIC_PAGES):
                if path == LOGIN_PATH:
                    # Under no-referrer a browser form post sends "Origin: null", which the strict
                    # Origin check below would refuse. Same-origin keeps the real Origin on this page only.
                    overrides["referrer-policy"] = "same-origin"
                    return await self.demo_login(scope, receive, safe_send, headers, expected, peer)
                if not self.demo.signed_in(headers.get("cookie")):
                    page = method == "GET" and not path.startswith(("/api/", "/assets/"))
                    response = (Response(status_code=303, headers={"Location": LOGIN_PATH}) if page
                                else JSONResponse({"error": say("signin.demo.required")}, status_code=401))
                    return await response(scope, receive, safe_send)
            if method not in {"GET", "HEAD", "OPTIONS"}:
                origin = headers.get("origin")
                if proxied and origin != expected:
                    reject(say("request.origin"), 403)
                # A provider's delivery callback is the one unauthenticated write: it has no browser origin and
                # is verified by its signature in the route. A request that does carry an Origin is not one.
                # An agent's request is not a browser's either: its key is checked in the route, and no cookie counts.
                hook = bool(self.auth and method == "POST" and origin is None
                            and (HOOK.fullmatch(path) or stop or path in {AGENTS, REGISTER, TOKENS}))
                if not hook and (self.auth and origin != expected or origin is not None and origin != expected):
                    reject(say("request.origin"), 403)
                if headers.get("sec-fetch-site") == "cross-site":
                    reject(say("request.origin"), 403)
                if not self.auth and headers.get("x-openturn-demo") != "local":
                    reject(say("request.demo.header"), 403)
            if self.auth and not probe:
                await run_in_threadpool(self.auth.budgets.peer, peer, path, method)
            if "transfer-encoding" in headers and "content-length" in headers:
                reject()
            length = headers.get("content-length")
            if length is not None and not re.fullmatch("[0-9]{1,8}", length):
                reject()
            if length and int(length) > BODY_LIMIT:
                reject(say("request.body.large"), 413)
            if headers.get("content-encoding", "identity").lower() != "identity":
                reject(say("request.encoding"), 415)
            data = bytearray()
            async with asyncio.timeout(BODY_SECONDS):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        reject()
                    chunk = message.get("body", b"")
                    if len(data) + len(chunk) > BODY_LIMIT:
                        reject(say("request.body.large"), 413)
                    data.extend(chunk)
                    if not message.get("more_body", False):
                        break
            if length is not None and len(data) != int(length):
                reject()
            if stop and method == "POST":
                kind = headers.get("content-type", "").split(";")[0].strip().lower()
                if len(data) > STOP_BODY_LIMIT or data and kind != "application/x-www-form-urlencoded":
                    reject(say("request.encoding"), 415)
            elif path == TOKENS and self.auth:
                if headers.get("content-type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
                    reject(say("request.encoding"), 415)
            elif data:
                if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                    reject(say("request.json"), 415)
                try:
                    json.loads(data.decode("utf8"), object_pairs_hook=object_pairs, parse_constant=lambda _: reject())
                except (ValueError, UnicodeError, RecursionError):
                    reject()
            elif method not in {"GET", "HEAD", "OPTIONS"} and self.auth:
                if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                    reject(say("request.json"), 415)
            sent_body = False

            async def replay():
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": bytes(data), "more_body": False}
                return await receive()

            await self.app(scope, replay, safe_send)
        except TimeoutError:
            if not started:
                await JSONResponse({"error": say("request.body.timeout")}, status_code=408)(scope, receive, safe_send)
        except RuleError as error:
            if not started:
                retry = getattr(error, "retry_after", 1)
                headers = {"Retry-After": str(retry)} if error.status in {429, 503} else {}
                if getattr(error, "definitive", False):
                    headers["X-OpenTurn-Outcome"] = "rejected"
                await JSONResponse(
                    {"error": str(error)},
                    status_code=error.status,
                    headers=headers,
                )(scope, receive, safe_send)
        except Exception:
            # Do not let the outer server log a raw exception containing invalid input/SQL/provider material.
            if not started:
                await JSONResponse({"error": say("request.failed")}, status_code=500)(
                    scope, receive, safe_send
                )
        finally:
            PEER.reset(context)

    async def demo_login(self, scope, receive, send, headers, expected, peer):
        """Shared-password sign-in for the closed preview. A plain form post: no script, no JSON."""
        method = scope["method"]
        if method in {"GET", "HEAD"}:
            return await HTMLResponse(login_page())(scope, receive, send)
        if method != "POST":
            reject(say("request.method"), 405)
        if headers.get("origin") != expected or headers.get("sec-fetch-site") == "cross-site":
            reject(say("request.origin"), 403)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            reject(say("request.form"), 415)
        if "transfer-encoding" in headers or not re.fullmatch("[0-9]{1,4}", headers.get("content-length", "")):
            reject()
        if int(headers["content-length"]) > LOGIN_BODY_LIMIT:
            reject(say("request.body.large"), 413)
        wait = self.demo.limiter.admit(peer)
        if wait:
            return await HTMLResponse(login_page(say("limit.demo.attempts")),
                                      status_code=429, headers={"Retry-After": str(wait)})(scope, receive, send)
        data = bytearray()
        async with asyncio.timeout(BODY_SECONDS):
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    reject()
                data.extend(message.get("body", b""))
                if len(data) > LOGIN_BODY_LIMIT:
                    reject(say("request.body.large"), 413)
                if not message.get("more_body", False):
                    break
        try:
            fields = parse_qs(data.decode("utf8"), keep_blank_values=True, strict_parsing=True, max_num_fields=4)
        except (ValueError, UnicodeError):
            reject()
        candidates = fields.get("password", [])
        if len(candidates) == 1 and self.demo.password_matches(candidates[0]):
            self.demo.limiter.succeeded(peer)
            return await Response(status_code=303, headers={"Location": DEMO_ENTRY, "Set-Cookie": self.demo.gate_cookie})(
                scope, receive, send)
        await HTMLResponse(login_page(say("signin.demo.password.wrong")), status_code=401)(scope, receive, send)

    async def join_waitlist(self, scope, receive, send, headers, expected, peer, query):
        """Hosted-service waitlist sign-up from the welcome page. A plain form post: no script, no JSON."""
        method = scope["method"]
        if method in {"GET", "HEAD"}:
            return await Response(status_code=303, headers={"Location": WAITLIST_ANCHOR})(scope, receive, send)
        if method != "POST":
            reject(say("request.method"), 405)
        if query:
            reject()
        if headers.get("origin") != expected or headers.get("sec-fetch-site") == "cross-site":
            reject(say("request.origin"), 403)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            reject(say("request.form"), 415)
        if "transfer-encoding" in headers or not re.fullmatch("[0-9]{1,4}", headers.get("content-length", "")):
            reject()
        if int(headers["content-length"]) > WAITLIST_BODY_LIMIT:
            reject(say("request.body.large"), 413)
        wait = self.waitlist_limiter.admit(peer)
        if wait:
            return await HTMLResponse(waitlist_page(message=say("limit.waitlist.signups")),
                                      status_code=429, headers={"Retry-After": str(wait)})(scope, receive, send)
        data = bytearray()
        async with asyncio.timeout(BODY_SECONDS):
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    reject()
                data.extend(message.get("body", b""))
                if len(data) > WAITLIST_BODY_LIMIT:
                    reject(say("request.body.large"), 413)
                if not message.get("more_body", False):
                    break
        if len(data) != int(headers["content-length"]):
            reject()
        try:
            parsed = parse_qs(data.decode("utf8"), keep_blank_values=True, strict_parsing=bool(data),
                              max_num_fields=len(WAITLIST_FIELDS))
        except (ValueError, UnicodeError):
            reject()
        if set(parsed) - WAITLIST_FIELDS or any(len(values) != 1 for values in parsed.values()):
            reject()
        fields = {key: values[0] for key, values in parsed.items()}
        if fields.get("website"):
            # A filled honeypot: answer exactly as a real sign-up would, and store nothing.
            return await HTMLResponse(waitlist_page(done=True))(scope, receive, send)
        try:
            email, business, interest = clean_waitlist(fields)
        except Invalid as error:
            return await HTMLResponse(waitlist_page(message=str(error), values=fields), status_code=400)(
                scope, receive, send)
        try:
            await run_in_threadpool(self.waitlist.join, email, business, interest)
        except RuleError as error:
            if error.status != 503:
                raise
            return await HTMLResponse(
                waitlist_page(message=say("limit.waitlist.full"),
                              values=fields), status_code=503, headers={"Retry-After": "3600"})(scope, receive, send)
        await HTMLResponse(waitlist_page(done=True))(scope, receive, send)
