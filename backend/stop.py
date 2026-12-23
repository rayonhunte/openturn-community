"""The stop link carried by every email: one signed, single-purpose capability per ticket.

It can only delete that ticket's email contact, which also removes its messages. It reveals nothing about
the ticket and answers the same whether the link is valid, already used, expired with its ticket or forged.
The worker signs links and the API verifies them with the same deployment secret, OPENTURN_STOP_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import re
from urllib.parse import urlsplit
from uuid import UUID

from fastapi.responses import HTMLResponse
from sqlalchemy import text

from .text import language, say

TOKEN = re.compile(r"[A-Za-z0-9_-]{64}\.[A-Za-z0-9_-]{43}")
PATH = re.compile(r"/stop/[A-Za-z0-9_-]{64}\.[A-Za-z0-9_-]{43}")
FIELDS = ("tenant_id", "workspace_id", "ticket_id")
STYLE = ("body{font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem;color:#1f2d24;"
         "line-height:1.5}button{font:inherit;padding:.7rem 1.1rem;border:0;border-radius:.4rem;"
         "background:#1f5a40;color:#fff}")


def _words(entry: str) -> str:
    return html.escape(say(entry), quote=False)


def ask_content() -> str:
    return (f"<h1>{_words('stop.ask.heading')}</h1><p>{_words('stop.ask.text')}</p>"
            f'<form method="post"><button>{_words("stop.ask.button")}</button></form>')


def done_content() -> str:
    return f"<h1>{_words('stop.done.heading')}</h1><p>{_words('stop.done.text')}</p>"


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _mac(key: bytes, payload: bytes) -> bytes:
    return hmac.new(key, b"stop\0" + payload, hashlib.sha256).digest()


def key_from_environment() -> bytes | None:
    value = os.environ.get("OPENTURN_STOP_KEY")
    if value is None:
        return None
    if len(value) < 32:
        raise ValueError("OPENTURN_STOP_KEY must be at least 32 characters.")
    return value.encode()


def origin_from_environment() -> str:
    """The public address stop links point at: https, or http on loopback for local validation."""
    value = os.environ.get("OPENTURN_PUBLIC_ORIGIN", "")
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        port = -1
    safe = parts.scheme == "https" or parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")
    plain = f"{parts.scheme}://{parts.hostname}" + (f":{port}" if port else "")
    if (not safe or port == -1 or not parts.hostname or value != plain
            or not re.fullmatch(r"[a-z0-9.-]{1,253}", parts.hostname)):
        raise ValueError("OPENTURN_PUBLIC_ORIGIN must be an https origin with no path, such as https://example.org.")
    return value


def token(key: bytes, tenant_id, workspace_id, ticket_id) -> str:
    """Deterministic, so a retried email carries the same link and the same bytes."""
    payload = b"".join(UUID(str(v)).bytes for v in (tenant_id, workspace_id, ticket_id))
    return _encode(payload) + "." + _encode(_mac(key, payload))


def read(key: bytes, value: str) -> dict | None:
    """The scope a link names, or None for anything not signed with this deployment's key."""
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        return None
    head, _, tail = value.partition(".")
    try:
        payload = base64.urlsafe_b64decode(head)
        supplied = base64.urlsafe_b64decode(tail + "=")
    except ValueError:
        return None
    # The last signature character has two unused bits; accept only the one canonical spelling of a link.
    if len(payload) != 48 or _encode(supplied) != tail or not hmac.compare_digest(_mac(key, payload), supplied):
        return None
    return {name: str(UUID(bytes=payload[i * 16:(i + 1) * 16])) for i, name in enumerate(FIELDS)}


def withdraw(engine, scope: dict) -> None:
    """Delete the one contact the link names. The database policy permits exactly that row."""
    with engine.begin() as c:
        c.execute(text("""SELECT set_config('openturn.tenant_id',:tenant_id,true),
            set_config('openturn.workspace_id',:workspace_id,true),
            set_config('openturn.stop_ticket',:ticket_id,true)"""), scope)
        c.execute(text("""DELETE FROM openturn.ticket_contacts WHERE tenant_id=:tenant_id
            AND workspace_id=:workspace_id AND ticket_id=:ticket_id AND channel='email'"""), scope)


def page(content: str) -> HTMLResponse:
    return HTMLResponse(f'<!doctype html><html lang="{language()}"><head><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<meta name="robots" content="noindex">'
                        f"<title>{_words('stop.title')}</title>"
                        f"<style>{STYLE}</style></head><body><main>{content}</main></body></html>")


def install_stop_routes(app, store, key: bytes) -> None:
    @app.get("/stop/{value}")
    def ask(value: str):
        return page(ask_content())  # The same page for any link: opening it changes nothing and reveals nothing.

    @app.post("/stop/{value}")
    def stop(value: str):
        scope = read(key, value)
        if scope:
            withdraw(store.engine, scope)
        return page(done_content())
