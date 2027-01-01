"""Normalized disposable-local PostgreSQL Store. Migrations/seeding are explicit operations.

All supported writers lock their workspace before reading or mutating children.
Secure admission establishes actor and workspace context for RLS.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from uuid import UUID

from psycopg.types.json import Jsonb
from psycopg.types.range import Range
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from .domain import (
    ACTIVE,
    PENDING,
    Exists,
    RuleError,
    clock,
    execute,
    initial,
    initial_from_config,
    uid,
    workspace_expired,
)
from .pg_config import REVISION, local_engine
from .storage import Snapshot
from .text import say

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MILLISECOND = timedelta(milliseconds=1)
TABLE_KEYS = {
    "workspaces": (), "services": ("service_id",), "resources": ("resource_id",),
    "tickets": ("ticket_id",), "reservations": ("reservation_id",),
    "active_sessions": ("active_session_id",), "events": ("event_id",),
    "command_receipts": ("generation_token", "idempotency_key"),
}
# A lasting workspace works with its open tickets and those finished within 48 hours, the longest a customer's
# browser access lasts. Older rows wait for the cleanup job. now() is fixed for the whole transaction, so a
# command writes back exactly the rows it read. Workspaces with an end date always use everything.
LASTING = """EXISTS (SELECT FROM openturn.workspaces w WHERE w.tenant_id=:tenant_id
    AND w.workspace_id=:workspace_id AND w.expires_at IS NULL)"""
CURRENT = "(finished_at IS NULL OR finished_at>now()-interval '48 hours')"
# As one list worked out first: the plan then does not depend on how fresh the table statistics are.
OF_CURRENT = f"""ticket_id=ANY(ARRAY(SELECT ticket_id FROM openturn.tickets
    WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND {CURRENT}))"""
WORKING = {"tickets": CURRENT, "reservations": OF_CURRENT, "active_sessions": OF_CURRENT, "events": OF_CURRENT,
           "command_receipts": "recorded_at>now()-interval '48 hours'"}
TICKET_FIELDS = {
    "id": "ticket_id", "number": "number", "serviceId": "service_id", "kind": "kind",
    "status": "status", "duration": "duration_minutes", "version": "version", "source": "source",
    "laneId": "lane_id",
}
TICKET_TIMES = {"createdAt": "created_at", "arrivedAt": "arrived_at",
                "calledAt": "called_at", "startedAt": "started_at", "completedAt": "completed_at"}
WORKSPACE_FIELDS = {"session": "generation_token", "version": "version", "expired": "expired",
                    "open": "opening_hour_utc", "close": "closing_hour_utc", "sequence": "ticket_sequence"}
WORKSPACE_TIMES = {"expiresAt": "expires_at", "clockAt": "clock_at", "clockBase": "clock_base"}


def instant(value: int) -> datetime:
    if type(value) is not int:
        raise ValueError("Fixture timestamps must be integer epoch milliseconds.")
    return EPOCH + value * MILLISECOND


def millis(value: datetime) -> int:
    return (value - EPOCH) // MILLISECOND


def fingerprint(command: dict) -> str:
    return json.dumps(command, sort_keys=True, separators=(",", ":"))


def settings(state: dict) -> str:
    """What an administrator sets, to tell whether a command changed any of it."""
    return json.dumps([state["services"], state["lanes"], state["open"], state["close"],
                       *(state.get(key) for key in ("calendar", "limits", "timeZone", "tzOffset"))], sort_keys=True)


def validate_receipts(state: dict) -> None:
    """Validate historical successes without re-executing commands against later state."""
    ticket_commands = {"join", "book", "call", "cancel", "checkin", "start", "complete", "noshow"}
    empty_commands = {"lane", "settings", "advance", "calendar"}
    transitions = {"cancel", "checkin", "start", "complete", "noshow"}
    try:
        receipts = state["receipts"]
        if (not isinstance(receipts, dict) or type(state["version"]) is not int
                or state["version"] < len(receipts)):
            raise ValueError
        tickets = {ticket["id"]: ticket for ticket in state["tickets"]}
        for key, receipt in receipts.items():
            if (not isinstance(key, str) or not 1 <= len(key) <= 100 or not isinstance(receipt, dict)
                    or set(receipt) != {"fingerprint", "result"} or not isinstance(receipt["fingerprint"], str)):
                raise ValueError
            command = json.loads(receipt["fingerprint"])
            if (not isinstance(command, dict) or not isinstance(command.get("type"), str)
                    or fingerprint(command) != receipt["fingerprint"]):
                raise ValueError
            kind, result = command["type"], receipt["result"]
            if not isinstance(result, dict):
                raise ValueError
            if kind in ticket_commands:
                if set(result) != {"ticketId"} or not isinstance(result["ticketId"], str):
                    raise ValueError
                ticket_id = result["ticketId"]
                UUID(ticket_id)
                if ticket_id not in tickets:
                    raise ValueError
                if kind in transitions and command.get("ticketId") != ticket_id:
                    raise ValueError
                if kind in {"join", "book"} and command.get("serviceId") != tickets[ticket_id]["serviceId"]:
                    raise ValueError
            elif kind not in empty_commands or result:
                raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Fixture contains invalid command receipts; no data was imported.") from None


class PostgresStore:
    storage_description = "Disposable local PostgreSQL via SQLAlchemy · no actor authorization / RLS"

    def __init__(self, url: str, tenant_id: str | None = None, workspace_id: str | None = None, *,
                 clock_source: Callable[[], int] | None = None, engine_factory=None):
        if (tenant_id is None) != (workspace_id is None):
            raise ValueError("Tenant and workspace must be configured together.")
        self._scope = ({"tenant_id": str(UUID(tenant_id)), "workspace_id": str(UUID(workspace_id))}
                       if tenant_id is not None else None)
        self.clock_source = clock_source
        self._budget = ContextVar(f"openturn_budget_{id(self)}", default=None)
        self._admission = ContextVar(f"openturn_admission_{id(self)}", default=None)
        factory = engine_factory or local_engine
        self.engine = factory(url)
        try:
            self.budget_engine = factory(url, budget=True) if engine_factory else factory(url)
        except Exception:
            self.engine.dispose()
            raise
        try:
            with self.engine.connect() as connection:
                revision = connection.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one()
            if revision != REVISION:
                raise ValueError("PostgreSQL schema revision mismatch. Apply the explicit migration command first.")
        except DBAPIError:
            self.engine.dispose()
            self.budget_engine.dispose()
            raise ValueError("PostgreSQL schema unavailable. Apply the explicit local migrations first.") from None
        except Exception:
            self.engine.dispose()
            self.budget_engine.dispose()
            raise

    @classmethod
    def from_environment(cls):
        from .runtime import engine_factory
        return cls(os.environ["OPENTURN_POSTGRES_URL"], os.environ.get("OPENTURN_TENANT_ID"),
                   os.environ.get("OPENTURN_WORKSPACE_ID"), engine_factory=engine_factory())

    @property
    def scope(self):
        admitted = self._admission.get()
        value = admitted[3] if admitted else self._scope
        if value is None:
            raise RuleError(say("signin.workspace.select"), 403)
        return dict(value)

    def _time(self, connection) -> int:
        real = (self.clock_source() if self.clock_source else connection.execute(text(
            "SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint")).scalar_one())
        if type(real) is not int:
            raise ValueError("Clock must return integer epoch milliseconds.")
        return real

    @contextmanager
    def atomic(self):
        """Supported maintenance boundary: yields connection, locked workspace, admission time."""
        try:
            with self._transaction() as connection:
                workspace = connection.execute(text(
                    "SELECT * FROM openturn.workspaces WHERE tenant_id=:tenant_id "
                    "AND workspace_id=:workspace_id FOR UPDATE"), self.scope).mappings().one_or_none()
                if workspace is None:
                    raise RuleError(say("store.workspace.unimported"), 404)
                admitted = self._admission.get()
                if admitted and admitted[2]:
                    admitted[2](connection)  # Recheck session deadlines after waiting for the workspace.
                real = self._time(connection)
                yield connection, workspace, real
        except IntegrityError:
            raise RuleError(say("store.database.conflict")) from None
        except PoolTimeoutError:
            raise RuleError(say("store.database.busy"), 503) from None
        except DBAPIError as error:
            code = getattr(error.orig, "sqlstate", None) or ""
            if (error.connection_invalidated or code.startswith("08")
                    or isinstance(error, OperationalError) and not code
                    or code in {"40P01", "40001", "55P03", "57014", "57P01", "57P02", "57P03", "53300"}):
                # A lost commit response has an unknown outcome; the original receipt resolves a retry.
                raise RuleError(say("store.database.unavailable"), 503) from None
            raise

    @contextmanager
    def _transaction(self):
        admitted = self._admission.get()
        if admitted is not None:
            yield admitted[0]
        else:
            with self.engine.begin() as connection:
                yield connection

    @contextmanager
    def authorized(self, connection, actor_id, validate=None, *, scope=None, guest_id=None, public_id=None, claim_digest=None):
        """Internal auth boundary: actor/session locks stay held through workspace commit."""
        if connection.engine is not self.engine or not connection.in_transaction():
            raise ValueError("Authorization requires the store's active transaction.")
        scope = scope if scope is not None else self.scope
        if set(scope) != {'tenant_id', 'workspace_id'}:
            raise ValueError("Authorization requires one exact workspace scope.")
        scope = {k: str(UUID(str(v))) for k, v in scope.items()}
        actor_id = str(UUID(str(actor_id))) if actor_id is not None else ''
        guest_id = str(UUID(str(guest_id))) if guest_id is not None else ''
        public_id = public_id or ''
        claim_digest = claim_digest or ''
        if sum(bool(x) for x in (actor_id,guest_id,public_id)) != 1:
            raise ValueError("Authorization requires exactly one staff, guest or public principal.")
        transaction = connection.get_transaction()
        previous = connection.info.get('openturn_transaction_scope')
        if previous and previous[0] is transaction and previous[1:] != (actor_id, scope, guest_id, public_id, claim_digest):
            raise ValueError("An authorized transaction cannot change actor or workspace.")
        connection.info['openturn_transaction_scope'] = (transaction, actor_id, scope, guest_id, public_id, claim_digest)
        connection.execute(text("""SELECT set_config('openturn.actor_id',:actor,true),
            set_config('openturn.tenant_id',:tenant_id,true),
            set_config('openturn.workspace_id',:workspace_id,true),
            set_config('openturn.guest_id',:guest,true),
            set_config('openturn.public_id',:public,true),
            set_config('openturn.claim_digest',:claim,true)"""),
            {**scope, 'actor': actor_id, 'guest': guest_id, 'public': public_id, 'claim': claim_digest})
        token = self._admission.set((connection, actor_id, validate, scope))
        try:
            yield
        finally:
            self._admission.reset(token)

    def _rows(self, connection, table: str, order: str = "") -> list[dict]:
        if table not in TABLE_KEYS:
            raise ValueError("Unknown persistence table.")
        # Asked separately, so the database can use its indexes for the rows themselves.
        lasting = table in WORKING and connection.execute(text(f"SELECT {LASTING}"), self.scope).scalar_one()
        working = f"AND {WORKING[table]} " if lasting else ""
        rows = connection.execute(text(f"SELECT * FROM openturn.{table} WHERE tenant_id=:tenant_id "
                                       f"AND workspace_id=:workspace_id {working}{order}"),
                                  self.scope).mappings()
        return [{k: str(v) if isinstance(v, UUID) else v for k, v in row.items()} for row in rows]

    def _orders(self, connection, table: str, identity: str, column: str, items: list[dict]) -> dict:
        """Each item's stored position; new ones continue after every stored row, loaded or not."""
        known = {row[identity]: row[column] for row in self._rows(connection, table)}
        new = [item["id"] for item in items if item["id"] not in known]
        if new:
            last = connection.execute(text(f"SELECT coalesce(max({column}),-1) FROM openturn.{table} "
                                           "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"),
                                      self.scope).scalar_one()
            known.update({key: last + i for i, key in enumerate(new, 1)})
        return known

    def _workspace(self, state: dict) -> dict:
        return {**self.scope, **{column: state[key] for key, column in WORKSPACE_FIELDS.items()},
                **{column: instant(state[key]) if state[key] is not None else None for key, column in WORKSPACE_TIMES.items()},
                'business_calendar': state.get('calendar'),
                'max_services': (state.get('limits') or {}).get('services'),
                'max_resources': (state.get('limits') or {}).get('bays')}

    def _read(self, connection, workspace, *, receipts=True, events=True) -> dict:
        state = {key: str(workspace[column]) if key == "session" else workspace[column]
                 for key, column in WORKSPACE_FIELDS.items()}
        state.update({key: millis(workspace[column]) if workspace[column] is not None else None for key, column in WORKSPACE_TIMES.items()})
        if workspace.get('business_calendar') is not None:
            state['calendar'] = workspace['business_calendar']
        if workspace.get('max_services') is not None:  # Set together, or not at all.
            state['limits'] = {'services': workspace['max_services'], 'bays': workspace['max_resources']}
        state["services"] = [{"id": r["service_id"], "name": r["name"], "duration": r["duration_minutes"],
                              "description": r["description"], "enabled": r["enabled"]}
                             for r in self._rows(connection, "services", "ORDER BY display_order")]
        state["lanes"] = [{"id": r["resource_id"], "name": r["name"], "staffed": r["staffed"]}
                          for r in self._rows(connection, "resources", "ORDER BY display_order")]
        reservations = {r["ticket_id"]: r for r in self._rows(connection, "reservations")}
        state["tickets"] = []
        for row in self._rows(connection, "tickets", "ORDER BY creation_order"):
            ticket = {key: row[column] for key, column in TICKET_FIELDS.items() if row[column] is not None}
            ticket.update({key: millis(row[column]) for key, column in TICKET_TIMES.items() if row[column] is not None})
            if ticket["id"] in reservations:
                ticket["scheduledAt"] = millis(reservations[ticket["id"]]["planned_interval"].lower)
            state["tickets"].append(ticket)
        state["events"] = [{"id": r["event_id"], "at": millis(r["at"]), "ticket": r["ticket_number"],
                            "type": r["type"], "message": r["message"], "delivery": r["delivery"]}
                           for r in (self._rows(connection, "events", "ORDER BY event_order") if events else [])]
        state["receipts"] = {r["idempotency_key"]: {"fingerprint": r["fingerprint"], "result": r["result"],
                                                 **({"actorId": r["actor_id"]} if r["actor_id"] else {})}
                             for r in (self._rows(connection, "command_receipts") if receipts else [])}
        return state

    def _insert(self, connection, table: str, row: dict):
        if table not in TABLE_KEYS:
            raise ValueError("Unknown persistence table.")
        columns = ", ".join(row)
        values = ", ".join(f":{key}" for key in row)
        params = {key: Jsonb(value) if key in {"result", "business_calendar"} and value is not None else value for key, value in row.items()}
        connection.execute(text(f"INSERT INTO openturn.{table} ({columns}) VALUES ({values})"), params)

    def _delete(self, connection, table: str, row: dict):
        keys = ("tenant_id", "workspace_id", *TABLE_KEYS[table])
        where = " AND ".join(f"{key}=:{key}" for key in keys)
        connection.execute(text(f"DELETE FROM openturn.{table} WHERE {where}"), {key: row[key] for key in keys})

    def _update(self, connection, table: str, row: dict):
        keys = ("tenant_id", "workspace_id", *TABLE_KEYS[table])
        updates = ", ".join(f"{key}=:{key}" for key in row if key not in keys)
        where = " AND ".join(f"{key}=:{key}" for key in keys)
        params = {key: Jsonb(value) if key in {"result", "business_calendar"} and value is not None else value for key, value in row.items()}
        connection.execute(text(f"UPDATE openturn.{table} SET {updates} WHERE {where}"), params)

    def _sync(self, connection, table: str, rows: list[dict], *, in_use: str | None = None):
        """Store what changed. A row may only go missing where ``in_use`` names the catalogue entry to answer
        with if it cannot."""
        keys = TABLE_KEYS[table]
        def identity(row):
            return tuple(row[key] for key in keys)
        old = {identity(row): row for row in self._rows(connection, table)}
        new = {identity(row): row for row in rows}
        gone = old.keys() - new.keys()
        if len(new) != len(rows) or (gone and in_use is None):
            raise ValueError("Duplicate or removed rows require an explicit reset/expiry operation.")
        for key in gone:
            try:
                with connection.begin_nested():
                    self._delete(connection, table, old[key])
            except IntegrityError:
                # Stored tickets still name it, among them finished ones that are no longer loaded.
                raise RuleError(say(in_use)) from None
        for key, row in new.items():
            if key not in old:
                self._insert(connection, table, row)
            elif any(old[key][column] != value for column, value in row.items()):
                self._update(connection, table, row)

    def _write(self, connection, state: dict, real: int, *, receipts=True, new_pool="general"):
        tickets = {t["id"]: t for t in state["tickets"]}
        reservations = self._rows(connection, "reservations")
        sessions = self._rows(connection, "active_sessions")
        # Release first: exclusion/unique constraints are immediate, final-state triggers deferred.
        for row in reservations:
            ticket = tickets[row["ticket_id"]]
            if row["holds_capacity"] and not (ticket["kind"] == "appointment" and ticket["status"] in PENDING):
                row["holds_capacity"] = False
                self._update(connection, "reservations", row)
        for row in sessions:
            ticket = tickets[row["ticket_id"]]
            if row["released_at"] is None and ticket["status"] not in ACTIVE:
                row.update(released_at=instant(clock(state, real)), release_reason=ticket["status"])
                self._update(connection, "active_sessions", row)
        self._sync(connection, "services", [
            {**self.scope, "service_id": s["id"], "name": s["name"], "duration_minutes": s["duration"],
             "description": s["description"], "enabled": s["enabled"], "display_order": i}
            for i, s in enumerate(state["services"])],
            in_use="rule.service.has_tickets")
        self._sync(connection, "resources", [
            {**self.scope, "resource_id": r["id"], "name": r["name"], "staffed": r["staffed"], "display_order": i}
            for i, r in enumerate(state["lanes"])],
            in_use="rule.bay.has_tickets")
        orders = self._orders(connection, "tickets", "ticket_id", "creation_order", state["tickets"])
        self._sync(connection, "tickets", [
            {**self.scope, **{column: t.get(key) for key, column in TICKET_FIELDS.items()},
             **{column: instant(t[key]) if key in t else None for key, column in TICKET_TIMES.items()},
             "creation_order": orders[t["id"]]} for t in state["tickets"]])
        reservation_map = {r["ticket_id"]: r for r in reservations}
        for ticket in state["tickets"]:
            if "scheduledAt" not in ticket:
                continue
            planned = {"resource_id": ticket.get("laneId") if ticket["kind"] == "appointment" else None,
                       "planned_interval": Range(instant(ticket["scheduledAt"]),
                                                 instant(ticket["scheduledAt"] + max(ticket["duration"], 10) * 60_000)),
                       "reserved_duration_minutes": max(ticket["duration"], 10),
                       "holds_capacity": ticket["kind"] == "appointment" and ticket["status"] in PENDING}
            if ticket["id"] not in reservation_map:
                reservation_map[ticket["id"]] = {**self.scope, "reservation_id": uid(), "ticket_id": ticket["id"],
                                                 **planned}
            elif planned["holds_capacity"]:
                # A ticket keeps one reservation; a pending appointment moved to a new time/bay updates it in place.
                reservation_map[ticket["id"]] = {**reservation_map[ticket["id"]], **planned}
        self._sync(connection, "reservations", list(reservation_map.values()))
        open_tickets = {row["ticket_id"] for row in sessions if row["released_at"] is None}
        for ticket in state["tickets"]:
            if ticket["status"] in ACTIVE and ticket["id"] not in open_tickets:
                sessions.append({**self.scope, "active_session_id": uid(), "ticket_id": ticket["id"],
                                 "resource_id": ticket["laneId"], "released_at": None, "release_reason": None})
        self._sync(connection, "active_sessions", sessions)
        by_number = {t["number"]: t["id"] for t in state["tickets"]}
        known = self._orders(connection, "events", "event_id", "event_order", [])
        orders = self._orders(connection, "events", "event_id", "event_order", state["events"])
        events = [
            {**self.scope, "event_id": e["id"], "event_order": orders[e["id"]], "at": instant(e["at"]),
             "ticket_id": by_number[e["ticket"]], "ticket_number": e["ticket"], "type": e["type"],
             "message": e["message"], "delivery": e["delivery"]} for e in state["events"]]
        self._sync(connection, "events", events)
        # Same transaction as the ticket change: a message exists exactly when its event does.
        from .outbox import enqueue
        enqueue(connection, self.scope, [e for e in events if e["event_id"] not in known], instant(real))
        if receipts:
            recorded = {r["idempotency_key"]: r for r in self._rows(connection, "command_receipts")}
            self._sync(connection, "command_receipts", [
                {**self.scope, "generation_token": state["session"], "idempotency_key": key,
                 "fingerprint": receipt["fingerprint"], "result": receipt["result"],
                 "actor_id": receipt.get("actorId"),
                 "recorded_at": recorded[key]["recorded_at"] if key in recorded else instant(real),
                 "pool": recorded[key]["pool"] if key in recorded else new_pool} for key, receipt in state["receipts"].items()])
        workspace_row = self._workspace(state) if receipts else {
            **self.scope, 'version': state['version'], 'ticket_sequence': state['sequence']}
        self._update(connection, "workspaces", workspace_row)

    def _purge(self, connection, *, configuration: bool = False):
        tables = ["outbox_messages", "ticket_contacts", "command_receipts", "events", "reservations",
                  "active_sessions", "tickets"]
        if configuration:
            tables.extend(["services", "resources"])
        from .contacts import remember
        remember(connection, self.scope)  # Visits outlive the addresses deleted below.
        for table in tables:
            connection.execute(text(f"DELETE FROM openturn.{table} "
                                    "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), self.scope)

    def snapshot(self, *, history=True) -> Snapshot:
        with self.atomic() as (connection, workspace, real):
            state = self._read(connection, workspace, events=history, receipts=history)
            if not state['expired'] and workspace_expired(state, real):
                self._purge(connection)
                state.update(expired=True, tickets=[], events=[], receipts={}, version=state["version"] + 1)
                connection.execute(text("""UPDATE openturn.workspaces SET expired=true,version=:version
                    WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""),
                                   {**self.scope, 'version': state['version']})
            return Snapshot(state, real)

    def get(self) -> dict:
        return self.snapshot().state

    def command(self, command: dict, key: str, version: int, session: str) -> dict:
        with self.atomic() as (connection, workspace, real):
            state = self._read(connection, workspace)
            if state["session"] != session:
                raise RuleError(say("store.workspace.reset"))
            if workspace_expired(state, real):
                raise RuleError(say("store.workspace.ended"), 410)
            value = fingerprint(command)
            admitted = self._admission.get()
            actor_id = admitted[1] if admitted else None
            cached = state["receipts"].get(key)
            if cached:
                if cached.get("actorId") != actor_id or cached["fingerprint"] != value:
                    raise RuleError(say("store.retry.reused"))
                return cached["result"]
            if state["version"] != version:
                raise RuleError(say("store.workspace.changed"))
            from .abuse import LIFECYCLE, receipt_budget
            pool = receipt_budget(connection, "openturn.command_receipts", self.scope, command["type"] in LIFECYCLE)
            if self._budget.get():
                self._budget.get().scoped("staff-command", self.scope, actor_id)
            before = settings(state)
            result = execute(state, command, real=real)
            state["version"] += 1
            state["receipts"][key] = {"fingerprint": value, "result": result}
            if actor_id:
                state["receipts"][key]["actorId"] = actor_id
            self._write(connection, state, real, new_pool=pool)
            if settings(state) != before:
                connection.execute(text("""UPDATE openturn.workspaces SET settings_version=settings_version+1
                    WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), self.scope)
            return result

    def reset(self, seed: bool = True) -> dict:
        with self.atomic() as (connection, workspace, real):
            previous = self._read(connection, workspace)
            real_clock = workspace['clock_policy'] == 'real'
            if real_clock:
                self._require_operator(connection)
            if real_clock and seed:
                raise ValueError('Real-clock workspaces cannot receive fictional seeds; reset with seed=False.')
            self._purge(connection, configuration=True)
            state = initial(real=real, seed=seed)
            if real_clock:
                state.update(clockAt=real, clockBase=real,
                             services=previous['services'], lanes=previous['lanes'],
                             open=previous['open'], close=previous['close'])
                for chosen in ('calendar', 'limits'):
                    if previous.get(chosen):
                        state[chosen] = previous[chosen]
                state['expiresAt'] = None
            self._update(connection, "workspaces", self._workspace(state))
            self._write(connection, state, real)
            return state

    def expire(self) -> dict:
        with self.atomic() as (connection, workspace, real):
            state = self._read(connection, workspace)
            self._purge(connection)
            state.update(expiresAt=real, expired=True, tickets=[], events=[], receipts={}, version=state["version"] + 1)
            self._update(connection, "workspaces", self._workspace(state))
            return state

    def import_fixture(self, state: dict, *, tenant_name: str = "Harbor Cycle") -> dict:
        """Import an explicitly supplied fictional snapshot to an empty scoped workspace, atomically."""
        expected = set(WORKSPACE_FIELDS) | set(WORKSPACE_TIMES) | {"services", "lanes", "tickets", "events", "receipts"}
        if (set(state) - {'calendar', 'limits'} != expected or not isinstance(state["receipts"], dict)
                or len(state["tickets"]) > 500 or len(state["receipts"]) > 5000):
            raise ValueError("Fixture must have the exact bounded workspace shape.")
        if (type(state["sequence"]) is not int or state["sequence"] < 0
                or any(int(t["number"].removeprefix("OT-")) > state["sequence"] for t in state["tickets"])
                or (state["expired"] and any(state[key] for key in ("tickets", "events", "receipts")))):
            raise ValueError("Fixture counters or expired-state contents are inconsistent.")
        UUID(state["session"])
        validate_receipts(state)
        try:
            with self.engine.begin() as connection:
                return self._install(connection, state, tenant_name)
        except (DBAPIError, KeyError, TypeError, OverflowError):
            raise ValueError("Invalid fictional fixture; no data was imported.") from None

    def _install(self, connection, state, tenant_name, *, real_clock=False):
        connection.execute(text("INSERT INTO openturn.tenants (tenant_id,name) VALUES (:tenant_id,:name) "
                                "ON CONFLICT (tenant_id) DO NOTHING"), {**self.scope, "name": tenant_name})
        if real_clock and connection.execute(text('SELECT name FROM openturn.tenants WHERE tenant_id=:tenant_id'),
                                              self.scope).scalar_one() != tenant_name:
            raise ValueError('Configuration name must match the existing tenant display name; no tenant was renamed.')
        row = self._workspace(state)
        if real_clock:
            row['clock_policy'] = 'real'
        params = {key: Jsonb(value) if key == 'business_calendar' and value is not None else value for key, value in row.items()}
        columns, values = ', '.join(row), ', '.join(f':{key}' for key in row)
        created = connection.execute(text(f"INSERT INTO openturn.workspaces ({columns}) VALUES ({values}) "
            "ON CONFLICT (tenant_id,workspace_id) DO NOTHING RETURNING workspace_id"), params).scalar_one_or_none()
        workspace = connection.execute(text("SELECT * FROM openturn.workspaces WHERE tenant_id=:tenant_id "
            "AND workspace_id=:workspace_id FOR UPDATE"), self.scope).mappings().one()
        if (real_clock and created is None or not real_clock and workspace['clock_policy'] == 'real'
                or any(self._rows(connection, table) for table in TABLE_KEYS if table != 'workspaces')):
            raise Exists('Workspace already exists or is populated; initialization/import will not overwrite it.')
        if real_clock:
            connection.execute(text("UPDATE openturn.workspaces SET clock_policy='real' "
                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), self.scope)
        self._update(connection, 'workspaces', row)
        self._write(connection, state, self._time(connection))
        result = self._read(connection, row)
        if result != state:
            raise ValueError('Workspace cannot be represented losslessly by the normalized schema.')
        return result

    def initialize(self, configuration, *, also=None):
        """Explicit owner-only empty initialization; never called by web startup or a probe.
        ``also`` receives the connection, so related rows are created in the same transaction or not at all."""
        from .configuration import WorkspaceConfig
        config = WorkspaceConfig.model_validate(configuration)
        with self.engine.begin() as connection:
            self._require_operator(connection)
            real = int(connection.execute(text(
                'SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint')).scalar_one())
            state = initial_from_config(config.model_dump(), real, real_clock=True)
            created = self._install(connection, state, config.name, real_clock=True)
            if also:
                also(connection)
            return created

    def record_delivery_reports(self, provider: str, reports) -> None:
        """Store verified provider reports for the sending worker. The API role can only add them."""
        if reports:
            with self.engine.begin() as connection:
                connection.execute(text("""INSERT INTO openturn.delivery_reports(provider,provider_message_id,outcome)
                    VALUES (:provider,:provider_id,:outcome)"""),
                                   [{"provider": provider, "provider_id": r.provider_id, "outcome": r.outcome}
                                    for r in reports])

    @staticmethod
    def _require_operator(connection):
        if not connection.execute(text("SELECT pg_has_role(current_user,relowner,'USAGE') "
            "FROM pg_class WHERE oid='openturn.workspaces'::regclass")).scalar_one():
            raise ValueError('Workspace initialization/reset requires the separate application-object owner.')

    def close(self) -> None:
        self.engine.dispose()
        self.budget_engine.dispose()
