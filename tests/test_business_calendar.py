"""Weekly/date rules are enforced by booking and dispatch, not just calendar styling."""
from copy import deepcopy
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import headers
from test_guests import access as access
from test_guests import restricted as restricted
from test_guests import staff_a
from test_guests import tenants as tenants
from test_hosted import CONFIG
from test_hosted import empty_store as empty_store

from backend import domain as d
from backend.auth import digest
from backend.business_calendar import day_rule, holiday, month_view
from backend.commands import BusinessCalendar
from backend.guests import Guests


def stamp(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp() * 1000)


def state(value='2026-12-04T09:00:00'):
    real = stamp(value)
    result = d.initial(real, seed=False)
    result.update(clockAt=real, clockBase=real)
    return result, real


def settings(exceptions=None):
    return {'timeZone': 'UTC', 'weekdays': [0, 1, 2, 3, 4], 'opening': 480, 'closing': 1080,
            'exceptions': exceptions or []}


def test_weekends_closed_by_default_in_domain_slots_and_forecast():
    s, real = state()
    saturday = stamp('2026-12-05T10:00:00')
    assert not d.hours(s, saturday, saturday + 15*d.MINUTE)
    assert d.slots(s, 'check', real, day='2026-12-05') == []
    assert d.next_open(s, saturday, 15) == stamp('2026-12-07T08:00:00')


def test_admin_date_override_opens_only_one_weekend_day():
    s, real = state()
    value = settings([{'date': '2026-12-05', 'closed': False, 'opening': 600, 'closing': 720, 'reason': 'Special opening'}])
    d.execute(s, {'type': 'calendar', 'calendar': value}, real)
    offers = d.slots(s, 'check', real, day='2026-12-05')
    assert offers and all(stamp('2026-12-05T10:00:00') <= offer['at'] < stamp('2026-12-05T12:00:00') for offer in offers)
    result = d.execute(s, {'type': 'book', 'serviceId': 'check', **offers[0]}, real)
    assert result['ticketId'] == s['tickets'][0]['id']
    assert not d.hours(s, stamp('2026-12-06T10:00:00'), stamp('2026-12-06T10:15:00'))


def test_early_close_is_enforced_against_an_old_booking_request():
    s, real = state('2026-12-02T09:00:00')
    late = stamp('2026-12-02T16:00:00')
    assert d.hours(s, late, late+10*d.MINUTE)
    value = settings([{'date': '2026-12-02', 'closed': False, 'opening': 480, 'closing': 720, 'reason': 'Closing early'}])
    d.execute(s, {'type': 'calendar', 'calendar': value}, real)
    with pytest.raises(d.RuleError, match='no longer available'):
        d.execute(s, {'type': 'book', 'serviceId': 'check', 'laneId': 'bay-1', 'at': late}, real)
    assert all(offer['at']+10*d.MINUTE <= stamp('2026-12-02T12:00:00') for offer in d.slots(s, 'check', real, day='2026-12-02'))
    assert d.hours(s, stamp('2026-12-03T16:00:00'), stamp('2026-12-03T16:10:00'))


def test_closing_day_cannot_silently_strand_an_existing_appointment():
    s, real = state('2026-12-02T09:00:00')
    d.execute(s, {'type': 'book', 'serviceId': 'check', **d.slots(s, 'check', real)[0]}, real)
    before = deepcopy(s)
    with pytest.raises(d.RuleError, match='Existing appointments'):
        d.execute(s, {'type': 'calendar', 'calendar': settings([{'date': '2026-12-02', 'closed': True}])}, real)
    assert s == before


def test_guyana_business_day_and_whole_day_closure_cross_utc_midnight():
    s, real = state('2026-12-02T03:00:00')  # Still 1 December in Guyana.
    value = settings([{'date': '2026-12-02', 'closed': True}])
    value.update(timeZone='America/Guyana', opening=0, closing=1440)
    s['calendar'] = BusinessCalendar.model_validate(value).model_dump()
    assert d.hours(s, real, real+10*d.MINUTE)
    assert not d.hours(s, stamp('2026-12-02T04:00:00'), stamp('2026-12-02T04:10:00'))
    assert d.slots(s, 'check', real, day='2026-12-02') == []


