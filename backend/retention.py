"""One-shot retention jobs and redacted status; schedule externally, never from an API."""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time

from sqlalchemy import text
from sqlalchemy.exc import ArgumentError, DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from .auth import Auth
from .domain import RuleError, uid
from .pg_config import REVISION, local_engine, validate_scope_security
from .text import say


def database_error(error):
    if isinstance(error, IntegrityError):
        return RuleError(say("store.maintenance.conflict"), 409)
    code = getattr(getattr(error, "orig", None), "sqlstate", None) or ""
    if (
        isinstance(error, PoolTimeoutError)
        or getattr(error, "connection_invalidated", False)
        or code.startswith("08")
        or isinstance(error, OperationalError)
        and not code
        or code in {"40P01", "40001", "55P03", "57014", "57P01", "57P02", "57P03", "53300"}
    ):
        return RuleError(say("store.maintenance.unavailable"), 503)
    return RuleError(say("store.maintenance.incomplete"), 500)


class Cleanup:
    job = ""
    role = ""

    def __init__(self, url, *, engine_factory=None):
        self.engine = (engine_factory or local_engine)(url)
        self.failures = 0
        try:
            with self.engine.begin() as c:
                row = (
                    c.execute(
                        text("""SELECT rolname,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,
                    pg_has_role(current_user,:role,'USAGE') AS worker,
                    EXISTS (SELECT FROM pg_roles r WHERE pg_has_role(current_user,r.oid,'MEMBER')
                      AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb
                        OR r.rolname IN ('openturn_api','openturn_maintenance','openturn_auth_cleanup','openturn_notifier',
                          'openturn_identity')
                           AND r.rolname!=:role)) AS privileged,
                    EXISTS (SELECT FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                      WHERE n.nspname IN ('openturn','openturn_auth')
                      AND pg_has_role(current_user,t.relowner,'MEMBER')) AS owns
                    FROM pg_roles WHERE rolname=current_user"""),
                        {"role": self.role},
                    )
                    .mappings()
                    .one()
                )
                if not row["worker"] or any(
                    row[k] for k in ("rolsuper", "rolbypassrls", "rolcreatedb", "rolcreaterole", "privileged", "owns")
                ):
                    raise ValueError("Maintenance requires a separate unprivileged cleanup role.")
                if c.execute(
                    text("""
                    SELECT EXISTS (SELECT FROM pg_roles r WHERE pg_has_role(current_user,r.oid,'MEMBER')
                      AND (has_column_privilege(r.oid,'openturn_auth.sessions','tokens','SELECT')
                        OR has_column_privilege(r.oid,'openturn_auth.sessions','csrf_digest','SELECT')
                        OR has_column_privilege(r.oid,'openturn_auth.sessions','provider_session','SELECT')
                        OR has_column_privilege(r.oid,'openturn_auth.guest_sessions','digest','SELECT')
                        OR has_column_privilege(r.oid,'openturn_auth.actors','subject','SELECT')
                        OR has_column_privilege(r.oid,'openturn_auth.sessions','tokens','UPDATE')
                        OR has_column_privilege(r.oid,'openturn_auth.memberships','role','UPDATE')))
                    """)
                ).scalar_one():
                    raise ValueError("Maintenance must not have authentication token or impersonation authority.")
                validate_scope_security(c, "Maintenance")
                if c.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() != REVISION:
                    raise ValueError("Maintenance schema revision mismatch.")
                required = (
                    ["cleanup_runs", "cleanup_failures"]
                    if self.job == "business"
                    else [
                        "cleanup_runs",
                        "sessions",
                        "guest_sessions",
                        "guest_links",
                        "throttles",
                        "actors",
                        "memberships",
                    ]
                )
                n = c.execute(
                    text("""SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname IN ('openturn','openturn_auth') AND t.relname=ANY(:names)
                    AND t.relrowsecurity AND t.relforcerowsecurity"""),
                    {"names": required},
                ).scalar_one()
                if n != len(required):
                    raise ValueError("Maintenance requires enforced cleanup row security.")
        except Exception:
            self.engine.dispose()
            raise

    def close(self):
        self.engine.dispose()

    def run(self, limit=100):
        run = uid()
        try:
            with self.engine.begin() as c:
                # A normally bounded invocation cannot run for five minutes.
                c.execute(
                    text("""UPDATE openturn.cleanup_runs SET status='interrupted',finished_at=clock_timestamp()
                    WHERE job=:job AND status='running' AND started_at<clock_timestamp()-interval '5 minutes'"""),
                    {"job": self.job},
                )
                c.execute(
                    text("INSERT INTO openturn.cleanup_runs(run_id,job,status) VALUES (:id,:job,'running')"),
                    {"id": run, "job": self.job},
                )
                c.execute(
                    text("""DELETE FROM openturn.cleanup_runs WHERE run_id IN (
                    SELECT run_id FROM openturn.cleanup_runs WHERE started_at<clock_timestamp()-interval '7 days'
                    ORDER BY started_at FOR UPDATE SKIP LOCKED LIMIT 1000)""")
                )
                if self.job == "business":
                    c.execute(
                        text("""DELETE FROM openturn.cleanup_failures WHERE failure_id IN (
                        SELECT failure_id FROM openturn.cleanup_failures
                        WHERE failed_at<clock_timestamp()-interval '7 days'
                        ORDER BY failed_at FOR UPDATE SKIP LOCKED LIMIT 1000)""")
                    )
            count = self.sweep(limit)
            status = self.status()
            incomplete = self.failures > 0 or status["pending"] > 0
            with self.engine.begin() as c:
                c.execute(
                    text("""UPDATE openturn.cleanup_runs SET status=:status,finished_at=clock_timestamp(),
                    processed=:count,failures=:failures WHERE run_id=:id"""),
                    {
                        "id": run,
                        "status": "failed" if incomplete else "succeeded",
                        "count": count,
                        "failures": self.failures,
                    },
                )
            return {
                "job": self.job,
                "processed": count,
                "failures": self.failures,
                "complete": not incomplete,
                **self.status(),
            }
        except (DBAPIError, PoolTimeoutError) as e:
            error = database_error(e)
        except RuleError as e:
            error = e
        except Exception:
            error = RuleError(say("store.cleanup.failure_status"), 500)
        # Best effort only. A database outage must remain visible to the scheduler via exit/stderr.
        try:
            with self.engine.begin() as c:
                c.execute(
                    text("""UPDATE openturn.cleanup_runs SET status='failed',finished_at=clock_timestamp(),
                    failures=failures+1 WHERE run_id=:id"""),
                    {"id": run},
                )
        except (DBAPIError, PoolTimeoutError):
            pass
        raise error from None

    def status(self):
        with self.engine.begin() as c:
            last = c.execute(
                text("""SELECT max(finished_at) FROM openturn.cleanup_runs
                WHERE status='succeeded' AND job=:job"""),
                {"job": self.job},
            ).scalar_one()
            now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
            running = c.execute(
                text("""SELECT count(*) FROM openturn.cleanup_runs
                WHERE status='running' AND started_at<clock_timestamp()-interval '5 minutes' AND job=:job"""),
                {"job": self.job},
            ).scalar_one()
            failed = c.execute(
                text("""SELECT count(*) FROM openturn.cleanup_runs
                WHERE job=:job AND status IN ('failed','interrupted')
                AND coalesce(finished_at,started_at)>coalesce(CAST(:last AS timestamptz),'-infinity'::timestamptz)"""),
                {"job": self.job, "last": last},
            ).scalar_one()
            pending, oldest, blocked = self.backlog(c)
            age = max(0, (now - oldest).total_seconds()) if oldest else 0
            return {
                "pending": pending,
                "blocked": blocked,
                "oldestOverdueSeconds": int(age),
                "lastSuccess": last.isoformat() if last else None,
                "staleRuns": running,
                "failedRuns": failed,
                "attention": bool(
                    age > 300 or blocked or running or failed or last is None or (now - last).total_seconds() > 300
                ),
            }

    @staticmethod
    def batch(limit):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Maintenance batches must contain 1 through 100 records.")


