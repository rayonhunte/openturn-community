"""A lasting business keeps issuing tickets: old ones are set aside, then deleted."""
import time

import pytest

pytest.importorskip("psycopg")
from sqlalchemy import text
from test_guests import access as access
from test_guests import command as guest_command
from test_retention import workers as workers
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend import contacts, domain
from backend.pg_config import ticket_retention_days

HERE = "tenant_id=:tenant_id AND workspace_id=:workspace_id"


def sql(store, statement, **values):
    with store.engine.begin() as c:
        result = c.execute(text(statement), {**store.scope, **values})
        return result.all() if result.returns_rows else None


def lasting(store):
    sql(store, f"UPDATE openturn.workspaces SET clock_policy='real',expires_at=NULL WHERE {HERE}")
    return store


def old(days, n):
    return f"OT-{days * 1_000_000 + n}"


def is_old(number):
    return int(number.removeprefix("OT-")) > 1_000_000


def finished(store, amount, days):
    """Tickets that finished this many days ago, with the event each one leaves behind."""
    sql(store, f"""WITH made AS (INSERT INTO openturn.tickets
        (tenant_id,workspace_id,ticket_id,number,service_id,kind,status,duration_minutes,version,source,
         created_at,completed_at,finished_at,creation_order)
        SELECT :tenant_id,:workspace_id,gen_random_uuid(),'OT-'||(:days*1000000+n),'check','walkin','completed',15,1,'desk',
          now()-make_interval(days=>:days),now()-make_interval(days=>:days),now()-make_interval(days=>:days),
          (SELECT max(creation_order) FROM openturn.tickets WHERE {HERE})+n
        FROM generate_series(1,:amount) n RETURNING ticket_id,number,creation_order)
        INSERT INTO openturn.events (tenant_id,workspace_id,event_id,event_order,at,ticket_id,ticket_number,type,message,delivery)
        SELECT :tenant_id,:workspace_id,gen_random_uuid(),
          (SELECT coalesce(max(event_order),0) FROM openturn.events WHERE {HERE})+row_number() OVER (),
          now()-make_interval(days=>:days),ticket_id,number,'completed','done','simulated' FROM made""",
        amount=amount, days=days)


def numbers(store):
    return {row.number for row in sql(store, f"SELECT number FROM openturn.tickets WHERE {HERE}")}


def join(store, key=None):
    s = store.get()
    return store.command({"type": "join", "serviceId": "check"}, key or domain.uid(), s["version"], s["session"])


def test_a_business_passes_500_tickets_and_work_stays_small(tenants):
    a = lasting(tenants[0])
    before = a.get()
    finished(a, 3000, 10)
    state = a.get()
    assert [t["id"] for t in state["tickets"]] == [t["id"] for t in before["tickets"]]
    assert len(state["events"]) == len(before["events"])
    started = time.monotonic()
    first, second = join(a), join(a)
    assert time.monotonic() - started < 5
    after = a.get()
    assert [t["id"] for t in after["tickets"]][-2:] == [first["ticketId"], second["ticketId"]]
    assert after["sequence"] == before["sequence"] + 2 and len(numbers(a)) == 3000 + len(before["tickets"]) + 2
    orders = [row[0] for row in sql(a, f"SELECT creation_order FROM openturn.tickets WHERE {HERE} ORDER BY 1")]
    assert len(set(orders)) == len(orders)
    newest = sql(a, f"SELECT ticket_id::text FROM openturn.tickets WHERE {HERE} ORDER BY creation_order DESC LIMIT 1")
    assert newest[0][0] == second["ticketId"]


def test_a_guest_can_still_join_after_500_tickets(access):
    a, _, _, _, _, entries, browser = access
    finished(lasting(a), 600, 10)
    assert guest_command(browser(), entries[0], {"type": "join", "serviceId": "check"}).status_code == 200


def test_a_demo_still_holds_500_in_total(tenants):
    a = tenants[0]
    finished(a, 500, 1)
    with pytest.raises(domain.RuleError, match="Reset the demo"):
        join(a)


