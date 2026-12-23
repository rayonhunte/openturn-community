"""Optional contact capture with consent, the returning-customer fingerprint and the business's delivery view.

    python -m backend.contacts forget --tenant <uuid> --workspace <uuid>   (the address is read from standard input)

``forget`` removes a customer's fingerprint record and any current contact for that address. It uses the
cleanup role (OPENTURN_MAINTENANCE_POSTGRES_URL) and the deployment's OPENTURN_FINGERPRINT_KEY.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from uuid import UUID

from sqlalchemy import text

from .domain import RuleError
from .outbox import SENDS, body
from .text import edition, say

CHANNEL = "email"
OPEN = ("waiting", "booked", "called")
EMAIL = re.compile(r"[^@\s]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?\.[a-z]{2,63}")
# Draft wording, stored by version with each consent so a later change never rewrites what someone agreed to.
# The final text follows the privacy policy review. Each version is paired with the entry that holds its wording.
NOTICES = {
    False: ("draft-1", "notice.session"),
    True: ("draft-1-returning", "notice.session.returning"),
}
CALENDAR_NOTICES = {
    False: ('draft-4-hosted', "notice.calendar"),
    True: ('draft-4-hosted-returning', "notice.calendar.returning"),
}
# What the business sees for a message; never a provider error. The entry for each state.
LABELS = {"pending": "notice.delivery.queued", "sending": "notice.delivery.queued", "sent": "notice.delivery.sent",
          "delivered": "notice.delivery.delivered"}

# A visit is a completed ticket that had a contact. Run before contacts are deleted.
_REMEMBER = """INSERT INTO openturn.customer_fingerprints AS f
    (tenant_id,workspace_id,fingerprint,first_seen,last_seen,visits,services)
    SELECT c.tenant_id,c.workspace_id,c.fingerprint,min(c.consent_at),max(c.consent_at),
           count(DISTINCT c.ticket_id),array_agg(DISTINCT t.service_id)
    FROM openturn.ticket_contacts c JOIN openturn.tickets t USING (tenant_id,workspace_id,ticket_id)
    WHERE c.tenant_id=:tenant_id AND c.workspace_id=:workspace_id AND c.fingerprint IS NOT NULL
      AND t.status='completed' {which}
    GROUP BY c.tenant_id,c.workspace_id,c.fingerprint
    ON CONFLICT (tenant_id,workspace_id,fingerprint) DO UPDATE SET
      first_seen=least(f.first_seen,excluded.first_seen),last_seen=greatest(f.last_seen,excluded.last_seen),
      visits=f.visits+excluded.visits,
      services=(SELECT array_agg(s) FROM (SELECT DISTINCT s FROM unnest(f.services||excluded.services) s
                                          ORDER BY s LIMIT 50) kept)"""
REMEMBER = text(_REMEMBER.format(which=""))
REMEMBER_FINISHED = text(_REMEMBER.format(which="AND t.ticket_id=ANY(CAST(:tickets AS uuid[]))"))


def key_from_environment() -> bytes | None:
    """The fingerprint secret, or None when the deployment keeps no fingerprints."""
    value = os.environ.get("OPENTURN_FINGERPRINT_KEY")
    if value is None:
        return None
    if len(value) < 32:
        raise ValueError("OPENTURN_FINGERPRINT_KEY must be at least 32 characters.")
    return value.encode()


def normalize(address: str) -> str:
    address = address.strip().lower()
    if len(address) > 254 or not EMAIL.fullmatch(address):
        raise RuleError(say("request.email.invalid"), 422)
    return address


def fingerprint(key: bytes, tenant_id: str, address: str) -> str:
    """Stable for one address at one business, unrelated at another, and untestable without the key."""
    return hmac.new(key, f"{UUID(str(tenant_id))}\n{address}".encode(), hashlib.sha256).hexdigest()


def mask(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}•••@{domain}"


def notice(key, *, persistent=False) -> dict:
    version, entry = (CALENDAR_NOTICES if persistent else NOTICES)[key is not None]
    return {"noticeVersion": version + edition(entry), "notice": say(entry)}


def remember(connection, scope) -> None:
    connection.execute(REMEMBER, scope)


def forget_finished(connection, scope, tickets) -> None:
    """Delete the addresses, and by cascade the messages, of these finished tickets. Their visits are kept once."""
    params = {**scope, "tickets": tickets}
    connection.execute(REMEMBER_FINISHED, params)
    connection.execute(text("""DELETE FROM openturn.ticket_contacts WHERE tenant_id=:tenant_id
        AND workspace_id=:workspace_id AND ticket_id=ANY(CAST(:tickets AS uuid[]))"""), params)


def enabled(connection, scope) -> bool:
    return bool(connection.execute(text("SELECT notifications_enabled FROM openturn.workspaces "
                                        "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"),
                                   scope).scalar_one_or_none())


def withdraw(connection, scope, ticket) -> None:
    """Deleting the contact removes the only copy of the address and, by cascade, its messages."""
    connection.execute(text("""DELETE FROM openturn.ticket_contacts WHERE tenant_id=:tenant_id
        AND workspace_id=:workspace_id AND ticket_id=:ticket AND channel=:channel"""),
                       {**scope, "ticket": ticket, "channel": CHANNEL})


def capture(connection, scope, ticket, address, version, key, now) -> str:
    """Replace the ticket's contact and queue its latest update as a confirmation. Returns the masked address."""
    withdraw(connection, scope, ticket)
    params = {**scope, "ticket": ticket, "channel": CHANNEL}
    connection.execute(text("""INSERT INTO openturn.ticket_contacts
        (tenant_id,workspace_id,ticket_id,channel,destination,consent_at,notice_version,fingerprint)
        VALUES (:tenant_id,:workspace_id,:ticket,:channel,:destination,:at,:version,:fingerprint)"""),
                       {**params, "destination": address, "at": now, "version": version,
                        "fingerprint": fingerprint(key, scope["tenant_id"], address) if key else None})
    latest = connection.execute(text("""SELECT event_id,type,message FROM openturn.events
        WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND ticket_id=:ticket AND type=ANY(:types)
        ORDER BY event_order DESC LIMIT 1"""), {**params, "types": list(SENDS)}).mappings().one_or_none()
    if latest:
        kind, minutes = SENDS[latest["type"]]
        connection.execute(text("""INSERT INTO openturn.outbox_messages
            (tenant_id,workspace_id,message_id,ticket_id,event_id,channel,kind,body,status,
             next_attempt_at,expires_at,created_at)
            VALUES (:tenant_id,:workspace_id,gen_random_uuid(),:ticket,:event,:channel,:kind,:body,'pending',
                    :at,:at+make_interval(mins=>:minutes),:at)"""),
                           {**params, "event": latest["event_id"], "kind": kind, "body": body(latest),
                            "at": now, "minutes": minutes})
    return mask(address)


