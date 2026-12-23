"""Per-visitor demo sandboxes: isolation, lifecycle, limits and structural admin commands."""
import pytest
from fastapi.testclient import TestClient

from backend import domain, storage
from backend.app import create_app
from backend.configuration import SAMPLE_CONFIG
from backend.storage import SandboxRegistry

REAL = 1792575000000  # 21 Oct 2026 09:30 UTC
HOURS_48 = 48 * 60 * domain.MINUTE
HEADERS = {"x-openturn-demo": "local"}
CONFIG = {
    "name": "Corner Clinic", "open": 13, "close": 21,
    "services": [{"id": "consult", "name": "Consultation", "description": "", "duration": 15, "enabled": True}],
    "resources": [{"id": "room-1", "name": "Room 1", "staffed": True}],
}


@pytest.fixture
def clock(monkeypatch):
    now = {"real": REAL}
    monkeypatch.setattr(domain, "timestamp", lambda: now["real"])
    monkeypatch.setattr(storage, "timestamp", lambda: now["real"])
    return now


@pytest.fixture
def registry(tmp_path, clock):
    adapter = SandboxRegistry(tmp_path / "sandboxes.sqlite", max_active=3, per_peer_hour=5)
    yield adapter
    adapter.close()


def visitor(registry):
    return TestClient(create_app(registry))


def create(client, body=None):
    return client.post("/api/sandboxes", headers=HEADERS, json=body or {"config": CONFIG})


def send(client, command, key=None):
    s = client.get("/api/state").json()
    return client.post("/api/command", headers={**HEADERS, "idempotency-key": key or domain.uid()},
                       json={"command": command, "version": s["version"], "session": s["session"]})


def test_landing_page_needs_no_sandbox(registry):
    with visitor(registry) as client:
        assert client.get("/welcome").status_code == 200  # no owner cookie, no 404 needsSandbox


def test_initial_from_config_reproduces_sample_seed_and_real_clock():
    sample = domain.initial_from_config(SAMPLE_CONFIG, REAL)
    expected = domain.initial(real=REAL, seed=False)
    assert {**sample, "session": None} == {**expected, "session": None}
    hosted = domain.initial_from_config(CONFIG, REAL, real_clock=True)
    assert hosted["clockAt"] == hosted["clockBase"] == REAL
    assert hosted["lanes"] == CONFIG["resources"] and (hosted["open"], hosted["close"]) == (13, 21)
    # A simulated business clock starts inside the configured opening hours.
    simulated = domain.initial_from_config(CONFIG, REAL)
    assert domain.workspace_availability(simulated, REAL)["state"] == "open"


def test_no_sandbox_requires_creation(registry):
    with visitor(registry) as client:
        assert client.get("/api/sandbox").json() == {"role": "none"}
        for response in (client.get("/api/state"), client.get("/api/slots"),
                         client.post("/api/reset", headers=HEADERS, json={"seed": False})):
            assert response.status_code == 404 and response.json()["needsSandbox"] is True
        r = client.post("/api/command", headers={**HEADERS, "idempotency-key": "k"},
                        json={"command": {"type": "join", "serviceId": "check"}, "version": 0, "session": domain.uid()})
        assert r.status_code == 404


def test_created_sandbox_uses_config_and_owner_cookie(registry):
    with visitor(registry) as client:
        r = create(client)
        assert r.status_code == 200, r.text
        cookie = r.headers["set-cookie"].lower()
        assert "openturn_sandbox=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        info = client.get("/api/sandbox").json()
        assert info["role"] == "owner" and info["name"] == "Corner Clinic" and info["expiresAt"] == REAL + HOURS_48
        assert info["template"] is None
        s = client.get("/api/state").json()
        assert s["name"] == "Corner Clinic" and s["template"] is None and [x["id"] for x in s["services"]] == ["consult"]
        assert client.get("/api/slots").json()["slots"][0]["laneId"] == "room-1"
        assert send(client, {"type": "join", "serviceId": "consult"}).status_code == 200


def test_sample_template_with_seed(registry):
    with visitor(registry) as client:
        assert create(client, {"template": "sample", "seed": True}).status_code == 200
        s = client.get("/api/state").json()
        assert len(s["tickets"]) == 4 and s["name"] == SAMPLE_CONFIG["name"] and s["template"] == "sample"
        assert client.get("/api/sandbox").json()["template"] == "sample"
        assert create(client, {"config": CONFIG, "seed": True}).status_code == 400


