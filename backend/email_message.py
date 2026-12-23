"""What a ticket email says and who may receive it, whichever server delivers it."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from . import stop
from .providers import Message, PermanentFailure
from .text import say

MAX_ALLOWLIST = 50
EVERYONE = "everyone"
ADDRESS = re.compile(r"[^@\s<>,;\"]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?\.[a-z]{2,63}")
UNSAFE = re.compile(r"[^\w &'.\-]", re.UNICODE)  # Anything that could end the display name or start a header.
SUBJECTS = {"joined": "email.subject.joined", "booked": "email.subject.booked", "rescheduled": "email.subject.booked",
            "called": "email.subject.called"}  # The entry for each kind of message.


def display(business: str) -> str:
    """A sender name that needs no quoting and cannot carry an address or a line break."""
    return " ".join(UNSAFE.sub("", " ".join(business.split())).split())[:60].strip()


@dataclass(frozen=True)
class Email:
    sender: str  # The display name only; each adapter adds its configured address.
    subject: str
    text: str
    headers: dict[str, str]


def compose(message: Message, stop_key: bytes, origin: str) -> Email:
    """Built only from stored values and the same way every time, so a retried message is identical."""
    business = display(message.business)
    name = business or "OpenTurn"
    try:
        link = f"{origin}/stop/" + stop.token(stop_key, message.tenant_id, message.workspace_id, message.ticket_id)
    except ValueError:
        raise PermanentFailure("rejected") from None  # No email leaves without a working stop link.
    return Email(
        say("email.sender", business=business) if business else "OpenTurn",
        say(SUBJECTS.get(message.kind, "email.subject.update"), name=name),
        (f"{name}\n\n{message.body}\n\n"
         f"{say('email.footer.about')}\n"
         f"{say('email.footer.stop', link=link)}\n\n{say('email.footer.sender', name=name)}\n"),
        # Lets a mail app offer its own one-click stop (RFC 8058).
        {"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


def refuses(destination: str, allowlist: frozenset[str] | None) -> str | None:
    """Why this address would never be sent to, decided without contacting anyone; None if it may be.
    The worker asks first, so a refusal does not use up the daily caps."""
    if not ADDRESS.fullmatch(destination):
        return "rejected"
    if allowlist is not None and destination not in allowlist:
        return "not_allowlisted"  # Test mode.
    return None


def settings() -> dict:
    """The settings every adapter needs. Raises ValueError, never echoing a value."""
    sender = os.environ.get("OPENTURN_EMAIL_FROM", "")
    if not ADDRESS.fullmatch(sender):
        raise ValueError("OPENTURN_EMAIL_FROM must be one bare lower-case address.")
    stop_key = stop.key_from_environment()
    if stop_key is None:
        raise ValueError("OPENTURN_STOP_KEY is required: every email carries a stop link.")
    found = {"sender": sender, "stop_key": stop_key, "origin": stop.origin_from_environment(), "allowlist": None}
    listed = os.environ.get("OPENTURN_EMAIL_ALLOWLIST")
    if listed is None:
        raise ValueError("OPENTURN_EMAIL_ALLOWLIST must list test addresses, or be 'everyone' to send to any "
                         "consented address.")
    if listed == EVERYONE:
        return found
    allowed = [item.strip().lower() for item in listed.split(",")]
    if not 1 <= len(allowed) <= MAX_ALLOWLIST or not all(ADDRESS.fullmatch(item) for item in allowed):
        raise ValueError(f"OPENTURN_EMAIL_ALLOWLIST must hold 1 to {MAX_ALLOWLIST} addresses, or be 'everyone'.")
    return {**found, "allowlist": frozenset(allowed)}


def from_environment():
    """The configured email adapter, or None when email is not configured. Raises ValueError, never echoing a
    value, when a provider is selected but its settings are missing or unsafe."""
    provider = os.environ.get("OPENTURN_EMAIL_PROVIDER")
    if provider is None:
        return None
    if provider == "resend":
        from .resend import from_environment as selected
    elif provider == "smtp":
        from .smtp import from_environment as selected
    else:
        raise ValueError("OPENTURN_EMAIL_PROVIDER must be unset, 'smtp' or 'resend'.")
    return selected()