def test_sourced_holidays_flag_tentative_dates_without_automatically_closing():
    s, real = state()
    assert holiday(date(2027, 1, 1)) == {'name': "New Year's Day", 'tentative': False}
    assert holiday(date(2027, 5, 16)) == {'name': 'Eid-ul-Adha', 'tentative': True}
    assert holiday(date(2027, 8, 15))['tentative']
    assert not day_rule(s, date(2027, 1, 1))['closed']
    december = month_view(s, 2026, 12, real)
    assert len(december['days']) == 31
    assert next(day for day in december['days'] if day['date']=='2026-12-05')['closed']
    assert month_view(s, 2028, 2, real)['holidaysComplete'] is False


@pytest.mark.parametrize('update', [{'weekdays': [0, 0]}, {'opening': 720, 'closing': 600},
                                  {'timeZone': 'Invalid/Zone'}, {'exceptions': [{'date': '2027-02-30', 'closed': True}]},
                                  {'exceptions': [{'date': '2026-12-03', 'closed': False}]}])
def test_calendar_configuration_rejects_ambiguous_or_invalid_rules(update):
    with pytest.raises(ValidationError):
        BusinessCalendar.model_validate({**settings(), **update})


def test_calendar_persists_and_public_months_remain_scoped(access):
    a, b, _auth, _provider, _staff, entries, browser = access
    current = a.get()
    value = settings([{'date': '2027-01-02', 'closed': False, 'opening': 600, 'closing': 720, 'reason': 'Special opening'}])
    a.command({'type': 'calendar', 'calendar': value}, d.uid(), current['version'], current['session'])
    assert a.get()['calendar'] == BusinessCalendar.model_validate(value).model_dump()
    assert 'calendar' not in b.get()
    guest = browser()
    response = guest.get('/public/'+entries[0]+'/calendar?year=2027&month=1')
    assert response.status_code == 200, response.json()
    month = response.json()
    response = guest.get('/public/'+entries[1]+'/calendar?year=2027&month=1')
    assert response.status_code == 200, response.json()
    other = response.json()
    assert next(day for day in month['days'] if day['date']=='2027-01-02')['closed'] is False
    assert next(day for day in other['days'] if day['date']=='2027-01-02')['closed'] is True
    assert next(day for day in month['days'] if day['date']=='2027-01-01')['holiday']['name'] == "New Year's Day"
    assert guest.get('/public/'+entries[0]+'/calendar?year=2027&month=13').status_code == 422
    assert guest.get('/public/'+entries[0]+'/slots?service=check&day=2027-02-30').status_code == 400


def test_staff_cannot_change_business_calendar(access):
    a, _, auth, _, _, _, _ = access
    client = staff_a(access)
    state = a.get()
    response = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': d.uid()},
                           json={'version': state['version'], 'session': state['session'],
                                 'command': {'type': 'calendar', 'calendar': settings()}})
    assert response.status_code == 403
    assert a.get() == state


def test_guest_database_context_cannot_change_calendar_column(access):
    a, _, auth, _, _, entries, browser = access
    client = browser()
    client.get('/guest/'+entries[0]+'/tickets')
    with a.engine.begin() as connection:
        guest = connection.execute(text('SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:digest'),
                                   {'digest': digest(client.cookies.get('openturn-dev-guest'))}).scalar_one()
    with pytest.raises(DBAPIError):
        with auth.store.engine.begin() as connection, auth.store.authorized(connection, None, scope=a.scope, guest_id=guest):
            connection.execute(text("UPDATE openturn.workspaces SET business_calendar='{}'::jsonb"))
    assert 'calendar' not in a.get()