def test_sandboxes_are_isolated(registry):
    with visitor(registry) as a, visitor(registry) as b:
        create(a)
        create(b, {"template": "sample"})
        tid = send(a, {"type": "join", "serviceId": "consult"}).json()["ticketId"]
        assert b.get("/api/state").json()["tickets"] == []
        assert send(b, {"type": "join", "serviceId": "consult"}).status_code == 400
        a_state = a.get("/api/state").json()
        stolen = b.post("/api/command", headers={**HEADERS, "idempotency-key": domain.uid()},
                        json={"command": {"type": "cancel", "ticketId": tid, "ticketVersion": 1},
                              "version": a_state["version"], "session": a_state["session"]})
        assert stolen.status_code == 409  # B's own session token; A's ticket is never reachable.
        assert a.get("/api/state").json()["tickets"][0]["status"] == "waiting"
        b.cookies.set("openturn_sandbox", "not-a-real-token")
        assert b.get("/api/state").status_code == 404


def test_creating_again_replaces_own_sandbox(registry):
    with visitor(registry) as client:
        create(client)
        create(client, {"template": "sample"})
        assert registry.count_active() == 1
        assert client.get("/api/state").json()["name"] == SAMPLE_CONFIG["name"]


def test_reset_keeps_config_and_deadline(registry, clock):
    with visitor(registry) as client:
        create(client)
        send(client, {"type": "service_upsert", "name": "Added later", "duration": 10})
        assert send(client, {'type': 'calendar', 'calendar': {'timeZone': 'America/Guyana', 'opening': 480,
                                                             'closing': 1080, 'exceptions': []}}).status_code == 200
        old = client.get("/api/state").json()
        send(client, {"type": "join", "serviceId": "consult"})
        clock["real"] += 60 * domain.MINUTE
        assert client.post("/api/reset", headers=HEADERS, json={"seed": False}).status_code == 200
        new = client.get("/api/state").json()
        assert new["tickets"] == [] and new["session"] != old["session"]
        assert new["services"] == old["services"] and new["expiresAt"] == old["expiresAt"]
        assert new['calendar'] == old['calendar']
        assert len(new["services"]) == 2
        assert client.post("/api/reset", headers=HEADERS, json={"seed": True}).status_code == 400


def test_sample_reset_restores_sample_day_or_keeps_edits(registry):
    with visitor(registry) as client:
        create(client, {"template": "sample"})
        send(client, {"type": "lane_upsert", "name": "Bay 03"})
        assert client.post("/api/reset", headers=HEADERS, json={"seed": False}).status_code == 200
        assert len(client.get("/api/state").json()["lanes"]) == 3
        assert client.post("/api/reset", headers=HEADERS, json={"seed": True}).status_code == 200
        s = client.get("/api/state").json()
        assert len(s["lanes"]) == 2 and len(s["tickets"]) == 4


def test_expire_deletes_only_own_sandbox(registry):
    with visitor(registry) as a, visitor(registry) as b:
        create(a)
        create(b)
        r = a.post("/api/expire", headers=HEADERS)
        assert r.status_code == 200 and 'openturn_sandbox=""' in r.headers["set-cookie"]
        assert a.get("/api/sandbox").json() == {"role": "none"}
        assert b.get("/api/state").status_code == 200 and registry.count_active() == 1


def test_expiry_deletes_after_48_hours(registry, clock):
    with visitor(registry) as old:
        create(old)
        clock["real"] += 24 * 60 * domain.MINUTE
        with visitor(registry) as young:
            create(young)
            clock["real"] += 24 * 60 * domain.MINUTE
            assert old.get("/api/state").status_code == 404
            assert young.get("/api/state").status_code == 200
            assert registry.delete_expired() == 0 and registry.count_active() == 1
            clock["real"] += 24 * 60 * domain.MINUTE
            assert registry.delete_expired() == 1 and registry.count_active() == 0