def held(connection, scope) -> dict:
    """Masked contact per ticket, for whichever tickets the caller's database context may read."""
    return {str(row[0]): mask(row[1]) for row in connection.execute(text(
        """SELECT ticket_id,destination FROM openturn.ticket_contacts
        WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND channel=:channel"""),
        {**scope, "channel": CHANNEL})}


def overview(store) -> dict:
    """What a business's staff may see: the switch, today's use against the cap, and per ticket a masked
    address, a plain delivery state and earlier visits. Never an address, a fingerprint or a provider error."""
    from .postgres import millis
    with store.atomic() as (c, workspace, real):
        scope = store.scope
        # Past the cutoff nothing about a ticket is shown, even if cleanup has not deleted the rows yet.
        expired = workspace["expired"] or (workspace['expires_at'] is not None and millis(workspace["expires_at"]) <= real)
        used, capped = c.execute(text("""SELECT coalesce(sum(attempts),0),coalesce(sum(capped),0)
            FROM openturn.message_usage WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id
            AND day=(clock_timestamp() AT TIME ZONE 'UTC')::date"""), scope).one()
        contacts = c.execute(text("""SELECT c.ticket_id,c.destination,c.fingerprint,t.number,
              (SELECT m.status||':'||coalesce(m.failure,'') FROM openturn.outbox_messages m
               WHERE m.tenant_id=c.tenant_id AND m.workspace_id=c.workspace_id AND m.ticket_id=c.ticket_id
               ORDER BY m.created_at DESC,m.message_id LIMIT 1) AS latest
            FROM openturn.ticket_contacts c JOIN openturn.tickets t USING (tenant_id,workspace_id,ticket_id)
            WHERE c.tenant_id=:tenant_id AND c.workspace_id=:workspace_id AND c.channel=:channel
            ORDER BY t.creation_order"""), {**scope, "channel": CHANNEL}).mappings().all() if not expired else []
        known = {row["fingerprint"]: row for row in c.execute(text(
            """SELECT fingerprint,visits,first_seen,last_seen,services FROM openturn.customer_fingerprints
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND fingerprint=ANY(:values)"""),
            {**scope, "values": [row["fingerprint"] for row in contacts if row["fingerprint"]]}).mappings()}

        def delivery(latest):
            if latest is None:
                return say("notice.delivery.none")
            status, _, failure = latest.partition(":")
            return say("notice.delivery.capped" if failure == "capped" else LABELS.get(status, "notice.delivery.failed"))

        def earlier(value):
            row = known.get(value)
            return row and {"visits": row["visits"], "firstVisit": millis(row["first_seen"]),
                            "lastVisit": millis(row["last_seen"]), "services": list(row["services"])}

        return {"enabled": workspace["notifications_enabled"], "dailyCap": workspace["notification_daily_cap"],
                "usedToday": int(used), "cappedToday": int(capped),
                "tickets": [{"ticketId": str(row["ticket_id"]), "number": row["number"],
                             "destination": mask(row["destination"]), "delivery": delivery(row["latest"]),
                             "returning": earlier(row["fingerprint"])} for row in contacts]}


def main(argv=None):
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["forget"])
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args(argv)
    worker = None
    try:
        from .maintenance import Maintenance
        from .runtime import engine_factory
        key = key_from_environment()
        if key is None:
            raise ValueError
        value = fingerprint(key, args.tenant, normalize(sys.stdin.readline()))
        worker = Maintenance(os.environ["OPENTURN_MAINTENANCE_POSTGRES_URL"], 
                             engine_factory=engine_factory(worker=True))
        print(json.dumps({"ok": True, **worker.forget(args.tenant, args.workspace, value)}))
        return 0
    except Exception:
        # Never echo the address or a database message.
        print(json.dumps({"ok": False, "error": "Removal failed; verify the target, the cleanup role, "
                                                "the fingerprint key and the address."}))
        return 1
    finally:
        if worker:
            worker.close()


if __name__ == "__main__":
    raise SystemExit(main())
