"""Shared PostgreSQL budgets. No provider calls or principal locks inside counter transactions."""

import hashlib
import hmac
import math
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy import text

from .domain import RuleError
from .text import say

PEER = ContextVar("openturn_peer", default=None)
LIFECYCLE = frozenset({"call", "cancel", "checkin", "start", "complete", "noshow"})
GENERAL_RECEIPTS, LIFECYCLE_RECEIPTS = 5000, 2500
# One short counter lock order, shared with the allocation trigger; never waits on business/auth rows.
COUNTER_LOCK = 73471001


class Capacity(RuleError):
    definitive = True

    def __init__(self, message=None):
        super().__init__(say("limit.capacity") if message is None else message, 503)


class Limited(RuleError):
    definitive = True

    def __init__(self, retry):
        super().__init__(say("limit.rate"), 429)
        self.retry_after = max(1, math.ceil(retry))


class Budgets:
    def __init__(self, auth):
        self.auth = auth

    def consume(self, specs, *, connection=None):
        if not specs:
            return
        if connection is None:
            # Denied attempts must commit their capped counters.
            with self.auth.counter_database() as c:
                retry = self._consume(c, specs)
        else:
            retry = self._consume(connection, specs)
        if retry:
            raise Limited(retry)

    def _consume(self, c, specs):
        c.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": COUNTER_LOCK})
        now = self._now(c)
        retry = 0
        for value, limit, seconds in sorted(specs):
            if not 1 <= seconds <= 3600 or not 1 <= limit <= 100000:
                raise ValueError("Unsafe rate profile.")
            window = int(now.timestamp()) // seconds
            until = datetime.fromtimestamp((window + 1) * seconds, UTC)
            bucket = hmac.new(
                self.auth.csrf_key, f"budget:{value}:{seconds}:{window}".encode(), hashlib.sha256
            ).hexdigest()
            row = (
                c.execute(
                    text("""INSERT INTO openturn_auth.throttles(bucket,attempts,until_at)
                VALUES (:key,1,:until)
                ON CONFLICT(bucket) DO UPDATE SET
                  attempts=CASE WHEN openturn_auth.throttles.until_at<=clock_timestamp() THEN 1
                    ELSE least(openturn_auth.throttles.attempts,:limit)+1 END,
                  until_at=CASE WHEN openturn_auth.throttles.until_at<=clock_timestamp()
                    THEN :until ELSE openturn_auth.throttles.until_at END
                RETURNING attempts"""),
                    {"key": bucket, "limit": limit, "until": until},
                )
                .mappings()
                .one()
            )
            if row["attempts"] > limit:
                retry = max(retry, 1, (until - now).total_seconds())
        return retry

    @staticmethod
    def _now(c):
        return c.execute(text("SELECT clock_timestamp()")).scalar_one()

    def scoped(self, action, scope, identity=None, *, connection=None):
        profile = {
            "read": (120, 1200, 2400, 60),
            "slots": (12, 120, 240, 60),
            "staff-command": (120, 300, 600, 60),
            "guest-command": (30, 300, 600, 60),
            "link": (10, 120, 240, 300),
            "create": (10, 100, 300, 3600),
            "agent": (60, 300, 600, 60),  # Per key; its own pool, so an agent never uses up the staff's.
            # Each change keeps a record for 48 hours, and staff need room for theirs (GENERAL_RECEIPTS).
            "agent-change": (60, 60, 120, 3600),
        }
        actor, workspace, tenant, seconds = profile[action]
        specs = [
            (f"{action}:workspace:{scope['tenant_id']}:{scope['workspace_id']}", workspace, seconds),
            (f"{action}:tenant:{scope['tenant_id']}", tenant, seconds),
        ]
        if identity:
            dimension = f"{scope['tenant_id']}:{scope['workspace_id']}:{identity}" if action == "create" else identity
            specs.append((f"{action}:identity:{dimension}", actor, seconds))
        if action == "create" and PEER.get():
            specs.append(("create:peer:" + PEER.get(), 30, 300))
        self.consume(specs, connection=connection)

    def peer(self, peer, path, method):
        # Fixed action classes; never allocate keys for arbitrary paths or unverified entry strings.
        if path in {"/health", "/retention-policy", "/", "/api/config"} or path.startswith("/assets/"):
            return
        specs = [("request:global", 6000, 60), ("request:peer:" + peer, 600, 60)]
        if path.endswith("/slots"):
            specs.append(("slots:peer:" + peer, 60, 60))
        if path == "/guest/claim" or path.endswith(("/recovery", "/guest-link")):
            specs.append(("link:peer:" + peer, 30, 300))
        if path.startswith("/guest/") and path.endswith("/contact"):
            specs.append(("contact:peer:" + peer, 20, 3600))  # Each accepted address is sent a message.
        if path.startswith("/stop/"):
            specs.append(("stop:peer:" + peer, 30, 300))
        if method == "POST" and path.startswith("/guest/") and path.endswith("/command"):
            specs.append(("guest-command:peer:" + peer, 120, 60))
        self.consume(specs)


def receipt_budget(c, table, scope, lifecycle):
    """Records of the last 48 hours count. Guest records already end with their 48-hour browser session."""
    assert table in {"openturn.command_receipts", "openturn_auth.guest_receipts"}
    pool = "lifecycle" if lifecycle else "general"
    recent = "AND recorded_at>now()-interval '48 hours'" if table == "openturn.command_receipts" else ""
    count = c.execute(
        text(f"""SELECT count(*) FROM {table} WHERE tenant_id=:tenant_id
        AND workspace_id=:workspace_id AND pool=:pool {recent}"""),
        {**scope, "pool": pool},
    ).scalar_one()
    if count >= (LIFECYCLE_RECEIPTS if lifecycle else GENERAL_RECEIPTS):
        raise Capacity(say("limit.workspace.requests"))
    return pool
