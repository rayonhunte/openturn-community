"""Keys for outside agents: the Agents page's API, and the check every agent request passes.

The web app's login cannot read or write a key. It may only call database functions (migration 0021): some
check for themselves that the session belongs to a two-step administrator, the others answer only for a key
that still works. A key is shown once and only its digest is stored. It acts for the administrator who made
it and stops when they are turned off or lose that role.
"""
from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .domain import RuleError, uid
from .http_boundary import AGENTS as PATH
from .local_identity import digest
from .text import say

LOGGER = logging.getLogger('openturn.agents')
PREFIX = 'openturn_key_'  # So a key left in a file or a message is recognised for what it is.
ACCESS = 'openturn_access_'  # An hour's access for an app that signed in; see connect.py.
BEARER = re.compile(rf'[Bb]earer +((?:{PREFIX}|{ACCESS})[A-Za-z0-9_-]{{43}})')
DAYS = 90
ALLOWED = {'read': ['read'], 'manage': ['read', 'manage'], 'staff': ['read', 'staff'],
           'all': ['read', 'manage', 'staff']}
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')
REFUSALS = {  # The entry each refusal reads, and its status.
    'denied': ('request.not_permitted', 403),
    'missing': ('agent.missing', 404),
    'full': ('agent.full', 409),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Create(Strict):
    action: Literal['create']
    name: str = Field(strict=True, min_length=1, max_length=60)
    expiresAt: int | None = Field(default=None, strict=True, ge=0, le=4_102_444_800_000)
    # Reading alone, or also changing services, bays and hours, or staff, or both. A key never gains what it was
    # not made with.
    permission: Literal['read', 'manage', 'staff', 'all'] = 'read'


class Cancel(Strict):
    action: Literal['cancel']
    key: UUID


class Apps(Strict):
    action: Literal['apps']
    allow: bool = Field(strict=True)


AgentBody = Annotated[Create | Cancel | Apps, Field(discriminator='action')]


def millis(value):
    return int(value.timestamp()*1000) if value else None


def shown(c, session):
    keys = c.execute(text('SELECT * FROM openturn_auth.agent_keys_shown(:session)'), {'session': session}).mappings()
    record = c.execute(text('SELECT * FROM openturn_auth.agent_changes_shown(:session)'), {'session': session}).mappings()
    apps = c.execute(text('SELECT * FROM openturn_auth.agent_apps_shown(:session)'), {'session': session}).one()
    return {'apps': apps.allowed, 'keys': [{'id': str(k['key_id']), 'name': k['name'], 'permissions': k['permissions'], 'state': k['state'],
                      'createdAt': millis(k['created_at']), 'expiresAt': millis(k['expires_at']),
                      'lastUsedAt': millis(k['last_used_at']), 'mine': k['mine'],
                      'app': k['key_id'] in apps.key_ids} for k in keys],
            'changes': [{'at': millis(r['at']), 'key': r['key_name'], 'action': r['action'], 'before': r['before'],
                         'after': r['after'], 'who': r['who']} for r in record]}


def agents(auth, token, csrf, change=None):
    """The keys and the record of changes, or one change. Returns the result and response headers."""
    with auth.database() as c:
        row, role, _ = auth.session(c, token, csrf, write=change is not None)
        if role != 'admin':
            raise RuleError(say('request.not_permitted'), 403)
        auth.throttle('agents:'+str(row['actor_id']), 60)
        headers = {'X-OpenTurn-Session': auth.csrf(token), 'X-OpenTurn-Role': role,
                   'X-OpenTurn-Tenant': str(row['tenant_id']), 'X-OpenTurn-Workspace': str(row['workspace_id'])}
        if change is None:
            return {'address': auth.config.origin+PATH, **shown(c, row['digest'])}, headers
        secret = None
        if isinstance(change, Create):
            name = change.name.strip()
            if not name or CONTROL.search(name):
                raise RuleError(say('agent.name'), 422)
            now = auth.now(c)
            ends = (datetime.fromtimestamp(change.expiresAt/1000, UTC) if change.expiresAt is not None
                    else now+timedelta(days=DAYS))
            if not now < ends <= now+timedelta(days=366):
                raise RuleError(say('agent.ends'), 422)
            secret, key = PREFIX+secrets.token_urlsafe(32), uid()
            outcome = c.execute(text('SELECT openturn_auth.agent_key_create(:session,:key,:name,:digest,:ends,:permissions)'), {
                'session': row['digest'], 'key': key, 'name': name, 'digest': digest(secret), 'ends': ends,
                'permissions': ALLOWED[change.permission]}).scalar_one()
        elif isinstance(change, Apps):
            key = 'for apps'
            outcome = c.execute(text('SELECT openturn_auth.agent_apps_set(:session,:allow)'),
                                {'session': row['digest'], 'allow': change.allow}).scalar_one()
        else:
            key = str(change.key)
            outcome = c.execute(text('SELECT openturn_auth.agent_key_cancel(:session,:key)'),
                                {'session': row['digest'], 'key': key}).scalar_one()
        if outcome != 'ok':
            entry, status = REFUSALS.get(outcome, ('request.change.refused', 422))
            raise RuleError(say(entry), status)
        c.execute(text('UPDATE openturn_auth.sessions SET activity_at=clock_timestamp() WHERE digest=:digest'),
                  {'digest': row['digest']})
        actor = str(row['actor_id'])
    LOGGER.info('Agent key %s: %s by actor %s', key, change.action, actor)
    # Shown once to this administrator; only its digest is stored.
    return {'ok': True, **({'secret': secret} if secret else {})}, headers


def cancel_all(connection):
    """For the server's operator: after a restored backup or an emergency, no earlier key may work."""
    connection.execute(text('DELETE FROM openturn_auth.agent_codes'))  # Nor an approval on its way to become one.
    return connection.execute(text("""WITH gone AS (
            UPDATE openturn_auth.agent_keys SET cancelled_at=clock_timestamp() WHERE cancelled_at IS NULL
            RETURNING tenant_id,workspace_id,key_id,name,permissions,expires_at)
        INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,action,before)
        SELECT tenant_id,workspace_id,key_id,name,'key-cancelled',jsonb_build_object('permissions',permissions,
            'expiresAt',floor(extract(epoch FROM expires_at)*1000)) FROM gone""")).rowcount


@dataclass(frozen=True)
class Agent:
    """A request whose key was accepted. The connection already carries its one business."""
    connection: Any
    key: str
    digest: str
    permissions: frozenset


def admit(auth, authorization, operation, member=None):
    """Check the key, then run ``operation(agent)`` inside the same transaction, as auth.perform does. ``member`` is
    the staff account it will change, if any."""
    found = BEARER.fullmatch(authorization or '')
    with auth.database() as c:
        secret = digest(found[1]) if found else None
        if secret and found[1].startswith(ACCESS):  # From here on an app is the key it was given.
            secret = c.execute(text('SELECT openturn_auth.agent_token_key(:access)'), {'access': secret}).scalar_one()
        owner = c.execute(text('SELECT * FROM openturn_auth.agent_key_owner(:secret)'),
                          {'secret': secret}).mappings().one_or_none() if secret else None
        if owner is None:
            apps = c.execute(text('SELECT openturn_auth.agent_apps_open()')).scalar_one()
            if not apps and not c.execute(text('SELECT openturn_auth.agent_keys_exist()')).scalar_one():
                raise RuleError(say('request.not_found'), 404)  # Switched off until someone makes a key or lets apps ask.
            error = RuleError(say('agent.key'), 401)
            error.apps = apps  # So the answer can say where to sign in.
            raise error
        actor = str(owner['actor_id'])
        scope = {'tenant_id': str(owner['tenant_id']), 'workspace_id': str(owner['workspace_id'])}
        # The lock order everywhere: account, then role, then key, then workspace. Two accounts go in ID order, as
        # on the Team page, so this and a change made there wait for each other instead of getting stuck.
        other = c.execute(text('SELECT openturn_auth.agent_staff_actor(:secret,:member)'),
                          {'secret': secret, 'member': member}).scalar_one() if member else None
        c.execute(text('SELECT 1 FROM openturn_auth.actors WHERE actor_id IN (:actor,:other) ORDER BY actor_id FOR UPDATE'),
                  {'actor': actor, 'other': other or actor}).all()
        auth.membership(c, actor, scope)
        key = c.execute(text('SELECT * FROM openturn_auth.agent_key_use(:secret)'), {'secret': secret}).mappings().one_or_none()
        if key is None:  # Cancelled, or its maker turned off, while this waited.
            raise RuleError(say('agent.key'), 401)
        auth.budgets.scoped('agent', scope, str(key['key_id']))

        def validate(connection):
            if key['expires_at'] <= auth.now(connection):
                raise RuleError(say('agent.key'), 401)
        with auth.store.authorized(c, actor, validate, scope=scope):
            return operation(Agent(c, str(key['key_id']), secret, frozenset(key['permissions'])))


def install_agent_routes(app, auth):
    def respond(request, change=None):
        result, headers = agents(auth, request.cookies.get(auth.config.cookie),
                                 request.headers.get('x-openturn-csrf'), change)
        return JSONResponse(result, headers=headers)

    @app.get('/api/agents')
    def keys(request: Request):
        return respond(request)

    @app.post('/api/agents')
    def change(body: AgentBody, request: Request):
        return respond(request, body)