class AuthCleanup(Cleanup):
    job, role = "auth", "openturn_auth_cleanup"
    predicates = {
        "sessions": ("digest", Auth.EXPIRED),
        "guest_links": ("digest", "expires_at<=clock_timestamp()"),
        "guest_sessions": ("guest_id", "expires_at<=clock_timestamp()"),
        "throttles": ("bucket", "until_at<=clock_timestamp()"),
    }

    def sweep(self, limit=100):
        self.batch(limit)
        count = 0
        self.failures = 0
        try:
            for table, (key, predicate) in self.predicates.items():
                with self.engine.begin() as c:
                    count += c.execute(
                        text(f"""DELETE FROM openturn_auth.{table} WHERE {key} IN (
                        SELECT {key} FROM openturn_auth.{table} s WHERE {predicate}
                        ORDER BY {key} FOR UPDATE OF s SKIP LOCKED LIMIT :limit)"""),
                        {"limit": limit},
                    ).rowcount
            return count
        except (DBAPIError, PoolTimeoutError) as error:
            raise database_error(error) from None

    def backlog(self, c):
        total, oldest = 0, None
        for table, (_, predicate) in self.predicates.items():
            # This timestamp only measures eligibility age; it never extends a credential.
            deadline = (
                "LEAST(expires_at,activity_at+interval '30 minutes',"
                "CASE WHEN actor_id IS NULL OR tenant_id IS NULL OR "
                "(aal='aal1' AND jsonb_array_length(factors)>0) OR "
                "((aal='aal1' OR jsonb_array_length(factors)=0) AND EXISTS ("
                "SELECT FROM openturn_auth.memberships m WHERE m.actor_id=s.actor_id "
                "AND m.tenant_id=s.tenant_id AND m.workspace_id=s.workspace_id AND m.role='admin')) "
                "THEN admission_at+interval '5 minutes' "
                "ELSE expires_at END)"
                if table == "sessions"
                else "until_at"
                if table == "throttles"
                else "expires_at"
            )
            n, at = c.execute(
                text(f"SELECT count(*),min({deadline}) FROM openturn_auth.{table} s WHERE {predicate}")
            ).one()
            total += n
            if at:
                oldest = min(oldest, at) if oldest else at
        return total, oldest, 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "status", "retry"])
    parser.add_argument("--job", choices=["business", "auth", "all"], default="all")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--tenant")
    parser.add_argument("--workspace")
    parser.add_argument("--generation")
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error("Limit must be between 1 and 100.")
    if args.action == "retry" and (args.job != "business" or not all((args.tenant, args.workspace, args.generation))):
        parser.error("Retry requires --job business and exact tenant, workspace and generation.")
    from .maintenance import Maintenance

    jobs = [
        ("business", Maintenance, "OPENTURN_MAINTENANCE_POSTGRES_URL"),
        ("auth", AuthCleanup, "OPENTURN_AUTH_CLEANUP_POSTGRES_URL"),
    ]
    reports, failed = [], False
    for name, cls, key in jobs:
        if args.job not in (name, "all"):
            continue
        for attempt in range(3):
            worker = None
            try:
                from .runtime import engine_factory
                worker = cls(os.environ[key], engine_factory=engine_factory(worker=True))
                report = (
                    worker.run(args.limit)
                    if args.action == "run"
                    else worker.retry(args.tenant, args.workspace, args.generation)
                    if args.action == "retry"
                    else {"job": name, **worker.status()}
                )
                reports.append(report)
                failed |= not report.get("complete", True) or report.get("attention", False)
                break
            except (DBAPIError, PoolTimeoutError) as e:
                error = database_error(e)
            except RuleError as e:
                error = e
            except (KeyError, ValueError, ArgumentError):
                error = RuleError(say("store.cleanup.unsafe"), 500)
            except Exception:
                error = RuleError(say("store.cleanup.failure"), 500)
            finally:
                if worker:
                    worker.close()
            if error.status == 503 and attempt < 2:
                time.sleep((2**attempt) + random.uniform(0, 0.25))
                continue
            failed = True
            print(
                json.dumps(
                    {"job": name, "error": "transient" if error.status == 503 else "permanent", "attempts": attempt + 1}
                ),
                file=sys.stderr,
            )
            break
    print(json.dumps({"jobs": reports}))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
