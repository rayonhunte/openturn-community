"""Explicit scoped business expiry; no auth tokens or operator credentials."""

import time
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from .contacts import forget_finished, remember
from .domain import RuleError, uid
from .pg_config import ticket_retention_days
from .retention import Cleanup, database_error
from .text import say

DUE = """expires_at<=clock_timestamp() AND cleanup_generation IS DISTINCT FROM generation_token"""


class Maintenance(Cleanup):
    job, role = "business", "openturn_maintenance"

    @staticmethod
    def context(c, scope):
        c.execute(
            text("""SELECT set_config('openturn.tenant_id',:tenant_id,true),
            set_config('openturn.workspace_id',:workspace_id,true)"""),
            scope,
        )

    def clean(self, c, row):
        scope = {k: str(row[k]) for k in ("tenant_id", "workspace_id")}
        self.context(c, scope)
        remember(c, scope)  # Visits outlive the addresses deleted below.
        for table in ("outbox_messages", "ticket_contacts", "command_receipts", "events", "reservations",
                      "active_sessions", "tickets"):
            c.execute(
                text(f"DELETE FROM openturn.{table} WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), scope
            )
        c.execute(
            text("DELETE FROM openturn_auth.publications WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"),
            scope,
        )
        c.execute(
            text("""UPDATE openturn.workspaces SET expired=true,
            version=version+CASE WHEN expired THEN 0 ELSE 1 END,
            cleanup_generation=generation_token,cleanup_attempts=0,cleanup_retry_at=NULL,cleanup_blocked=false
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""),
            scope,
        )

    def record_failure(self, row, error):
        scope = {k: str(row[k]) for k in ("tenant_id", "workspace_id")}
        with self.engine.begin() as c:
            self.context(c, scope)
            current = c.execute(
                text(f"""SELECT cleanup_attempts FROM openturn.workspaces
                WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND generation_token=:generation
                AND {DUE} FOR UPDATE"""),
                {**scope, "generation": row["generation_token"]},
            ).scalar_one_or_none()
            if current is None:
                return
            attempt = min(current + 1, 3)
            category = "transient" if error.status == 503 else "conflict" if error.status == 409 else "permanent"
            c.execute(
                text("""UPDATE openturn.workspaces SET cleanup_attempts=:attempt,
                cleanup_blocked=:blocked,cleanup_retry_at=clock_timestamp()+make_interval(secs=>:delay)
                WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""),
                {**scope, "attempt": attempt, "blocked": error.status != 503 or attempt >= 3, "delay": 2**attempt},
            )
            c.execute(
                text("""INSERT INTO openturn.cleanup_failures
                (failure_id,tenant_id,workspace_id,generation_token,category)
                VALUES (:id,:tenant_id,:workspace_id,:generation,:category)"""),
                {**scope, "id": uid(), "generation": row["generation_token"], "category": category},
            )

    def sweep(self, limit=100):
        self.batch(limit)
        count, visited = 0, 0
        self.failures = 0
        deadline = time.monotonic() + 50
        try:
            while visited < limit and time.monotonic() < deadline:
                row = None
                try:
                    with self.engine.begin() as c:
                        row = (
                            c.execute(
                                text(f"""SELECT * FROM openturn.workspaces WHERE {DUE}
                            AND NOT cleanup_blocked AND (cleanup_retry_at IS NULL OR cleanup_retry_at<=clock_timestamp())
                            ORDER BY expires_at,tenant_id,workspace_id FOR UPDATE SKIP LOCKED LIMIT 1""")
                            )
                            .mappings()
                            .one_or_none()
                        )
                        if row is None:
                            break
                        visited += 1
                        self.clean(c, row)
                    count += 1
                except (DBAPIError, PoolTimeoutError) as e:
                    error = database_error(e)
                    if row is None:
                        raise error from None
                    self.failures += 1
                    self.record_failure(row, error)
                except RuleError as error:
                    if row is None:
                        raise
                    self.failures += 1
                    self.record_failure(row, error)
                except Exception:
                    if row is None:
                        raise RuleError(say("store.maintenance.failure"), 500) from None
                    self.failures += 1
                    self.record_failure(row, RuleError(say("store.maintenance.failure"), 500))
            self.prune(deadline)
            return count
        except (DBAPIError, PoolTimeoutError) as error:
            raise database_error(error) from None

    def prune(self, deadline, batch=500):
        """Delete what lasting workspaces no longer need. One failing workspace never holds up the others."""
        days = ticket_retention_days()
        with self.engine.begin() as c:
            scopes = [{k: str(v) for k, v in row.items()} for row in c.execute(
                text("SELECT tenant_id,workspace_id FROM openturn.workspaces WHERE expires_at IS NULL "
                     "ORDER BY random()")).mappings()]
        for scope in scopes:
            try:
                while time.monotonic() < deadline:
                    with self.engine.begin() as c:
                        if not self.prune_batch(c, scope, days, batch):
                            break
            except (DBAPIError, PoolTimeoutError):
                self.failures += 1

    def prune_batch(self, c, scope, days, batch):
        """One short transaction. Returns whether there may be more to delete."""
        self.context(c, scope)
        where = "tenant_id=:tenant_id AND workspace_id=:workspace_id"
        params = {**scope, "days": days, "batch": batch}
        found = {}
        for name, query in (
            ("contacts", f"""SELECT ticket_id FROM openturn.ticket_contacts JOIN openturn.tickets
                USING (tenant_id,workspace_id,ticket_id) WHERE {where}
                AND finished_at<=now()-interval '48 hours' LIMIT :batch"""),
            ("tickets", f"""SELECT ticket_id FROM openturn.tickets WHERE {where}
                AND finished_at<=now()-make_interval(days=>:days) ORDER BY finished_at LIMIT :batch"""),
            ("receipts", f"""SELECT idempotency_key FROM openturn.command_receipts WHERE {where}
                AND recorded_at<=now()-interval '48 hours' LIMIT :batch"""),
        ):
            found[name] = [str(value) for value in c.execute(text(query), params).scalars()]
        if not any(found.values()):
            return False
        # Finished tickets never reopen, so what was found is still right once the workspace is locked.
        if c.execute(text(f"SELECT 1 FROM openturn.workspaces WHERE {where} FOR UPDATE SKIP LOCKED"),
                     scope).scalar_one_or_none() is None:
            return False  # In use right now; the next run continues.
        forget_finished(c, scope, sorted({*found["contacts"], *found["tickets"]}))
        for table in ("events", "reservations", "active_sessions", "tickets"):
            c.execute(text(f"DELETE FROM openturn.{table} WHERE {where} AND ticket_id=ANY(CAST(:ids AS uuid[]))"),
                      {**scope, "ids": found["tickets"]})
        c.execute(text(f"""DELETE FROM openturn.command_receipts WHERE {where} AND idempotency_key=ANY(:ids)
            AND recorded_at<=now()-interval '48 hours'"""), {**scope, "ids": found["receipts"]})
        return any(len(rows) == batch for rows in found.values())

    def backlog(self, c):
        n, oldest, blocked = c.execute(
            text(f"""SELECT count(*),min(expires_at),
            count(*) FILTER (WHERE cleanup_blocked) FROM openturn.workspaces WHERE {DUE}""")
        ).one()
        return n, oldest, blocked

    def retry(self, tenant, workspace, generation):
        scope = {"tenant_id": str(UUID(tenant)), "workspace_id": str(UUID(workspace))}
        with self.engine.begin() as c:
            self.context(c, scope)
            changed = c.execute(
                text(f"""UPDATE openturn.workspaces SET cleanup_attempts=0,
                cleanup_blocked=false,cleanup_retry_at=NULL WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id
                AND generation_token=:generation AND {DUE}"""),
                {**scope, "generation": str(UUID(generation))},
            ).rowcount
        return {"job": self.job, "resetFailures": changed, "complete": True}


    def forget(self, tenant, workspace, fingerprint):
        """Remove one customer's fingerprint record and any current contact, with its messages, on request."""
        scope = {"tenant_id": str(UUID(tenant)), "workspace_id": str(UUID(workspace))}
        with self.engine.begin() as c:
            self.context(c, scope)
            removed = [c.execute(text(f"""DELETE FROM openturn.{table} WHERE tenant_id=:tenant_id
                AND workspace_id=:workspace_id AND fingerprint=:fingerprint"""),
                                 {**scope, "fingerprint": fingerprint}).rowcount
                       for table in ("ticket_contacts", "customer_fingerprints")]
        return {"contactsRemoved": removed[0], "recordsRemoved": removed[1]}


def main():
    import sys

    from .retention import main as run

    if len(sys.argv) == 1:
        sys.argv.extend(["run", "--job", "business"])
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
