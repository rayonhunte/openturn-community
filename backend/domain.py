"""Runtime-independent OpenTurn rules. All timestamps are UTC epoch milliseconds."""
from __future__ import annotations

import math
import time
from uuid import uuid4

from . import business_calendar
from .text import say

MINUTE = 60_000
DAY = 24 * 60 * MINUTE
ACTIVE = {"called", "serving"}
PENDING = {"booked", "waiting"}
STRUCTURAL = {"service_upsert", "service_remove", "lane_upsert", "lane_remove"}
SANDBOX_ONLY = STRUCTURAL | {"time_zone"}
SANDBOX_MAX_SERVICES = 8
SANDBOX_MAX_LANES = 6
# The most a business may allow itself. The database holds the same ceiling (revision 0019).
LIMIT_CEILING = {"services": 50, "bays": 30}
# Catalogue names, read with say() when the refusal is raised. A limit speaks to a business or to a demo org.
LIMIT_REACHED = {("services", True): "rule.limit.services", ("services", False): "rule.limit.services_demo",
                 ("bays", True): "rule.limit.bays", ("bays", False): "rule.limit.bays_demo"}
LIMIT_BELOW = {"services": "rule.limit.below_services", "bays": "rule.limit.below_bays"}
# Why a call found no ticket, as the whole refusal.
NO_CALL = {"reason.paused": "rule.call.paused", "reason.occupied": "rule.call.occupied", "reason.closed": "rule.call.closed", "reason.no_fit": "rule.call.no_fit",
           "reason.no_arrival": "rule.call.no_arrival"}


class Exists(ValueError):
    """Something is already there. Callers tell it apart by this type, never by its wording."""


class RuleError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def timestamp() -> int:
    return int(time.time() * 1000)


def clock(s: dict, real: int | None = None) -> int:
    return s["clockAt"] + ((timestamp() if real is None else real) - s["clockBase"])


def workspace_expired(s: dict, real: int) -> bool:
    return s['expired'] or s['expiresAt'] is not None and real >= s['expiresAt']


def uid() -> str:
    return str(uuid4())


def local_midnight(s: dict, at: int) -> int:
    """Epoch ms of the org-local midnight that starts the business day containing ``at``, in
    the org's ``timeZone`` (a named zone), older ``tzOffset`` (minutes) or UTC when absent."""
    return business_calendar.local_midnight(s, at)


def initial(real: int | None = None, seed: bool = True, tz_offset: int = 0,
            time_zone: str | None = None) -> dict:
    """The sample day: 09:30 business time on the first open business day from today, so the
    sample shop opens during hours even when it is created on a closed weekend."""
    real = timestamp() if real is None else real
    sample_hours = {"open": 8, "close": 18, "tzOffset": tz_offset, "timeZone": time_zone}
    interval = business_calendar.first_open_window(sample_hours, real)
    at = (interval[0] if interval else local_midnight(sample_hours, real) + 8 * 60 * MINUTE) + 90 * MINUTE
    s = {"version": 0, "session": uid(), "expiresAt": real + 48 * 60 * MINUTE, "expired": False,
         "clockAt": at, "clockBase": real, "open": 8, "close": 18, "sequence": 100,
         "services": [
             {"id": "tune", "name": "Cycle tune-up", "duration": 20, "description": "A smoother ride, from brakes to gears.", "enabled": True},
             {"id": "check", "name": "Safety check", "duration": 10, "description": "A quick, expert once-over for your bike.", "enabled": True},
             {"id": "fit", "name": "Bike fitting", "duration": 30, "description": "Get comfortable. Find your perfect fit.", "enabled": True}],
         "lanes": [{"id": "bay-1", "name": "Bay 01 · Morgan", "staffed": True},
                   {"id": "bay-2", "name": "Bay 02 · Alex", "staffed": True}],
         "tickets": [], "events": [], "receipts": {}}
    if time_zone:  # a named zone; it replaces any fixed offset
        s["timeZone"] = time_zone
    elif tz_offset:  # absent means UTC, keeping the exact shape operator workspaces store
        s["tzOffset"] = tz_offset
    if seed:
        a = create_ticket(s, "tune", "walkin", "desk", at - 12 * MINUTE, real=real)
        a.update(status="serving", laneId="bay-1", startedAt=at - 5 * MINUTE)
        create_ticket(s, "check", "walkin", "customer", at - 8 * MINUTE, real=real)
        create_ticket(s, "tune", "walkin", "desk", at - 4 * MINUTE, real=real)
        b = create_ticket(s, "fit", "appointment", "customer", at - 60 * MINUTE, real=real)
        b.update(status="booked", scheduledAt=at + 30 * MINUTE, laneId="bay-2")
    return s


