"""Closed-preview hosting for the fictional sandbox demo only (local runtime, demo auth).

One public HTTPS origin may be configured for a same-machine tunnel. Proxy headers are
trusted only from a loopback TCP peer on that origin. An optional shared password adds a
simple gate. None of this applies to secure or hosted-private execution."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from html import escape
from time import monotonic
from urllib.parse import urlsplit

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
GATE_COOKIE = "openturn_demo_gate"
GATE_SECONDS = 7 * 24 * 60 * 60
LOGIN_PATH = "/demo-login"
# Static, script-free pages with no demo data; readable without the shared password.
PUBLIC_PAGES = {"/welcome", "/privacy", "/license"}
# On the hosted preview the bare address opens the welcome page; the demo itself is entered here.
WELCOME_PATH = "/welcome"
DEMO_ENTRY = "/?view=overview"
LOGIN_ATTEMPTS = 5
LOGIN_GLOBAL_ATTEMPTS = 60
LOGIN_WINDOW_SECONDS = 300
# A form post percent-encodes UTF-8: up to 12 bytes per character, so 200 characters need 2,409 bytes.
LOGIN_BODY_LIMIT = 4096
PASSWORD_MIN, PASSWORD_MAX = 12, 200


def is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def client_address(value: str | None) -> str | None:
    """A syntactically valid IP from the trusted proxy, normalized; otherwise None."""
    try:
        return str(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


HOSTNAME = re.compile(r"(?=.{4,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")


def parse_origin(value: str) -> tuple[str, str, int]:
    """Exactly https://dns-name[:port]. The stored form must equal what a browser sends as Origin."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("OPENTURN_DEMO_ORIGIN is invalid.") from None
    host = (parsed.hostname or "").lower()
    normalized = f"https://{host}" + (f":{port}" if port not in (None, 443) else "")
    # A DNS name only: no IP literals, loopback names, trailing dot, credentials, path or whitespace.
    if (not HOSTNAME.fullmatch(host) or host in LOOPBACK_HOSTS or client_address(host) or port == 0
            or value.lower() not in {normalized, f"https://{host}:443"}):
        raise ValueError("OPENTURN_DEMO_ORIGIN must be https://host with no path, query or credentials.")
    return normalized, host, port or 443


class LoginLimiter:
    """Sign-in attempts per client and overall, in a sliding window. In-memory, one worker.
    An attempt is reserved before the password is read, so parallel guesses cannot outrun the limit."""

    def __init__(self):
        self._attempts: dict[str, deque] = {}
        self._all: deque = deque()
        self._lock = threading.Lock()

    @staticmethod
    def _trim(window: deque, now: float) -> None:
        while window and window[0] <= now - LOGIN_WINDOW_SECONDS:
            window.popleft()

    def admit(self, peer: str) -> int:
        """Reserve one attempt. Returns 0 when admitted, otherwise seconds to wait."""
        now = monotonic()
        with self._lock:
            self._trim(self._all, now)
            for key in list(self._attempts):
                self._trim(self._attempts[key], now)
                if not self._attempts[key]:
                    del self._attempts[key]
            own = self._attempts.get(peer, ())
            blocked = own if len(own) >= LOGIN_ATTEMPTS else self._all if len(self._all) >= LOGIN_GLOBAL_ATTEMPTS else None
            if blocked:
                return max(1, int(blocked[0] + LOGIN_WINDOW_SECONDS - now) + 1)
            self._attempts.setdefault(peer, deque()).append(now)
            self._all.append(now)
            return 0

    def succeeded(self, peer: str) -> None:
        """A correct password does not count against the client or the group."""
        with self._lock:
            own = self._attempts.get(peer)
            if own:
                stamp = own.pop()
                if not own:
                    del self._attempts[peer]
                try:
                    self._all.remove(stamp)
                except ValueError:
                    pass