def test_capacity_and_per_peer_creation_limits(tmp_path, clock):
    full = SandboxRegistry(tmp_path / "full.sqlite", max_active=2, per_peer_hour=10)
    try:
        clients = [visitor(full) for _ in range(3)]
        assert [create(c).status_code for c in clients] == [200, 200, 429]
    finally:
        full.close()
    busy = SandboxRegistry(tmp_path / "busy.sqlite", max_active=10, per_peer_hour=2)
    try:
        with visitor(busy) as client:
            assert [create(client).status_code for _ in range(3)] == [200, 200, 429]
            clock["real"] += 61 * domain.MINUTE
            assert create(client).status_code == 200
    finally:
        busy.close()


@pytest.mark.parametrize("config", [
    {**CONFIG, "name": ""},
    {**CONFIG, "name": "x" * 61},
    {**CONFIG, "open": 18, "close": 9},
    {**CONFIG, "services": [{**CONFIG["services"][0], "id": f"s{i}"} for i in range(9)]},
    {**CONFIG, "resources": [{**CONFIG["resources"][0], "id": f"r{i}"} for i in range(7)]},
    {**CONFIG, "services": [{**CONFIG["services"][0], "duration": 600}]},
])
def test_invalid_configs_rejected(registry, config):
    with visitor(registry) as client:
        assert create(client, {"config": config}).status_code == 422
        assert registry.count_active() == 0


def test_structural_service_commands(registry):
    with visitor(registry) as client:
        create(client)
        r = send(client, {"type": "service_upsert", "name": "Follow-up", "description": "Short visit", "duration": 10})
        assert r.status_code == 200, r.text
        new_id = r.json()["serviceId"]
        s = client.get("/api/state").json()
        assert [x["name"] for x in s["services"]] == ["Consultation", "Follow-up"]
        assert send(client, {"type": "service_upsert", "serviceId": new_id, "name": "Review", "duration": 20,
                             "enabled": False}).status_code == 200
        svc = next(x for x in client.get("/api/state").json()["services"] if x["id"] == new_id)
        assert svc == {"id": new_id, "name": "Review", "description": "", "duration": 20, "enabled": False}
        assert send(client, {"type": "join", "serviceId": new_id}).status_code == 400
        # The last available service cannot be disabled or removed.
        assert send(client, {"type": "service_upsert", "serviceId": "consult", "name": "Consultation",
                             "duration": 15, "enabled": False}).status_code == 409
        assert send(client, {"type": "service_remove", "serviceId": new_id}).status_code == 200
        assert send(client, {"type": "service_remove", "serviceId": "consult"}).status_code == 409
        # A service with ticket history can be disabled but not removed.
        send(client, {"type": "service_upsert", "name": "Extra", "duration": 10})
        send(client, {"type": "join", "serviceId": "consult"})
        assert send(client, {"type": "service_remove", "serviceId": "consult"}).status_code == 409
        assert send(client, {"type": "service_upsert", "name": "Too long", "duration": 600}).status_code == 422
        assert send(client, {"type": "service_upsert", "serviceId": "missing", "name": "X",
                             "duration": 10}).status_code == 404
        for i in range(6):
            assert send(client, {"type": "service_upsert", "name": f"S{i}", "duration": 10}).status_code == 200
        assert send(client, {"type": "service_upsert", "name": "Ninth", "duration": 10}).status_code == 409


def test_settings_can_edit_a_turned_off_service(registry):
    with visitor(registry) as client:
        create(client)
        off = send(client, {"type": "service_upsert", "name": "Follow-up", "duration": 10, "enabled": False})
        off_id = off.json()["serviceId"]
        r = send(client, {"type": "settings", "serviceId": off_id, "name": "Review", "duration": 20, "open": 12, "close": 21})
        assert r.status_code == 200, r.text
        s = client.get("/api/state").json()
        svc = next(x for x in s["services"] if x["id"] == off_id)
        assert (svc["name"], svc["duration"], svc["enabled"], s["open"]) == ("Review", 20, False, 12)
        assert send(client, {"type": "settings", "serviceId": "missing", "name": "X", "duration": 10,
                             "open": 12, "close": 21}).status_code == 400


def test_service_duration_must_fit_opening_hours(registry):
    short = {**CONFIG, "open": 9, "close": 10}
    with visitor(registry) as client:
        create(client, {"config": short})
        assert send(client, {"type": "service_upsert", "name": "Long", "duration": 90}).status_code == 400


