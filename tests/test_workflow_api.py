"""Workflow projections and cutoff behavior through actual restricted API roles."""
import pytest

pytest.importorskip("psycopg")
from sqlalchemy import text
from test_auth import headers
from test_guests import access as access
from test_guests import command, joined, own, staff_a
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import business_calendar
from backend import domain as d


def test_workflow_metadata_preserves_public_allowlists_and_private_dispatch(access):
    _, _, _, _, _, entries, browser = access
    guest = browser()
    catalog = guest.get("/public/"+entries[0]+"/catalog").json()
    assert set(catalog["availability"]) == {"state", "nextOpeningAt"}
    assert catalog["availability"]["state"] == "open"
    assert "dispatch" not in catalog and "staff" not in str(catalog).lower()
    board = guest.get("/public/"+entries[0]+"/board").json()
    assert set(board) == {"brand", "serving", "waitingCount"}
    staff = staff_a(access)
    s = staff.get("/api/state").json()
    hint = s["dispatch"]["bay-2"]
    assert hint["ticketId"] and "walk-in" in hint["reason"]
    response = staff.post("/api/command", headers={**headers(access[2], staff), "idempotency-key": d.uid()},
                          json={"command": {"type": "call", "laneId": "bay-2"}, "version": s["version"],
                                "session": s["session"]})
    assert response.status_code == 200 and response.json()["ticketId"] == hint["ticketId"]


def test_closed_guest_queue_has_business_clock_guidance_without_extending_cutoff(access):
    a, _, _, _, _, entries, browser = access
    expires = a.get()["expiresAt"]
    # Open every day: with the default week, on a Friday the next opening falls after the 48-hour deletion.
    s = a.get()
    week = {**business_calendar.configuration(s), "weekdays": list(range(7))}
    a.command({"type": "calendar", "calendar": week}, d.uid(), s["version"], s["session"])
    for _ in range(6):
        s = a.get()
        a.command({"type": "advance", "minutes": 120}, d.uid(), s["version"], s["session"])
    guest = browser()
    catalog = guest.get("/public/"+entries[0]+"/catalog").json()
    assert catalog["availability"]["state"] == "closed"
    assert catalog["availability"]["nextOpeningAt"] > catalog["now"]
    ticket = joined(guest, entries[0])
    projection = own(guest, entries[0])
    assert projection["tickets"][0]["id"] == ticket
    assert projection["now"] >= catalog["now"] and projection["expiresAt"] == expires
    assert a.get()["expiresAt"] == expires


def test_demo_future_offer_remains_bookable_until_actual_workspace_expiry(access):
    a, _, _, _, _, entries, browser = access
    guest = browser()
    offered = guest.get("/public/"+entries[0]+"/slots?service=check").json()["slots"]
    assert offered
    with a.engine.begin() as c:
        c.execute(text("""UPDATE openturn.workspaces SET expires_at=clock_timestamp()+interval '10 minutes'
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), a.scope)
    assert guest.get("/public/"+entries[0]+"/slots?service=check").json()["slots"]
    before = len(a.get()["tickets"])
    response = command(guest, entries[0], {"type": "book", "offer": offered[0]["offer"]})
    assert response.status_code == 200 and len(a.get()["tickets"]) == before + 1
    with a.engine.begin() as c:
        c.execute(text("""UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval '1 second'
            WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), a.scope)
    assert guest.get("/public/"+entries[0]+"/slots?service=check").status_code == 404
