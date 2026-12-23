"""Supabase identity adapter. No browser SDK, global user client or application roles."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

import httpx
import jwt

from .domain import RuleError
from .text import say


@dataclass(frozen=True)
class Identity:
    subject: str
    session: str
    aal: str
    expires: int
    factors: tuple[str, ...]
    access: str = field(repr=False)
    refresh: str = field(repr=False)


class IdentityProvider(Protocol):
    issuer: str

    def login(self, email: str, password: str) -> Identity: ...
    def renew(self, refresh: str) -> Identity: ...
    def logout(self, access: str, everywhere: bool) -> None: ...
    def enroll(self, access: str) -> dict: ...
    def verify(self, access: str, factor: str, code: str, refresh: str) -> Identity: ...


class SupabaseProvider:
    def __init__(self, url: str, issuer: str, publishable_key: str, *, transport=None):
        self.url, self.issuer, self.key = url.rstrip('/'), issuer, publishable_key
        self.transport = transport
        self._keys = {}
        self._keys_until = 0
        self._key_lock = threading.Lock()

    def request(self, method, path, *, access=None, body=None, params=None):
        headers = {"apikey": self.key}
        if access:
            headers["Authorization"] = f"Bearer {access}"
        try:
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False,
                              transport=self.transport) as client:
                response = client.request(method, self.url + path, headers=headers, json=body, params=params)
            if response.status_code == 429:
                raise RuleError(say("limit.signin.attempts"), 429)
            if response.status_code >= 500 or response.is_redirect:
                raise RuleError(say("signin.unavailable"), 503)
            if response.status_code >= 400:
                raise RuleError(say("signin.failed.operator"), 401)
            return response.json() if response.content else {}
        except (httpx.HTTPError, ValueError):
            raise RuleError(say("signin.unavailable"), 503) from None

    def claims(self, access):
        try:
            header = jwt.get_unverified_header(access)
            # Supabase asymmetric signing keys only. Never accept a token-selected URL/algorithm.
            if header.get("alg") not in {"ES256", "RS256"} or not isinstance(header.get("kid"), str):
                raise ValueError
            with self._key_lock:
                if time.monotonic() >= self._keys_until or header["kid"] not in self._keys:
                    data = self.request("GET", "/.well-known/jwks.json")
                    self._keys = {k["kid"]: jwt.PyJWK(k) for k in data["keys"]
                                  if k.get("alg") in {"ES256", "RS256"} and k.get("use", "sig") == "sig"}
                    self._keys_until = time.monotonic() + 60
                key = self._keys.get(header["kid"])
            if key is None or key.algorithm_name != header["alg"]:
                raise ValueError
            claims = jwt.decode(access, key.key, algorithms=[key.algorithm_name], issuer=self.issuer,
                                audience="authenticated", options={"require": ["exp", "iat", "sub", "iss", "aud",
                                                                             "session_id", "aal", "role"]})
            UUID(claims["sub"])
            UUID(claims["session_id"])
            if (claims["aal"] not in {"aal1", "aal2"} or claims.get("is_anonymous", False)
                    or claims["role"] != 'authenticated'):
                raise ValueError
            methods = {a.get("method") for a in claims.get("amr", [])}
            # This adapter only enables password login. GoTrue recovery verification can use
            # the generic `otp` AMR rather than `recovery`; absence of password must fail closed.
            if 'password' not in methods or 'recovery' in methods:
                raise ValueError
            return claims
        except (jwt.PyJWTError, ValueError, KeyError, TypeError, AttributeError):
            raise RuleError(say("signin.failed"), 401) from None

    def identity(self, data, refresh=None):
        try:
            access = data["access_token"]
            claims = self.claims(access)
            # Online user lookup verifies enabled/confirmed identity and supplies trusted factor status.
            user = self.request("GET", "/user", access=access)
            if user["id"] != claims["sub"] or not user.get("email_confirmed_at"):
                raise ValueError
            factors = tuple(str(UUID(f["id"])) for f in user.get("factors", [])
                            if f.get("factor_type") == "totp" and f.get("status") == "verified")
            token = data.get("refresh_token") or refresh
            if not isinstance(token, str) or not token:
                raise ValueError
            return Identity(claims["sub"], claims["session_id"], claims["aal"], int(claims["exp"]),
                            factors, access, token)
        except (KeyError, TypeError, ValueError):
            raise RuleError(say("signin.failed"), 401) from None

    def login(self, email, password):
        return self.identity(self.request("POST", "/token", params={"grant_type": "password"},
                                          body={"email": email, "password": password}))

    def renew(self, refresh):
        return self.identity(self.request("POST", "/token", params={"grant_type": "refresh_token"},
                                          body={"refresh_token": refresh}))

    def logout(self, access, everywhere=False):
        self.request("POST", "/logout", access=access, params={"scope": "global" if everywhere else "local"})

    def enroll(self, access):
        user = self.request("GET", "/user", access=access)
        for factor in user.get("factors", []):
            if factor.get("factor_type") == "totp" and factor.get("status") == "unverified":
                # A reload during setup must not permanently strand an invited administrator.
                factor_id = str(UUID(factor["id"]))
                self.request("DELETE", f"/factors/{factor_id}", access=access)
        data = self.request("POST", "/factors", access=access,
                            body={"factor_type": "totp", "friendly_name": "OpenTurn authenticator"})
        # Never render arbitrary provider SVG/HTML. Show the manual secret/otpauth URI as text.
        try:
            return {"factor": str(UUID(data["id"])), "secret": data["totp"]["secret"]}
        except (KeyError, ValueError, TypeError):
            raise RuleError(say("signin.unavailable"), 503) from None

    def verify(self, access, factor, code, refresh):
        factor = str(UUID(factor))
        challenge = self.request("POST", f"/factors/{factor}/challenge", access=access, body={})
        data = self.request("POST", f"/factors/{factor}/verify", access=access,
                            body={"challenge_id": challenge["id"], "code": code})
        return self.identity(data, refresh)
