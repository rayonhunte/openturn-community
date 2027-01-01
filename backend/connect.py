"""Letting an app get its own key by signing in: the few parts of OAuth 2.1 that agent apps use.

An app sends itself to ``/connect`` in the administrator's browser. They sign in as usual, see where the answer
will go, choose what the app may do, and approve. The app gets a code, exchanges it for tokens, and from then on is
a key on the Agents page (migration 0024). Nothing here answers until an administrator lets apps ask.

An app introduces itself first (RFC 7591). Nothing is stored for that: its ID is its own description, signed.
The newer way, where the server fetches the description from the app's site, would need the web app to reach the
internet, which the self-hosted stack does not let it do. Specification:
https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from .agents import ACCESS, ALLOWED, DAYS, REFUSALS, Strict
from .domain import RuleError, uid
from .http_boundary import AGENTS, CONNECT, REGISTER, TOKENS
from .local_identity import digest
from .text import say

RESOURCE = '/.well-known/oauth-protected-resource'
SERVER = '/.well-known/oauth-authorization-server'
APP, CODE, RENEWAL = 'openturn_app_', 'openturn_code_', 'openturn_refresh_'
S256 = re.compile(r'[A-Za-z0-9_-]{43}')
VERIFIER = re.compile(r'[A-Za-z0-9._~-]{43,128}')
HOST = re.compile(r'[a-z0-9-]+(\.[a-z0-9-]+)+')
DEVICE = {'localhost', '127.0.0.1', '::1'}  # An app on the same device waits there, on a port it picks each time.


class Unusable(Exception):
    """An answer in OAuth's own words, for a program rather than a person."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def address(value):
    """An address an answer may be sent to, taken apart; None when it is not one."""
    if not isinstance(value, str) or not 1 <= len(value) <= 500 or not re.fullmatch(r'[!-~]+', value) or '\\' in value:
        return None
    try:
        parts = urlsplit(value)
        host, _ = (parts.hostname or ''), parts.port
    except ValueError:
        return None
    if '#' in value or '@' in parts.netloc:
        return None
    if parts.scheme == 'http' and host in DEVICE or parts.scheme == 'https' and HOST.fullmatch(host):
        return parts
    return None


def same(registered, sent):
    """Exactly the same, except the port of an address on the device itself (RFC 8252, section 7.3)."""
    if registered == sent:
        return True
    first, second = address(registered), address(sent)
    return bool(first and second and first.scheme == second.scheme == 'http' and first.hostname == second.hostname
                and (first.path, first.query) == (second.path, second.query))


def signature(auth, body):
    return base64.urlsafe_b64encode(hmac.new(auth.csrf_key, b'app\0'+body.encode(), hashlib.sha256).digest()[:24]).decode()


def register(auth, sent):
    """An ID for an app that says what it is called and where its answers go."""
    addresses = sent.get('redirect_uris') if isinstance(sent, dict) else None
    if (not isinstance(addresses, list) or not 1 <= len(addresses) <= 10 or not all(address(a) for a in addresses)
            or sum(map(len, addresses)) > 2000):
        raise Unusable('invalid_redirect_uri')
    name = sent.get('client_name')
    # Without characters nobody sees, such as those that turn the direction of the text around them.
    name = ''.join(x for x in name if x.isprintable()).strip()[:40].strip() if isinstance(name, str) else ''
    body = base64.urlsafe_b64encode(json.dumps([name, addresses], separators=(',', ':')).encode()).decode().rstrip('=')
    return {'client_id': f'{APP}{body}.{signature(auth, body)}', 'client_id_issued_at': int(datetime.now(UTC).timestamp()),
            **({'client_name': name} if name else {}), 'redirect_uris': addresses,
            'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code'],
            'token_endpoint_auth_method': 'none'}


def known(auth, client):
    """What the app said when it introduced itself, or None if this server did not give out that ID."""
    body, _, signed = client.removeprefix(APP).partition('.')
    if not client.startswith(APP) or not client.isascii() or not hmac.compare_digest(signed, signature(auth, body)):
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(body+'='*(-len(body) % 4)))
    except (binascii.Error, ValueError):  # pragma: no cover - this server signed it.
        return None


class Asked(Strict):
    """What the app put in the address of the approval page. Anything else there is left out by the page."""
    client_id: str = Field(max_length=4000)
    redirect_uri: str = Field(max_length=500)
    response_type: str = Field(default='', max_length=40)
    state: str | None = Field(default=None, max_length=2000)
    code_challenge: str = Field(default='', max_length=200)
    code_challenge_method: str = Field(default='', max_length=40)
    resource: str | None = Field(default=None, max_length=500)


