"""Strict guest/public HTTP boundary; bearer secrets are accepted only in JSON bodies."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .contacts import overview
from .guests import Guests


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Join(Strict):
    type: Literal["join"]
    serviceId: str = Field(min_length=1, max_length=100)


class Book(Strict):
    type: Literal["book"]
    offer: str = Field(min_length=1, max_length=4096)


class Transition(Strict):
    type: Literal["cancel", "checkin"]
    ticketId: UUID
    ticketVersion: int = Field(strict=True, ge=0)


class GuestCommand(Strict):
    generation: UUID
    command: Annotated[Join | Book | Transition, Field(discriminator="type")]


class Claim(Strict):
    secret: str = Field(min_length=43, max_length=43)


class Contact(Strict):
    destination: str = Field(min_length=3, max_length=254)
    noticeVersion: str = Field(min_length=1, max_length=40)


class Access(Strict):
    guestEnabled: bool = Field(strict=True)
    boardEnabled: bool = Field(strict=True)


def install_guest_routes(app, auth, protected, fingerprint_key=None):
    guests = app.state.guests = Guests(auth, fingerprint_key)

    def cookie(request):
        return request.cookies.get(guests.cookie)

    def csrf(request):
        return request.headers.get("x-openturn-csrf")

    def client(request):
        return request.client.host if request.client else "unknown"

    def set_cookie(response, token, info):
        response.set_cookie(
            guests.cookie,
            token,
            httponly=True,
            secure=auth.config.secure,
            samesite="lax",
            path="/",
            max_age=max(0, (info["expiresAt"] - info["serverNow"]) // 1000),
        )
        return response

    def tag(response, token, entry=None):
        response.headers["X-OpenTurn-Guest"] = auth.csrf(token)
        if entry is not None:
            response.headers["X-OpenTurn-Entry"] = entry
        return response

    @app.get("/guest/csrf")
    def bootstrap(request: Request):
        token, info = guests.bootstrap(cookie(request), client(request))
        response = JSONResponse(info)
        if token != cookie(request):
            set_cookie(response, token, info)
        return tag(response, token)

    @app.get("/guest/session")
    def session(request: Request):
        with auth.database() as c:
            row = guests.session(c, cookie(request))
            return tag(JSONResponse(guests.info(row, cookie(request), c)), cookie(request))

    @app.post("/guest/logout")
    def logout(request: Request):
        response = JSONResponse(guests.logout(cookie(request), csrf(request)))
        response.delete_cookie(guests.cookie, httponly=True, secure=auth.config.secure, samesite="lax", path="/")
        return response

    @app.post("/guest/claim")
    def claim(body: Claim, request: Request):
        token, info = guests.claim(cookie(request), csrf(request), body.secret)
        return tag(set_cookie(JSONResponse(info), token, info), token)

    @app.get("/public/{entry}/catalog")
    def catalog(entry: str, request: Request):
        return guests.public(entry, "catalog", token=cookie(request))

    @app.get("/public/{entry}/slots")
    def available(entry: str, request: Request, service: str = Query(default="check", min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"),
                  day: str | None = Query(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')):
        return guests.public(entry, "slots", service, token=cookie(request), day=day)

    @app.get('/public/{entry}/calendar')
    def calendar(entry: str, request: Request, year: int = Query(ge=2000, le=2100), month: int = Query(ge=1, le=12)):
        return guests.public(entry, 'calendar', token=cookie(request), year=year, month=month)

    @app.get("/public/{entry}/board")
    def board(entry: str, request: Request):
        return guests.public(entry, "board", token=cookie(request))

    @app.get("/guest/{entry}/tickets")
    def own(entry: str, request: Request):
        return tag(JSONResponse(guests.own(cookie(request), entry)), cookie(request), entry)

    @app.post("/guest/{entry}/command")
    def command(
        entry: str,
        body: GuestCommand,
        request: Request,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=100)],
    ):
        result = guests.command(
            cookie(request),
            csrf(request),
            entry,
            body.command.model_dump(mode="json"),
            str(body.generation),
            idempotency_key,
        )
        return tag(JSONResponse(result), cookie(request), entry)

    @app.post("/guest/{entry}/tickets/{ticket}/recovery")
    def recovery(entry: str, ticket: UUID, request: Request):
        return tag(
            JSONResponse(guests.recovery(cookie(request), csrf(request), entry, str(ticket))), cookie(request), entry
        )

    @app.post("/guest/{entry}/tickets/{ticket}/contact")
    def contact(entry: str, ticket: UUID, body: Contact, request: Request):
        result = guests.contact(cookie(request), csrf(request), entry, str(ticket), body.model_dump())
        return tag(JSONResponse(result), cookie(request), entry)

    @app.post("/guest/{entry}/tickets/{ticket}/contact/withdraw")
    def withdraw(entry: str, ticket: UUID, request: Request):
        return tag(JSONResponse(guests.contact(cookie(request), csrf(request), entry, str(ticket))),
                   cookie(request), entry)

    @app.get("/api/notifications")
    def notifications(request: Request, response: Response):
        return protected(request, response, lambda: overview(auth.store))

    @app.get("/api/access")
    def access(request: Request, response: Response):
        return protected(request, response, guests.settings)

    @app.post("/api/access")
    def publish(body: Access, request: Request, response: Response):
        return protected(
            request,
            response,
            lambda: guests.settings({"guest": body.guestEnabled, "board": body.boardEnabled}),
            command="settings",
        )

    @app.post("/api/tickets/{ticket}/guest-link")
    def desk(ticket: UUID, request: Request, response: Response):
        return protected(request, response, lambda: guests.desk(str(ticket), issue=True), command="guest_access")

    @app.post("/api/tickets/{ticket}/revoke-guest")
    def revoke(ticket: UUID, request: Request, response: Response):
        return protected(request, response, lambda: guests.desk(str(ticket), issue=False), command="guest_access")
