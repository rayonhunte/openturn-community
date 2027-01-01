"""Local SQLAlchemy adapter. SQLite BEGIN IMMEDIATE serializes every read-modify-write.

The Store interface is intentionally small. The optional disposable PostgreSQL
adapter is in postgres.py; its bounded local concurrency proof is documented separately.
Public authorization remains deferred.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    func,
    insert,
    select,
    update,
)

from .domain import MINUTE, RuleError, execute, initial, initial_from_config, timestamp, uid
from .text import say


@dataclass(frozen=True)
class Snapshot:
    state: dict
    real: int


class Store(Protocol):
    storage_description: str
    def get(self) -> dict: ...
    def snapshot(self) -> Snapshot: ...
    def command(self, command: dict, key: str, version: int, session: str) -> dict: ...
    def reset(self, seed: bool = True) -> dict: ...
    def expire(self) -> dict: ...
    def close(self) -> None: ...


def apply_command(state: dict, command: dict, key: str, version: int, real: int) -> tuple[dict, bool]:
    """Idempotent optimistic command on an in-memory state; returns (result, changed)."""
    fingerprint = json.dumps(command, sort_keys=True, separators=(",", ":"))
    cached = state["receipts"].get(key)
    if cached:
        if cached["fingerprint"] != fingerprint:
            raise RuleError(say("store.retry.reused"))
        return cached["result"], False
    if state["version"] != version:
        raise RuleError(say("store.workspace.changed"))
    if len(state["receipts"]) >= 5000:
        raise RuleError(say("store.demo.command_limit"))
    result = execute(state, command, real=real)
    state["version"] += 1
    state["receipts"][key] = {"fingerprint": fingerprint, "result": result}
    return result, True


class SQLiteStore:
    storage_description = "Local SQLite via SQLAlchemy · no Postgres / RLS"

    def __init__(self, path: Path | str):
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"timeout": 10, "check_same_thread": False})
        metadata = MetaData()
        self.workspace = Table("workspace", metadata, Column("id", Integer, primary_key=True), Column("data", Text, nullable=False))
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.commit()
        metadata.create_all(self.engine)  # Only this project's SQLite file; never a remote migration.
        with self.atomic() as connection:
            if connection.execute(select(self.workspace.c.id)).first() is None:
                connection.execute(insert(self.workspace).values(id=1, data=json.dumps(initial())))

    @contextmanager
    def atomic(self):
        with self.engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def read(self, connection) -> dict:
        return json.loads(connection.execute(select(self.workspace.c.data).where(self.workspace.c.id == 1)).scalar_one())

    def write(self, connection, state: dict) -> None:
        connection.execute(update(self.workspace).where(self.workspace.c.id == 1).values(data=json.dumps(state)))

    @staticmethod
    def scrub(state: dict) -> None:
        state.update(expired=True, tickets=[], events=[], receipts={})
        state["version"] += 1

    def get(self) -> dict:
        return self.snapshot().state

    def snapshot(self) -> Snapshot:
        with self.atomic() as connection:
            real = timestamp()
            state = self.read(connection)
            if not state["expired"] and real >= state["expiresAt"]:
                self.scrub(state)
                self.write(connection, state)
            return Snapshot(state, real)

    def command(self, command: dict, key: str, version: int, session: str) -> dict:
        with self.atomic() as connection:
            real = timestamp()
            state = self.read(connection)
            if state["session"] != session:
                raise RuleError(say("store.demo.session_changed"))
            if state["expired"] or real >= state["expiresAt"]:
                raise RuleError(say("store.demo.expired"), 410)
            result, changed = apply_command(state, command, key, version, real)
            if changed:
                self.write(connection, state)
            return result

    def reset(self, seed: bool = True) -> dict:
        with self.atomic() as connection:
            state = initial(real=timestamp(), seed=seed)
            self.write(connection, state)
            return state

    def expire(self) -> dict:
        with self.atomic() as connection:
            state = self.read(connection)
            state["expiresAt"] = timestamp()
            self.scrub(state)
            self.write(connection, state)
            return state

    def close(self) -> None:
        self.engine.dispose()


SANDBOX_LIFETIME = 48 * 60 * MINUTE
SANDBOX_COOKIE = "openturn_sandbox"


class NoSandbox(RuleError):
    def __init__(self, message: str | None = None):
        super().__init__(say("store.sandbox.missing") if message is None else message, 404)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SandboxRegistry:
    """Per-visitor fictional demo orgs in one local SQLite file. Each sandbox is one row,
    addressed only by the hash of its owner's bearer cookie, and is deleted 48 hours
    after creation. BEGIN IMMEDIATE serializes every read-modify-write."""
    storage_description = "Local SQLite demo sandbox · no Postgres / RLS"

    def __init__(self, path: Path | str, *, max_active: int = 200, per_peer_hour: int = 20):
        path = Path(path).resolve()
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"timeout": 10, "check_same_thread": False})
        metadata = MetaData()
        self.table = Table(
            "sandboxes", metadata,
            Column("id", String(36), primary_key=True),
            Column("owner_hash", String(64), nullable=False, unique=True),
            Column("share_hash", String(64), unique=True),
            Column("name", String(60), nullable=False),
            Column("config", Text, nullable=False),
            Column("data", Text, nullable=False),
            Column("created_at", BigInteger, nullable=False),
            Column("expires_at", BigInteger, nullable=False, index=True),
        )
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.commit()
        metadata.create_all(self.engine)  # Only this project's SQLite file; never a remote migration.
        self.max_active, self.per_peer_hour = max_active, per_peer_hour
        self._created: dict[str, deque] = {}
        self._lock = threading.Lock()

    @contextmanager
    def atomic(self):
        with self.engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _admit(self, peer: str, real: int) -> None:
        with self._lock:
            window = self._created.setdefault(peer, deque())
            while window and window[0] <= real - 60 * MINUTE:
                window.popleft()
            if len(window) >= self.per_peer_hour:
                error = RuleError(say("store.sandbox.too_many"), 429)
                error.retry_after = max(1, (window[0] + 60 * MINUTE - real) // 1000)
                raise error
            window.append(real)
            if len(self._created) > 1024:
                # Hosted previews see many visitor addresses; drop every expired window, not only this peer's.
                for other in self._created.values():
                    while other and other[0] <= real - 60 * MINUTE:
                        other.popleft()
            for key in [k for k, v in self._created.items() if not v]:
                del self._created[key]

    def create(self, config: dict, *, template: str | None = None, seed: bool = False,
               replace: str | None = None, peer: str = "local") -> str:
        """Create a sandbox and return its new owner bearer token. ``replace`` is the caller's
        current owner token; that sandbox is deleted so each browser holds at most one."""
        real = timestamp()
        if seed and template != "sample":
            raise RuleError(say("store.sandbox.sample_only"), 400)
        tz_offset = config.get("tzOffset", 0)
        state = (initial(real=real, seed=seed, tz_offset=tz_offset, time_zone=config.get("timeZone"))
                 if template == "sample" else initial_from_config(config, real))
        state["expiresAt"] = real + SANDBOX_LIFETIME
        token = secrets.token_urlsafe(32)
        stored = {"template": template, **config}
        with self.atomic() as connection:
            if replace:
                connection.execute(delete(self.table).where(self.table.c.owner_hash == token_hash(replace)))
            active = connection.execute(select(func.count()).select_from(self.table)
                                        .where(self.table.c.expires_at > real)).scalar_one()
            if active >= self.max_active:
                error = RuleError(say("store.sandbox.capacity"), 429)
                error.retry_after = 60
                raise error
            self._admit(peer, real)
            connection.execute(insert(self.table).values(
                id=uid(), owner_hash=token_hash(token), name=config["name"].strip(),
                config=json.dumps(stored), data=json.dumps(state), created_at=real, expires_at=state["expiresAt"]))
        return token

    def resolve_owner(self, token: str | None) -> SandboxStore:
        if not token or len(token) > 100:
            raise NoSandbox()
        with self.engine.connect() as connection:
            row = connection.execute(select(self.table.c.id, self.table.c.name, self.table.c.config)
                                     .where(self.table.c.owner_hash == token_hash(token))).first()
        if row is None:
            raise NoSandbox()
        return SandboxStore(self, row.id, row.name, json.loads(row.config).get("template"))

    def delete(self, sandbox_id: str) -> None:
        with self.atomic() as connection:
            connection.execute(delete(self.table).where(self.table.c.id == sandbox_id))

    def delete_expired(self) -> int:
        with self.atomic() as connection:
            return connection.execute(delete(self.table).where(self.table.c.expires_at <= timestamp())).rowcount

    def count_active(self) -> int:
        with self.engine.connect() as connection:
            return connection.execute(select(func.count()).select_from(self.table)
                                      .where(self.table.c.expires_at > timestamp())).scalar_one()

    def close(self) -> None:
        self.engine.dispose()


class SandboxStore:
    """The Store protocol scoped to one sandbox row. A missing or expired row is NoSandbox."""

    def __init__(self, registry: SandboxRegistry, sandbox_id: str, name: str, template: str | None = None):
        self.registry, self.id, self.name, self.template = registry, sandbox_id, name, template
        self.storage_description = registry.storage_description
        self.table = registry.table

    def _row(self, connection, real: int):
        row = connection.execute(select(self.table.c.data, self.table.c.config, self.table.c.expires_at)
                                 .where(self.table.c.id == self.id)).first()
        if row is None:
            return None
        if real >= row.expires_at:
            connection.execute(delete(self.table).where(self.table.c.id == self.id))
            return None
        return row

    def _write(self, connection, state: dict) -> None:
        connection.execute(update(self.table).where(self.table.c.id == self.id).values(data=json.dumps(state)))

    def get(self) -> dict:
        return self.snapshot().state

    def snapshot(self) -> Snapshot:
        with self.registry.atomic() as connection:
            real = timestamp()
            row = self._row(connection, real)
            state = json.loads(row.data) if row else None
        if state is None:
            raise NoSandbox(say("store.sandbox.gone"))
        return Snapshot(state, real)

    def command(self, command: dict, key: str, version: int, session: str) -> dict:
        with self.registry.atomic() as connection:
            real = timestamp()
            row = self._row(connection, real)
            if row is not None:
                state = json.loads(row.data)
                if state["session"] != session:
                    raise RuleError(say("store.demo.session_changed"))
                result, changed = apply_command(state, command, key, version, real)
                if changed:
                    self._write(connection, state)
        if row is None:
            raise NoSandbox(say("store.sandbox.gone"))
        return result

    def reset(self, seed: bool = True) -> dict:
        """Clear runtime data and start a new generation; the 48-hour deadline stays."""
        with self.registry.atomic() as connection:
            real = timestamp()
            row = self._row(connection, real)
            if row is not None:
                current = json.loads(row.data)
                if seed and json.loads(row.config).get("template") != "sample":
                    raise RuleError(say("store.sandbox.sample_only"), 400)
                # Restoring the sample day also restores the sample org; otherwise keep the
                # org's current services, bays and hours, including later admin edits.
                tz_offset, time_zone = current.get("tzOffset", 0), current.get("timeZone")
                state = initial(real=real, seed=True, tz_offset=tz_offset, time_zone=time_zone) if seed else initial_from_config(
                    {"services": current["services"], "resources": current["lanes"],
                     "open": current["open"], "close": current["close"], "tzOffset": tz_offset,
                     "timeZone": time_zone, "calendar": current.get('calendar')}, real)
                state["expiresAt"] = row.expires_at
                self._write(connection, state)
                return state
        raise NoSandbox(say("store.sandbox.gone"))

    def expire(self) -> dict:
        self.registry.delete(self.id)
        return {}

    def close(self) -> None:
        """The registry owns the engine."""