def test_structural_lane_commands(registry):
    with visitor(registry) as client:
        create(client)
        r = send(client, {"type": "lane_upsert", "name": "Room 2"})
        assert r.status_code == 200, r.text
        lane_id = r.json()["laneId"]
        lanes = client.get("/api/state").json()["lanes"]
        assert lanes[-1] == {"id": lane_id, "name": "Room 2", "staffed": True}
        assert send(client, {"type": "lane_upsert", "laneId": lane_id, "name": "Room B"}).status_code == 200
        assert client.get("/api/state").json()["lanes"][-1]["name"] == "Room B"
        tid = send(client, {"type": "join", "serviceId": "consult"}).json()["ticketId"]
        assert send(client, {"type": "call", "laneId": lane_id}).json()["ticketId"] == tid
        assert send(client, {"type": "lane_remove", "laneId": lane_id}).status_code == 409
        assert send(client, {"type": "lane_remove", "laneId": "room-1"}).status_code == 200
        assert send(client, {"type": "lane_remove", "laneId": lane_id}).status_code == 409  # last bay
        for i in range(5):
            assert send(client, {"type": "lane_upsert", "name": f"R{i}"}).status_code == 200
        assert send(client, {"type": "lane_upsert", "name": "Seventh"}).status_code == 409


def test_structural_commands_unavailable_outside_sandboxes(tmp_path, clock):
    single = storage.SQLiteStore(tmp_path / "single.sqlite")
    try:
        with TestClient(create_app(single)) as client:
            assert send(client, {"type": "service_upsert", "name": "X", "duration": 10}).status_code == 403
            assert send(client, {"type": "lane_remove", "laneId": "bay-1"}).status_code == 403
            assert client.post("/api/sandboxes", headers=HEADERS, json={"config": CONFIG}).status_code == 404
            assert client.get("/api/sandbox").json() == {"role": "unavailable"}
            assert "name" not in client.get("/api/state").json()
    finally:
        single.close()


def test_sandbox_routes_keep_local_boundary(registry):
    with visitor(registry) as client:
        assert client.post("/api/sandboxes", json={"config": CONFIG}).status_code == 403
        assert client.post("/api/sandboxes", headers={**HEADERS, "origin": "https://example.com"},
                           json={"config": CONFIG}).status_code == 403
        assert client.post("/api/sandboxes", headers=HEADERS, json={"template": "other"}).status_code == 422
        assert client.post("/api/sandboxes", headers=HEADERS,
                           json={"template": "sample", "config": CONFIG}).status_code == 422


def test_reopened_registry_keeps_sandboxes(tmp_path, clock):
    path = tmp_path / "persist.sqlite"
    first = SandboxRegistry(path)
    with TestClient(create_app(first)) as client:
        create(client)
        token = client.cookies.get("openturn_sandbox")
    first.close()
    second = SandboxRegistry(path)
    try:
        with TestClient(create_app(second)) as client:
            client.cookies.set("openturn_sandbox", token)
            assert client.get("/api/state").json()["name"] == "Corner Clinic"
    finally:
        second.close()


DAY_START = REAL - 9 * 60 * domain.MINUTE - 30 * domain.MINUTE  # 21 Oct 2026 00:00 UTC
HOUR = 60 * domain.MINUTE


def local(offset, **changes):
    return {**CONFIG, "open": 9, "close": 17, "tzOffset": offset, **changes}


def test_opening_hours_follow_the_org_utc_offset():
    east = domain.initial_from_config(local(600), REAL)  # UTC+10
    assert domain.hours(east, DAY_START - 30 * domain.MINUTE, DAY_START - 15 * domain.MINUTE)  # 09:30 local
    assert not domain.hours(east, DAY_START + 8 * HOUR, DAY_START + 8 * HOUR + 15 * domain.MINUTE)  # 18:00 local
    west = domain.initial_from_config(local(-240), REAL)  # UTC-4
    assert domain.hours(west, DAY_START + 13 * HOUR + 30 * domain.MINUTE, DAY_START + 14 * HOUR)  # 09:30 local
    assert not domain.hours(west, DAY_START + 21 * HOUR + 30 * domain.MINUTE, DAY_START + 22 * HOUR)  # 17:30 local
    india = domain.initial_from_config(local(330), REAL)  # UTC+5:30, 15:00 local at REAL
    assert domain.workspace_availability(india, REAL)["state"] == "open"
    assert india["clockAt"] == REAL
    # Next opening for a closed org is the org-local 09:00, not 09:00 UTC.
    west["clockAt"], west["clockBase"] = DAY_START + 22 * HOUR, REAL
    assert domain.workspace_availability(west, REAL)["nextOpeningAt"] == DAY_START + 37 * HOUR


