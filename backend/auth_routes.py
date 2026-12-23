"""Same-origin browser auth endpoints. Registered only in explicit secure mode."""
from typing import Annotated
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr


class LoginBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=4096)


class VerifyBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    factor: UUID
    code: Annotated[str, Field(pattern=r'^[0-9]{6}$')]


class PasswordBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: SecretStr = Field(min_length=43, max_length=43)
    password: SecretStr = Field(min_length=1, max_length=1024)


class WorkspaceBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tenant_id: UUID
    workspace_id: UUID


def install_auth_routes(app, auth):
    def token(request):
        return request.cookies.get(auth.config.cookie)

    def csrf(request):
        return request.headers.get('x-openturn-csrf')

    def set_cookie(response, value, max_age):
        response.set_cookie(auth.config.cookie, value, max_age=max_age, httponly=True,
                            secure=auth.config.secure, samesite='lax', path='/')
        return response

    @app.get('/auth/csrf')
    def bootstrap(request: Request):
        value, verification = auth.bootstrap(token(request), request.client.host if request.client else 'unknown')
        response = JSONResponse({'csrf': verification})
        # An existing login cookie must not acquire a new absolute lifetime from a bootstrap GET.
        if value != token(request):
            set_cookie(response, value, 300)
        return response

    @app.post('/auth/login')
    def login(body: LoginBody, request: Request):
        value = auth.login(token(request), csrf(request), body.email, body.password.get_secret_value(),
                           request.client.host if request.client else 'unknown')
        return set_cookie(JSONResponse(auth.info(value)), value, 8*3600)

    if hasattr(auth.provider, 'set_password'):
        @app.post('/auth/password')
        def password(body: PasswordBody, request: Request):
            # Possession of the one-time link is the authority here, so no session or CSRF token is involved.
            auth.throttle('password-ip:' + (request.client.host if request.client else 'unknown'), 30)
            auth.provider.set_password(body.token.get_secret_value(), body.password.get_secret_value())
            return {'ok': True}

    @app.get('/auth/session')
    def session(request: Request):
        return auth.info(token(request))

    @app.post('/auth/workspace')
    def workspace(body: WorkspaceBody, request: Request):
        value = auth.select_workspace(token(request), csrf(request), body.model_dump())
        info = auth.info(value)
        remaining = max(0, (info['expiresAt']-info['serverNow'])//1000)
        return set_cookie(JSONResponse(info), value, remaining)

    @app.post('/auth/activity')
    def activity(request: Request):
        auth.perform(token(request), csrf(request), lambda: None, activity=True)
        return auth.info(token(request))

    @app.post('/auth/logout')
    def logout(request: Request):
        result = auth.logout(token(request), csrf(request))
        response = JSONResponse(result)
        response.delete_cookie(auth.config.cookie, httponly=True,
                               secure=auth.config.secure, samesite='lax', path='/')
        return response

    @app.post('/auth/logout-all')
    def logout_all(request: Request):
        result = auth.logout(token(request), csrf(request), everywhere=True)
        response = JSONResponse(result)
        response.delete_cookie(auth.config.cookie, httponly=True,
                               secure=auth.config.secure, samesite='lax', path='/')
        return response

    @app.post('/auth/mfa/enroll')
    def enroll(request: Request):
        return auth.enroll(token(request), csrf(request))

    @app.post('/auth/mfa/verify')
    def verify(body: VerifyBody, request: Request):
        value = auth.verify(token(request), csrf(request), str(body.factor), body.code)
        info = auth.info(value)
        import time
        return set_cookie(JSONResponse(info), value, max(0, int(info['expiresAt']/1000-time.time())))
