"""A business's own name and colour on its pages, in place of the product's.

The web app's login cannot read or write the business row. It may only call three database functions
(migration 0020): one gives the name and colour when the install has a single business, one gives them to
whoever holds a published customer link, and one changes them after checking for itself that the session
belongs to a two-step administrator. The notice "OpenTurn by HunteInvest" stays on every page regardless.
"""
from __future__ import annotations

import logging
import re
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .abuse import Capacity
from .domain import RuleError
from .text import say

KEEP = 5  # Seconds the sign-in page's name and colour are remembered between questions to the database.

LOGGER = logging.getLogger('openturn.brand')
COLOR = re.compile(r'#[0-9a-f]{6}')
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')
# Buttons and headers put white text on the colour; WCAG asks 4.5 to 1 for text of ordinary size.
CONTRAST = 4.5


class BrandBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(strict=True, min_length=1, max_length=100)
    color: str | None = Field(default=None, strict=True, max_length=7)


def contrast_with_white(color):
    def channel(value):
        value /= 255
        return value/12.92 if value <= 0.04045 else ((value+0.055)/1.055)**2.4
    red, green, blue = (channel(int(color[i:i+2], 16)) for i in (1, 3, 5))
    return 1.05/(0.2126*red+0.7152*green+0.0722*blue+0.05)


def checked(body):
    name = body.name.strip()
    if not name or CONTROL.search(name):
        raise RuleError(say('brand.name'), 422)
    color = body.color.strip().lower() if body.color else None
    if color is not None:
        if not COLOR.fullmatch(color):
            raise RuleError(say('brand.color.format'), 422)
        if contrast_with_white(color) < CONTRAST:
            raise RuleError(say('brand.color.light'), 422)
    return name, color


def shown(row):
    return {'name': row['name'], 'color': row['color']} if row else None


def of_install(auth):
    """For pages nobody has signed in to. Nothing when the install serves several businesses.

    Every page asks for this before anything else and nobody is limited on it, so it asks the database at
    most once in a while, and a database that cannot answer costs the page its name, never its opening.
    """
    now = time.monotonic()
    kept = getattr(auth, 'brand_kept', None)
    if kept and now < kept[0]:
        return kept[1]
    try:
        with auth.database() as c:
            found = shown(c.execute(text('SELECT * FROM openturn_auth.branding()')).mappings().one_or_none())
    except (RuleError, Capacity, SQLAlchemyError):
        found = kept[1] if kept else None  # What it last said, until the database answers again.
    auth.brand_kept = (now+KEEP, found)
    return found


def of_entry(c, entry):
    """For a customer page or board, by its published link."""
    return shown(c.execute(text('SELECT * FROM openturn_auth.entry_brand(:entry)'), {'entry': entry})
                 .mappings().one_or_none())


def of_session(c, scope):
    """For signed-in staff. The caller has already named the actor, so row security lets them see their own."""
    return shown(c.execute(text('SELECT name,brand_color AS color FROM openturn.tenants WHERE tenant_id=:tenant_id'),
                           {'tenant_id': scope['tenant_id']}).mappings().one_or_none()) if scope else None


def change(auth, token, csrf, body):
    name, color = checked(body)
    with auth.database() as c:
        row, role, _ = auth.session(c, token, csrf, write=True)
        if role != 'admin':
            raise RuleError(say('request.not_permitted'), 403)
        auth.throttle('brand:'+str(row['actor_id']), 30)
        outcome = c.execute(text('SELECT openturn_auth.brand_change(:session,:name,:color)'),
                            {'session': row['digest'], 'name': name, 'color': color}).scalar_one()
        if outcome != 'ok':
            raise RuleError(*{'denied': (say('request.not_permitted'), 403)}.get(
                outcome, (say('request.change.refused'), 422)))
        c.execute(text('UPDATE openturn_auth.sessions SET activity_at=clock_timestamp() WHERE digest=:digest'),
                  {'digest': row['digest']})
        headers = {'X-OpenTurn-Session': auth.csrf(token), 'X-OpenTurn-Role': role,
                   'X-OpenTurn-Tenant': str(row['tenant_id']), 'X-OpenTurn-Workspace': str(row['workspace_id'])}
        actor = str(row['actor_id'])
    auth.brand_kept = None  # The sign-in page asks afresh; other server processes follow within KEEP seconds.
    LOGGER.info('Branding changed by actor %s', actor)
    return {'ok': True, 'brand': {'name': name, 'color': color}}, headers


def install_brand_routes(app, auth):
    @app.post('/api/brand')
    def brand(body: BrandBody, request: Request):
        result, headers = change(auth, request.cookies.get(auth.config.cookie),
                                 request.headers.get('x-openturn-csrf'), body)
        return JSONResponse(result, headers=headers)