def test_utc_workspaces_keep_the_exact_stored_shape():
    # Operator (PostgreSQL) fixtures require the exact bounded workspace shape.
    assert "tzOffset" not in domain.initial(real=REAL)
    assert "tzOffset" not in domain.initial_from_config(CONFIG, REAL)


def test_demo_clock_uses_real_time_only_while_open():
    assert domain.initial_from_config(local(0), REAL)["clockAt"] == REAL  # 09:30 local, open
    # 05:30 local: closed, so the simulated day starts 90 minutes after the local opening.
    assert domain.initial_from_config(local(-240), REAL)["clockAt"] == DAY_START + 14 * HOUR + 30 * domain.MINUTE
    # Less than an hour before closing: simulated start too.
    late = domain.initial_from_config(local(0, open=8, close=10), REAL)
    assert late["clockAt"] == DAY_START + 9 * HOUR
    assert domain.initial(real=REAL, seed=True, tz_offset=-240)["clockAt"] == DAY_START + 13 * HOUR + 30 * domain.MINUTE


SATURDAY = REAL + 3 * 24 * HOUR + 30 * domain.MINUTE  # Sat 24 Oct 2026 10:00 UTC (06:00 UTC-4)
MONDAY_START = DAY_START + 5 * 24 * HOUR  # Mon 26 Oct 2026 00:00 UTC


def test_demo_created_on_a_closed_weekend_starts_on_the_next_open_day():
    # Weekends are closed by default, so a visitor arriving on Saturday starts on Monday.
    sample = domain.initial(real=SATURDAY, seed=True, tz_offset=-240)
    assert sample["clockAt"] == MONDAY_START + 13 * HOUR + 30 * domain.MINUTE  # 09:30 local
    assert domain.workspace_availability(sample, SATURDAY)["state"] == "open"
    assert all(domain.hours(sample, t["scheduledAt"], domain.reservation_end(t))
               for t in sample["tickets"] if t["status"] == "booked")
    custom = domain.initial_from_config(local(-240), SATURDAY)
    assert custom["clockAt"] == MONDAY_START + 14 * HOUR + 30 * domain.MINUTE  # 09:00 local + 90 min
    assert domain.workspace_availability(custom, SATURDAY)["state"] == "open"
    # The 48-hour deletion time still follows actual time.
    assert custom["expiresAt"] == SATURDAY + HOURS_48
    # An org that opens on Saturdays runs on real time instead.
    weekend = local(-240, calendar={"bookingDays": 30, "timeZone": "UTC", "weekdays": list(range(7)),
                                    "opening": 6 * 60, "closing": 17 * 60, "exceptions": []})
    assert domain.initial_from_config(weekend, SATURDAY)["clockAt"] == SATURDAY


def test_a_demo_orgs_utc_offset_is_also_its_calendar_time_zone(registry):
    with visitor(registry) as client:
        create(client, {"config": local(-240)})
        month = client.get("/api/calendar", params={"year": 2026, "month": 10}).json()
        assert month["timeZone"] == "UTC-04:00"
        # Saving the business calendar keeps the org's own UTC-4 hours, whatever zone it names.
        calendar = {"timeZone": "UTC", "weekdays": [0, 1, 2, 3, 4], "opening": 9 * 60, "closing": 17 * 60,
                    "exceptions": []}
        assert send(client, {"type": "calendar", "calendar": calendar}).status_code == 200
        assert client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["timeZone"] == "UTC-04:00"
        slots = client.get("/api/slots", params={"service": "consult", "day": "2026-10-22"}).json()["slots"]
        assert slots and slots[0]["at"] == DAY_START + 24 * HOUR + 13 * HOUR  # Thu 09:00 local
    with visitor(registry) as client:
        create(client, {"config": local(330)})
        assert client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["timeZone"] == "UTC+05:30"
        create(client, {"config": local(0)})
        assert client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["timeZone"] == "UTC"


