"""The one-time setup page of a self-hosted install: it creates the business and its first administrator.

Started by `selfhost/openturn install`, never with the rest of the stack, because it holds the database owner's
login and the web app must not. It needs the one-time code that command prints, refuses to run once a business
exists, and exits by itself after finishing or after an hour.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
import threading
from types import SimpleNamespace

import uvicorn
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text
from starlette.background import BackgroundTask

from . import accounts
from .auth import checked_url
from .configuration import WorkspaceConfig
from .domain import Exists
from .http_boundary import Boundary
from .postgres import PostgresStore
from .runtime import engine_factory, self_hosted
from .text import say, shell

LIFETIME = 3600
DIGEST = re.compile('[a-f0-9]{64}')


class SetupBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: SecretStr = Field(min_length=1, max_length=200)
    email: str = Field(strict=True, min_length=3, max_length=254)
    business: WorkspaceConfig


def has_business(store):
    with store.engine.connect() as c:
        return c.execute(text('SELECT EXISTS (SELECT FROM openturn.workspaces)')).scalar_one()


def create_business(store, business, email):
    """One transaction: there is never a business without someone who can sign in to it. Returns their one-time link."""
    link = {}
    store.initialize(business, also=lambda c: link.update(accounts.create(c, store.scope, email, 'admin')))
    return link


def create_setup_app(store, origin, code_digest, finished):
    app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)
    # The same host, origin, body and proxy rules as the app itself. A 160-bit code needs no guess limit.
    app.add_middleware(Boundary, auth=SimpleNamespace(
        config=SimpleNamespace(origin=origin), budgets=SimpleNamespace(peer=lambda *_: None)))

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, _error):
        return JSONResponse({'error': say('setup.invalid')}, status_code=422)

    @app.get('/health')
    def health():
        return {'ok': True}

    @app.get('/setup')
    def page():
        return HTMLResponse(shell())  # Its script, styles and translation come from the app itself.

    @app.post('/setup')
    def create(body: SetupBody):
        supplied = hashlib.sha256(body.code.get_secret_value().encode()).hexdigest()
        if not hmac.compare_digest(supplied, code_digest):
            return JSONResponse({'error': say('setup.code.wrong')},
                                status_code=403)
        if has_business(store):
            return JSONResponse({'error': say('setup.exists')}, status_code=409)
        try:
            created = create_business(store, body.business.model_dump(), body.email)
        except ValueError as error:
            # Only a refusal worded for a page is shown as it is; anything else was written for the operator.
            exists = isinstance(error, Exists)
            shown = str(error) if isinstance(error, accounts.Refused) else say('setup.exists' if exists else 'setup.invalid')
            return JSONResponse({'error': shown}, status_code=409 if exists else 422)
        return JSONResponse({'next': f"/#password={created['token']}"}, background=BackgroundTask(finished))
    return app


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    store = None
    try:
        if not self_hosted():
            raise ValueError('This page is only for OPENTURN_RUNTIME=self-hosted.')
        digest = os.environ.get('OPENTURN_SETUP_CODE_DIGEST', '')
        if argv != ['exists'] and (argv or not DIGEST.fullmatch(digest)):
            raise ValueError('Start this page with: ./openturn install')
        origin = checked_url('origin', os.environ.get('OPENTURN_AUTH_ORIGIN', ''))
        store = PostgresStore(os.environ['OPENTURN_OPERATOR_POSTGRES_URL'], os.environ['OPENTURN_TENANT_ID'],
                              os.environ['OPENTURN_WORKSPACE_ID'], engine_factory=engine_factory())
        if argv:
            print('yes' if has_business(store) else 'no')
            return 0
        if has_business(store):
            raise ValueError('This install already has a business. Manage staff with: ./openturn staff')
        server = None

        def finished():
            server.should_exit = True
        server = uvicorn.Server(uvicorn.Config(create_setup_app(store, origin, digest, finished), host='0.0.0.0',
                                               port=8080, proxy_headers=False, access_log=False, log_level='warning',
                                               limit_concurrency=16, timeout_graceful_shutdown=5))
        timer = threading.Timer(LIFETIME, finished)
        timer.daemon = True
        timer.start()
        server.run()
        print('Setup finished.' if has_business(store) else 'Setup page closed without creating a business.')
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:
        print(f'Setup page failed ({type(error).__name__}).', file=sys.stderr)  # Never the message: it can hold a URL.
        return 1
    finally:
        if store:
            store.close()


if __name__ == '__main__':
    raise SystemExit(main())
