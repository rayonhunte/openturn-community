"""The Team screen's API: an administrator manages built-in staff accounts from the app.

The web app's login still cannot read or write accounts. It may only call two database functions
(migration 0017), which check for themselves that the session belongs to a two-step administrator of the
same business. An administrator cannot change their own access, so one always remains.
"""
from __future__ import annotations

import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .accounts import new_token, valid_email
from .domain import RuleError, uid
from .local_identity import LOCAL_ISSUER, digest
from .text import say

LOGGER = logging.getLogger('openturn.team')
LOCK = text('SELECT pg_advisory_xact_lock(1330925618)')  # The same lock the function takes; see team().
ACTORS = text("""SELECT actor_id FROM openturn_auth.actors WHERE actor_id=:me
    OR issuer=:issuer AND subject::text=:member ORDER BY actor_id FOR UPDATE""")
REFUSALS = {  # The entry each refusal reads, and its status.
    'denied': ('request.not_permitted', 403),
    'exists': ('team.exists', 409),
    'missing': ('team.missing', 404),
    'self': ('team.self', 409),
    'disabled': ('team.disabled', 409),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Add(Strict):
    action: Literal['add']
    email: str = Field(strict=True, min_length=3, max_length=254)
    role: Literal['staff', 'admin']


class Role(Strict):
    action: Literal['role']
    member: UUID
    role: Literal['staff', 'admin']


class Change(Strict):
    action: Literal['enable', 'disable', 'reset-password', 'reset-two-step']
    member: UUID


TeamBody = Annotated[Add | Role | Change, Field(discriminator='action')]


def team(auth, token, csrf, change=None):
    """Everyone in the business, or one change to a colleague. Returns the result and response headers."""
    def checked(c):
        row, role, _ = auth.session(c, token, csrf, write=change is not None)
        if role != 'admin':
            raise RuleError(say('request.not_permitted'), 403)
        return row, role
    if change:
        # First on its own, so a request that will be refused never makes a real administrator wait.
        with auth.database() as c:
            me = checked(c)[0]['actor_id']
        auth.throttle('team:'+str(me), 60)
    with auth.database() as c:
        if change:
            # Before any account lock, so two administrators changing each other wait in line. Then both accounts
            # in ID order, as when everyone is signed out.
            c.execute(LOCK)
            c.execute(ACTORS, {'me': me, 'issuer': LOCAL_ISSUER, 'member': str(getattr(change, 'member', ''))}).all()
        row, role = checked(c)
        if not change:
            auth.throttle('team:'+str(row['actor_id']), 60)
        headers = {'X-OpenTurn-Session': auth.csrf(token), 'X-OpenTurn-Role': role,
                   'X-OpenTurn-Tenant': str(row['tenant_id']), 'X-OpenTurn-Workspace': str(row['workspace_id'])}
        if change is None:
            people = c.execute(text('SELECT * FROM openturn_auth.team_list(:session)'), {'session': row['digest']})
            return {'team': [{'id': str(p['member']), 'email': p['email'], 'role': p['role'], 'enabled': p['enabled'],
                              'passwordSet': p['password_set'], 'twoStep': p['two_step'], 'self': p['self']}
                             for p in people.mappings()]}, headers
        email = None
        if change.action == 'add':
            try:
                email = valid_email(change.email)
            except ValueError as error:
                raise RuleError(str(error), 422) from None
        member = uid() if email else str(change.member)
        link = new_token() if change.action in {'add', 'reset-password'} else None
        outcome = c.execute(text('SELECT openturn_auth.team_change(:session,:action,:member,:email,:role,:link)'), {
            'session': row['digest'], 'action': change.action, 'member': member, 'email': email,
            'role': getattr(change, 'role', None), 'link': digest(link) if link else None}).scalar_one()
        if outcome != 'ok':
            entry, status = REFUSALS.get(outcome, ('request.change.refused', 422))
            raise RuleError(say(entry), status)
        c.execute(text('UPDATE openturn_auth.sessions SET activity_at=clock_timestamp() WHERE digest=:digest'),
                  {'digest': row['digest']})
        actor = str(row['actor_id'])
    LOGGER.info('Team change %s to account %s by actor %s', change.action, member, actor)
    # Shown once to this administrator; only its digest is stored. After '#', so it reaches no server log.
    return {'ok': True, **({'link': f'{auth.config.origin}/#password={link}'} if link else {})}, headers


def install_team_routes(app, auth):
    def respond(request, change=None):
        result, headers = team(auth, request.cookies.get(auth.config.cookie),
                               request.headers.get('x-openturn-csrf'), change)
        return JSONResponse(result, headers=headers)

    @app.get('/api/team')
    def people(request: Request):
        return respond(request)

    @app.post('/api/team')
    def change(body: TeamBody, request: Request):
        return respond(request, body)