def test_sandbox_keeps_its_utc_offset(registry):
    with visitor(registry) as client:
        assert create(client, {"config": local(-240)}).status_code == 200
        assert client.get("/api/state").json()["tzOffset"] == -240
        assert client.get("/api/sandbox").json()["tzOffset"] == -240
        assert client.post("/api/reset", headers=HEADERS, json={"seed": False}).status_code == 200
        s = client.get("/api/state").json()
        assert s["tzOffset"] == -240 and s["now"] == DAY_START + 14 * HOUR + 30 * domain.MINUTE
    with visitor(registry) as client:
        assert create(client, {"template": "sample", "seed": True, "tzOffset": 330}).status_code == 200
        s = client.get("/api/state").json()
        assert s["tzOffset"] == 330 and len(s["tickets"]) == 4
        assert client.post("/api/reset", headers=HEADERS, json={"seed": True}).status_code == 200
        assert client.get("/api/state").json()["tzOffset"] == 330


@pytest.mark.parametrize("body", [
    {"config": local(7)}, {"config": local(900)}, {"config": local(-780)}, {"config": local("60")},
    {"template": "sample", "tzOffset": 7}, {"config": local(60), "tzOffset": 60},
])
def test_invalid_utc_offsets_rejected(registry, body):
    with visitor(registry) as client:
        assert create(client, body).status_code == 422
        assert registry.count_active() == 0


def test_admin_changes_the_org_utc_offset(registry):
    with visitor(registry) as client:
        create(client, {"config": local(0)})  # 09:30 local at REAL: open
        r = send(client, {"type": "time_zone", "tzOffset": -240}, key="tz-1")
        assert r.status_code == 200, r.text
        s = client.get("/api/state").json()
        # Hours keep their local clock times, so 09:00-17:00 is now 13:00-21:00 UTC.
        assert (s["tzOffset"], s["open"], s["close"]) == (-240, 9, 17)
        assert s["now"] == REAL  # the clock itself does not move
        assert s["availability"] == {"state": "closed", "nextOpeningAt": DAY_START + 13 * HOUR}
        assert client.get("/api/sandbox").json()["tzOffset"] == -240
        # Replaying the same key returns the stored result without a second change.
        version = s["version"]
        assert send(client, {"type": "time_zone", "tzOffset": -240}, key="tz-1").status_code == 200
        assert client.get("/api/state").json()["version"] == version
        assert client.post("/api/reset", headers=HEADERS, json={"seed": False}).status_code == 200
        assert client.get("/api/state").json()["tzOffset"] == -240


def test_utc_offset_change_back_to_utc_drops_the_key():
    s = domain.initial_from_config(local(330), REAL)
    assert domain.execute(s, {"type": "time_zone", "tzOffset": 0}, REAL) == {}
    assert "tzOffset" not in s and s["timeZone"] == "UTC"
    domain.execute(s, {"type": "time_zone", "tzOffset": 60}, REAL)
    assert s["tzOffset"] == 60 and "timeZone" not in s


def test_zero_offset_moves_a_named_zone_org_to_utc_despite_its_calendar():
    from datetime import date

    from backend import business_calendar
    # The setup form saves the org's zone in its business calendar too; an older client's
    # zero offset must still move the org to UTC, not fall back to the calendar's zone.
    calendar = {"timeZone": "America/Toronto", "weekdays": [0, 1, 2, 3, 4], "opening": 9 * 60,
                "closing": 17 * 60, "exceptions": []}
    s = domain.initial_from_config(named("America/Toronto", calendar=calendar), REAL)
    assert business_calendar.window(s, date(2026, 10, 21)) == (DAY_START + 13 * HOUR, DAY_START + 21 * HOUR)
    assert domain.execute(s, {"type": "time_zone", "tzOffset": 0}, REAL) == {}
    assert business_calendar.zone_name(s) == "UTC"
    assert business_calendar.window(s, date(2026, 10, 21)) == (DAY_START + 9 * HOUR, DAY_START + 17 * HOUR)