class Look(Strict):
    action: Literal['look', 'refuse']
    asked: Asked


class Approve(Strict):
    action: Literal['approve']
    asked: Asked
    permission: Literal['read', 'manage', 'staff', 'all'] = 'read'
    expiresAt: int | None = Field(default=None, strict=True, ge=0, le=4_102_444_800_000)


ConnectBody = Annotated[Look | Approve, Field(discriminator='action')]


def back(auth, asked, **answer):
    """The address that takes the browser back to the app with this answer."""
    query = urlencode({**answer, **({'state': asked.state} if asked.state is not None else {}), 'iss': auth.config.origin})
    return asked.redirect_uri+('&' if '?' in asked.redirect_uri else '?')+query


def ours(auth, resource):
    """Whether the app wants a token for this server. One that names none can only mean this one."""
    wanted = auth.config.origin+AGENTS
    return resource is None or resource == wanted or resource.lower() == wanted.lower() and resource.endswith(AGENTS)


def wrong(auth, asked):
    if asked.response_type != 'code':
        return 'unsupported_response_type'
    if asked.code_challenge_method != 'S256' or not S256.fullmatch(asked.code_challenge):
        return 'invalid_request'
    return None if ours(auth, asked.resource) else 'invalid_target'


def connect(auth, token, csrf, change):
    """Show what an app asks, or answer it. Only an administrator signed in with two steps gets this far."""
    asked = change.asked
    with auth.database() as c:
        row, role, _ = auth.session(c, token, csrf, write=True)
        if role != 'admin':
            raise RuleError(say('request.not_permitted'), 403)
        auth.throttle('agents:'+str(row['actor_id']), 60)
        headers = {'X-OpenTurn-Session': auth.csrf(token), 'X-OpenTurn-Role': role,
                   'X-OpenTurn-Tenant': str(row['tenant_id']), 'X-OpenTurn-Workspace': str(row['workspace_id'])}
        app = known(auth, asked.client_id)
        # Until this holds, the address may belong to anyone, so nothing is sent there.
        if app is None or address(asked.redirect_uri) is None or not any(same(a, asked.redirect_uri) for a in app[1]):
            raise RuleError(say('connect.unknown'), 422)
        host = address(asked.redirect_uri).hostname
        problem = wrong(auth, asked)
        if problem:
            return {'host': host, 'problem': say('connect.wrong'), 'return': back(auth, asked, error=problem)}, headers
        if change.action == 'refuse':
            return {'return': back(auth, asked, error='access_denied')}, headers
        allowed = c.execute(text('SELECT allowed FROM openturn_auth.agent_apps_shown(:session)'),
                            {'session': row['digest']}).scalar_one_or_none()
        if not allowed:
            raise RuleError(say('connect.off'), 409)
        if change.action == 'look':
            return {'host': host, 'name': app[0], 'device': host in DEVICE}, headers
        now = auth.now(c)
        ends = (datetime.fromtimestamp(change.expiresAt/1000, UTC) if change.expiresAt is not None
                else now+timedelta(days=DAYS))
        if not now < ends <= now+timedelta(days=366):
            raise RuleError(say('agent.ends'), 422)
        code = CODE+secrets.token_urlsafe(32)
        # The host is what was checked; the name is only what the app calls itself.
        outcome = c.execute(text("""SELECT openturn_auth.agent_app_approve(:session,:code,:name,:client,:address,:challenge,
                                    :ends,:permissions)"""), {
            'session': row['digest'], 'code': digest(code), 'client': digest(asked.client_id),
            'name': (f'{app[0]} ({host})' if app[0] and len(app[0])+len(host) <= 57 else host)[:60],
            'address': asked.redirect_uri, 'challenge': asked.code_challenge, 'ends': ends,
            'permissions': ALLOWED[change.permission]}).scalar_one()
        if outcome != 'ok':
            entry, status = {**REFUSALS, 'off': ('connect.off', 409)}.get(outcome, ('request.change.refused', 422))
            raise RuleError(say(entry), status)
        c.execute(text('UPDATE openturn_auth.sessions SET activity_at=clock_timestamp() WHERE digest=:digest'),
                  {'digest': row['digest']})
    return {'return': back(auth, asked, code=code)}, headers