def initial_from_config(config: dict, real: int | None = None, *, real_clock: bool = False) -> dict:
    """Empty state for a validated configuration (name ignored). Days follow the org's
    ``timeZone`` (or an older org's ``tzOffset``). The demo clock runs on real time while the org is open with at least an
    hour left; otherwise a simulated day starts 90 minutes after opening (or halfway
    through shorter days) on the first open business day from today, so the demo is
    usable at any hour and on closed days such as weekends."""
    real = timestamp() if real is None else real
    s = initial(real=real, seed=False, tz_offset=config.get("tzOffset", 0), time_zone=config.get("timeZone"))
    s.update(services=[dict(x) for x in config["services"]], lanes=[dict(r) for r in config["resources"]],
             open=config["open"], close=config["close"])
    if config.get('calendar'):
        s['calendar'] = config['calendar']
    if real_clock:
        s['expiresAt'] = None
        s.update(clockAt=real, clockBase=real)
        return s
    interval = business_calendar.first_open_window(s, real)
    if interval is None:  # A calendar without any opening: keep today's configured hours.
        midnight = local_midnight(s, real)
        interval = (midnight + config["open"] * 60 * MINUTE, midnight + config["close"] * 60 * MINUTE)
    opening, closing = interval
    if opening <= real <= closing - 60 * MINUTE:
        s.update(clockAt=real, clockBase=real)
    else:
        s["clockAt"] = opening + min(90 * MINUTE, (closing - opening) // 2)
    return s


def emit(s: dict, t: dict, kind: str, message: str, *, real: int | None = None) -> None:
    s["events"].append({"id": uid(), "at": clock(s, real), "ticket": t["number"], "type": kind,
                        "message": message, "delivery": "simulated"})


def service(s: dict, service_id: str) -> dict:
    found = next((x for x in s["services"] if x["id"] == service_id and x["enabled"]), None)
    if not found:
        raise RuleError(say("rule.service.unavailable"), 400)
    return found


def create_ticket(s: dict, service_id: str, kind: str, source: str, at: int | None = None,
                  *, real: int | None = None) -> dict:
    svc = service(s, service_id)
    # A lasting workspace clears finished tickets by itself; a demo keeps them all until its deadline.
    lasting = s["expiresAt"] is None
    if sum(not lasting or t["status"] in ACTIVE | PENDING for t in s["tickets"]) >= 500:
        raise RuleError(say("rule.tickets.full" if lasting else "rule.tickets.full_demo"))
    s["sequence"] += 1
    t = {"id": uid(), "number": f'OT-{s["sequence"]}', "serviceId": service_id, "kind": kind,
         "status": "waiting", "createdAt": clock(s, real) if at is None else at, "duration": svc["duration"],
         "version": 1, "source": source}
    s["tickets"].append(t)
    emit(s, t, "joined", say("event.joined", ticket=t["number"], service=svc["name"]) + " " + say("event.simulated"), real=real)
    return t


def overlap(start: int, end: int, other_start: int, other_end: int) -> bool:
    return start < other_end and other_start < end


def hours(s: dict, start: int, end: int) -> bool:
    return business_calendar.fits(s, start, end)


def next_open(s: dict, at: int, duration: int) -> int:
    """Move to the next opening interval that can contain a whole service."""
    return business_calendar.next_opening(s, at, duration)


def reservations(s: dict, lane_id: str, ignore: str | None = None) -> list[dict]:
    return sorted([t for t in s["tickets"] if t.get("laneId") == lane_id and t["id"] != ignore and
                   t["kind"] == "appointment" and t["status"] in PENDING], key=lambda t: t["scheduledAt"])


def reservation_end(t: dict) -> int:
    return t["scheduledAt"] + max(t["duration"], 10) * MINUTE


def available(s: dict, lane: dict, start: int, duration: int, current: int, ignore: str | None = None) -> bool:
    """Whether a lane can hold a booking; `ignore` is a ticket whose own reservation is being moved."""
    end = start + duration * MINUTE
    if not lane["staffed"] or not hours(s, start, end):
        return False
    if any(overlap(start, end, t["scheduledAt"], reservation_end(t)) for t in reservations(s, lane["id"], ignore)):
        return False
    for t in s["tickets"]:
        if t.get("laneId") == lane["id"] and t["status"] in ACTIVE:
            predicted = t.get("startedAt", t.get("calledAt", current)) + t["duration"] * MINUTE
            if overlap(start, end, current, max(current + 5 * MINUTE, predicted)):
                return False
    return True


def slots(s: dict, service_id: str, real: int | None = None, ignore: str | None = None, day: str | None = None) -> list[dict]:
    """Bookable starts for a service; with `ignore`, starts a movable ticket could move to (its own duration)."""
    if workspace_expired(s, timestamp() if real is None else real):
        return []
    svc = service(s, service_id)
    moving = next((t for t in s["tickets"] if t["id"] == ignore and t["serviceId"] == service_id and
                   (t["kind"] == "walkin" and t["status"] == "waiting" or t["status"] == "booked")), None)
    duration = moving["duration"] if moving else svc["duration"]
    current_slot = (moving.get("scheduledAt"), moving.get("laneId")) if moving and moving["status"] == "booked" else None
    real = timestamp() if real is None else real
    current = clock(s, real)
    start = math.ceil((current + 15 * MINUTE) / (15 * MINUTE)) * 15 * MINUTE
    end = current + business_calendar.booking_days(s) * DAY
    if day is not None:
        try:
            day_start, day_end = business_calendar.date_interval(s, day)
        except ValueError:
            raise RuleError(say('rule.date.format'), 400) from None
        start, end = max(start, day_start), min(end, day_end)
    result = []
    for at in range(start, end, 15 * MINUTE):
        for lane in s["lanes"]:
            if ((at, lane["id"]) != current_slot and
                    available(s, lane, at, duration, current, moving and moving["id"])):
                result.append({"at": at, "laneId": lane["id"]})
        if len(result) >= (192 if day is not None else 36):
            break
    return result


def workspace_availability(s: dict, real: int | None = None) -> dict:
    """Public-safe opening state; admission still follows opt-in and workspace rights."""
    real = timestamp() if real is None else real
    current = clock(s, real)
    if workspace_expired(s, real):
        return {"state": "expired", "nextOpeningAt": None}
    interval = business_calendar.window(s, business_calendar.business_date(s, current))
    is_open = interval is not None and interval[0] <= current < interval[1]
    opening = current if is_open else next_open(s, current, 1)
    if not is_open:
        state = "closed"
    else:
        state = "open" if any(lane["staffed"] for lane in s["lanes"]) else "paused"
    cutoff = math.inf if s['expiresAt'] is None else current + s['expiresAt'] - real
    return {"state": state, "nextOpeningAt": opening if current < opening < cutoff else None}


def dispatch_guidance(s: dict, lane: dict, current: int) -> dict:
    """Explain the same candidate selection used by call; staff-only projection."""
    ticket_id, reason = candidate(s, lane, current)
    return {"ticketId": ticket_id, "reason": say(reason)}


def candidate(s: dict, lane: dict, current: int) -> tuple[str | None, str]:
    """The ticket this bay would call now, and the catalogue name of the reason."""
    if not lane["staffed"]:
        return None, "reason.paused"
    if any(t.get("laneId") == lane["id"] and t["status"] in ACTIVE for t in s["tickets"]):
        return None, "reason.occupied"
    held = reservations(s, lane["id"])
    due = sorted([t for t in held if t["status"] == "waiting" and t["scheduledAt"] <= current],
                 key=lambda t: (t["scheduledAt"], t["createdAt"], t["number"]))
    if due:
        return due[0]["id"], "reason.due"
    fits = {}  # Whether a service of this length fits now depends only on its length: work it out once.

    def eligible(t):
        minutes = t["duration"]
        if minutes not in fits:
            end = current + minutes * MINUTE
            fits[minutes] = hours(s, current, end) and not any(
                overlap(current, end, r["scheduledAt"], reservation_end(r)) for r in held)
        return fits[minutes]
    walk = next((t for t in sorted((t for t in s["tickets"] if t["kind"] == "walkin" and t["status"] == "waiting"),
                                   key=lambda t: (t["createdAt"], t["number"])) if eligible(t)), None)
    if walk:
        return walk["id"], "reason.walkin"
    if not hours(s, current, current + MINUTE):
        reason = "reason.closed"
    elif any(t["status"] == "waiting" and t["kind"] == "walkin" for t in s["tickets"]):
        reason = "reason.no_fit"
    else:
        reason = "reason.no_arrival"
    return None, reason


def forecast(s: dict, real: int | None = None) -> dict:
    """Conservative simulation: active sessions, reserved intervals, then oldest walk-ins."""
    real = timestamp() if real is None else real
    current = clock(s, real)
    lanes = []
    waits = {}
    openings = {}  # Many bays are free at the same moment: ask the calendar once for each moment and length.

    def opening(at: int, minutes: int) -> int:
        if (at, minutes) not in openings:
            openings[at, minutes] = next_open(s, at, minutes)
        return openings[at, minutes]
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
                # Due checked-in appointments retain their bay even when delayed beyond closing.
                waits[t["id"]] = {"minutes": max(0, math.ceil((at - current) / MINUTE)),
                                  "uncertain": uncertain or at > t["scheduledAt"]}
                reserved_free = at + t["duration"] * MINUTE
                end = max(reserved_free, reservation_end(t))
            else:
                # An unarrived booking holds only its original planned interval.
                end = reservation_end(t)
            intervals.append((at, end))
        lanes.append({"id": lane["id"], "free": free, "uncertain": uncertain, "intervals": sorted(intervals)})
    for t in sorted((t for t in s["tickets"] if t["status"] == "waiting" and t["kind"] == "walkin"), key=lambda t: (t["createdAt"], t["number"])):
        options = []
        for lane in lanes:
            at = opening(lane["free"], t["duration"])
            for start, end in lane["intervals"]:
                if overlap(at, at + t["duration"] * MINUTE, start, end):
                    at = opening(end, t["duration"])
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


def limits(s: dict) -> dict:
    """How many services and bays this workspace may have: its own choice, or the starting limits."""
    return {"services": SANDBOX_MAX_SERVICES, "bays": SANDBOX_MAX_LANES, **(s.get("limits") or {})}


def permanent(s: dict) -> bool:
    """Who a limit is addressed to: a workspace with no end date is a business, not a demo."""
    return s.get("expiresAt") is None


def fresh_id(prefix: str, rows: list[dict]) -> str:
    taken = {row["id"] for row in rows}
    while (candidate := f"{prefix}-{uid()[:8]}") in taken:
        pass
    return candidate


def require_string(c: dict, key: str) -> str:
    value = c.get(key)
    if not isinstance(value, str) or not value:
        raise RuleError(say("rule.field.missing", field=key), 400)
    return value


def integer(c: dict, key: str, low: int, high: int) -> int:
    value = c.get(key)
    if type(value) is not int or not low <= value <= high:
        raise RuleError(say("rule.field.integer", field=key, low=low, high=high), 400)
    return value


def keeps_appointments(changed: dict, refusal: str) -> None:
    """Refuse a change of hours or time zone that would strand a pending appointment; ``refusal`` names
    the catalogue entry that says which change it was."""
    if any(t["kind"] == "appointment" and t["status"] in PENDING and
           not hours(changed, t["scheduledAt"], reservation_end(t)) for t in changed["tickets"]):
        raise RuleError(say(refusal))


def bookable(s: dict, c: dict, duration: int, current: int, real: int, ignore: str | None = None) -> dict:
    """Validate a requested booking slot (shared by book and reschedule) and return its lane."""
    lane = next((lane for lane in s["lanes"] if lane["id"] == c.get("laneId")), None)
    at = c.get("at")
    if (type(at) is not int or at < current + 14 * MINUTE or at > current + business_calendar.booking_days(s) * DAY or
            at % (15 * MINUTE) != 0 or
            not lane or not available(s, lane, at, duration, current, ignore)):
        raise RuleError(say("rule.slot.gone"))
    return lane


def execute(s: dict, c: dict, real: int | None = None) -> dict:
    real = timestamp() if real is None else real
    if workspace_expired(s, real):
        raise RuleError(say("rule.demo.expired"), 410)
    current, kind = clock(s, real), c.get("type")
    if kind == 'calendar':
        from pydantic import ValidationError

        from .commands import BusinessCalendar
        try:
            value = BusinessCalendar.model_validate(c.get('calendar')).model_dump()
        except ValidationError:
            raise RuleError(say('rule.calendar.invalid'), 400) from None
        keeps_appointments({**s, 'calendar': value}, 'rule.appointments.outside_calendar')
        s['calendar'] = value
        return {}
    if kind == "join":
        t = create_ticket(s, require_string(c, "serviceId"), "walkin",
                          "desk" if c.get("source") == "desk" else "customer", real=real)
        return {"ticketId": t["id"]}
    if kind == "book":
        svc = service(s, require_string(c, "serviceId"))
        lane = bookable(s, c, svc["duration"], current, real)
        at = c["at"]
        t = create_ticket(s, svc["id"], "appointment", "customer", real=real)
        t.update(status="booked", scheduledAt=at, laneId=lane["id"])
        emit(s, t, "booked", say("event.booked", ticket=t["number"], minutes=svc["duration"]), real=real)
        return {"ticketId": t["id"]}
    if kind == "reschedule":
        t = next((t for t in s["tickets"] if t["id"] == c.get("ticketId")), None)
        if not t:
            raise RuleError(say("rule.ticket.missing"), 404)
        if c.get("ticketVersion") != t["version"]:
            raise RuleError(say("rule.ticket.changed"))
        waiting = t["kind"] == "walkin" and t["status"] == "waiting"
        if not waiting and not (t["kind"] == "appointment" and t["status"] == "booked"):
            raise RuleError(say("rule.ticket.not_movable"))
        if not waiting and (c.get("at"), c.get("laneId")) == (t["scheduledAt"], t["laneId"]):
            raise RuleError(say("rule.ticket.same_time"))
        lane = bookable(s, c, t["duration"], current, real, ignore=t["id"])
        t.update(kind="appointment", status="booked", scheduledAt=c["at"], laneId=lane["id"])
        t.pop("arrivedAt", None)  # A moved ticket checks in again for its new time.
        t["version"] += 1
        emit(s, t, "rescheduled", say("event.moved_from_queue" if waiting else "event.moved", ticket=t["number"]),
             real=real)
        return {"ticketId": t["id"]}
    if kind == "call":
        lane = next((lane for lane in s["lanes"] if lane["id"] == c.get("laneId")), None)
        if not lane or not lane["staffed"]:
            raise RuleError(say("rule.bay.paused"))
        if any(t.get("laneId") == lane["id"] and t["status"] in ACTIVE for t in s["tickets"]):
            raise RuleError(say("rule.bay.busy"))
        ticket_id, reason = candidate(s, lane, current)
        t = next((t for t in s["tickets"] if t["id"] == ticket_id), None)
        if not t:
            raise RuleError(say(NO_CALL[reason]))
        t.update(laneId=lane["id"], status="called", calledAt=current)
        t["version"] += 1
        emit(s, t, "called", say("event.called", ticket=t["number"], bay=lane["name"].split(" · ")[0]), real=real)
        return {"ticketId": t["id"]}
    if kind in {"cancel", "checkin", "start", "complete", "noshow"}:
        t = next((t for t in s["tickets"] if t["id"] == c.get("ticketId")), None)
        if not t:
            raise RuleError(say("rule.ticket.missing"), 404)
        if c.get("ticketVersion") != t["version"]:
            raise RuleError(say("rule.ticket.changed"))
        if kind == "cancel":
            if t["status"] not in {"waiting", "booked", "called"}:
                raise RuleError(say("rule.ticket.not_cancellable"))
            t["status"] = "cancelled"
            emit(s, t, "cancelled", say("event.cancelled", ticket=t["number"]), real=real)
        elif kind == "checkin":
            if t["status"] != "booked":
                raise RuleError(say("rule.checkin.not_booked"))
            if t["scheduledAt"] > current + 15 * MINUTE:
                raise RuleError(say("rule.checkin.early"))
            if current > t["scheduledAt"] + 10 * MINUTE:
                t.update(kind="walkin", createdAt=current)
                t.pop("laneId", None)
                emit(s, t, "late", say("event.late", ticket=t["number"]), real=real)
            t.update(status="waiting", arrivedAt=current)
            emit(s, t, "arrived", say("event.arrived", ticket=t["number"]), real=real)
        elif kind == "noshow":
            if t["status"] != "booked" or current < t["scheduledAt"] + 10 * MINUTE:
                raise RuleError(say("rule.noshow.early"))
            t["status"] = "cancelled"
            emit(s, t, "no-show", say("event.no_show", ticket=t["number"]), real=real)
        elif kind == "start":
            if t["status"] != "called":
                raise RuleError(say("rule.ticket.not_called"))
            t.update(status="serving", startedAt=current)
            emit(s, t, "started", say("event.started", ticket=t["number"]), real=real)
        elif kind == "complete":
            if t["status"] != "serving":
                raise RuleError(say("rule.ticket.not_started"))
            t.update(status="completed", completedAt=current)
            emit(s, t, "completed", say("event.completed", ticket=t["number"]), real=real)
        t["version"] += 1
        return {"ticketId": t["id"]}
    if kind == "lane":
        lane = next((lane for lane in s["lanes"] if lane["id"] == c.get("laneId")), None)
        if not lane or type(c.get("staffed")) is not bool:
            raise RuleError(say("rule.bay.invalid"), 400)
        if not c["staffed"] and any(t.get("laneId") == lane["id"] and
                                   (t["status"] in ACTIVE or t["kind"] == "appointment" and t["status"] in PENDING)
                                   for t in s["tickets"]):
            raise RuleError(say("rule.bay.in_use"))
        lane["staffed"] = c["staffed"]
        return {}
    if kind == "settings":
        # Admins may edit a turned-off service; only ticket creation requires an enabled one.
        service_id = require_string(c, "serviceId")
        svc = next((x for x in s["services"] if x["id"] == service_id), None)
        if svc is None:
            raise RuleError(say("rule.service.unknown"), 400)
        name = require_string(c, "name").strip()
        duration, opening, closing = integer(c, "duration", 5, 120), integer(c, "open", 0, 23), integer(c, "close", 1, 24)
        if s.get('calendar') and (opening != s['open'] or closing != s['close']):
            raise RuleError(say('rule.hours.in_calendar'), 400)
        if not name or len(name) > 50 or opening >= closing or duration > (closing - opening) * 60:
            raise RuleError(say("rule.settings.invalid"), 400)
        keeps_appointments({**s, "open": opening, "close": closing}, "rule.appointments.outside_hours")
        svc.update(name=name, duration=duration)
        s.update(open=opening, close=closing)
        return {}
    if kind == "time_zone":
        # Hours keep their local clock times, so they move in UTC with the zone. A named zone
        # replaces an older fixed offset; older clients may still send an offset.
        zone = {}
        if c.get("timeZone") is not None:
            name = require_string(c, "timeZone")
            if not business_calendar.known_zone(name):
                raise RuleError(say("rule.zone.unknown"), 400)
            zone["timeZone"] = name
        else:
            offset = integer(c, "tzOffset", -720, 840)
            if offset % 15:
                raise RuleError(say("rule.zone.quarter"), 400)
            # Zero is stored as the named zone UTC: with no zone at all, a saved business
            # calendar's own zone would apply instead, so the org would not move to UTC.
            zone = {"tzOffset": offset} if offset else {"timeZone": "UTC"}
        changed = {k: v for k, v in s.items() if k not in {"timeZone", "tzOffset"}} | zone
        keeps_appointments(changed, "rule.appointments.outside_zone")
        s.pop("timeZone", None)
        s.pop("tzOffset", None)
        s.update(zone)
        return {}
    if kind == "service_upsert":
        name = require_string(c, "name").strip()
        description = c.get("description", "")
        duration = integer(c, "duration", 5, 120)
        enabled = c.get("enabled", True)
        if not name or len(name) > 50 or not isinstance(description, str) or len(description) > 300 \
                or type(enabled) is not bool:
            raise RuleError(say("rule.service.invalid"), 400)
        if duration > (s["close"] - s["open"]) * 60:
            raise RuleError(say("rule.service.too_long"), 400)
        if c.get("serviceId") is not None:
            svc = next((x for x in s["services"] if x["id"] == c["serviceId"]), None)
            if not svc:
                raise RuleError(say("rule.service.missing"), 404)
            if not enabled and not any(x["enabled"] for x in s["services"] if x is not svc):
                raise RuleError(say("rule.service.last"))
            svc.update(name=name, description=description.strip(), duration=duration, enabled=enabled)
            return {"serviceId": svc["id"]}
        if len(s["services"]) >= limits(s)["services"]:
            raise RuleError(say(LIMIT_REACHED["services", permanent(s)], limit=limits(s)["services"]))
        svc = {"id": fresh_id("svc", s["services"]), "name": name, "description": description.strip(),
               "duration": duration, "enabled": enabled}
        s["services"].append(svc)
        return {"serviceId": svc["id"]}
    if kind == "service_remove":
        svc = next((x for x in s["services"] if x["id"] == c.get("serviceId")), None)
        if not svc:
            raise RuleError(say("rule.service.missing"), 404)
        if not any(x["enabled"] for x in s["services"] if x is not svc):
            raise RuleError(say("rule.service.last"))
        if any(t["serviceId"] == svc["id"] for t in s["tickets"]):
            raise RuleError(say("rule.service.has_tickets"))
        s["services"].remove(svc)
        return {}
    if kind == "lane_upsert":
        name = require_string(c, "name").strip()
        if not name or len(name) > 50:
            raise RuleError(say("rule.bay.name"), 400)
        if c.get("laneId") is not None:
            lane = next((x for x in s["lanes"] if x["id"] == c["laneId"]), None)
            if not lane:
                raise RuleError(say("rule.bay.missing"), 404)
            lane["name"] = name
            return {"laneId": lane["id"]}
        if len(s["lanes"]) >= limits(s)["bays"]:
            raise RuleError(say(LIMIT_REACHED["bays", permanent(s)], limit=limits(s)["bays"]))
        lane = {"id": fresh_id("bay", s["lanes"]), "name": name, "staffed": True}
        s["lanes"].append(lane)
        return {"laneId": lane["id"]}
    if kind == "lane_remove":
        lane = next((x for x in s["lanes"] if x["id"] == c.get("laneId")), None)
        if not lane:
            raise RuleError(say("rule.bay.missing"), 404)
        if len(s["lanes"]) == 1:
            raise RuleError(say("rule.bay.last"))
        if any(t.get("laneId") == lane["id"] for t in s["tickets"]):
            raise RuleError(say("rule.bay.has_tickets"))
        s["lanes"].remove(lane)
        return {}
    if kind == "limits":
        if s.get("expiresAt") is not None:
            raise RuleError(say("rule.limit.demo_fixed", services=SANDBOX_MAX_SERVICES, bays=SANDBOX_MAX_LANES), 403)
        chosen = {key: integer(c, key, 1, LIMIT_CEILING[key]) for key in ("services", "bays")}
        for key, rows in (("services", s["services"]), ("bays", s["lanes"])):
            if chosen[key] < len(rows):
                raise RuleError(say(LIMIT_BELOW[key], count=len(rows)))
        s["limits"] = chosen
        return {}
    if kind == "advance":
        minutes = integer(c, "minutes", 1, 120)
        s.update(clockAt=current + minutes * MINUTE, clockBase=real)
        return {}
    raise RuleError(say("rule.command.unknown"), 400)