def test_utc_offset_change_cannot_strand_appointments(registry):
    with visitor(registry) as client:
        create(client, {"config": local(0)})
        at = DAY_START + 16 * HOUR  # 16:00-16:15 local
        assert send(client, {"type": "book", "serviceId": "consult", "laneId": "room-1", "at": at}).status_code == 200
        before = client.get("/api/state").json()
        r = send(client, {"type": "time_zone", "tzOffset": 600})  # would be 02:00 local
        assert r.status_code == 409 and "appointments" in r.json()["error"].lower()
        after = client.get("/api/state").json()
        assert (after["tzOffset"], after["version"]) == (0, before["version"])
        assert send(client, {"type": "time_zone", "tzOffset": 60}).status_code == 409  # 17:00-17:15 local
        assert send(client, {"type": "time_zone", "tzOffset": -60}).status_code == 200  # 15:00 local, still fits


@pytest.mark.parametrize("offset", [7, 900, -780, "60", None])
def test_invalid_utc_offset_changes_rejected(registry, offset):
    with visitor(registry) as client:
        create(client, {"config": local(0)})
        assert send(client, {"type": "time_zone", "tzOffset": offset}).status_code == 422
        assert client.get("/api/state").json()["tzOffset"] == 0


def named(zone, **changes):
    return {**CONFIG, "open": 9, "close": 17, "timeZone": zone, **changes}


def test_named_time_zones_follow_daylight_saving_time():
    from datetime import date

    from backend import business_calendar
    s = domain.initial_from_config(named("America/New_York"), REAL)
    assert "tzOffset" not in s and business_calendar.zone_name(s) == "America/New_York"
    # 09:00-17:00 New York is 13:00-21:00 UTC in October (EDT) and 14:00-22:00 UTC in November (EST).
    assert business_calendar.window(s, date(2026, 10, 21)) == (DAY_START + 13 * HOUR, DAY_START + 21 * HOUR)
    november = DAY_START + 12 * 24 * HOUR  # Mon 2 Nov 2026 00:00 UTC
    assert business_calendar.window(s, date(2026, 11, 2)) == (november + 14 * HOUR, november + 22 * HOUR)
    # The days the clocks change are 25 and 23 hours long, midnight to midnight.
    start, end = business_calendar.date_interval(s, "2026-11-01")
    assert (start, end - start) == (november - 24 * HOUR + 4 * HOUR, 25 * HOUR)
    start, end = business_calendar.date_interval(s, "2026-03-08")
    assert end - start == 23 * HOUR
    # Closed on Friday evening before the change, the next opening is Monday 09:00 EST.
    s["clockAt"], s["clockBase"] = DAY_START + 9 * 24 * HOUR + 22 * HOUR, REAL  # Fri 30 Oct 18:00 EDT
    s["expiresAt"] = REAL + 30 * 24 * HOUR  # past the next opening, unlike a 48-hour demo
    assert domain.workspace_availability(s, REAL) == {"state": "closed", "nextOpeningAt": november + 14 * HOUR}


def test_sandbox_keeps_its_named_time_zone(registry):
    with visitor(registry) as client:
        assert create(client, {"config": named("America/Toronto")}).status_code == 200
        s = client.get("/api/state").json()
        assert (s["timeZone"], s["tzOffset"]) == ("America/Toronto", 0)
        assert client.get("/api/sandbox").json()["timeZone"] == "America/Toronto"
        assert client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["timeZone"] == "America/Toronto"
        assert client.post("/api/reset", headers=HEADERS, json={"seed": False}).status_code == 200
        s = client.get("/api/state").json()
        # 05:30 in Toronto at REAL: the day starts at 09:00 local + 90 minutes.
        assert s["timeZone"] == "America/Toronto" and s["now"] == DAY_START + 14 * HOUR + 30 * domain.MINUTE
    with visitor(registry) as client:
        assert create(client, {"template": "sample", "seed": True, "timeZone": "Asia/Kolkata"}).status_code == 200
        s = client.get("/api/state").json()
        assert s["timeZone"] == "Asia/Kolkata" and "tzOffset" not in domain.initial(real=REAL, time_zone="Asia/Kolkata")
        assert s["now"] == DAY_START + 4 * HOUR  # 09:30 India time
        assert client.post("/api/reset", headers=HEADERS, json={"seed": True}).status_code == 200
        assert client.get("/api/state").json()["timeZone"] == "Asia/Kolkata"