def test_only_open_tickets_count_towards_the_limit():
    ticket = {"status": "waiting"}
    state = {"expiresAt": None, "tickets": [dict(ticket) for _ in range(500)],
             "services": [{"id": "a", "name": "Visit", "duration": 15, "enabled": True}]}
    with pytest.raises(domain.RuleError, match="500 open tickets") as refused:
        domain.create_ticket(state, "a", "walkin", "staff")
    assert "demo" not in str(refused.value)
    state["tickets"][0]["status"] = "completed"
    state.update(sequence=0, events=[], clockAt=0, clockBase=0)
    assert domain.create_ticket(state, "a", "walkin", "staff", real=0)["number"] == "OT-1"


def test_finishing_is_timed_once_and_a_finished_ticket_leaves_after_two_days(tenants):
    a = lasting(tenants[0])
    ticket = join(a)["ticketId"]
    s = a.get()
    version = next(t for t in s["tickets"] if t["id"] == ticket)["version"]
    a.command({"type": "cancel", "ticketId": ticket, "ticketVersion": version}, "stop", s["version"], s["session"])
    when = f"SELECT finished_at FROM openturn.tickets WHERE {HERE} AND ticket_id=:ticket"
    stamped = sql(a, when, ticket=ticket)[0][0]
    assert stamped is not None and ticket in [t["id"] for t in a.get()["tickets"]]
    join(a)
    assert sql(a, when, ticket=ticket)[0][0] == stamped
    sql(a, f"UPDATE openturn.tickets SET finished_at=now()-interval '49 hours' WHERE {HERE} AND ticket_id=:ticket", ticket=ticket)
    assert ticket not in [t["id"] for t in a.get()["tickets"]]
    join(a)  # Writing the rest back must not disturb what was not loaded.
    assert len(sql(a, when, ticket=ticket)) == 1


def test_the_job_deletes_only_old_finished_tickets_of_a_lasting_business(tenants, workers, monkeypatch):
    a, b, *_ = tenants
    open_tickets = {t["number"] for t in lasting(a).get()["tickets"] if t["status"] in domain.ACTIVE | domain.PENDING}
    assert open_tickets
    sql(a, f"UPDATE openturn.tickets SET created_at=now()-interval '400 days' WHERE {HERE} AND finished_at IS NULL")
    for store in (a, b):
        finished(store, 1200, 91)
        finished(store, 3, 89)
    result = workers[0].run()
    assert result["complete"] and result["failures"] == 0
    left = numbers(a)
    assert open_tickets <= left and set(filter(is_old, left)) == {old(89, n) for n in (1, 2, 3)}
    assert {row[0] for row in sql(a, f"SELECT ticket_number FROM openturn.events WHERE {HERE}")} <= left
    assert len(numbers(b)) > 1200  # A workspace with an end date waits for that date.
    assert join(a)["ticketId"]
    monkeypatch.setenv("OPENTURN_TICKET_RETENTION_DAYS", "30")
    workers[0].run()
    assert not list(filter(is_old, numbers(a))) and open_tickets <= numbers(a)


def test_addresses_go_two_days_after_the_visit_and_count_it_once(tenants, workers):
    a = lasting(tenants[0])
    finished(a, 1, 3)
    finished(a, 1, 1)
    for number in (old(3, 1), old(1, 1), next(t["number"] for t in a.get()["tickets"] if t["status"] == "waiting")):
        sql(a, f"""INSERT INTO openturn.ticket_contacts
            (tenant_id,workspace_id,ticket_id,channel,destination,consent_at,notice_version,fingerprint)
            SELECT tenant_id,workspace_id,ticket_id,'email','riley@example.test',now(),'test',:print
            FROM openturn.tickets WHERE {HERE} AND number=:number""", number=number, print="f"*64)
    for _ in range(2):
        assert workers[0].run()["complete"]
        held = {row[0] for row in sql(a, f"""SELECT number FROM openturn.ticket_contacts JOIN openturn.tickets
            USING (tenant_id,workspace_id,ticket_id) WHERE {HERE}""")}
        assert old(3, 1) not in held and old(1, 1) in held and len(held) == 2
        assert sql(a, f"SELECT visits FROM openturn.customer_fingerprints WHERE {HERE}") == [(1,)]
    assert old(3, 1) in numbers(a)
    sql(a, f"DELETE FROM openturn.customer_fingerprints WHERE {HERE}")
    assert "two days" in contacts.notice(None, persistent=True)["notice"]