@dataclass(frozen=True)
class DemoHosting:
    origin: str | None = None
    host: str | None = None
    port: int = 443
    password: str | None = field(default=None, repr=False)
    limiter: LoginLimiter = field(default_factory=LoginLimiter, repr=False, compare=False)

    @classmethod
    def from_environment(cls, *, auth_mode: str, hosted: bool) -> DemoHosting:
        origin, password = os.environ.get("OPENTURN_DEMO_ORIGIN"), os.environ.get("OPENTURN_DEMO_PASSWORD")
        if origin is None and password is None:
            return cls()
        if auth_mode != "demo" or hosted:
            raise ValueError("Demo hosting settings are only allowed for the local fictional demo.")
        if origin is None:
            raise ValueError("OPENTURN_DEMO_PASSWORD requires OPENTURN_DEMO_ORIGIN.")
        normalized, host, port = parse_origin(origin)
        if password is not None and not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            raise ValueError(f"OPENTURN_DEMO_PASSWORD must be {PASSWORD_MIN} to {PASSWORD_MAX} characters.")
        return cls(normalized, host, port, password)

    def accepts(self, hostname: str, port: int | None) -> bool:
        return bool(self.origin) and (hostname, port or 443) == (self.host, self.port)

    @property
    def gate_token(self) -> str:
        # Derived, so it survives restarts and is revoked by changing the password.
        return hmac.new(self.password.encode(), b"openturn-demo-gate-v1", hashlib.sha256).hexdigest()

    def signed_in(self, cookie_header: str | None) -> bool:
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == GATE_COOKIE and hmac.compare_digest(value.encode(), self.gate_token.encode()):
                return True
        return False

    def password_matches(self, candidate: str) -> bool:
        # Hash both sides so the constant-time comparison always sees equal lengths.
        return hmac.compare_digest(hashlib.sha256(candidate.encode()).digest(),
                                   hashlib.sha256(self.password.encode()).digest())

    @property
    def gate_cookie(self) -> str:
        return f"{GATE_COOKIE}={self.gate_token}; Max-Age={GATE_SECONDS}; Path=/; HttpOnly; Secure; SameSite=Lax"


def sandbox_limits() -> dict[str, int]:
    def read(name: str, default: int, maximum: int) -> int:
        raw = os.environ.get(name)
        if raw is None:
            return default
        if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= maximum:
            raise ValueError(f"{name} must be a whole number from 1 to {maximum}.")
        return int(raw)
    return {"max_active": read("OPENTURN_SANDBOX_MAX_ACTIVE", 200, 10_000),
            "per_peer_hour": read("OPENTURN_SANDBOX_PER_PEER_HOUR", 20, 1_000)}


def login_page(message: str = "") -> str:
    note = f'<p role="alert" class="e">{escape(message)}</p>' if message else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
        "<title>OpenTurn demo · early access</title><style>"
        "body{font-family:Inter,Segoe UI,Arial,sans-serif;background:#f6f7f4;color:#253b35;margin:0;"
        "min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px}"
        "main{background:#fff;border:1px solid #e2e7dc;border-radius:12px;padding:32px;max-width:380px;width:100%}"
        "h1{font-size:22px;margin:0 0 8px}p{font-size:14px;line-height:1.6;color:#4c5d50;margin:0 0 16px}"
        "label{display:block;font-size:14px;font-weight:600;margin-bottom:6px}"
        "input{width:100%;box-sizing:border-box;font-size:16px;padding:11px;border:1px solid #6b7c6b;border-radius:6px}"
        "button{margin-top:16px;width:100%;min-height:44px;font-size:15px;font-weight:600;color:#fff;"
        "background:#1c5847;border:0;border-radius:6px;cursor:pointer}"
        "input:focus-visible,button:focus-visible{outline:3px solid #174d40;outline-offset:3px}"
        ".e{color:#87402b;font-weight:600}a{color:#1c5847}</style></head><body><main>"
        "<h1>OpenTurn early-access demo</h1>"
        "<p>This preview is for invited testers. It uses fictional data only. "
        '<a href="/welcome">About OpenTurn</a></p>'
        f'{note}<form method="post" action="{LOGIN_PATH}">'
        '<label for="password">Access password</label>'
        '<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>'
        "<button>Enter the demo</button></form></main></body></html>"
    )
