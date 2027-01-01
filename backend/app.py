from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool

from .commands import CommandBody
from .configuration import SAMPLE_CONFIG, SandboxConfig, TzOffset, ZoneName
from .domain import (
    SANDBOX_ONLY,
    STRUCTURAL,
    RuleError,
    clock,
    dispatch_guidance,
    forecast,
    limits,
    slots,
    workspace_availability,
)
from .storage import SANDBOX_COOKIE, SANDBOX_LIFETIME, NoSandbox, SandboxRegistry, Store
from .text import pages, say, shell

ROOT = Path(__file__).resolve().parent.parent
LOGGER = logging.getLogger(__name__)
EXPIRY_INTERVAL_SECONDS = 30
def retention_text() -> str:
    """The privacy summary the customers of a real business read: about that business, never about the demo."""
    from .pg_config import privacy_contact, ticket_retention_days
    contact = privacy_contact()
    return say("privacy.summary", days=ticket_retention_days(), contact=(
        say("privacy.contact_named", contact=contact) if contact else say("privacy.contact_staff")))


class ResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed: bool = Field(default=True, strict=True)


class SandboxCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Literal["sample"] | None = None
    config: SandboxConfig | None = None
    seed: bool = Field(default=False, strict=True)
    tzOffset: TzOffset | None = None  # sample template only; a configuration carries its own
    timeZone: ZoneName | None = None  # sample template only; replaces tzOffset

    @model_validator(mode="after")
    def one_source(self):
        if (self.template is None) == (self.config is None):
            raise ValueError("Choose the sample template or provide a configuration.")
        if self.config is not None and (self.tzOffset is not None or self.timeZone is not None):
            raise ValueError("Put the time zone inside the configuration.")
        if self.timeZone is not None and self.tzOffset:
            raise ValueError("Use either a named time zone or a UTC offset.")
        return self


