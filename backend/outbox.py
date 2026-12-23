"""Queue customer messages in the same transaction as the ticket change that caused them."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import text

from .text import known

# Event type -> (message kind, minutes before the message is too stale to send).
# Arrived, started and completed are not sent: the customer is at the counter.
SENDS = {
    "joined": ("joined", 30),
    "booked": ("booked", 30),
    "rescheduled": ("rescheduled", 30),
    "called": ("called", 10),
    "cancelled": ("cancelled", 30),
    "late": ("late", 30),
    "no-show": ("no-show", 30),
}
# The demo note that follows a join message, by its catalogue name. It is never part of an email.
SIMULATED_NOTE = "event.simulated"

# One row per consented contact on the event's ticket, only while the workspace has real delivery on.
ENQUEUE = text("""INSERT INTO openturn.outbox_messages
    (tenant_id,workspace_id,message_id,ticket_id,event_id,channel,kind,body,status,
     next_attempt_at,expires_at,created_at)
    SELECT c.tenant_id,c.workspace_id,gen_random_uuid(),c.ticket_id,:event,c.channel,:kind,:body,'pending',
           :at,:until,:at
    FROM openturn.ticket_contacts c JOIN openturn.workspaces w USING (tenant_id,workspace_id)
    WHERE c.tenant_id=:tenant_id AND c.workspace_id=:workspace_id AND c.ticket_id=:ticket
      AND w.notifications_enabled""")


def body(event: dict) -> str:
    message = event["message"]
    for note in known(SIMULATED_NOTE):  # The update may have been written before the install changed language.
        message = message.replace(" " + note, "")
    return message[:1000]


def enqueue(connection, scope: dict, events: list[dict], created) -> None:
    """``events`` are rows just inserted into openturn.events; ``created`` is the admission time."""
    for event in events:
        send = SENDS.get(event["type"])
        if send:
            kind, minutes = send
            connection.execute(ENQUEUE, {**scope, "event": event["event_id"], "ticket": event["ticket_id"],
                                         "kind": kind, "body": body(event), "at": created,
                                         "until": created + timedelta(minutes=minutes)})