def test_demo_previews_thirty_day_bookings_but_still_expires_after_48_hours():
    s, real = state('2026-12-02T09:00:00')
    s['calendar'] = BusinessCalendar.model_validate(settings()).model_dump()
    assert s['expiresAt'] == real + 2*d.DAY
    offers = d.slots(s, 'check', real, day='2026-12-23')
    assert offers
    d.execute(s, {'type': 'book', 'serviceId': 'check', **offers[0]}, real)
    with pytest.raises(d.RuleError, match='expired'):
        d.execute(s, {'type': 'join', 'serviceId': 'check'}, real+2*d.DAY)
    assert d.slots(s, 'check', real, day='2027-01-04') == []
    with pytest.raises(d.RuleError, match='no longer available'):
        d.execute(s, {'type': 'book', 'serviceId': 'check', 'laneId': 'bay-1', 'at': stamp('2027-01-04T10:00:00')}, real)


def test_operator_initializes_and_resets_a_persistent_thirty_day_booking_workspace(empty_store):
    config = {**deepcopy(CONFIG), 'calendar': {**settings(), 'timeZone': 'America/Guyana'}}
    created = empty_store.initialize(config)
    assert created['calendar']['bookingDays'] == 30
    assert created['expiresAt'] is None
    reset = empty_store.reset(seed=False)
    assert reset['calendar'] == created['calendar']
    assert reset['expiresAt'] is None


def test_future_appointment_recovery_survives_old_browser_session_removal(access):
    from test_guests import command, guest_headers, own
    a, _, auth, _, _, entries, browser = access
    current = a.get()
    a.command({'type': 'calendar', 'calendar': settings()}, d.uid(), current['version'], current['session'])
    with a.engine.begin() as connection:
        connection.execute(text("UPDATE openturn.workspaces SET clock_policy='real',expires_at=NULL "
                                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"), a.scope)
    snapshot = a.snapshot()
    for amount in range(20, 25):
        day = datetime.fromtimestamp((d.clock(snapshot.state, snapshot.real)+amount*d.DAY)/1000, UTC).date()
        if day.weekday()<5:
            break
    guest = browser()
    response = guest.get('/public/'+entries[0]+'/slots?service=check&day='+day.isoformat())
    assert response.status_code == 200
    response = command(guest, entries[0], {'type': 'book', 'offer': response.json()['slots'][0]['offer']})
    assert response.status_code == 200
    ticket = response.json()['ticketId']
    response = guest.post('/guest/'+entries[0]+'/tickets/'+ticket+'/recovery', headers=guest_headers(guest), json={})
    assert response.status_code == 200
    recovery = response.json()
    assert a.get()['expiresAt'] is None
    assert snapshot.real + 20*d.DAY < recovery['expiresAt'] <= snapshot.real+32*d.DAY
    notice = own(guest, entries[0])['contact']
    assert notice['noticeVersion'].startswith('draft-4-hosted') and 'demo' not in notice['notice'].lower()
    with a.engine.begin() as connection:
        connection.execute(text('DELETE FROM openturn_auth.guest_sessions WHERE digest=:digest'),
                           {'digest': digest(guest.cookies.get(Guests(auth).cookie))})
    replacement = browser()
    response = replacement.post('/guest/claim', headers=guest_headers(replacement), json={'secret': recovery['secret']})
    assert response.status_code == 200
    assert [row['id'] for row in own(replacement, entries[0])['tickets']] == [ticket]
    from backend.contacts import overview
    from backend.maintenance import DUE
    assert overview(a)['tickets'] == []  # No optional address was collected.
    with a.engine.begin() as connection:
        assert not connection.execute(text(f'SELECT count(*) FROM openturn.workspaces WHERE {DUE} '
                                           'AND tenant_id=:tenant_id AND workspace_id=:workspace_id'), a.scope).scalar_one()
    original_clock = a.clock_source
    try:
        a.clock_source = lambda: snapshot.real + 90*d.DAY
        later = a.snapshot().state
        assert later['expiresAt'] is None and not later['expired']
        assert ticket in [row['id'] for row in later['tickets']]
    finally:
        a.clock_source = original_clock