def test_old_retry_records_neither_count_nor_stay(tenants, workers):
    a = lasting(tenants[0])
    session = a.get()["session"]
    sql(a, """INSERT INTO openturn.command_receipts
        (tenant_id,workspace_id,generation_token,idempotency_key,fingerprint,result,recorded_at,pool)
        SELECT :tenant_id,:workspace_id,:session,'old-'||n,'{}','{}'::jsonb,now()-interval '3 days','general'
        FROM generate_series(1,5000) n""", session=session)
    fresh = join(a, "fresh")
    assert workers[0].run()["complete"]
    keys = {row[0] for row in sql(a, f"SELECT idempotency_key FROM openturn.command_receipts WHERE {HERE}")}
    assert "fresh" in keys and not [k for k in keys if k.startswith("old-")]
    assert join(a, "fresh") == fresh  # A recent retry still gives the first answer.


def test_one_busy_business_does_not_hold_up_another(tenants, workers):
    a, b, *_ = (lasting(store) for store in tenants[:2])
    for store in (a, b):
        finished(store, 2, 100)
    with a.atomic():
        assert workers[0].run()["complete"]
        assert not list(filter(is_old, numbers(b))) and list(filter(is_old, numbers(a)))
    workers[0].run()
    assert not list(filter(is_old, numbers(a)))


@pytest.mark.parametrize("value", ["0", "1", "3651", "-5", "ninety", "9.5", "²"])
def test_an_unusable_retention_setting_is_refused(monkeypatch, value):
    monkeypatch.setenv("OPENTURN_TICKET_RETENTION_DAYS", value)
    with pytest.raises(ValueError, match="2 to 3650"):
        ticket_retention_days()


def test_customers_are_told_how_to_reach_the_business(monkeypatch):
    from backend.app import retention_text
    from backend.pg_config import privacy_contact
    assert "Ask its staff about that" in retention_text() and "contact:" not in retention_text()
    monkeypatch.setenv("OPENTURN_PRIVACY_CONTACT", "  privacy@example.test or {the desk}  ")
    assert "kept. To ask about that, about your ticket, or about copies the business keeps, contact: privacy@example.test or {the desk}\n" in retention_text()
    for bad in ("a\nb", "x"*201, "tab\there"):
        monkeypatch.setenv("OPENTURN_PRIVACY_CONTACT", bad)
        with pytest.raises(ValueError, match="one line"):
            privacy_contact()


def test_customers_are_told_the_real_number_of_days(restricted, monkeypatch):
    assert "after 90 days" in restricted[2].get("/retention-policy").text
    monkeypatch.setenv("OPENTURN_TICKET_RETENTION_DAYS", "")
    assert ticket_retention_days() == 90


def run(store, **command):
    s = store.get()
    return store.command(command, domain.uid(), s["version"], s["session"])


def test_a_service_or_bay_stays_while_stored_tickets_name_it(tenants):
    """The desk no longer shows a ticket finished days ago, but its record still names its service and bay."""
    a = lasting(tenants[0])
    service, bay = run(a, type="service_upsert", name="Brake check", duration=20)["serviceId"], \
        run(a, type="lane_upsert", name="Bay 3")["laneId"]
    finished(a, 1, 9)
    sql(a, f"UPDATE openturn.tickets SET service_id=:service,lane_id=:bay WHERE {HERE} AND number=:number",
        service=service, bay=bay, number=old(9, 1))
    assert old(9, 1) not in [t["number"] for t in a.get()["tickets"]]
    for command, advice in (({"type": "service_remove", "serviceId": service}, "Turn it off instead"),
                            ({"type": "lane_remove", "laneId": bay}, "Pause it instead")):
        before = a.get()
        with pytest.raises(domain.RuleError) as refused:
            run(a, **command)
        assert refused.value.status == 409 and advice in str(refused.value) and a.get() == before
    assert old(9, 1) in numbers(a)
    # Once the cleanup job has deleted the ticket, nothing holds them.
    sql(a, f"DELETE FROM openturn.events WHERE {HERE} AND ticket_number=:number", number=old(9, 1))
    sql(a, f"DELETE FROM openturn.tickets WHERE {HERE} AND number=:number", number=old(9, 1))
    run(a, type="service_remove", serviceId=service)
    run(a, type="lane_remove", laneId=bay)
    state = a.get()
    assert service not in [x["id"] for x in state["services"]] and bay not in [x["id"] for x in state["lanes"]]
    assert join(a)["ticketId"]


