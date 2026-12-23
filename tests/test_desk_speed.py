"""The desk's estimates and call guidance give the same answers with less repeated work."""
import math
import random

import pytest

from backend import business_calendar, domain
from backend.domain import ACTIVE, MINUTE, clock, hours, next_open, overlap, reservation_end, reservations


def earlier_guidance(s, lane, current):
    """The guidance exactly as it was computed before, kept as the reference answer."""
    if not lane["staffed"]:
        return {"ticketId": None, "reason": "This bay is paused. Resume it in configuration before calling."}
    if any(t.get("laneId") == lane["id"] and t["status"] in ACTIVE for t in s["tickets"]):
        return {"ticketId": None, "reason": "Complete or release the current ticket; overruns keep the bay occupied."}
    due = sorted([t for t in reservations(s, lane["id"]) if t["status"] == "waiting" and t["scheduledAt"] <= current],
                 key=lambda t: (t["scheduledAt"], t["createdAt"], t["number"]))
    walk = sorted([t for t in s["tickets"] if t["kind"] == "walkin" and t["status"] == "waiting" and
                   hours(s, current, current + t["duration"] * MINUTE) and
                   not any(overlap(current, current + t["duration"] * MINUTE, r["scheduledAt"], reservation_end(r))
                           for r in reservations(s, lane["id"]))], key=lambda t: (t["createdAt"], t["number"]))
    if due:
        return {"ticketId": due[0]["id"], "reason": "Due, checked-in appointment first on its reserved bay."}
    if walk:
        return {"ticketId": walk[0]["id"], "reason": "Oldest eligible walk-in that fits opening hours and reservations."}
    if not hours(s, current, current + MINUTE):
        reason = "Closed for new walk-in service. Due, checked-in appointments retain priority."
    elif any(t["status"] == "waiting" and t["kind"] == "walkin" for t in s["tickets"]):
        reason = "Waiting work does not fit before closing or this bay's next reservation."
    else:
        reason = "No eligible arrival. Booked tickets must check in and reach their scheduled time."
    return {"ticketId": None, "reason": reason}


def earlier_forecast(s, real):
    """The estimates exactly as they were computed before, kept as the reference answer."""
    current = clock(s, real)
    lanes = []
    waits = {}
    for lane in s["lanes"]:
        if not lane["staffed"]:
            continue
        free, uncertain = current, False
        active = next((t for t in s["tickets"] if t.get("laneId") == lane["id"] and t["status"] in ACTIVE), None)
        if active:
            predicted = active.get("startedAt", active.get("calledAt", current)) + active["duration"] * MINUTE
            uncertain = predicted < current
            free = max(current + 5 * MINUTE, predicted)
        intervals = []
        reserved_free = free
        for t in reservations(s, lane["id"]):
            if t["status"] == "booked" and reservation_end(t) <= current:
                continue
            at = max(reserved_free if t["status"] == "waiting" else current, t["scheduledAt"])
            if t["status"] == "waiting":
                waits[t["id"]] = {"minutes": max(0, math.ceil((at - current) / MINUTE)),
                                  "uncertain": uncertain or at > t["scheduledAt"]}
                reserved_free = at + t["duration"] * MINUTE
                end = max(reserved_free, reservation_end(t))
            else:
                end = reservation_end(t)
            intervals.append((at, end))
        lanes.append({"id": lane["id"], "free": free, "uncertain": uncertain, "intervals": intervals})
    for t in sorted((t for t in s["tickets"] if t["status"] == "waiting" and t["kind"] == "walkin"),
                    key=lambda t: (t["createdAt"], t["number"])):
        options = []
        for lane in lanes:
            at = next_open(s, lane["free"], t["duration"])
            for start, end in sorted(lane["intervals"]):
                if overlap(at, at + t["duration"] * MINUTE, start, end):
                    at = next_open(s, end, t["duration"])
            options.append((at, lane["id"], lane))
        if not options:
            waits[t["id"]] = {"minutes": None, "uncertain": True, "reason": "paused"}
            continue
        at, _, lane = min(options, key=lambda item: (item[0], item[1]))
        waits[t["id"]] = {"minutes": max(0, math.ceil((at - current) / MINUTE)), "uncertain": lane["uncertain"]}
        lane["free"] = at + t["duration"] * MINUTE
    cutoff = math.inf if s['expiresAt'] is None else current + s['expiresAt'] - real
    for t in s["tickets"]:
        estimate = waits.get(t["id"])
        if estimate and estimate["minutes"] is not None:
            if current + (estimate["minutes"] + t["duration"]) * MINUTE > cutoff:
                waits[t["id"]] = {"minutes": None, "uncertain": True, "reason": "cutoff"}
    return waits