def create_app(store: Store | None = None, *, auth=None, assets_dir: Path | None = None,
               callbacks: dict | None = None) -> FastAPI:
    from .runtime import profile, self_hosted, validate_web
    validate_web()
    hosted_runtime = profile() != "local"
    auth_mode = os.environ.get("OPENTURN_AUTH_MODE", "secure" if auth else "demo")
    if auth_mode not in {"demo", "secure"}:
        raise ValueError("OPENTURN_AUTH_MODE must be demo or secure.")
    if auth and auth_mode != "secure":
        raise ValueError("An auth adapter cannot be used in simulated demo mode.")
    from .demo_hosting import DemoHosting, sandbox_limits
    demo_hosting = DemoHosting.from_environment(auth_mode=auth_mode, hosted=hosted_runtime)
    from .http_boundary import security_headers
    headers = security_headers()  # Fail at startup, not on the first request.
    if auth_mode == "secure" and store is None and os.environ.get("OPENTURN_STORE") != "postgres":
        raise ValueError("Secure authentication requires PostgreSQL; no SQLite fallback is allowed.")
    if auth_mode == "secure":
        from .auth import Auth, AuthConfig
        from .postgres import PostgresStore
        config = auth.config if auth else AuthConfig.from_environment()
        if store is not None and not isinstance(store, PostgresStore):
            raise ValueError("Secure authentication requires PostgreSQL.")
    owned_store, owned_auth = store is None, auth is None
    if store is None:
        adapter = os.environ.get("OPENTURN_STORE", "sqlite")
        if adapter == "postgres":
            from .postgres import PostgresStore
            store = PostgresStore.from_environment()
        elif adapter == "sqlite":
            store = SandboxRegistry(os.environ.get("OPENTURN_DB", str(ROOT / "data" / "openturn.sqlite")),
                                    **sandbox_limits())
        else:
            raise ValueError("OPENTURN_STORE must be sqlite or postgres.")
    if auth_mode == "secure":
        try:
            auth = auth or Auth(store, config)
            if auth.store is not store:
                raise ValueError("Auth and workspace store must share the same transaction engine.")
            auth.validate_runtime()
        except Exception:
            if owned_auth and auth:
                auth.close()
            if owned_store:
                store.close()
            raise

    # Demo sandboxes: each visitor's cookie selects their own scoped store. An explicitly
    # supplied single Store keeps the original one-workspace demo behaviour.
    sandboxes = store if isinstance(store, SandboxRegistry) else None
    # Hosted-service waitlist beside the sandbox demo: its own file, never swept or reset with demo data.
    waitlist = None
    if sandboxes and not auth:
        from .waitlist import WaitlistStore
        waitlist = WaitlistStore(os.environ.get("OPENTURN_WAITLIST_DB") or sandboxes.path.parent / "waitlist.sqlite")

    def sweep():
        return sandboxes.delete_expired() if sandboxes else store.get()

    def scoped(request: Request) -> Store:
        return sandboxes.resolve_owner(request.cookies.get(SANDBOX_COOKIE)) if sandboxes else store

    @asynccontextmanager
    async def lifespan(_app):
        async def expiry_loop():
            while True:
                await asyncio.sleep(EXPIRY_INTERVAL_SECONDS)
                try:
                    if auth:
                        await run_in_threadpool(auth.sweep)
                    else:
                        await run_in_threadpool(sweep)
                except RuleError as error:
                    if error.status != 503:
                        raise
                    LOGGER.warning("Expiry sweep postponed after a retryable database failure; will retry.")
                except DBAPIError as error:
                    if not error.connection_invalidated:
                        raise
                    LOGGER.warning("Expiry sweep postponed after a lost database connection; will retry.")
        task = asyncio.create_task(expiry_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            finally:
                try:
                    if waitlist:
                        waitlist.close()
                finally:
                    if owned_auth and auth:
                        auth.close()
                    if owned_store:
                        store.close()

    app = FastAPI(title="OpenTurn", docs_url="/api/docs" if not auth else None,
                  openapi_url="/openapi.json" if not auth else None,
                  redoc_url="/redoc" if not auth else None, lifespan=lifespan)

    def protected(request, response, operation, *, command=None):
        if not auth:
            return operation()
        token = request.cookies.get(auth.config.cookie)
        session_meta = {}
        result = auth.perform(token, request.headers.get("x-openturn-csrf"), operation, command=command,
                              session_meta=session_meta,
                              budget_action=("link" if command == "guest_access" and request.url.path.endswith("/guest-link") else
                                             "staff-command" if request.url.path == "/api/access" and command else
                                             "slots" if request.url.path == "/api/slots" else
                                             "read" if command is None else None))
        # Public verification tag, not a bearer credential or provider token. A browser tab
        # must discard a response if its cookies switched to another login while it was open.
        response.headers['X-OpenTurn-Session'] = auth.csrf(token)
        response.headers['X-OpenTurn-Session-Remaining'] = str(session_meta['remainingMs'])
        response.headers['X-OpenTurn-Role'] = session_meta['role']
        response.headers['X-OpenTurn-Workspace'] = session_meta['scope']['workspace_id']
        response.headers['X-OpenTurn-Tenant'] = session_meta['scope']['tenant_id']
        return result

    from .http_boundary import Boundary
    app.add_middleware(Boundary, auth=auth, demo=demo_hosting, waitlist=waitlist, headers=headers)

    @app.exception_handler(RuleError)
    async def rule_error(_request, error: RuleError):
        headers = {"Retry-After": str(getattr(error, "retry_after", 1))} if error.status in {429, 503} else {}
        if getattr(error, "definitive", False):
            headers["X-OpenTurn-Outcome"] = "rejected"
        body = {"error": str(error), **({"needsSandbox": True} if isinstance(error, NoSandbox) else {})}
        return JSONResponse(body, status_code=error.status, headers=headers)

    if auth:
        from .auth_routes import install_auth_routes
        install_auth_routes(app, auth)
        from .brand import install_brand_routes
        install_brand_routes(app, auth)
        from .agents import install_agent_routes
        from .mcp import install_mcp_route
        install_agent_routes(app, auth)
        install_mcp_route(app, auth)
        from .connect import install_connect_routes
        install_connect_routes(app, auth, lambda: HTMLResponse(shell()))
        if auth.config.provider == 'local':
            from .team import install_team_routes
            install_team_routes(app, auth)
        from .providers import InvalidCallback

        # No provider is configured by default, so this answers 404 until a deployment sets a webhook secret.
        providers = dict(callbacks or {})
        if callbacks is None:
            from .resend import reports_from_environment
            configured = reports_from_environment()
            if configured:
                providers[configured.name] = configured

        @app.post("/hooks/{provider}")
        async def delivery_callback(provider: str, request: Request):
            """Record a provider's signed delivery reports. The sending worker applies them later, so this
            route cannot change a message and answers the same whether or not it knows the message."""
            adapter = providers.get(provider)
            if adapter is None:
                return JSONResponse({"error": say("request.not_found")}, status_code=404)
            try:
                reports = adapter.parse_callback(dict(request.headers), await request.body())
            except InvalidCallback:
                return JSONResponse({"error": say("rule.hook.unverified")}, status_code=401)
            await run_in_threadpool(store.record_delivery_reports, provider, reports)
            return {"ok": True}
        from .stop import install_stop_routes
        from .stop import key_from_environment as stop_key
        if stop_key():
            install_stop_routes(app, store, stop_key())
        from .contacts import key_from_environment
        from .guest_routes import install_guest_routes
        install_guest_routes(app, auth, protected, key_from_environment())

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error(_request, _error):
        return JSONResponse({"error": say("rule.request.invalid")}, status_code=422)

    if auth_mode == "secure":
        business_retention = retention_text()  # A bad setting fails at startup.

    @app.get("/retention-policy")
    def retention_policy():
        from fastapi.responses import PlainTextResponse
        if auth_mode == "secure":
            return PlainTextResponse(business_retention)
        return PlainTextResponse(
            "OpenTurn controlled demo retention policy\n\n"
            "Ticket access ends at the workspace cutoff. Standard demo workspaces last at most 48 hours. "
            "The HunteInvest-hosted pilot, hosted service and self-hosted real-clock workspaces have no demo expiry. "
            "Their ticket data remains until the operator removes it under the service's retention policy. "
            "Demo appointments can show future dates up to 30 days ahead, but demo data is still deleted "
            "at its 48-hour deadline. "
            "New ticket operations and saved-link access are denied at expiry even if cleanup is delayed. "
            "A command admitted before expiry may finish afterward.\n\n"
            "At a demo cutoff or explicit operator expiry, tickets, appointment/occupancy history, simulated notifications, retry records and workspace "
            "guest links/rights are logically deleted. Scheduled cleanup targets five minutes when healthy; "
            "outages and locked workspaces can delay deletion. Shared guest identities retain other workspace "
            "rights and expire within 48 hours; staff sessions use their own shorter deadlines. "
            "An explicit recovery link for a future appointment can remain valid until 48 hours after its "
            "scheduled start, bounded by demo expiry where applicable and staff revocation. Save that link to "
            "reopen an appointment after browser access expires.\n\n"
            "Workspace configuration, staff identities and memberships remain until operator removal. "
            "Minimal restricted cleanup diagnostics are kept for seven days. Abuse counters use pseudonymized "
            "keys that expire within one hour, with the same healthy cleanup target afterward. Guest creation "
            "accounting is removed with ticket data, including after device logout. An explicit reset invalidates "
            "old public entry URLs and requires fresh administrator opt-in.\n\n"
            "Where email updates are switched on for a workspace, an address a customer chooses to add is "
            "deleted with the ticket data, or at once when they stop updates. If this deployment recognises "
            "returning customers, a keyed code that cannot be turned back into the address is kept with a "
            "visit count, dates and services used until removal is requested from the operator.\n\n"
            "Logical deletion does not securely erase database pages, WAL, replicas, backups or copies "
            "saved by users. Backup retention requires separate operator configuration. No external "
            "notification delivery, storage objects or customer exports are currently enabled. Contact "
            "the workspace operator for account removal, recovery and the actual backup policy."
        )

    from .about import link_source, source_url
    source = source_url()

    @app.get("/api/config")
    def configuration():
        if auth:
            from .brand import of_install
            return {"authMode": auth_mode, "source": source, "brand": of_install(auth)}
        return {"authMode": auth_mode, "source": source}

    if sandboxes:
        @app.post("/api/sandboxes")
        def create_sandbox(body: SandboxCreate, request: Request, response: Response):
            config = ({**SAMPLE_CONFIG, "tzOffset": body.tzOffset or 0, "timeZone": body.timeZone}
                      if body.template else body.config.model_dump())
            token = sandboxes.create(config, template=body.template, seed=body.seed,
                                     replace=request.cookies.get(SANDBOX_COOKIE),
                                     peer=(request.client.host if request.client else "unknown"))
            response.set_cookie(SANDBOX_COOKIE, token, max_age=SANDBOX_LIFETIME // 1000, path="/",
                                httponly=True, samesite="lax", secure=request.url.scheme == "https")
            return {"ok": True}

        @app.get("/api/sandbox")
        def sandbox_info(request: Request):
            try:
                current = scoped(request)
                snapshot = current.snapshot()
            except NoSandbox:
                return {"role": "none"}
            return {"role": "owner", "name": current.name, "template": current.template,
                    "tzOffset": snapshot.state.get("tzOffset", 0), "timeZone": snapshot.state.get("timeZone"),
                    "expiresAt": snapshot.state["expiresAt"]}
    else:
        @app.get("/api/sandbox")
        def sandbox_info_unavailable():
            return {"role": "unavailable"}

    @app.get("/api/state")
    def state(request: Request, response: Response):
        current = scoped(request)
        snapshot = protected(request, response, (lambda: store.snapshot(history=False)) if auth else current.snapshot)
        s, real = snapshot.state, snapshot.real
        named = ({"name": current.name, "template": current.template, "tzOffset": s.get("tzOffset", 0),
                  "timeZone": s.get("timeZone")} if sandboxes else {})
        return {**{k: v for k, v in s.items() if k != "receipts"}, **named, "now": clock(s, real), "limits": limits(s),
                "forecasts": forecast(s, real), "availability": workspace_availability(s, real),
                "dispatch": {lane["id"]: dispatch_guidance(s, lane, clock(s, real)) for lane in s["lanes"]},
                "storage": ("PostgreSQL · verified actor access; " if hosted_runtime else
                            "Disposable local PostgreSQL · verified actor access; ") +
                "tenant RLS enforced" if auth else store.storage_description}

    @app.get("/api/slots")
    def available_slots(request: Request, response: Response, service: str | None = Query(default=None, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"),
                        ignore: UUID | None = None, day: str | None = Query(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')):
        """Bookable starts; `ignore` is a ticket being moved, whose own booking must not block its new time."""
        current = scoped(request)
        snapshot = protected(request, response, (lambda: store.snapshot(history=False)) if auth else current.snapshot)
        if service is None:
            enabled = [x["id"] for x in snapshot.state["services"] if x["enabled"]]
            service = "check" if "check" in enabled or not enabled else enabled[0]
        return {"slots": slots(snapshot.state, service, snapshot.real, str(ignore) if ignore else None, day=day)[:192 if day else 40]}

    @app.get('/api/calendar')
    def business_calendar(request: Request, response: Response, year: int = Query(ge=2000, le=2100), month: int = Query(ge=1, le=12)):
        from .business_calendar import month_view
        current = scoped(request)
        snapshot = protected(request, response, (lambda: store.snapshot(history=False)) if auth else current.snapshot)
        return month_view(snapshot.state, year, month, snapshot.real)

    @app.post("/api/command")
    def command(body: CommandBody, request: Request, response: Response,
                idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
        payload = body.command.model_dump(exclude_unset=True)
        # The administrator of a business may change its services and bays; auth.py holds that to administrators.
        if payload["type"] in SANDBOX_ONLY and not sandboxes and not (auth and payload["type"] in STRUCTURAL):
            structural = payload["type"] in STRUCTURAL
            raise RuleError(say("rule.demo.structure_only" if structural else "rule.demo.zone_only"), 403)
        current = scoped(request)
        return protected(request, response, lambda: current.command(payload, idempotency_key, body.version, body.session),
                         command=payload["type"])

    if auth:
        @app.get("/api/events")
        def events(request: Request, response: Response, cursor: str | None = None, limit: int = 50):
            from .history import page
            return protected(request, response, lambda: page(auth, cursor, limit))

    @app.post("/api/reset")
    def reset(body: ResetBody, request: Request):
        if auth:
            raise RuleError(say("rule.demo.lifecycle"), 403)
        scoped(request).reset(body.seed)
        return {"ok": True}

    @app.post("/api/expire")
    def expire(request: Request, response: Response):
        if auth:
            raise RuleError(say("rule.demo.lifecycle"), 403)
        scoped(request).expire()
        if sandboxes:
            response.delete_cookie(SANDBOX_COOKIE, path="/", httponly=True, samesite="lax")
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True, "runtime": "Python / FastAPI", "mode": "secure-self-hosted" if self_hosted()
                else "secure-private-hosted" if hosted_runtime
                else "secure-local-validation" if auth
                else "fictional-local-demo"}

    @app.get("/ready")
    async def ready():
        from .runtime import readiness
        try:
            ok = await asyncio.wait_for(run_in_threadpool(readiness, store, auth), timeout=4)
        except Exception:
            ok = False
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    @app.get("/assets/{filename}")
    def assets(filename: Literal["main.js", "main.css"]):
        return FileResponse((assets_dir or ROOT / "dist") / filename)

    @app.get("/license")
    def license_text():
        """The notices and license, so every copy can show them without another site."""
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse("\n\n".join((ROOT / name).read_text(encoding="utf-8") for name in ("NOTICE", "LICENSE")))

    @app.get("/")
    def index():
        return HTMLResponse(shell())

    @app.get("/api/language")
    def page_language():
        """The pages' wording in the install's language; nothing while it is English, which is built in."""
        return pages()

    if self_hosted():
        return app  # The pages below describe HunteInvest's own site, not this business.

    @app.get("/welcome")
    def landing():
        """Static landing page: what OpenTurn is and how to use it. No scripts, no data."""
        from .waitlist import landing_html
        html = landing_html((ROOT / "web" / "landing.html").read_text(encoding="utf-8"), offered=waitlist is not None)
        if demo_hosting.origin:
            # Hosted preview: the bare address redirects here, so "Try the demo" must enter the demo itself.
            from .demo_hosting import DEMO_ENTRY
            html = html.replace('href="/"', f'href="{DEMO_ENTRY}"')
        return HTMLResponse(link_source(html, source))

    @app.get("/privacy")
    def privacy():
        """Static privacy notice for the hosted demo and its waitlist. No scripts, no data."""
        return HTMLResponse((ROOT / "web" / "privacy.html").read_text(encoding="utf-8"))

    return app
