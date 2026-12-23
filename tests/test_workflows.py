"""Issue #8: business-day forecasts and explanations match authoritative dispatch."""
from datetime import UTC, datetime

import pytest

from backend import domain as d

REAL = 1792575000000


def state(hour=9, minute=30):
    s = d.initial(REAL, seed=False)
    s["clockAt"] = int(datetime(2026, 10, 21, hour, minute, tzinfo=UTC).timestamp()*1000)
    s["lanes"][1]["staffed"] = False
    return s


def add(s, *, status="waiting", kind="walkin", at=None, duration=10):
    t = d.create_ticket(s, "check", kind, "desk", real=REAL)
    t.update(status=status, duration=duration)
    if kind == "appointment":
        t.update(laneId="bay-1", scheduledAt=at)
    return t


def test_overrun_delays_checked_in_appointments_sequentially():
    s = state()
    active = add(s, status="serving")
    active.update(laneId="bay-1", startedAt=s["clockAt"]-30*d.MINUTE)
    appointments = [add(s, kind="appointment", at=s["clockAt"]-v*d.MINUTE) for v in (20, 10)]
    before = d.forecast(s, REAL)
    assert [before[t["id"]]["minutes"] for t in appointments] == [5, 15]
    assert all(before[t["id"]]["uncertain"] for t in appointments)
    assert active["status"] == "serving"  # A forecast never releases the overrun.


def test_unarrived_booking_holds_only_original_planned_interval():
    s = state()
    add(s, status="booked", kind="appointment", at=s["clockAt"]-5*d.MINUTE)
    walk = add(s)
    assert d.forecast(s, REAL)[walk["id"]]["minutes"] == 5


def test_due_checked_in_appointment_forecast_matches_dispatch_after_closing():
    s = state(18, 5)
    appointment = add(s, kind="appointment", at=s["clockAt"]-10*d.MINUTE)
    walk = add(s)
    assert d.forecast(s, REAL)[appointment["id"]]["minutes"] == 0
    hint = d.dispatch_guidance(s, s["lanes"][0], s["clockAt"])
    assert hint["ticketId"] == appointment["id"] and "appointment" in hint["reason"]
    assert d.execute(s, {"type": "call", "laneId": "bay-1"}, REAL)["ticketId"] == appointment["id"]
    assert walk["status"] == "waiting"


@pytest.mark.parametrize("hour,minute,expected,next_day", [
    (7, 30, "closed", False), (8, 0, "open", False),
    (17, 59, "open", False), (18, 0, "closed", True),
    (23, 59, "closed", True), (0, 0, "closed", False),
])
def test_opening_midnight_and_closing_states(hour, minute, expected, next_day):
    s = state(hour, minute)
    value = d.workspace_availability(s, REAL)
    assert value["state"] == expected
    if expected == "closed":
        at = datetime.fromtimestamp(value["nextOpeningAt"]/1000, UTC)
        assert at.hour == s["open"] and at.day == 21 + int(next_day)
    else:
        assert value["nextOpeningAt"] is None


def test_last_seconds_before_closing_do_not_claim_shop_is_closed():
    s = state(17, 59)
    s["clockAt"] += 59_000
    assert d.workspace_availability(s, REAL)["state"] == "open"


def test_paused_queue_admission_and_unavailable_estimate_preserve_existing_policy():
    s = state()
    for lane in s["lanes"]:
        lane["staffed"] = False
    result = d.execute(s, {"type": "join", "serviceId": "check"}, REAL)
    assert d.workspace_availability(s, REAL)["state"] == "paused"
    assert d.forecast(s, REAL)[result["ticketId"]] == {"minutes": None, "uncertain": True, "reason": "paused"}


def test_closed_queue_admission_and_next_opening_forecast_are_explicit():
    s = state(20, 0)
    ticket = d.execute(s, {"type": "join", "serviceId": "check"}, REAL)["ticketId"]
    assert d.workspace_availability(s, REAL)["state"] == "closed"
    assert d.forecast(s, REAL)[ticket]["minutes"] == 12*60


def test_demo_cutoff_hides_unusable_forecasts_but_allows_example_future_bookings():
    s = state(9, 30)
    s["expiresAt"] = REAL + 25*d.MINUTE
    waiting = add(s, duration=30)
    value = d.forecast(s, REAL)[waiting["id"]]
    assert value == {"minutes": None, "uncertain": True, "reason": "cutoff"}
    offered = d.slots(s, "check", REAL)
    assert offered and any(v['at']+10*d.MINUTE > s['clockAt']+25*d.MINUTE for v in offered)
    result = d.execute(s, {"type": "book", "serviceId": "tune", "laneId": "bay-1",
                          "at": s["clockAt"]+15*d.MINUTE}, REAL)
    assert result['ticketId']
    with pytest.raises(d.RuleError, match='expired'):
        d.execute(s, {'type':'join', 'serviceId':'check'}, REAL+25*d.MINUTE)


def test_no_opening_before_cutoff_and_expired_workspace_are_honest():
    s = state(20, 0)
    s["expiresAt"] = REAL + 10*d.MINUTE
    assert d.workspace_availability(s, REAL) == {"state": "closed", "nextOpeningAt": None}
    assert d.workspace_availability(s, REAL+10*d.MINUTE) == {"state": "expired", "nextOpeningAt": None}


def test_dispatch_guidance_explains_paused_busy_reserved_and_ready_bays():
    s = state()
    lane = s["lanes"][0]
    assert "No eligible" in d.dispatch_guidance(s, lane, s["clockAt"])["reason"]
    walk = add(s, duration=30)
    appointment = add(s, status="booked", kind="appointment", at=s["clockAt"]+15*d.MINUTE)
    assert d.dispatch_guidance(s, lane, s["clockAt"])["ticketId"] is None
    assert "reservation" in d.dispatch_guidance(s, lane, s["clockAt"])["reason"]
    appointment["status"] = "cancelled"
    assert d.dispatch_guidance(s, lane, s["clockAt"])["ticketId"] == walk["id"]
    d.execute(s, {"type": "call", "laneId": lane["id"]}, REAL)
    assert "current ticket" in d.dispatch_guidance(s, lane, s["clockAt"])["reason"]
    lane["staffed"] = False
    assert "paused" in d.dispatch_guidance(s, lane, s["clockAt"])["reason"]


@pytest.mark.parametrize("offset,late", [(-15, False), (10, False), (11, True)])
def test_arrival_boundaries_remain_unchanged(offset, late):
    s = state()
    t = add(s, status="booked", kind="appointment", at=s["clockAt"]-offset*d.MINUTE)
    d.execute(s, {"type": "checkin", "ticketId": t["id"], "ticketVersion": t["version"]}, REAL)
    assert (t["kind"] == "walkin") == late
    assert t["status"] == "waiting"


def test_demo_short_booking_can_outlive_preview_but_keeps_its_arrival_window():
    s = state()
    s["services"][1]["duration"] = 5
    s["expiresAt"] = REAL + 20*d.MINUTE
    assert d.slots(s, 'check', REAL)
    result = d.execute(s, {"type": "book", "serviceId": "check", "laneId": "bay-1",
                          "at": s["clockAt"]+15*d.MINUTE}, REAL)
    ticket = next(t for t in s['tickets'] if t['id']==result['ticketId'])
    assert d.reservation_end(ticket)-ticket['scheduledAt'] == 10*d.MINUTE
