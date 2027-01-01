"""Sending worker for the outbox. Run outside the API with its own restricted role; never from a request.

    python -m backend.notify run             # one bounded batch, then exit (schedule it externally)
    python -m backend.notify status          # counts by state and today's usage
    python -m backend.notify undeliverable   # messages set aside for an operator
    python -m backend.notify retry <id>      # give one of those another round of attempts

It reads only what it sends and moves a message's state. Logs and command output carry message IDs
and redacted categories, never an address, a message body or provider detail.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from datetime import UTC, timedelta
from uuid import UUID

from sqlalchemy import text

from . import text as _wording  # noqa: F401  Before anything starts: a language that cannot be used says so.
from .pg_config import REVISION, local_engine
from .providers import Accepted, Message, PermanentFailure, SimulatedAdapter, TemporaryFailure

LOGGER = logging.getLogger("openturn.notify")
ROLE = "openturn_notifier"
MAX_ATTEMPTS = 5
DELAYS = (10, 30, 120, 300, 900)  # Seconds before attempts 2..5; the last is unused once attempts run out.
OUTCOMES = ("claimed", "sent", "retry", "failed", "expired", "undeliverable", "skipped", "reports")
COUNTERS = ("attempts", "sent", "delivered", "bounced", "failed", "expired", "undeliverable", "capped")
DAILY_CAP = 5000  # Provider calls per UTC day across the whole deployment.
REPORT_BATCH = 200
REPORT_WAIT = timedelta(hours=1)  # How long an unmatched delivery report is kept before it is dropped.

KEY = "tenant_id,workspace_id,channel"
EXPIRE = text(f"""UPDATE openturn.outbox_messages SET status='expired',lease_until=NULL
    WHERE (status='pending' OR status='sending' AND lease_until<=:now) AND expires_at<=:now RETURNING {KEY}""")
EXHAUSTED = text(f"""UPDATE openturn.outbox_messages SET status='undeliverable',lease_until=NULL
    WHERE status='sending' AND lease_until<=:now AND attempts>=:max RETURNING {KEY}""")
CLAIM = text("""UPDATE openturn.outbox_messages m
    SET status='sending',attempts=m.attempts+1,lease_until=:lease
    FROM (SELECT tenant_id,workspace_id,message_id FROM openturn.outbox_messages
          WHERE (status='pending' AND next_attempt_at<=:now OR status='sending' AND lease_until<=:now)
            AND expires_at>:now AND attempts<:max
          ORDER BY next_attempt_at FOR UPDATE SKIP LOCKED LIMIT :limit) due
    WHERE (m.tenant_id,m.workspace_id,m.message_id)=(due.tenant_id,due.workspace_id,due.message_id)
    RETURNING m.tenant_id,m.workspace_id,m.message_id,m.ticket_id,m.channel,m.kind,m.body,m.attempts,m.expires_at""")
# Immediately before each send: still our claim, still inside its time limit, contact still present.
# Renewing the lease here gives every message a full lease for its own provider call, however slow
# the earlier ones in the batch were. The address is read now, never from the earlier claim.
RENEW = text("""UPDATE openturn.outbox_messages m SET lease_until=:lease
    FROM openturn.ticket_contacts c, openturn.tenants t, openturn.workspaces w
    WHERE m.tenant_id=:tenant_id AND m.workspace_id=:workspace_id AND m.message_id=:message_id
      AND m.status='sending' AND m.attempts=:attempts AND m.lease_until>:now AND m.expires_at>:now
      AND (c.tenant_id,c.workspace_id,c.ticket_id,c.channel)=(m.tenant_id,m.workspace_id,m.ticket_id,m.channel)
      AND t.tenant_id=m.tenant_id AND (w.tenant_id,w.workspace_id)=(m.tenant_id,m.workspace_id)
    RETURNING c.destination,t.name,w.notifications_enabled,w.notification_daily_cap""")
# Reserving a provider call is serialized by one advisory lock held to the end of its short transaction,
# so the totals read here cannot be overtaken: both caps are exact, across channels and across workers.
RESERVE_LOCK = text("SELECT pg_advisory_xact_lock(:key)")
RESERVE_KEY = 0x4F54_4E31  # "OTN1"; this database is OpenTurn's own.
USED = text("""SELECT coalesce(sum(attempts),0) AS deployment,
    coalesce(sum(attempts) FILTER (WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id),0) AS workspace
    FROM openturn.message_usage WHERE day=:day""")
# Every state change is conditional on still holding the claim, so a late worker cannot overwrite a newer one.
HELD = "tenant_id=:tenant_id AND workspace_id=:workspace_id AND message_id=:message_id AND status='sending' AND attempts=:attempts"
SENT = text(f"""UPDATE openturn.outbox_messages SET status='sent',lease_until=NULL,provider=:provider,
    provider_message_id=:provider_id,sent_at=:now,failure=NULL WHERE {HELD}""")
SETTLE = text(f"""UPDATE openturn.outbox_messages SET status=:status,lease_until=NULL,failure=:failure,
    next_attempt_at=:next WHERE {HELD}""")
# Only reports whose message is known are taken, so unmatched ones can never fill a batch and hold up the rest.
REPORTS = text("""SELECT r.report_id,r.provider,r.provider_message_id,r.outcome FROM openturn.delivery_reports r
    WHERE EXISTS (SELECT 1 FROM openturn.outbox_messages m
                  WHERE m.provider=r.provider AND m.provider_message_id=r.provider_message_id)
    ORDER BY r.received_at,r.report_id FOR UPDATE OF r SKIP LOCKED LIMIT :limit""")
# A report can arrive before its send is recorded, so an unmatched one waits a while before it is dropped.
STALE_REPORTS = text("""DELETE FROM openturn.delivery_reports WHERE report_id IN (
    SELECT report_id FROM openturn.delivery_reports WHERE received_at<=:before
    ORDER BY received_at FOR UPDATE SKIP LOCKED LIMIT 1000)""")
# Delivery state only moves forward: sent -> delivered or bounced, and delivered -> bounced.
APPLY = text(f"""UPDATE openturn.outbox_messages SET status=:outcome
    WHERE provider=:provider AND provider_message_id=:provider_message_id
      AND (status='sent' OR status='delivered' AND :outcome='bounced') RETURNING {KEY}""")
RETRY = text("""UPDATE openturn.outbox_messages SET status='pending',attempts=0,failure=NULL,next_attempt_at=:now
    WHERE message_id=:message_id AND status IN ('undeliverable','failed') AND expires_at>:now""")
FINISHED = text("""INSERT INTO openturn.job_successes AS j (job,at) VALUES ('messages',clock_timestamp())
    ON CONFLICT (job) DO UPDATE SET at=EXCLUDED.at""")


class Notifier:
    def __init__(self, url, adapters, *, engine_factory=None, clock=None, jitter=None, batch=20, lease_seconds=60,
                 daily_cap=DAILY_CAP):
        if (not 1 <= batch <= 200 or not 5 <= lease_seconds <= 600
                or type(daily_cap) is not int or not 0 <= daily_cap <= 1_000_000):
            raise ValueError("Unsafe notifier batch, lease or daily cap.")
        self.adapters, self.clock, self.batch, self.lease = dict(adapters), clock, batch, lease_seconds
        self.daily_cap = daily_cap
        self.jitter = jitter or (lambda: random.uniform(0.8, 1.2))
        self.engine = (engine_factory or local_engine)(url)
        try:
            with self.engine.begin() as c:
                row = c.execute(text("""SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,
                    pg_has_role(current_user,:role,'USAGE') AS worker,
                    EXISTS (SELECT FROM pg_roles r WHERE pg_has_role(current_user,r.oid,'MEMBER')
                      AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb
                        OR r.rolname IN ('openturn_api','openturn_maintenance','openturn_auth_cleanup',
                          'openturn_identity'))) AS privileged,
                    EXISTS (SELECT FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                      WHERE n.nspname IN ('openturn','openturn_auth')
                      AND pg_has_role(current_user,t.relowner,'MEMBER')) AS owns
                    FROM pg_roles WHERE rolname=current_user"""), {"role": ROLE}).mappings().one()
                if not row["worker"] or any(row[k] for k in ("rolsuper", "rolbypassrls", "rolcreatedb",
                                                             "rolcreaterole", "privileged", "owns")):
                    raise ValueError("Sending requires a separate unprivileged notifier role.")
                if c.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() != REVISION:
                    raise ValueError("Notifier schema revision mismatch.")
                secured = c.execute(text("""SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname='openturn' AND t.relname IN ('ticket_contacts','outbox_messages',
                      'message_usage','delivery_reports')
                    AND t.relrowsecurity AND t.relforcerowsecurity""")).scalar_one()
                if secured != 4:
                    raise ValueError("Sending requires enforced outbox row security.")
        except Exception:
            self.engine.dispose()
            raise

    def close(self):
        self.engine.dispose()

    def _now(self, connection):
        return self.clock() if self.clock else connection.execute(text("SELECT clock_timestamp()")).scalar_one()

    @staticmethod
    def _day(now):
        return now.astimezone(UTC).date()

    @staticmethod
    def _count(connection, row, counter, now):
        """Add one to a per-business daily counter. Counts carry no ticket, address or text."""
        if counter not in COUNTERS:
            raise ValueError("Unknown usage counter.")
        connection.execute(text(f"""INSERT INTO openturn.message_usage AS u (tenant_id,workspace_id,day,channel,{counter})
            VALUES (:tenant_id,:workspace_id,:day,:channel,1)
            ON CONFLICT (tenant_id,workspace_id,day,channel) DO UPDATE SET {counter}=u.{counter}+1"""),
                           {"tenant_id": row["tenant_id"], "workspace_id": row["workspace_id"],
                            "channel": row["channel"], "day": Notifier._day(now)})

    def run(self):
        """Apply delivery reports, claim one batch, attempt each message once; returns counts by outcome."""
        counts = dict.fromkeys(OUTCOMES, 0)
        counts["reports"] = self._apply_reports()
        # Claim and commit before any provider call: a crash mid-send holds no lock and loses no row.
        with self.engine.begin() as c:
            now = self._now(c)
            for statement, outcome, params in ((EXPIRE, "expired", {"now": now}),
                                               (EXHAUSTED, "undeliverable", {"now": now, "max": MAX_ATTEMPTS})):
                for row in c.execute(statement, params).mappings().all():
                    counts[outcome] += 1
                    self._count(c, row, outcome, now)
            claimed = [dict(r) for r in c.execute(CLAIM, {"now": now, "max": MAX_ATTEMPTS, "limit": self.batch,
                                                          "lease": now + timedelta(seconds=self.lease)}).mappings()]
        counts["claimed"] = len(claimed)
        for row in claimed:
            counts[self._attempt(row)] += 1
        with self.engine.begin() as c:  # Read by the health check: this container's own record is not.
            c.execute(FINISHED)
        if any(counts.values()):
            LOGGER.info("Notifier batch %s", " ".join(f"{k}={v}" for k, v in counts.items()))
        return counts

    def _attempt(self, row):
        adapter = self.adapters.get(row["channel"])
        if adapter is None:
            return self._settle(row, "failed", "unconfigured")
        with self.engine.begin() as c:
            now = self._now(c)
            current = c.execute(RENEW, {**row, "now": now, "lease": now + timedelta(seconds=self.lease)}).one_or_none()
            reserved = False
            # An adapter that can refuse an address outright (test mode, a malformed address) does so here,
            # before a provider call is reserved against the caps.
            refuses = getattr(adapter, "refuses", None)
            refused = refuses(current[0]) if current is not None and current[2] and refuses else None
            if current is not None and current[2] and not refused:
                # Caps count provider calls, so a retry uses allowance too. The workspace cap covers all its channels.
                c.execute(RESERVE_LOCK, {"key": RESERVE_KEY})
                used = c.execute(USED, {**row, "day": self._day(now)}).one()
                if used.deployment < self.daily_cap and used.workspace < current[3]:
                    self._count(c, row, "attempts", now)
                    reserved = True
        if current is None:
            # Withdrawn, stale, or no longer ours. Send nothing; the row's own state decides what happens next.
            LOGGER.info("Message %s skipped before sending", row["message_id"])
            return "skipped"
        if not current[2]:
            return self._settle(row, "failed", "disabled")  # Real delivery was switched off after it was queued.
        if refused:
            return self._settle(row, "failed", refused)
        if not reserved:
            return self._settle(row, "failed", "capped", counter="capped")
        message = Message(str(row["message_id"]), row["channel"], row["kind"], current[0], current[1], row["body"],
                          str(row["tenant_id"]), str(row["workspace_id"]), str(row["ticket_id"]))
        try:
            accepted = adapter.send(message)
            if not isinstance(accepted, Accepted) or not 1 <= len(accepted.provider_id) <= 200:
                raise TemporaryFailure("bad_response")
        except PermanentFailure as error:
            return self._settle(row, "failed", error.category)
        except TemporaryFailure as error:
            return self._retry(row, error.category)
        except Exception:
            # Never log or store the exception: it can carry an address, a body or provider credentials.
            return self._retry(row, "error")
        with self.engine.begin() as c:
            now = self._now(c)
            updated = c.execute(SENT, {**row, "provider": adapter.name, "provider_id": accepted.provider_id,
                                       "now": now}).rowcount
            if updated:
                self._count(c, row, "sent", now)
        LOGGER.info("Message %s sent via %s", row["message_id"], adapter.name)
        return "sent" if updated else "retry"

    def _retry(self, row, category):
        if row["attempts"] >= MAX_ATTEMPTS:
            return self._settle(row, "undeliverable", category)
        with self.engine.begin() as c:
            due = self._now(c) + timedelta(seconds=DELAYS[row["attempts"] - 1] * self.jitter())
        if due >= row["expires_at"]:
            return self._settle(row, "expired", category)
        return self._settle(row, "pending", category, due)

    def _settle(self, row, status, category, due=None, *, counter=None):
        category = category if isinstance(category, str) and category.isidentifier() and len(category) <= 40 else "error"
        with self.engine.begin() as c:
            now = self._now(c)
            updated = c.execute(SETTLE, {**row, "status": status, "failure": category, "next": due or now}).rowcount
            if updated and status != "pending":
                self._count(c, row, counter or status, now)
        LOGGER.info("Message %s %s (%s)", row["message_id"], status, category)
        return "retry" if status == "pending" else status

    def _apply_reports(self):
        """Move sent messages to delivered or bounced from verified provider reports. Returns reports consumed."""
        with self.engine.begin() as c:
            now = self._now(c)
            done = []
            for report in c.execute(REPORTS, {"limit": REPORT_BATCH}).mappings().all():
                for row in c.execute(APPLY, dict(report)).mappings().all():
                    self._count(c, row, report["outcome"], now)
                done.append(report["report_id"])  # Applied, a duplicate, or a step backwards: finished either way.
            if done:
                c.execute(text("DELETE FROM openturn.delivery_reports WHERE report_id=ANY(:ids)"), {"ids": done})
            dropped = c.execute(STALE_REPORTS, {"before": now - REPORT_WAIT}).rowcount
        return len(done) + dropped

    def status(self):
        with self.engine.begin() as c:
            by_status = dict(c.execute(text(
                "SELECT status,count(*) FROM openturn.outbox_messages GROUP BY status ORDER BY status")).all())
            today = c.execute(text(f"""SELECT {",".join(f"coalesce(sum({name}),0) AS {name}" for name in COUNTERS)}
                FROM openturn.message_usage WHERE day=:day"""), {"day": self._day(self._now(c))}).mappings().one()
            waiting = c.execute(text("SELECT count(*) FROM openturn.delivery_reports")).scalar_one()
        return {"by_status": by_status, "today": {k: int(v) for k, v in today.items()},
                "daily_cap": self.daily_cap, "reports_waiting": waiting}

    def undeliverable(self, limit=100):
        """Messages set aside after a permanent failure or exhausted attempts. No address or text."""
        with self.engine.begin() as c:
            found = c.execute(text("""SELECT message_id,tenant_id,workspace_id,channel,kind,status,failure,attempts
                FROM openturn.outbox_messages WHERE status IN ('undeliverable','failed')
                ORDER BY created_at LIMIT :limit"""), {"limit": limit}).mappings().all()
        return [{k: str(v) if isinstance(v, UUID) else v for k, v in row.items()} for row in found]

    def retry(self, message_id):
        """Give one set-aside message a fresh round of attempts, if it is still inside its time limit."""
        try:
            message_id = str(UUID(str(message_id)))
        except ValueError:
            return False
        with self.engine.begin() as c:
            return c.execute(RETRY, {"message_id": message_id, "now": self._now(c)}).rowcount == 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="OpenTurn sending worker and operator commands.")
    parser.add_argument("action", nargs="?", default="run", choices=["run", "status", "undeliverable", "retry"])
    parser.add_argument("message_id", nargs="?")
    args = parser.parse_args(argv)
    if (args.action == "retry") != bool(args.message_id):
        parser.error("Only retry takes a message ID.")
    url = os.environ.get("OPENTURN_NOTIFIER_URL")
    if not url:
        print("Set OPENTURN_NOTIFIER_URL to the notifier role's database URL.", file=sys.stderr)
        return 2
    try:
        cap = int(os.environ.get("OPENTURN_NOTIFY_DAILY_CAP", DAILY_CAP))
        from .email_message import from_environment
        from .runtime import engine_factory, self_hosted
        # Email is simulated unless a provider is explicitly configured; WhatsApp is always simulated. A self-hosted
        # install has real customers, so there nothing pretends: a channel with no provider fails as unconfigured.
        email = from_environment()
        adapters = {"email": email} if email else {}
        if not self_hosted():
            adapters = {"email": SimulatedAdapter(), "whatsapp": SimulatedAdapter(), **adapters}
        # Hosted: the exact pooler target and certificate with one connection, as the cleanup job uses.
        worker = Notifier(url, adapters, daily_cap=cap,
                          engine_factory=engine_factory(worker=True))
    except Exception:
        print("Notifier could not start; verify its role, grants, schema revision, daily cap and email settings.",
              file=sys.stderr)
        return 1
    try:
        if args.action == "run":
            result = worker.run()
        elif args.action == "status":
            result = worker.status()
        elif args.action == "undeliverable":
            result = worker.undeliverable()
        else:
            result = {"retried": worker.retry(args.message_id)}
    except Exception:
        print("Notifier command failed; no details are printed.", file=sys.stderr)
        return 1
    finally:
        worker.close()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
