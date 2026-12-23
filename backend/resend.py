"""Resend email adapter (phase 2). Selected only by explicit configuration.

Facts about Resend's API used here were read from its documentation on 2026-11-14 and are pinned by
tests/test_resend.py. No exception, log line or failure category carries an address, a message body,
Resend's error text or the API key.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time

import httpx

from . import email_message
from .providers import Accepted, DeliveryReport, InvalidCallback, Message, PermanentFailure, TemporaryFailure

ENDPOINT = "https://api.resend.com/emails"
USER_AGENT = "openturn/0.1"  # Resend rejects requests without one. Deliberately carries no contact detail.
TIMEOUT = 10.0  # Seconds; well inside the worker's lease for one message.
MAX_RESPONSE = 65_536
API_KEY = re.compile(r"re_[A-Za-z0-9_]{17,200}")
QUOTAS = frozenset({"daily_quota_exceeded", "monthly_quota_exceeded"})
WEBHOOK_SECRET = re.compile(r"whsec_([A-Za-z0-9+/]{16,200}={0,2})")
TOLERANCE = 300  # Seconds a report's timestamp may differ from ours; our choice, Svix leaves it to the receiver.
# Resend's event types that settle a message. Everything else is acknowledged and ignored.
EVENTS = {"email.delivered": "delivered", "email.bounced": "bounced", "email.complained": "bounced",
          "email.failed": "bounced", "email.suppressed": "bounced"}


class ResendAdapter:
    name = "resend"

    def __init__(self, api_key: str, sender: str, *, stop_key: bytes, origin: str,
                 allowlist: frozenset[str] | None = None, transport=None):
        self._key, self.sender, self.allowlist = api_key, sender, allowlist
        self._stop_key, self.origin = stop_key, origin
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False)

    def __repr__(self):
        return "ResendAdapter()"

    def close(self):
        self._client.close()

    def refuses(self, destination: str) -> str | None:
        return email_message.refuses(destination, self.allowlist)

    def send(self, message: Message) -> Accepted:
        destination = message.destination
        refused = self.refuses(destination)
        if refused:
            raise PermanentFailure(refused)
        email = email_message.compose(message, self._stop_key, self.origin)
        # Serialized the same way every time: Resend refuses a repeated idempotency key whose body differs.
        body = json.dumps({"from": f"{email.sender} <{self.sender}>", "to": [destination], "subject": email.subject,
                           "text": email.text, "headers": email.headers},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        try:
            response = self._client.post(ENDPOINT, content=body, headers={
                "Authorization": "Bearer " + self._key, "Idempotency-Key": message.message_id,
                "User-Agent": USER_AGENT, "Content-Type": "application/json"})
            status, raw = response.status_code, response.content[:MAX_RESPONSE + 1]
        except httpx.HTTPError:
            raise TemporaryFailure("provider_unavailable") from None  # The original can name the address.
        name = self._field(raw, "name")
        if status == 200:
            provider_id = self._field(raw, "id")
            if not provider_id or len(provider_id) > 200:
                raise TemporaryFailure("bad_response")
            return Accepted(provider_id)
        if status >= 500:
            raise TemporaryFailure("provider_unavailable")
        if status == 429:
            raise TemporaryFailure("provider_quota" if name in QUOTAS else "rate_limited")
        if status == 409 and name == "concurrent_idempotent_requests":
            raise TemporaryFailure("rate_limited")
        if status in (401, 403):
            # The key or the domain is at fault, not the customer: retry, then expire, and let status show it.
            raise TemporaryFailure("provider_config")
        raise PermanentFailure("rejected")

    @staticmethod
    def _field(raw: bytes, key: str) -> str | None:
        if len(raw) > MAX_RESPONSE:
            return None
        try:
            value = json.loads(raw)[key]
        except (ValueError, KeyError, TypeError, IndexError):
            return None
        return value if isinstance(value, str) else None

    def parse_callback(self, headers: dict, body: bytes) -> list[DeliveryReport]:
        raise InvalidCallback  # The worker holds no webhook secret; the API verifies with ResendReports.


class ResendReports:
    """Verifies and reads Resend's delivery reports. Held by the API, which never has the sending key.

    Resend signs with Svix: an HMAC-SHA-256 over ``<svix-id>.<svix-timestamp>.<raw body>`` keyed with the
    base64-decoded part of the signing secret after ``whsec_``, sent as space-separated ``v1,<base64>`` values.
    """
    name = "resend"

    def __init__(self, secret: str, *, clock=time.time):
        match = WEBHOOK_SECRET.fullmatch(secret)
        try:
            self._key = base64.b64decode(match.group(1), validate=True) if match else b""
        except (binascii.Error, ValueError):
            self._key = b""
        if len(self._key) < 12:
            raise ValueError("RESEND_WEBHOOK_SECRET is missing or malformed.")
        self._clock = clock

    def __repr__(self):
        return "ResendReports()"

    def parse_callback(self, headers: dict, body: bytes) -> list[DeliveryReport]:
        found = {str(k).lower(): v for k, v in headers.items()}
        identifier, stamp, supplied = (found.get("svix-" + part) for part in ("id", "timestamp", "signature"))
        if not all(isinstance(v, str) and v for v in (identifier, stamp, supplied)) or not stamp.isascii():
            raise InvalidCallback
        if not stamp.isdigit() or len(stamp) > 12 or abs(self._clock() - int(stamp)) > TOLERANCE:
            raise InvalidCallback  # Stale or future: a captured report cannot be replayed later.
        expected = base64.b64encode(hmac.new(
            self._key, identifier.encode() + b"." + stamp.encode() + b"." + body, hashlib.sha256).digest())
        offered = [item[3:].encode("utf8", "replace") for item in supplied.split(" ")[:10] if item.startswith("v1,")]
        if not any(hmac.compare_digest(expected, value) for value in offered):
            raise InvalidCallback
        # Verified. An event we do not act on, or one without a usable ID, is acknowledged with no report
        # so that Resend neither retries it nor disables the endpoint.
        try:
            event = json.loads(body)
            outcome, provider_id = EVENTS.get(event["type"]), event["data"]["email_id"]
        except (ValueError, KeyError, TypeError):
            return []
        if outcome is None or not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 200:
            return []
        return [DeliveryReport(provider_id, outcome)]


def reports_from_environment() -> ResendReports | None:
    """The API's verifier for Resend's reports, or None when no webhook is configured. A malformed secret
    raises ValueError without echoing it."""
    secret = os.environ.get("RESEND_WEBHOOK_SECRET")
    return None if secret is None else ResendReports(secret)


def from_environment() -> ResendAdapter:
    """Called by email_message.from_environment when Resend is selected. Raises ValueError, never echoing a
    value, when a setting is missing or unsafe."""
    key = os.environ.get("RESEND_API_KEY", "")
    if not API_KEY.fullmatch(key):
        raise ValueError("RESEND_API_KEY is missing or malformed.")
    found = email_message.settings()
    return ResendAdapter(key, found.pop("sender"), **found)
