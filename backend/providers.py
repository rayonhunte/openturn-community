"""Provider-neutral sending interface. Real providers are separate adapters; none is contacted here."""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Protocol

OUTCOMES = ("delivered", "bounced")
MAX_REPORTS = 100


@dataclass(frozen=True)
class Message:
    message_id: str  # Also the idempotency key handed to the provider.
    channel: str
    kind: str
    destination: str
    business: str
    body: str
    # Which ticket the message is about; an adapter may need it for a stop link. Never sent as-is.
    tenant_id: str = ""
    workspace_id: str = ""
    ticket_id: str = ""


@dataclass(frozen=True)
class Accepted:
    provider_id: str


class TemporaryFailure(Exception):
    """Worth retrying: timeouts, rate limits, provider outages. Carries a short redacted category only."""

    def __init__(self, category: str = "temporary"):
        super().__init__(category)
        self.category = category


class PermanentFailure(Exception):
    """Never retried: invalid or blocked destination, rejected content."""

    def __init__(self, category: str = "rejected"):
        super().__init__(category)
        self.category = category


@dataclass(frozen=True)
class DeliveryReport:
    provider_id: str
    outcome: str  # One of OUTCOMES.


class InvalidCallback(Exception):
    """The callback could not be verified or understood. Carries no detail by design."""


class Adapter(Protocol):
    name: str

    def send(self, message: Message) -> Accepted: ...

    def parse_callback(self, headers: dict, body: bytes) -> list[DeliveryReport]:
        """Verify the provider's signature first, then return its reports; raise InvalidCallback otherwise."""
        ...


class SimulatedAdapter:
    """Accepts everything and contacts nobody; the default until a real provider is configured."""
    name = "simulated"

    def send(self, message: Message) -> Accepted:
        return Accepted("simulated-" + message.message_id)

    def parse_callback(self, headers: dict, body: bytes) -> list[DeliveryReport]:
        raise InvalidCallback  # Nothing was sent, so nothing can report back.


class FakeAdapter:
    """Test double: plays a script of outcomes (an exception to raise, or None to accept) in order."""
    name = "fake"

    def __init__(self, script=None, *, secret=None):
        self.script = list(script or [])
        self.secret = secret
        self.sent: list[Message] = []
        self.attempts = 0

    def send(self, message: Message) -> Accepted:
        self.attempts += 1
        outcome = self.script.pop(0) if self.script else None
        if outcome is not None:
            raise outcome
        self.sent.append(message)
        return Accepted("fake-" + message.message_id)

    def parse_callback(self, headers: dict, body: bytes) -> list[DeliveryReport]:
        """Signature: hex HMAC-SHA-256 of the raw body in ``x-fake-signature``."""
        supplied = {k.lower(): v for k, v in headers.items()}.get("x-fake-signature", "")
        if not self.secret:
            raise InvalidCallback
        expected = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), supplied.encode("utf8", "replace")):
            raise InvalidCallback
        return reports_from(body)


def reports_from(body: bytes) -> list[DeliveryReport]:
    """Shared strict shape for the test adapter: {"reports": [{"id": ..., "outcome": ...}]}."""
    try:
        items = json.loads(body)["reports"]
        if not isinstance(items, list) or len(items) > MAX_REPORTS:
            raise ValueError
        found = [DeliveryReport(item["id"], item["outcome"]) for item in items]
    except (ValueError, KeyError, TypeError):
        raise InvalidCallback from None
    if any(type(r.provider_id) is not str or not 1 <= len(r.provider_id) <= 200 or r.outcome not in OUTCOMES
           for r in found):
        raise InvalidCallback
    return found