def tokens(auth, sent):
    """Tokens for a code, or the next ones for a refresh token."""
    if not ours(auth, sent.get('resource')):
        raise Unusable('invalid_target')
    grant, client = sent.get('grant_type'), sent.get('client_id')
    if grant not in {'authorization_code', 'refresh_token'}:
        raise Unusable('unsupported_grant_type' if grant else 'invalid_request')
    needed = ('client_id', *(('code', 'redirect_uri', 'code_verifier') if grant == 'authorization_code' else ('refresh_token',)))
    if not all(sent.get(name) for name in needed):
        raise Unusable('invalid_request')
    access, renewal = ACCESS+secrets.token_urlsafe(32), RENEWAL+secrets.token_urlsafe(32)
    new = {'client': digest(client), 'access': digest(access), 'renewal': digest(renewal)}
    with auth.database() as c:  # Committed even when refused: an old code or token stops the app's key.
        if grant == 'refresh_token':
            given = c.execute(text('SELECT * FROM openturn_auth.agent_token_renew(:old,:client,:access,:renewal)'),
                              {**new, 'old': digest(sent['refresh_token'])}).one_or_none()
        elif not VERIFIER.fullmatch(sent['code_verifier']):
            given = None
        else:
            challenge = base64.urlsafe_b64encode(hashlib.sha256(sent['code_verifier'].encode()).digest()).decode().rstrip('=')
            # Nobody is ever told the key itself, so what it is a digest of is thrown away here.
            given = c.execute(text("""SELECT * FROM openturn_auth.agent_code_use(:code,:client,:address,:challenge,:key,
                                      :digest,:access,:renewal)"""), {
                **new, 'code': digest(sent['code']), 'address': sent['redirect_uri'], 'challenge': challenge,
                'key': uid(), 'digest': digest(secrets.token_urlsafe(32))}).one_or_none()
    if given is None:
        raise Unusable('invalid_grant')
    return {'access_token': access, 'token_type': 'Bearer', 'expires_in': given.seconds, 'refresh_token': renewal,
            'scope': ' '.join(given.permissions)}


def challenge(auth, sent):
    """What a refused request to /mcp is told, so an app knows where to sign in."""
    told = {'resource_metadata': auth.config.origin+RESOURCE+AGENTS, 'scope': 'read', **({'error': 'invalid_token'} if sent else {})}
    return 'Bearer '+', '.join(f'{name}="{value}"' for name, value in told.items())


def install_connect_routes(app, auth, page):
    def is_open():
        with auth.database() as c:
            if not c.execute(text('SELECT openturn_auth.agent_apps_open()')).scalar_one():
                raise RuleError(say('request.not_found'), 404)

    def program(operation):
        """Answers a program's request in the form it expects. Limits still answer as they do everywhere."""
        try:
            is_open()
            return operation()
        except Unusable as error:
            return JSONResponse({'error': error.code}, status_code=error.status)

    @app.get(CONNECT)
    def approval_page():
        return page()

    @app.get(RESOURCE)
    @app.get(RESOURCE+AGENTS)
    def resource():
        is_open()
        origin = auth.config.origin
        return {'resource': origin+AGENTS, 'authorization_servers': [origin], 'scopes_supported': ['read'],
                'bearer_methods_supported': ['header'], 'resource_name': 'OpenTurn'}

    @app.get(SERVER)
    def server():
        is_open()
        origin = auth.config.origin
        return {'issuer': origin, 'authorization_endpoint': origin+CONNECT, 'token_endpoint': origin+TOKENS,
                'registration_endpoint': origin+REGISTER, 'scopes_supported': ['read', 'manage', 'staff'],
                'response_types_supported': ['code'], 'response_modes_supported': ['query'],
                'grant_types_supported': ['authorization_code', 'refresh_token'],
                'token_endpoint_auth_methods_supported': ['none'], 'code_challenge_methods_supported': ['S256'],
                'authorization_response_iss_parameter_supported': True}

    @app.post(REGISTER)
    async def registration(request: Request):
        body = await request.body()  # Already known to be JSON, and small.
        return await run_in_threadpool(program, lambda: JSONResponse(register(auth, json.loads(body or b'null')), status_code=201))

    @app.post(TOKENS)
    async def exchange(request: Request):
        body = await request.body()

        def handle():
            try:
                pairs = parse_qsl(body.decode('ascii'), keep_blank_values=True, strict_parsing=bool(body),
                                  max_num_fields=20, errors='strict')
            except ValueError:
                raise Unusable('invalid_request') from None
            if len({name for name, _ in pairs}) != len(pairs):
                raise Unusable('invalid_request')
            return tokens(auth, dict(pairs))
        return await run_in_threadpool(program, handle)

    @app.post('/api/connect')
    def approval(body: ConnectBody, request: Request):
        result, headers = connect(auth, request.cookies.get(auth.config.cookie), request.headers.get('x-openturn-csrf'), body)
        return JSONResponse(result, headers=headers)