@pytest.mark.parametrize("expires,owner", [(None, "You can"), (1, "A demo org can")])
def test_the_limits_on_services_and_bays_do_not_call_a_business_a_demo(expires, owner):
    state = domain.initial(seed=False)
    state["expiresAt"] = expires if expires is None else state["expiresAt"]
    for command, rows, word in (({"type": "service_upsert", "name": "More", "duration": 10}, "services", "services"),
                                ({"type": "lane_upsert", "name": "More"}, "lanes", "bays")):
        while len(state[rows]) < {"services": domain.SANDBOX_MAX_SERVICES, "lanes": domain.SANDBOX_MAX_LANES}[rows]:
            domain.execute(state, {**command, "name": f"More {len(state[rows])}"})
        with pytest.raises(domain.RuleError) as refused:
            domain.execute(state, command)
        assert str(refused.value).startswith(owner+" have up to") and str(refused.value).endswith(word+".")
        assert ("demo" in str(refused.value).lower()) == (expires is not None)


def stored_limits(store):
    return tuple(sql(store, f"SELECT max_services,max_resources FROM openturn.workspaces WHERE {HERE}")[0])


def test_a_business_sets_its_own_limits_within_the_ceiling(tenants):
    a, b = lasting(tenants[0]), lasting(tenants[1])
    assert "limits" not in a.get() and stored_limits(a) == (None, None)
    run(a, type="limits", services=12, bays=7)
    assert a.get()["limits"] == {"services": 12, "bays": 7} and stored_limits(a) == (12, 7)
    assert "limits" not in b.get() and stored_limits(b) == (None, None)
    while len(a.get()["lanes"]) < 7:
        run(a, type="lane_upsert", name=f"Bay {len(a.get()['lanes'])+1}")
    for refused, status, words in (({"services": 12, "bays": 6}, 409, "You already have 7 bays"),
                                   ({"services": 2, "bays": 7}, 409, "You already have 3 services"),
                                   ({"services": 51, "bays": 7}, 400, "from 1 to 50"),
                                   ({"services": 12, "bays": 31}, 400, "from 1 to 30"),
                                   ({"services": 0, "bays": 7}, 400, "from 1 to 50")):
        with pytest.raises(domain.RuleError) as error:
            run(a, type="limits", **refused)
        assert error.value.status == status and words in str(error.value)
    assert stored_limits(a) == (12, 7)
    with pytest.raises(domain.RuleError) as error:
        run(a, type="lane_upsert", name="One too many")
    assert str(error.value) == "You can have up to 7 bays."
    # The database holds the ceiling too.
    for column, value in (("max_services", 51), ("max_resources", 31), ("max_services", 0)):
        with pytest.raises(Exception, match="check constraint"):
            sql(a, f"UPDATE openturn.workspaces SET {column}=:value WHERE {HERE}", value=value)


def test_a_demo_keeps_its_fixed_limits(tenants):
    a = tenants[0]
    assert a.get()["expiresAt"] is not None
    with pytest.raises(domain.RuleError) as error:
        run(a, type="limits", services=12, bays=7)
    assert error.value.status == 403 and "demo" in str(error.value).lower() and stored_limits(a) == (None, None)
    state = domain.initial(seed=False)
    with pytest.raises(domain.RuleError):
        domain.execute(state, {"type": "limits", "services": 12, "bays": 7})
    assert "limits" not in state and domain.limits(state) == {"services": 8, "bays": 6}


def test_an_operator_reset_keeps_the_limits_a_business_chose(tenants):
    a = lasting(tenants[0])
    run(a, type="limits", services=12, bays=7)
    while len(a.get()["services"]) < 10:
        run(a, type="service_upsert", name=f"Service {len(a.get()['services'])+1}", duration=10)
    a.reset(seed=False)
    state = a.get()
    assert state["limits"] == {"services": 12, "bays": 7} and stored_limits(a) == (12, 7) and len(state["services"]) == 10
    run(a, type="service_upsert", name="One more", duration=10)
