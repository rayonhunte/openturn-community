"""Authenticated, generation-fenced event pages; full ticket snapshots remain coherent."""

import json

from cryptography.fernet import InvalidToken
from sqlalchemy import text

from .domain import RuleError
from .text import say


def page(auth, cursor, limit):
    if not 1 <= limit <= 100:
        raise RuleError(say("rule.history.page_size"), 422)
    store = auth.store
    with store.atomic() as (c, workspace, real):
        generation = str(workspace["generation_token"])
        if workspace["expired"] or (workspace['expires_at'] is not None and workspace["expires_at"].timestamp() * 1000 <= real):
            raise RuleError(say("rule.history.expired"), 410)
        after = -1
        if cursor:
            try:
                value = json.loads(auth.cipher.decrypt(cursor.encode()))
                if (
                    value["purpose"] != "event-page"
                    or value["scope"] != store.scope
                    or value["generation"] != generation
                ):
                    raise ValueError
                after = value["after"]
                if type(after) is not int or not -1 <= after <= 100000:
                    raise ValueError
            except (InvalidToken, ValueError, KeyError, TypeError):
                raise RuleError(say("rule.history.cursor"), 409) from None
        rows = (
            c.execute(
                text("""SELECT event_order,event_id::text,at,ticket_number,type,message,delivery
            FROM openturn.events WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND event_order>:after
            ORDER BY event_order LIMIT :limit"""),
                {**store.scope, "after": after, "limit": limit + 1},
            )
            .mappings()
            .all()
        )
        shown = rows[:limit]
        next_cursor = (
            auth.cipher.encrypt(
                json.dumps(
                    {
                        "purpose": "event-page",
                        "scope": store.scope,
                        "generation": generation,
                        "after": shown[-1]["event_order"],
                    }
                ).encode()
            ).decode()
            if len(rows) > limit
            else None
        )
        return {
            "generation": generation,
            "events": [
                {
                    "id": row["event_id"],
                    "at": int(row["at"].timestamp() * 1000),
                    "ticket": row["ticket_number"],
                    "type": row["type"],
                    "message": row["message"],
                    "delivery": row["delivery"],
                }
                for row in shown
            ],
            "nextCursor": next_cursor,
        }
