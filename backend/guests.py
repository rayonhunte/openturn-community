"""Private guest capabilities and explicit public projections for the trusted BFF."""

from __future__ import annotations

import hmac
import json
import secrets
from contextlib import contextmanager
from datetime import timedelta

from cryptography.fernet import InvalidToken
from sqlalchemy import text

from . import brand, contacts
from .abuse import Capacity
from .auth import digest
from .business_calendar import booking_days, configuration, month_view
from .domain import RuleError, clock, execute, forecast, slots, uid, workspace_availability
from .postgres import fingerprint, instant, millis
from .text import say

NOT_FOUND = "guest.unavailable"  # The entry every such refusal reads.
MAX_GRANTS = 5000


class Guests:
    def __init__(self, auth, fingerprint_key=None):
        self.auth, self.store, self.fingerprint_key = auth, auth.store, fingerprint_key
        self.cookie = "__Host-openturn-guest" if auth.config.secure else "openturn-dev-guest"

    def session(self, c, token, csrf=None, *, write=False):
        row = (
            c.execute(
                text("SELECT * FROM openturn_auth.guest_sessions WHERE digest=:d FOR UPDATE"),
                {"d": digest(token or "")},
            )
            .mappings()
            .one_or_none()
        )
        if row is None or row["expires_at"] <= self.auth.now(c):
            raise RuleError(say("guest.session.unavailable"), 401)
        if write and (not csrf or not hmac.compare_digest(csrf, self.auth.csrf(token))):
            raise RuleError(say("request.verification"), 403)
        return row

    def info(self, row, token, c):
        return {
            "csrf": self.auth.csrf(token),
            "tag": self.auth.csrf(token),
            "serverNow": millis(self.auth.now(c)),
            "expiresAt": millis(row["expires_at"]),
        }

    def bootstrap(self, token, client):
        self.auth.throttle("guest-bootstrap:" + client, 100)
        with self.auth.database() as c:
            try:
                row = self.session(c, token)
            except RuleError as e:
                if e.status != 401:
                    raise
                self.auth.budgets.consume([("guest-issuance:peer:" + client, 30, 300),
                                           ("guest-issuance:global", 300, 60)])
                token = secrets.token_urlsafe(32)
                now = self.auth.now(c)
                row = (
                    c.execute(
                        text("""INSERT INTO openturn_auth.guest_sessions(guest_id,digest,created_at,expires_at)
                    VALUES (:id,:d,:now,:end) RETURNING *"""),
                        {"id": uid(), "d": digest(token), "now": now, "end": now + timedelta(hours=48)},
                    )
                    .mappings()
                    .one()
                )
            return token, self.info(row, token, c)

    def publication(self, c, entry):
        row = (
            c.execute(text("SELECT * FROM openturn_auth.publications WHERE entry_id=:entry"), {"entry": entry})
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise RuleError(say(NOT_FOUND), 404)
        return dict(row)

    def settings(self, values=None):
        with self.store.atomic() as (c, workspace, _):
            if values is not None:
                if workspace["expired"] or (workspace['expires_at'] is not None and workspace["expires_at"] <= self.auth.now(c)):
                    raise RuleError(say(NOT_FOUND), 404)
                c.execute(
                    text("""INSERT INTO openturn_auth.publications
                    (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
                    VALUES (:tenant_id,:workspace_id,:entry,:guest,:board)
                    ON CONFLICT (tenant_id,workspace_id) DO UPDATE
                    SET guest_enabled=excluded.guest_enabled,board_enabled=excluded.board_enabled"""),
                    {**self.store.scope, "entry": secrets.token_hex(16), **values},
                )
            row = (
                c.execute(
                    text(
                        "SELECT * FROM openturn_auth.publications "
                        "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"
                    ),
                    self.store.scope,
                )
                .mappings()
                .one_or_none()
            )
            return {
                "entry": row["entry_id"] if row else None,
                "guestEnabled": row["guest_enabled"] if row else False,
                "boardEnabled": row["board_enabled"] if row else False,
            }

    @contextmanager
    def workspace(self, c, publication, guest=None, *, write=False, claim_digest=None, budget="read", identity=None):
        scope = {k: str(publication[k]) for k in ("tenant_id", "workspace_id")}

        def valid(connection):
            if guest and guest["expires_at"] <= self.auth.now(connection):
                raise RuleError(say("guest.session.expired"), 401)

        with self.store.authorized(
            c,
            None,
            valid,
            scope=scope,
            guest_id=guest["guest_id"] if guest else None,
            public_id=None if guest else publication["entry_id"],
            claim_digest=claim_digest,
        ):
            query = "SELECT * FROM openturn.workspaces WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"
            workspace = (
                c.execute(text(query + (" FOR UPDATE" if write or guest else "")), scope).mappings().one_or_none()
            )
            real = millis(self.auth.now(c))
            valid(c)
            if workspace is None or workspace["expired"] or (workspace['expires_at'] is not None and millis(workspace["expires_at"]) <= real):
                raise RuleError(say(NOT_FOUND), 404)
            # Entry opt-out and link revocation are rechecked after workspace lock waits.
            current = self.publication(c, publication["entry_id"])
            if budget:
                self.auth.budgets.scoped(budget, scope, str(guest["guest_id"]) if guest else identity)
            state = self.store._read(c, workspace, receipts=False, events=write)
            yield state, real, current
            if state['expiresAt'] is not None and millis(self.auth.now(c)) >= state["expiresAt"]:
                raise RuleError(say(NOT_FOUND), 404)
            valid(c)

    def public(self, entry, kind, service=None, token=None, *, day=None, year=None, month=None):
        with self.auth.database() as c:
            identity = c.execute(text("""SELECT guest_id::text FROM openturn_auth.guest_sessions
                WHERE digest=:digest AND expires_at>clock_timestamp()"""),
                {"digest": digest(token or "")}).scalar_one_or_none() if token else None
            p = self.publication(c, entry)
            flag = "board_enabled" if kind == "board" else "guest_enabled"
            if not p[flag]:
                raise RuleError(say(NOT_FOUND), 404)
            with self.workspace(c, p, budget="slots" if kind == "slots" else "read", identity=identity) as (s, real, p):
                if kind == "slots":
                    self.auth.budgets.scoped("read", self.store.scope, identity)
                if not p[flag]:
                    raise RuleError(say(NOT_FOUND), 404)
                if kind == 'calendar':
                    return month_view(s, year, month, real)
                if kind == "board":
                    return {
                        "brand": brand.of_entry(c, entry),
                        "serving": [
                            {"number": t["number"], "status": t["status"], "bay": self.bay(s, t.get("laneId"))}
                            for t in s["tickets"]
                            if t["status"] in {"called", "serving"}
                        ],
                        "waitingCount": sum(t["status"] == "waiting" for t in s["tickets"]),
                    }
                if kind == "slots":
                    return {
                        "slots": [
                            {
                                "at": v["at"],
                                "bay": self.bay(s, v["laneId"]),
                                "offer": self.auth.cipher.encrypt(
                                    json.dumps(
                                        {
                                            "entry": entry,
                                            "purpose": "guest-slot",
                                            "issued": real,
                                            "until": real + 300000,
                                            "generation": s["session"],
                                            "serviceId": service,
                                            **v,
                                        }
                                    ).encode()
                                ).decode(),
                            }
                            for v in slots(s, service, real, day=day)[:192 if day else 40]
                        ]
                    }
                return {
                    "brand": brand.of_entry(c, entry),
                    "generation": s["session"],
                    "availability": workspace_availability(s, real),
                    "now": clock(s, real),
                    "open": s["open"],
                    "close": s["close"],
                    "timeZone": configuration(s)['timeZone'],
                    "bookingDays": booking_days(s),
                    "workspaceExpiresAt": s['expiresAt'],
                    "services": [
                        {k: v[k] for k in ("id", "name", "duration", "description")}
                        for v in s["services"]
                        if v["enabled"]
                    ],
                }

    @staticmethod
    def bay(s, lane):
        return next((say("guest.bay", number=f"{i + 1:02}") for i, r in enumerate(s["lanes"]) if r["id"] == lane), None)

    def projection(self, s, ticket, real, estimates):
        service = next(v for v in s["services"] if v["id"] == ticket["serviceId"])
        return {
            **{
                k: ticket[k]
                for k in ("id", "number", "status", "version", "kind", "scheduledAt", "arrivedAt")
                if k in ticket
            },
            "service": service["name"],
            "bay": self.bay(s, ticket.get("laneId")),
            "estimate": estimates.get(ticket["id"]),
            "generation": s["session"],
        }

    def grant(self, c, guest, ticket, *, expires=None):
        params = {**self.store.scope, "guest": guest["guest_id"], "ticket": ticket}
        if expires:
            exists = c.execute(text("""SELECT 1 FROM openturn_auth.guest_grants WHERE tenant_id=:tenant_id
                AND workspace_id=:workspace_id AND ticket_id=:ticket AND guest_id=:guest"""), params).scalar_one_or_none()
            if not exists and c.execute(text("""SELECT count(*) FROM openturn_auth.guest_grants
                WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), self.store.scope).scalar_one() >= MAX_GRANTS:
                raise Capacity(say("limit.workspace.guests"))
            c.execute(
                text("""INSERT INTO openturn_auth.guest_grants
                (tenant_id,workspace_id,ticket_id,guest_id,expires_at)
                VALUES (:tenant_id,:workspace_id,:ticket,:guest,:end)
                ON CONFLICT (tenant_id,workspace_id,ticket_id,guest_id) DO UPDATE
                SET expires_at=excluded.expires_at"""),
                {**params, "end": min(expires, guest["expires_at"])},
            )
        allowed = c.execute(
            text("""SELECT 1 FROM openturn_auth.guest_grants
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND ticket_id=:ticket
            AND guest_id=:guest AND expires_at>clock_timestamp()"""),
            params,
        ).scalar_one_or_none()
        if allowed is None:
            raise RuleError(say(NOT_FOUND), 404)

    def own(self, token, entry):
        with self.auth.database() as c:
            g = self.session(c, token)
            p = self.publication(c, entry)
            with self.workspace(c, p, g) as (s, real, _):
                ids = {
                    str(v)
                    for v in c.execute(
                        text("""SELECT ticket_id FROM openturn_auth.guest_grants
                    WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND guest_id=:guest
                    AND expires_at>clock_timestamp()"""),
                        {**self.store.scope, "guest": g["guest_id"]},
                    ).scalars()
                }
                owned = [t for t in s["tickets"] if t["id"] in ids]
                estimates = forecast(s, real) if owned else {}
                held = contacts.held(c, self.store.scope)  # Row security limits this to the guest's own tickets.
                return {
                    "contact": {"available": contacts.enabled(c, self.store.scope),
                                **contacts.notice(self.fingerprint_key, persistent=s['expiresAt'] is None)},
                    **self.info(g, token, c),
                    "expiresAt": min(millis(g["expires_at"]), s["expiresAt"]) if s['expiresAt'] is not None else millis(g['expires_at']),
                    "entry": entry,
                    "brand": brand.of_entry(c, entry),
                    "now": clock(s, real),
                    "generation": s["session"],
                    "tickets": [{**self.projection(s, t, real, estimates), "contact": held.get(t["id"])}
                                for t in owned],
                }

    def command(self, token, csrf, entry, command, generation, key):
        with self.auth.database() as c:
            g = self.session(c, token, csrf, write=True)
            p = self.publication(c, entry)
            with self.workspace(c, p, g, write=True, budget=None) as (s, real, p):
                if s["session"] != generation:
                    raise RuleError(say("guest.workspace.changed"), 409)
                params = {**self.store.scope, "guest": g["guest_id"], "generation": generation, "key": key}
                cached = (
                    c.execute(
                        text("""SELECT fingerprint,ticket_id FROM openturn_auth.guest_receipts
                    WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND guest_id=:guest
                    AND generation_token=:generation AND idempotency_key=:key"""),
                        params,
                    )
                    .mappings()
                    .one_or_none()
                )
                value = fingerprint(command)
                if cached:
                    self.grant(c, g, str(cached["ticket_id"]))
                    if cached["fingerprint"] != value:
                        raise RuleError(say("store.retry.reused"), 409)
                    return {"ticketId": str(cached["ticket_id"])}
                from .abuse import receipt_budget
                pool = receipt_budget(c, "openturn_auth.guest_receipts", self.store.scope,
                                      command["type"] in {"cancel", "checkin"})
                self.auth.budgets.scoped("guest-command", self.store.scope, str(g["guest_id"]))
                if command["type"] in {"join", "book"}:
                    counts = c.execute(text("""SELECT count(*) AS active,
                        count(*) FILTER(WHERE t.status='booked') AS bookings
                        FROM openturn_auth.guest_creations gc JOIN openturn.tickets t
                        USING(tenant_id,workspace_id,ticket_id)
                        WHERE gc.tenant_id=:tenant_id AND gc.workspace_id=:workspace_id AND gc.guest_id=:guest
                        AND t.status IN ('waiting','booked','called','serving')"""), params).mappings().one()
                    if counts["active"] >= 3 or command["type"] == "book" and counts["bookings"] >= 2:
                        raise RuleError(say("guest.ticket.limit"), 409)
                    if not p["guest_enabled"]:
                        raise RuleError(say(NOT_FOUND), 404)
                    if command["type"] == "book":
                        try:
                            offer = json.loads(self.auth.cipher.decrypt(command["offer"].encode()))
                            if (
                                offer["entry"] != entry
                                or offer["generation"] != generation
                                or offer["purpose"] != "guest-slot"
                                or not offer["issued"] <= real < offer["until"]
                                or offer["until"] - offer["issued"] != 300000
                            ):
                                raise ValueError
                            canonical = {k: offer[k] for k in ("serviceId", "at", "laneId")}
                        except (InvalidToken, ValueError, KeyError, TypeError):
                            raise RuleError(say("guest.offer.expired"), 409) from None
                        canonical["type"] = "book"
                    else:
                        canonical = {"type": "join", "serviceId": command["serviceId"], "source": "customer"}
                else:
                    self.grant(c, g, command["ticketId"])
                    canonical = command
                if command["type"] in {"join", "book"}:
                    self.auth.budgets.scoped("create", self.store.scope, str(g["guest_id"]), connection=c)
                result = execute(s, canonical, real=real)
                if command["type"] in {"join", "book"}:
                    self.grant(c, g, result["ticketId"], expires=instant(s["expiresAt"]) if s['expiresAt'] is not None else g['expires_at'])
                s["version"] += 1
                self.store._write(c, s, real, receipts=False)
                if command["type"] in {"join", "book"}:
                    c.execute(text("""INSERT INTO openturn_auth.guest_creations
                        (tenant_id,workspace_id,ticket_id,guest_id) VALUES (:tenant_id,:workspace_id,:ticket,:guest)"""),
                        {**params, "ticket": result["ticketId"]})
                c.execute(
                    text("""INSERT INTO openturn_auth.guest_receipts
                    (tenant_id,workspace_id,generation_token,guest_id,idempotency_key,fingerprint,ticket_id,pool)
                    VALUES (:tenant_id,:workspace_id,:generation,:guest,:key,:fp,:ticket,:pool)"""),
                    {**params, "fp": value, "ticket": result["ticketId"], "pool": pool},
                )
                return result

    def contact(self, token, csrf, entry, ticket, value=None):
        """Add or replace the email for one owned ticket, or withdraw it when ``value`` is None."""
        with self.auth.database() as c:
            g = self.session(c, token, csrf, write=True)
            if value is not None:
                # Each new address is sent a message, so a browser gets few of them.
                self.auth.budgets.consume([("contact-guest:" + str(g["guest_id"]), 5, 3600)])
            p = self.publication(c, entry)
            with self.workspace(c, p, g, write=True, budget="link") as (s, _, _p):
                self.grant(c, g, ticket)
                scope = self.store.scope
                if value is None:
                    contacts.withdraw(c, scope, ticket)
                    return {"contact": None}
                current = next((t for t in s["tickets"] if t["id"] == ticket), None)
                if current is None or current["status"] not in contacts.OPEN:
                    raise RuleError(say("guest.updates.finished"), 409)
                if not contacts.enabled(c, scope):
                    raise RuleError(say("guest.updates.unavailable"), 409)
                if value["noticeVersion"] != contacts.notice(self.fingerprint_key, persistent=s['expiresAt'] is None)["noticeVersion"]:
                    raise RuleError(say("guest.notice.changed"), 409)
                address = contacts.normalize(value["destination"])
                return {"contact": contacts.capture(c, scope, ticket, address, value["noticeVersion"],
                                                    self.fingerprint_key, self.auth.now(c))}

    def revoke(self, c, ticket):
        for table in ("guest_links", "guest_grants"):
            c.execute(
                text(
                    f"DELETE FROM openturn_auth.{table} WHERE tenant_id=:tenant_id "
                    "AND workspace_id=:workspace_id AND ticket_id=:ticket"
                ),
                {**self.store.scope, "ticket": ticket},
            )

    def link(self, c, ticket, kind, cutoff, *, recovery_until=None):
        secret = secrets.token_urlsafe(32)
        end = (self.auth.now(c) + timedelta(minutes=15) if kind == 'claim' else
               max(self.auth.now(c) + timedelta(hours=48), recovery_until or self.auth.now(c)))
        if cutoff is not None:
            end = min(cutoff, end)
        c.execute(
            text("""INSERT INTO openturn_auth.guest_links
            (digest,tenant_id,workspace_id,ticket_id,kind,expires_at)
            VALUES (:d,:tenant_id,:workspace_id,:ticket,:kind,:end)"""),
            {**self.store.scope, "d": digest(secret), "ticket": ticket, "kind": kind, "end": end},
        )
        return {"secret": secret, "expiresAt": millis(end), "kind": kind}

    def desk(self, ticket, *, issue):
        with self.store.atomic() as (c, w, _):
            if (
                c.execute(
                    text(
                        "SELECT 1 FROM openturn.tickets WHERE tenant_id=:tenant_id "
                        "AND workspace_id=:workspace_id AND ticket_id=:ticket"
                    ),
                    {**self.store.scope, "ticket": ticket},
                ).scalar_one_or_none()
                is None
            ):
                raise RuleError(say(NOT_FOUND), 404)
            if w['expired'] or (w['expires_at'] is not None and w["expires_at"] <= self.auth.now(c)):
                raise RuleError(say(NOT_FOUND), 404)
            self.revoke(c, ticket)
            if not issue:
                return {"ok": True}
            # A desk claim works without enabling anonymous creation or the board.
            settings = self.settings()
            if settings["entry"] is None:
                self.settings({"guest": False, "board": False})
            return self.link(c, ticket, "claim", w["expires_at"])

    def recovery(self, token, csrf, entry, ticket):
        with self.auth.database() as c:
            g = self.session(c, token, csrf, write=True)
            p = self.publication(c, entry)
            with self.workspace(c, p, g, write=True, budget="link") as (state, real, _p):
                self.grant(c, g, ticket)
                c.execute(
                    text("""DELETE FROM openturn_auth.guest_links WHERE tenant_id=:tenant_id
                    AND workspace_id=:workspace_id AND ticket_id=:ticket AND kind='recovery'"""),
                    {**self.store.scope, "ticket": ticket},
                )
                w = c.execute(
                    text(
                        "SELECT expires_at FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                        "AND workspace_id=:workspace_id"
                    ),
                    self.store.scope,
                ).scalar_one()
                owned = next((t for t in state['tickets'] if t['id'] == ticket), None)
                if owned is None:  # Finished too long ago to be shown.
                    raise RuleError(say(NOT_FOUND), 404)
                until = None
                if (booking_days(state) == 30 and owned.get('scheduledAt') is not None
                        and owned['status'] in {'booked', 'waiting', 'called', 'serving'}):
                    until = self.auth.now(c) + timedelta(milliseconds=max(0, owned['scheduledAt'] - clock(state, real)), hours=48)
                return self.link(c, ticket, "recovery", w, recovery_until=until)

    def claim(self, token, csrf, secret):
        with self.auth.database() as c:
            g = self.session(c, token, csrf, write=True)
            self.auth.budgets.consume([("link-guest:" + str(g["guest_id"]), 10, 300)])
            hint = (
                c.execute(text("SELECT * FROM openturn_auth.guest_links WHERE digest=:d"), {"d": digest(secret)})
                .mappings()
                .one_or_none()
            )
            if hint is None:
                raise RuleError(say(NOT_FOUND), 404)
            p = (
                c.execute(
                    text(
                        "SELECT * FROM openturn_auth.publications WHERE tenant_id=:tenant_id "
                        "AND workspace_id=:workspace_id"
                    ),
                    dict(hint),
                )
                .mappings()
                .one()
            )
            # Claim-only workspaces have no prior grant/opt-in. Use the validated link as scoped
            # admission after checking its cutoff; the grant is still locked/rechecked below.
            if hint["used_at"] or hint["expires_at"] <= self.auth.now(c):
                raise RuleError(say(NOT_FOUND), 404)
            with self.workspace(c, p, g, write=True, claim_digest=digest(secret), budget="link") as (s, _, _):
                link = (
                    c.execute(
                        text("SELECT * FROM openturn_auth.guest_links WHERE digest=:d FOR UPDATE"),
                        {"d": digest(secret)},
                    )
                    .mappings()
                    .one_or_none()
                )
                if link is None or link["used_at"] or link["expires_at"] <= self.auth.now(c):
                    raise RuleError(say(NOT_FOUND), 404)
                if link["kind"] == "claim":
                    c.execute(
                        text("UPDATE openturn_auth.guest_links SET used_at=clock_timestamp() WHERE digest=:d"),
                        {"d": digest(secret)},
                    )
                self.grant(c, g, str(link["ticket_id"]), expires=instant(s["expiresAt"]) if s['expiresAt'] is not None else g['expires_at'])
                new = secrets.token_urlsafe(32)
                c.execute(
                    text("UPDATE openturn_auth.guest_sessions SET digest=:d WHERE guest_id=:guest"),
                    {"d": digest(new), "guest": g["guest_id"]},
                )
                return new, {**self.info(g, new, c), "entry": p["entry_id"], "ticketId": str(link["ticket_id"])}

    def logout(self, token, csrf):
        with self.auth.database() as c:
            g = self.session(c, token, csrf, write=True)
            c.execute(text("DELETE FROM openturn_auth.guest_sessions WHERE guest_id=:g"), {"g": g["guest_id"]})
        return {"ok": True}