@pytest.mark.parametrize("body", [
    {"config": named("Mars/Olympus_Mons")}, {"config": named("")}, {"config": named("america/toronto")},
    {"config": named("America/Toronto", tzOffset=-240)}, {"config": named(-240)},
    {"template": "sample", "timeZone": "Not/AZone"}, {"template": "sample", "timeZone": "UTC", "tzOffset": 60},
    {"config": named("UTC"), "timeZone": "UTC"},
])
def test_unknown_or_conflicting_time_zones_rejected(registry, body):
    with visitor(registry) as client:
        assert create(client, body).status_code == 422
        assert registry.count_active() == 0


def test_admin_switches_between_named_zones_and_offsets(registry):
    with visitor(registry) as client:
        create(client, {"config": local(-240)})  # an older org with a fixed offset
        assert send(client, {"type": "time_zone", "timeZone": "America/Toronto"}).status_code == 200
        s = client.get("/api/state").json()
        assert (s["timeZone"], s["tzOffset"], s["open"], s["close"]) == ("America/Toronto", 0, 9, 17)
        assert send(client, {"type": "time_zone", "tzOffset": 60}).status_code == 200
        s = client.get("/api/state").json()
        assert (s["timeZone"], s["tzOffset"]) == (None, 60)
        for bad in ({"timeZone": "Nowhere/Town"}, {"timeZone": "UTC", "tzOffset": 0}, {}):
            assert send(client, {"type": "time_zone", **bad}).status_code == 422
        assert client.get("/api/state").json()["tzOffset"] == 60
        s = domain.initial_from_config(local(0), REAL)
        with pytest.raises(domain.RuleError):
            domain.execute(s, {"type": "time_zone", "timeZone": "Nowhere/Town"}, REAL)


def test_named_zone_change_cannot_strand_appointments(registry):
    with visitor(registry) as client:
        create(client, {"config": named("UTC")})
        at = DAY_START + 16 * HOUR  # 16:00-16:15 UTC
        assert send(client, {"type": "book", "serviceId": "consult", "laneId": "room-1", "at": at}).status_code == 200
        r = send(client, {"type": "time_zone", "timeZone": "Europe/London"})  # 17:00 BST
        assert r.status_code == 409 and "appointments" in r.json()["error"].lower()
        assert client.get("/api/state").json()["timeZone"] == "UTC"
        assert send(client, {"type": "time_zone", "timeZone": "America/Sao_Paulo"}).status_code == 200  # 13:00


def test_custom_org_chooses_its_opening_days(registry, clock):
    # Open Monday to Saturday: created on Saturday during hours, it runs on real time.
    clock["real"] = SATURDAY
    calendar = {"timeZone": "UTC", "weekdays": [0, 1, 2, 3, 4, 5], "opening": 9 * 60, "closing": 17 * 60,
                "exceptions": []}
    with visitor(registry) as client:
        assert create(client, {"config": named("UTC", calendar=calendar)}).status_code == 200
        s = client.get("/api/state").json()
        assert s["now"] == SATURDAY and s["availability"]["state"] == "open"
        assert s["calendar"]["weekdays"] == [0, 1, 2, 3, 4, 5]
        days = {d["date"]: d["closed"] for d in client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["days"]}
        assert (days["2026-10-24"], days["2026-10-25"]) == (False, True)  # Saturday open, Sunday closed
    with visitor(registry) as client:  # open every day
        every = {**calendar, "weekdays": list(range(7))}
        assert create(client, {"config": named("UTC", calendar=every)}).status_code == 200
        days = client.get("/api/calendar", params={"year": 2026, "month": 10}).json()["days"]
        assert not any(d["closed"] for d in days)


def test_utc_offset_change_unavailable_outside_sandboxes(tmp_path, clock):
    single = storage.SQLiteStore(tmp_path / "single.sqlite")
    try:
        with TestClient(create_app(single)) as client:
            assert send(client, {"type": "time_zone", "tzOffset": 60}).status_code == 403
            assert "tzOffset" not in client.get("/api/state").json()
    finally:
        single.close()
