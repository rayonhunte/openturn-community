"""Operator switch for real delivery per workspace. Needs the application-object owner, never the API role.

    python -m backend.notify_admin enable --tenant <uuid> --workspace <uuid> [--cap 500]
    python -m backend.notify_admin disable --tenant <uuid> --workspace <uuid>

Switching a workspace on only allows queueing and sending; a provider must also be configured for the
worker. Switching it off stops new messages and fails any still queued.
"""
from __future__ import annotations

import argparse
import json
import os
from uuid import UUID

from sqlalchemy import text

MAX_CAP = 100_000


def set_delivery(engine, scope, *, enabled, cap=None):
    """Set a workspace's real-delivery switch and, optionally, its daily cap of provider calls."""
    if type(enabled) is not bool or cap is not None and (type(cap) is not int or not 0 <= cap <= MAX_CAP):
        raise ValueError(f"The switch is true or false and the cap a whole number from 0 to {MAX_CAP}.")
    scope = {key: str(UUID(str(scope[key]))) for key in ("tenant_id", "workspace_id")}
    with engine.begin() as c:
        if not c.execute(text("SELECT pg_has_role(current_user,relowner,'USAGE') "
                              "FROM pg_class WHERE oid='openturn.workspaces'::regclass")).scalar_one():
            raise ValueError("Switching delivery requires the separate application-object owner.")
        changed = c.execute(text("""UPDATE openturn.workspaces SET notifications_enabled=:enabled,
            notification_daily_cap=coalesce(:cap,notification_daily_cap)
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id
            RETURNING notifications_enabled,notification_daily_cap"""),
                            {**scope, "enabled": enabled, "cap": cap}).one_or_none()
    if changed is None:
        raise ValueError("No such workspace.")
    return {"enabled": changed[0], "dailyCap": changed[1]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["enable", "disable"])
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--cap", type=int)
    args = parser.parse_args(argv)
    if args.action == "disable" and args.cap is not None:
        parser.error("Only enable takes --cap.")
    from .pg_config import local_engine
    from .runtime import engine_factory
    engine = None
    try:
        engine = (engine_factory() or local_engine)(os.environ["OPENTURN_OPERATOR_POSTGRES_URL"])
        result = set_delivery(engine, {"tenant_id": args.tenant, "workspace_id": args.workspace},
                              enabled=args.action == "enable", cap=args.cap)
        print(json.dumps({"ok": True, **result}))
        return 0
    except Exception:
        print(json.dumps({"ok": False, "error": "Operator action failed; verify target, owner role and values."}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