def a_day(seed, bays=None, waiting=None):
    """A made-up moment at the desk: any hour, paused bays, work in progress, bookings and a queue."""
    pick = random.Random(seed)
    s = domain.initial(real=1_800_000_000_000 + pick.randrange(14) * domain.DAY, seed=False)
    if pick.random() < .5:
        s["expiresAt"] = None
    if pick.random() < .3:
        s["calendar"] = {**business_calendar.configuration(s), "weekdays": pick.sample(range(7), pick.randint(1, 7))}
    s["lanes"] = [{"id": f"bay-{n}", "name": f"Bay {n}", "staffed": pick.random() < .85}
                  for n in range(bays or pick.randint(1, 8))]
    real = s["clockBase"] + pick.randrange(-3 * 60, 14 * 60) * MINUTE
    current = clock(s, real)
    tickets = []

    def ticket(**fields):
        number = len(tickets) + 1
        tickets.append({"id": f"t{number}", "number": f"OT-{number}", "duration": pick.choice([5, 10, 15, 30, 45, 120]),
                        "createdAt": current - pick.randrange(0, 300) * MINUTE, "version": 1, **fields})
    for lane in s["lanes"]:
        if pick.random() < .4:
            started = current - pick.randrange(0, 90) * MINUTE
            ticket(kind=pick.choice(["walkin", "appointment"]), status=pick.choice(sorted(ACTIVE)), laneId=lane["id"],
                   calledAt=started, **({"startedAt": started} if pick.random() < .5 else {}),
                   scheduledAt=started)
        for _ in range(pick.randrange(0, 4)):
            ticket(kind="appointment", status=pick.choice(["booked", "booked", "waiting"]), laneId=lane["id"],
                   scheduledAt=current + pick.randrange(-8, 40) * 15 * MINUTE)
    for _ in range(pick.randrange(0, 25) if waiting is None else waiting):
        ticket(kind="walkin", status="waiting")
    for _ in range(pick.randrange(0, 3)):
        ticket(kind="walkin", status=pick.choice(["completed", "cancelled"]))
    pick.shuffle(tickets)
    s["tickets"] = tickets
    return s, real


@pytest.mark.parametrize("seed", range(400))
def test_estimates_and_guidance_are_unchanged(seed):
    s, real = a_day(seed)
    current = clock(s, real)
    assert domain.forecast(s, real) == earlier_forecast(s, real)
    for lane in s["lanes"]:
        assert domain.dispatch_guidance(s, lane, current) == earlier_guidance(s, lane, current)


def test_a_full_house_does_not_repeat_the_same_work(monkeypatch):
    """Thirty bays and 450 waiting tickets: the work must grow with bays plus tickets, not with their product."""
    s, real = a_day(7, bays=30, waiting=450)
    for lane in s["lanes"]:
        lane["staffed"] = True
    current = clock(s, real)
    assert domain.forecast(s, real) == earlier_forecast(s, real)
    counted = {"reservations": 0, "openings": 0, "fits": 0}
    whole = {"reservations": domain.reservations, "openings": business_calendar.next_opening, "fits": business_calendar.fits}

    def counting(name):
        def call(*args, **kwargs):
            counted[name] += 1
            return whole[name](*args, **kwargs)
        return call
    monkeypatch.setattr(domain, "reservations", counting("reservations"))
    monkeypatch.setattr(business_calendar, "next_opening", counting("openings"))
    monkeypatch.setattr(business_calendar, "fits", counting("fits"))
    domain.forecast(s, real)
    for lane in s["lanes"]:
        domain.dispatch_guidance(s, lane, current)
    assert counted["reservations"] <= 3 * len(s["lanes"]), counted
    assert counted["openings"] <= 4 * (len(s["lanes"]) + len(s["tickets"])), counted
    assert counted["fits"] <= 10 * len(s["lanes"]), counted
