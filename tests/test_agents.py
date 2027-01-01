"""An administrator gives an agent a key; the key reads one business through /mcp, and changes its settings only if
it was made to."""
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_auth import headers
from test_local_identity import ORIGIN, PASSWORD, world  # noqa: F401
from test_team import office  # noqa: F401

from backend import about, accounts, agents, mcp
from backend.agent_tools import TOOLS
from backend.domain import DAY, MINUTE, uid
from backend.local_identity import digest
from backend.retention import AuthCleanup

META = {mcp.META+'protocolVersion': mcp.CURRENT, mcp.META+'clientCapabilities': {}}
NOTHING = 'openturn_key_'+'x'*43


def ask(client, secret, method, params=None, *, sent=None, **message):
    """One request in the current revision, with the headers that repeat it."""
    params = {**(params or {}), '_meta': META}
    named = {'Mcp-Name': params['name']} if method == 'tools/call' else {}
    return client.post('/mcp', headers={'Authorization': f'Bearer {secret}', 'MCP-Protocol-Version': mcp.CURRENT,
                                        'Mcp-Method': method, **named, **(sent or {})},
                       json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params, **message})


READS = [name for name, found in TOOLS.items() if found.permission == 'read']
CHANGES = [name for name, found in TOOLS.items() if found.permission == 'manage']
STAFF = [name for name, found in TOOLS.items() if found.permission == 'staff']


def tool(client, secret, name, /, **sent):
    r = ask(client, secret, 'tools/call', {'name': name, **({'arguments': sent} if sent else {})})
    assert r.status_code == 200, r.text
    result = r.json()['result']
    assert result['isError'] is False and json.loads(result['content'][0]['text']) == result['structuredContent']
    return result['structuredContent']


def refused(client, secret, name, /, **sent):
    r = ask(client, secret, 'tools/call', {'name': name, 'arguments': sent})
    assert r.status_code == 200 and r.json()['result']['isError'] is True, r.text
    return r.json()['result']['content'][0]['text']


@pytest.fixture
def desk(office):  # noqa: F811
    """An administrator with a working key, and an outside client that holds nothing else."""
    world, admin = office.world, office.admin()  # noqa: F811

    def change(who, action, **body):
        return who.client.post('/api/agents', headers=headers(world.auth, who.client), json={'action': action, **body})

    def make(who=admin, **body):
        r = change(who, 'create', **{'name': 'Front desk helper', **body})
        assert r.status_code == 200, r.text
        return r.json()['secret']

    def shown(who=admin):
        r = who.client.get('/api/agents')
        assert r.status_code == 200, r.text
        return r.json()

    def command(kind, **body):
        store = world.owner
        state = store.get()
        return store.command({'type': kind, **body}, uid(), state['version'], state['session'])
    return SimpleNamespace(world=world, office=office, admin=admin, change=change, make=make, shown=shown,
                           command=command, agent=world.client())


def test_a_key_is_shown_once_kept_as_a_digest_and_listed(desk):
    secret = desk.make(name='  Front desk helper ')
    assert agents.BEARER.fullmatch('Bearer '+secret)
    kept = desk.world.sql('SELECT * FROM openturn_auth.agent_keys')
    assert kept[0]['digest'] == digest(secret) and secret not in str(kept)
    seen = desk.shown()
    assert secret not in json.dumps(seen) and digest(secret) not in json.dumps(seen)
    [key] = seen['keys']
    assert (key['name'], key['permissions'], key['state'], key['mine'], key['lastUsedAt']) == (
        'Front desk helper', ['read'], 'working', True, None)
    assert abs(key['expiresAt']-key['createdAt']-90*DAY) < MINUTE
    assert seen['address'] == ORIGIN+'/mcp'
    tool(desk.agent, secret, 'open_bays')
    assert desk.shown()['keys'][0]['lastUsedAt'] >= key['createdAt']


def test_the_address_answers_nothing_until_a_key_exists(desk):
    assert ask(desk.agent, NOTHING, 'tools/list').status_code == 404
    secret = desk.make()
    refused = ask(desk.agent, NOTHING, 'tools/list')
    assert refused.status_code == 401 and refused.headers['www-authenticate'] == 'Bearer'
    for wrong in ('', 'Basic '+secret, secret, 'Bearer '+secret+'x', 'Bearer '):
        assert desk.agent.post('/mcp', headers={'Authorization': wrong}, json={}).status_code == 401
    assert desk.agent.post('/mcp', json={}).status_code == 401
    # Signed in as an administrator is not enough: only the key counts.
    assert desk.admin.client.post('/mcp', headers={'Origin': ORIGIN}, json={}).status_code == 401
    assert ask(desk.agent, secret, 'tools/list').status_code == 200


def test_a_cancelled_key_stops_at_once_and_the_record_says_who(desk):
    secret, other = desk.make(), desk.office.admin()
    key = desk.shown()['keys'][0]['id']
    assert desk.shown(other)['keys'][0]['mine'] is False
    assert desk.change(other, 'cancel', key=key).status_code == 200
    assert ask(desk.agent, secret, 'tools/list').status_code == 404  # It was the only one.
    assert desk.change(desk.admin, 'cancel', key=key).status_code == 404
    seen = desk.shown()
    assert seen['keys'] == []
    assert [(r['action'], r['key'], r['who']) for r in seen['changes']] == [
        ('key-cancelled', 'Front desk helper', 'other'), ('key-created', 'Front desk helper', 'me')]
    gone, made = seen['changes']
    assert made['before'] is None and made['after']['permissions'] == ['read']
    assert gone['before'] == made['after'] and gone['after'] is None


@pytest.mark.parametrize('action,extra', [('disable', {}), ('role', {'role': 'staff'})])
def test_a_key_stops_with_the_administrator_who_made_it(desk, action, extra):
    office, other = desk.office, desk.office.admin()  # noqa: F811
    secret, kept = desk.make(other), desk.make()
    assert ask(desk.agent, secret, 'tools/list').status_code == 200
    assert office.change(desk.admin, action, member=office.id(other.email), **extra).status_code == 200
    assert ask(desk.agent, secret, 'tools/list').status_code == 401
    assert ask(desk.agent, kept, 'tools/list').status_code == 200
    assert sorted(k['state'] for k in desk.shown()['keys']) == ['stopped', 'working']


def test_a_key_ends_by_itself(desk):
    secret = desk.make()
    desk.make(name='Another')
    desk.world.sql("""UPDATE openturn_auth.agent_keys SET created_at=now()-interval '2 days',
        expires_at=now()-interval '1 second' WHERE digest=:digest""", digest=digest(secret))
    assert ask(desk.agent, secret, 'tools/list').status_code == 401
    assert {k['name']: k['state'] for k in desk.shown()['keys']} == {'Front desk helper': 'ended', 'Another': 'working'}


def test_only_a_verified_administrator_may_look_make_or_cancel(desk):
    world = desk.world  # noqa: F811
    desk.make()
    key = desk.shown()['keys'][0]['id']
    staff, half = world.client(), world.client()
    world.sign_in(staff, world.member())
    assert staff.get('/auth/session').json()['agents'] is False
    world.sign_in(half, world.member('admin'))  # Password only.
    for client in (staff, half):
        assert client.get('/api/agents').status_code == 403
        for body in ({'action': 'create', 'name': 'x'}, {'action': 'cancel', 'key': key}):
            assert client.post('/api/agents', headers=headers(world.auth, client), json=body).status_code == 403
    assert world.client().get('/api/agents').status_code == 401
    r = desk.admin.client.post('/api/agents', headers={'Origin': ORIGIN, 'x-openturn-csrf': 'wrong'},
                               json={'action': 'cancel', 'key': key})
    assert r.status_code == 403 and desk.shown()['keys'][0]['state'] == 'working'
    assert desk.admin.client.get('/auth/session').json()['agents'] is True


def test_what_a_key_may_be(desk):
    now = int(datetime.now(UTC).timestamp()*1000)
    for wrong in ({'name': ' '}, {'name': 'x'*61}, {'name': 'a\nb'}, {'expiresAt': now-DAY}, {'expiresAt': now+370*DAY},
                  {'permission': 'admin'}, {'permission': ['manage']}, {'permissions': ['read', 'staff']}, {'more': 1}):
        assert desk.change(desk.admin, 'create', **{'name': 'Helper', **wrong}).status_code == 422
    desk.make(expiresAt=now+DAY)
    assert desk.shown()['keys'][0]['expiresAt'] == now+DAY
    for _ in range(19):
        desk.make()
    assert desk.change(desk.admin, 'create', name='One more').status_code == 409


def test_the_app_login_cannot_reach_keys_except_through_the_functions(desk):
    world = desk.world  # noqa: F811
    desk.make()
    for statement in ('SELECT * FROM openturn_auth.agent_keys', 'DELETE FROM openturn_auth.agent_changes',
                      "UPDATE openturn_auth.agent_keys SET permissions='{read,staff}'",
                      'SELECT * FROM openturn.job_successes', "SELECT * FROM openturn_auth.agent_admin('x')"):
        with pytest.raises(DBAPIError) as refused, world.store.engine.begin() as c:
            c.execute(text(statement))
        assert refused.value.orig.sqlstate == '42501'
    # Each function proves the session for itself.
    with world.store.engine.begin() as c:
        assert c.execute(text("SELECT openturn_auth.agent_key_create('x',:key,'n',:digest,now()+interval '1 day','{read}')"),
                         {'key': uid(), 'digest': 'a'*64}).scalar_one() == 'denied'
        assert c.execute(text("SELECT openturn_auth.agent_key_cancel('x',:key)"), {'key': uid()}).scalar_one() == 'denied'
        assert c.execute(text("SELECT count(*) FROM openturn_auth.agent_keys_shown('x')")).scalar_one() == 0


def test_ending_every_sign_in_cancels_every_key(desk):
    secret = desk.make()
    accounts.sign_out_all(desk.world.owner)
    assert ask(desk.agent, secret, 'tools/list').status_code == 404
    assert [r['action'] for r in desk.world.sql('SELECT action FROM openturn_auth.agent_changes ORDER BY change_id')] == [
        'key-created', 'key-cancelled']


def test_each_key_has_its_own_limit(desk, window_start):
    secret, other = desk.make(), desk.make(name='Another')
    codes = [ask(desk.agent, secret, 'tools/list').status_code for _ in range(61)]
    assert codes == [200]*60+[429]
    assert int(ask(desk.agent, secret, 'tools/list').headers['retry-after']) >= 1
    assert ask(desk.agent, other, 'tools/list').status_code == 200


# What each tool says.

def test_the_queue_waits_bays_and_todays_totals(desk):
    world, secret = desk.world, desk.make()  # noqa: F811
    state = world.owner.get()
    service, bay = state['services'][0], state['lanes'][0]
    for _ in range(4):
        desk.command('join', serviceId=service['id'], source='desk')
    numbers = [t['number'] for t in world.owner.get()['tickets']]

    def move(i, kind):
        t = world.owner.get()['tickets'][i]
        desk.command(kind, ticketId=t['id'], ticketVersion=t['version'])
    world.sql("UPDATE openturn.tickets SET created_at=created_at-interval '6 minutes'")
    desk.command('call', laneId=bay['id'])
    move(0, 'start')
    move(0, 'complete')
    move(1, 'cancel')
    desk.command('call', laneId=bay['id'])
    queue = tool(desk.agent, secret, 'queue_now')
    assert [(t['ticket'], t['status'], t['bay']) for t in queue['tickets']] == [
        (numbers[2], 'called', bay['name']), (numbers[3], 'waiting', None)]
    assert queue['counts'] == {'serving': 0, 'called': 1, 'waiting': 1, 'booked': 0} and queue['notShown'] == 0
    assert queue['tickets'][0]['service'] == service['name'] and queue['tickets'][0]['kind'] == 'walk-in'
    datetime.fromisoformat(queue['tickets'][0]['arrivedAt'])
    [wait] = tool(desk.agent, secret, 'wait_times')['waiting']
    assert wait['ticket'] == numbers[3] and wait['minutes'] >= 0 and wait['uncertain'] in (True, False)
    bays = tool(desk.agent, secret, 'open_bays')['bays']
    assert bays[0] == {'bay': bay['name'], 'state': 'open', 'ticket': numbers[2], 'ticketStatus': 'called'}
    assert bays[1]['ticket'] is None
    today = tool(desk.agent, secret, 'today_summary')
    assert (today['served'], today['cancelled'], today['missed'], today['called']) == (1, 1, 0, 2)
    assert 5.9 <= today['averageWaitMinutes'] <= 7


def test_a_missed_booking_counts_as_missed_not_cancelled(desk):
    world, secret = desk.world, desk.make()  # noqa: F811
    state = world.owner.get()
    from backend.domain import slots
    slot = slots(state, state['services'][0]['id'])[0]
    ticket = desk.command('book', serviceId=state['services'][0]['id'], at=slot['at'], laneId=slot['laneId'])['ticketId']
    [booked] = tool(desk.agent, secret, 'queue_now')['tickets']
    assert (booked['status'], booked['kind'], booked['arrivedAt']) == ('booked', 'appointment', None) and booked['bookedFor']
    desk.command('advance', minutes=60)
    desk.command('noshow', ticketId=ticket, ticketVersion=1)
    today = tool(desk.agent, secret, 'today_summary')
    assert (today['missed'], today['cancelled'], today['averageWaitMinutes']) == (1, 0, None)


def test_settings_and_health(desk):
    world, secret = desk.world, desk.make()  # noqa: F811
    state = world.owner.get()
    settings = tool(desk.agent, secret, 'business_settings')
    assert [s['name'] for s in settings['services']] == [s['name'] for s in state['services']]
    assert (settings['openDays'], settings['opens'], settings['closes']) == (
        ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'], '08:00', '18:00')
    desk.command('calendar', calendar={'timeZone': 'America/Guyana', 'weekdays': [5], 'opening': 540, 'closing': 1020,
        'bookingDays': 30, 'exceptions': [{'date': '2027-01-01', 'closed': True, 'opening': None, 'closing': None,
                                           'reason': 'New year'}]})
    settings = tool(desk.agent, secret, 'business_settings')
    assert settings['timeZone'] == 'America/Guyana' and settings['now'].endswith('-04:00') and settings['openDays'] == ['Saturday']
    assert settings['changedDates'] == [{'date': '2027-01-01', 'closed': True, 'reason': 'New year', 'opens': None, 'closes': None}]
    world.sql('DELETE FROM openturn.cleanup_runs')
    world.sql('DELETE FROM openturn.job_successes')
    health = tool(desk.agent, secret, 'app_health')
    assert (health['database'], health['version']) == ('working', about.VERSION)
    assert {j['job']: j['state'] for j in health['jobs']} == dict.fromkeys(
        ('business-cleanup', 'sign-in-cleanup', 'messages'), 'never-ran')
    worker = AuthCleanup(world.login_role('openturn_auth_cleanup'))
    worker.run()
    worker.close()
    world.sql("INSERT INTO openturn.job_successes VALUES ('messages',now()-interval '20 minutes')")
    jobs = {j['job']: (j['state'], j['minutesSinceLastSuccess']) for j in tool(desk.agent, secret, 'app_health')['jobs']}
    assert jobs == {'business-cleanup': ('never-ran', None), 'sign-in-cleanup': ('working', 0), 'messages': ('late', 20)}


def test_no_answer_carries_a_customer_detail(desk):
    world, secret = desk.world, desk.make()  # noqa: F811
    ticket = desk.command('join', serviceId=world.owner.get()['services'][0]['id'], source='desk')['ticketId']
    world.sql("""INSERT INTO openturn.ticket_contacts(tenant_id,workspace_id,ticket_id,channel,destination,consent_at,notice_version)
        VALUES (:tenant_id,:workspace_id,:ticket,'email','someone@example.test',now(),'draft-1')""", ticket=ticket, **world.owner.scope)
    said = json.dumps([tool(desk.agent, secret, name) for name in READS])
    assert '@' not in said and 'someone' not in said and ticket not in said


def test_reading_changes_nothing(desk):
    secret, before = desk.make(), desk.world.owner.get()
    for name in READS:
        tool(desk.agent, secret, name)
    after = desk.world.owner.get()
    assert after == before


# What a key made for it may change.

@pytest.fixture
def manage(desk):
    secret = desk.make(permission='manage')

    def change(name, /, **sent):
        return tool(desk.agent, secret, name, **{'settingsVersion': desk.settings()['settingsVersion'], **sent})

    def refuse(name, /, **sent):
        return refused(desk.agent, secret, name, **{'settingsVersion': desk.settings()['settingsVersion'], **sent})
    desk.settings = lambda: tool(desk.agent, secret, 'business_settings')
    desk.secret, desk.does, desk.refuses = secret, change, refuse
    return desk


def record(desk):
    return [(r['action'], r['before'], r['after']) for r in desk.shown()['changes'] if not r['action'].startswith('key-')]


def test_a_reading_key_has_no_way_to_change_anything(desk):
    secret, before = desk.make(), desk.world.owner.get()
    for name in CHANGES+STAFF:
        r = ask(desk.agent, secret, 'tools/call', {'name': name, 'arguments': {}})
        assert r.status_code == 400 and r.json()['error']['code'] == -32602
    # Nor does the database put a change on record for it.
    with desk.world.store.engine.begin() as c:
        assert c.execute(text("SELECT openturn_auth.agent_change_note(:secret,'hours-changed','{}','{}')"),
                         {'secret': digest(secret)}).scalar_one() is False
    assert desk.world.owner.get() == before and record(desk) == []
    assert 'only read' in ask(desk.agent, secret, 'server/discover').json()['result']['instructions']


def test_a_managing_key_lists_what_it_can_change(manage):
    assert [k['permissions'] for k in manage.shown()['keys']] == [['read', 'manage']]
    assert manage.shown()['changes'][0]['after']['permissions'] == ['read', 'manage']
    listed = {t['name']: t for t in ask(manage.agent, manage.secret, 'tools/list').json()['result']['tools']}
    assert list(listed) == READS+CHANGES
    for name in CHANGES:
        found = listed[name]
        assert found['annotations']['readOnlyHint'] is False and found['annotations']['destructiveHint'] is True
        assert 'settingsVersion' in found['inputSchema']['required'] and found['inputSchema']['additionalProperties'] is False
        assert '$ref' not in json.dumps(found) and 'agent.field' not in json.dumps(found)
    assert listed['set_hours']['inputSchema']['properties']['changedDates']['items']['properties']['date']['description']


def test_services_are_added_changed_and_removed_with_old_and_new_values_on_record(manage):
    added = manage.does('save_service', name='Wheel truing', minutes=25)
    assert added['done'] and added['changed'] and not added['repeated']
    mine = {'id': added['id'], 'name': 'Wheel truing', 'description': '', 'minutes': 25, 'offered': True}
    assert manage.settings()['services'][-1] == mine and manage.settings()['settingsVersion'] == added['settingsVersion']
    manage.does('save_service', id=added['id'], minutes=30, description='Straight again.')
    assert manage.settings()['services'][-1] == {**mine, 'minutes': 30, 'description': 'Straight again.'}
    manage.does('save_service', id=added['id'], offered=False)
    assert manage.settings()['services'][-1] == {**mine, 'minutes': 30, 'description': 'Straight again.', 'offered': False}
    manage.does('remove_service', id=added['id'])
    assert added['id'] not in [s['id'] for s in manage.settings()['services']]
    final = {**mine, 'minutes': 30, 'description': 'Straight again.', 'offered': False}
    assert record(manage) == [
        ('service-removed', final, None),
        ('service-changed', {'name': 'Wheel truing', 'offered': True}, {'name': 'Wheel truing', 'offered': False}),
        ('service-changed', {'name': 'Wheel truing', 'description': '', 'minutes': 25},
         {'name': 'Wheel truing', 'description': 'Straight again.', 'minutes': 30}),
        ('service-added', None, mine)]


def test_bays_are_added_renamed_paused_and_removed(manage):
    bay = manage.does('save_bay', name='Bay 03')['id']
    assert manage.settings()['bays'][-1] == {'id': bay, 'name': 'Bay 03', 'open': True}
    manage.does('save_bay', id=bay, name='Back room')
    manage.does('set_bay_open', id=bay, open=False)
    assert manage.settings()['bays'][-1] == {'id': bay, 'name': 'Back room', 'open': False}
    manage.does('remove_bay', id=bay)
    assert [r[0] for r in record(manage)] == ['bay-removed', 'bay-changed', 'bay-changed', 'bay-added']
    assert record(manage)[2][1:] == ({'name': 'Bay 03'}, {'name': 'Back room'})


def test_hours_change_only_what_was_sent(manage):
    before = manage.settings()
    christmas = {'date': '2027-12-25', 'closed': True, 'reason': 'Christmas', 'opens': None, 'closes': None}
    eve = {'date': '2027-12-24', 'closed': False, 'reason': '', 'opens': '09:00', 'closes': '24:00'}
    manage.does('set_hours', openDays=['Saturday', 'Monday'], closes='17:30',
                changedDates=[{'date': '2027-12-25', 'closed': True, 'reason': 'Christmas'},
                              {'date': '2027-12-24', 'closed': False, 'opens': '09:00', 'closes': '24:00'}])
    after = manage.settings()
    assert (after['openDays'], after['opens'], after['closes']) == (['Monday', 'Saturday'], before['opens'], '17:30')
    assert after['changedDates'] == [eve, christmas] and after['timeZone'] == before['timeZone']
    assert record(manage) == [('hours-changed',
        {'openDays': before['openDays'], 'closes': '18:00', 'changedDates': []},
        {'openDays': ['Monday', 'Saturday'], 'closes': '17:30', 'changedDates': [eve, christmas]})]
    manage.does('set_hours', opens='10:00')
    assert manage.settings()['changedDates'] == [eve, christmas]


def test_a_change_made_on_old_settings_is_refused_but_a_busy_queue_is_no_reason(manage):
    read = manage.settings()['settingsVersion']
    services = manage.settings()['services']
    manage.command('join', serviceId=services[0]['id'], source='desk')
    assert manage.settings()['settingsVersion'] == read
    manage.command('service_upsert', serviceId=services[0]['id'], name='Renamed by a person', duration=20)
    said = refused(manage.agent, manage.secret, 'save_service', settingsVersion=read, id=services[0]['id'], name='By an agent')
    assert 'business_settings' in said and manage.settings()['services'][0]['name'] == 'Renamed by a person'
    assert record(manage) == []


def test_repeating_a_request_does_not_apply_it_twice(manage):
    sent = {'settingsVersion': manage.settings()['settingsVersion'], 'name': 'Bay 03'}
    first, again = (tool(manage.agent, manage.secret, 'save_bay', **sent) for _ in range(2))
    assert (first['changed'], first['repeated']) == (True, False)
    # The repeat brings no version: someone may have changed the settings since, and this agent has not read that.
    assert again == {'done': True, 'repeated': True, 'id': first['id']}
    assert len(manage.settings()['bays']) == 3 and len(record(manage)) == 1
    # Another agent asking the same of the settings as they were is not a repeat.
    other = manage.make(name='Another', permission='manage')
    assert 'business_settings' in refused(manage.agent, other, 'save_bay', **sent)


def test_a_version_never_comes_back_so_an_old_request_is_never_taken_for_a_new_one(manage):
    bay, start = manage.settings()['bays'][1]['id'], manage.settings()['settingsVersion']
    manage.does('set_bay_open', id=bay, open=False)
    manage.does('set_bay_open', id=bay, open=True)
    assert manage.settings()['settingsVersion'] != start
    assert manage.does('set_bay_open', id=bay, open=False)['changed'] and manage.settings()['bays'][1]['open'] is False


def test_what_a_person_changes_and_changes_back_still_has_to_be_read_again(manage):
    read, bay = manage.settings(), manage.settings()['bays'][1]['id']
    manage.command('lane', laneId=bay, staffed=False)
    manage.command('lane', laneId=bay, staffed=True)
    now = manage.settings()
    assert now['bays'] == read['bays'] and now['settingsVersion'] != read['settingsVersion']
    assert 'business_settings' in refused(manage.agent, manage.secret, 'set_bay_open',
                                          settingsVersion=read['settingsVersion'], id=bay, open=False)
    assert manage.settings()['bays'] == read['bays'] and record(manage) == []


def test_a_change_that_changes_nothing_is_not_put_on_record(manage):
    service = manage.settings()['services'][0]
    done = manage.does('save_service', id=service['id'], name=service['name'])
    assert (done['done'], done['changed']) == (True, False) and record(manage) == []


def test_the_apps_own_rules_still_apply_and_leave_nothing_behind(manage):
    world, settings = manage.world, manage.settings()  # noqa: F811
    first, bays = settings['services'][0]['id'], settings['bays']
    manage.command('join', serviceId=first, source='desk')
    manage.command('call', laneId=bays[0]['id'])
    before = world.owner.get()
    manage.refuses('remove_service', id=first)
    manage.refuses('remove_bay', id=bays[0]['id'])
    manage.refuses('set_bay_open', id=bays[0]['id'], open=False)
    manage.refuses('set_hours', opens='18:00', closes='08:00')
    manage.refuses('set_hours', changedDates=[{'date': '2027-02-30', 'closed': True}])
    manage.refuses('set_hours', changedDates=[{'date': '2027-02-03', 'closed': False}])
    manage.refuses('save_service', id='nothing', name='x')
    manage.refuses('save_bay', id='nothing', name='x')
    assert 'name' in manage.refuses('save_service', name='No length')
    for wrong in ({'name': ''}, {'name': 'x'*51}, {'minutes': 4}, {'minutes': '20'}, {'offered': 'yes'}, {'color': 'red'}, {'id': None}):
        assert next(iter(wrong)) in manage.refuses('save_service', **{'name': 'x', 'minutes': 20, **wrong})
    assert 'openDays' in manage.refuses('set_hours', openDays=['Caturday'])
    assert 'settingsVersion' in refused(manage.agent, manage.secret, 'remove_bay', id=bays[0]['id'])
    assert world.owner.get() == before and record(manage) == []


def test_hours_that_would_strand_an_appointment_are_refused(manage):
    from backend.domain import slots
    state = manage.world.owner.get()
    slot = slots(state, state['services'][0]['id'])[-1]
    manage.command('book', serviceId=state['services'][0]['id'], at=slot['at'], laneId=slot['laneId'])
    manage.refuses('set_hours', openDays=[])
    assert record(manage) == []


def test_changes_have_a_limit_of_their_own_and_reading_goes_on(manage, monkeypatch):
    from backend.abuse import Budgets, Limited
    real = Budgets.scoped

    def full(self, action, *args, **kwargs):
        if action == 'agent-change':
            raise Limited(1800)
        return real(self, action, *args, **kwargs)
    monkeypatch.setattr(Budgets, 'scoped', full)
    r = ask(manage.agent, manage.secret, 'tools/call',
            {'name': 'save_bay', 'arguments': {'name': 'x', 'settingsVersion': manage.settings()['settingsVersion']}})
    assert r.status_code == 429 and r.headers['retry-after'] == '1800' and len(manage.settings()['bays']) == 2


def test_two_agents_changing_at_once_cannot_overwrite_each_other(manage):
    from concurrent.futures import ThreadPoolExecutor
    other = manage.make(name='Another', permission='manage')
    read, bay = manage.settings()['settingsVersion'], manage.settings()['bays'][0]['id']

    def rename(secret):
        return ask(manage.world.client(), secret, 'tools/call', {'name': 'save_bay', 'arguments': {
            'settingsVersion': read, 'id': bay, 'name': secret[-8:]}}).json()['result']['isError']
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(rename, (manage.secret, other))) == [False, True]
    assert len(record(manage)) == 1


@pytest.mark.server_roles
def test_stepping_back_leaves_every_key_reading_only(postgres_url):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    from backend.pg_config import local_engine, local_url
    name = 'openturn_disposable_agents_'+uid().replace('-', '')
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f'CREATE DATABASE {name}')
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.attributes['url'] = url
    engine = local_engine(url)
    functions = "SELECT oidvectortypes(proargtypes) FROM pg_proc WHERE proname IN ('agent_key_create','agent_change_note')"
    try:
        command.upgrade(config, 'head')
        with engine.begin() as c:
            c.execute(text("SET session_replication_role=replica"))  # A key alone is enough here.
            c.execute(text("""INSERT INTO openturn_auth.agent_keys(key_id,tenant_id,workspace_id,actor_id,name,digest,expires_at,permissions)
                VALUES (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),'x',repeat('a',64),
                        now()+interval '1 day','{read,manage,staff}')"""))
        command.downgrade(config, '0022')
        with engine.begin() as c:
            assert c.execute(text('SELECT permissions FROM openturn_auth.agent_keys')).scalar_one() == ['read', 'manage']
            assert c.execute(text("SELECT count(*) FROM pg_proc WHERE proname LIKE 'agent_staff%'")).scalar_one() == 0
        command.downgrade(config, '0021')
        with engine.begin() as c:
            assert c.execute(text(functions)).scalars().all() == ['text, uuid, text, text, timestamp with time zone']
        command.upgrade(config, 'head')
        with engine.begin() as c:
            assert len(c.execute(text(functions)).all()) == 2
            assert c.execute(text('SELECT permissions FROM openturn_auth.agent_keys')).scalar_one() == ['read']
    finally:
        engine.dispose()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {name} WITH (FORCE)')
        admin.dispose()


# Staff accounts.
def test_only_a_built_in_administrator_gives_out_the_staff_permission(desk):
    create = text("SELECT openturn_auth.agent_key_create(:session,gen_random_uuid(),'n',repeat('b',64),now()+interval '1 day',:may)")
    with desk.world.owner.engine.connect() as c:
        session = c.execute(text('''SELECT s.digest FROM openturn_auth.sessions s JOIN openturn_auth.actors a USING (actor_id)
            JOIN openturn_identity.accounts i ON i.account_id=a.subject WHERE i.email=:email AND s.aal='aal2' '''),
                            {'email': desk.admin.email}).scalar_one()
        c.execute(text("UPDATE openturn_auth.actors SET issuer='https://accounts.example.test' WHERE subject=:id"),
                  {'id': desk.office.id(desk.admin.email)})
        for may, outcome in ((['read', 'staff'], 'invalid'), (['read', 'manage', 'staff'], 'invalid'), (['staff'], 'invalid'),
                             (['read', 'manage'], 'ok')):
            assert c.execute(create, {'session': session, 'may': may}).scalar_one() == outcome
        c.rollback()


@pytest.fixture
def staffing(desk):
    desk.secret = desk.make(name='Office helper', permission='staff')

    def people():
        return {p['email']: p for p in tool(desk.agent, desk.secret, 'list_staff')['staff']}
    desk.people = people
    return desk


def test_a_staff_key_lists_staff_and_never_an_administrator(staffing):
    world = staffing.world  # noqa: F811
    email = world.member('staff')
    assert [k['permissions'] for k in staffing.shown()['keys']] == [['read', 'staff']]
    listed = {t['name']: t for t in ask(staffing.agent, staffing.secret, 'tools/list').json()['result']['tools']}
    assert list(listed) == READS+STAFF and 'agent.' not in json.dumps(listed)
    assert [listed[n]['annotations']['readOnlyHint'] for n in STAFF] == [True, False, False]
    assert [listed[n]['annotations']['destructiveHint'] for n in STAFF] == [False, False, True]
    assert staffing.people() == {email: {'id': staffing.office.id(email), 'email': email, 'active': True, 'passwordSet': True}}
    for name in CHANGES:
        assert ask(staffing.agent, staffing.secret, 'tools/call', {'name': name, 'arguments': {}}).status_code == 400
    both = staffing.make(permission='all')
    assert len(ask(staffing.agent, both, 'tools/list').json()['result']['tools']) == len(TOOLS)
    said = [ask(staffing.agent, secret, 'server/discover').json()['result']['instructions'] for secret in (staffing.secret, both)]
    assert all('staff accounts' in x for x in said) and 'settingsVersion' in said[1] and 'settingsVersion' not in said[0]


def test_someone_an_agent_adds_waits_for_an_administrators_link(staffing):
    world, email = staffing.world, staffing.world.email()  # noqa: F811
    added = tool(staffing.agent, staffing.secret, 'add_staff', email=' '+email.upper())
    assert added == {'done': True, 'changed': True, 'id': staffing.office.id(email)}
    assert staffing.people()[email] == {'id': added['id'], 'email': email, 'active': True, 'passwordSet': False}
    assert world.sql('SELECT * FROM openturn_identity.links WHERE account_id=:id', id=added['id']) == []
    # A repeat, as after a lost answer, adds and records nothing more.
    assert tool(staffing.agent, staffing.secret, 'add_staff', email=email) == {**added, 'changed': False}
    assert record(staffing) == [('staff-added', None, {'name': email, 'active': True})]
    r = staffing.office.change(staffing.admin, 'reset-password', member=added['id'])
    client = world.client()
    assert client.post('/auth/password', headers={'Origin': ORIGIN},
                       json={'token': r.json()['link'].split('=')[1], 'password': PASSWORD}).status_code == 200
    signed = world.sign_in(client, email)
    assert signed.status_code == 200 and signed.json()['role'] == 'staff'


def test_an_agent_turns_staff_off_at_once_and_only_a_person_turns_them_on(staffing):
    world, email = staffing.world, staffing.world.member('staff')  # noqa: F811
    client, member = world.client(), staffing.office.id(email)
    assert world.sign_in(client, email).status_code == 200 and client.get('/api/state').status_code == 200
    assert tool(staffing.agent, staffing.secret, 'turn_off_staff', id=member) == {'done': True, 'changed': True, 'id': member}
    assert client.get('/api/state').status_code == 401 and world.sign_in(client, email).status_code == 401
    assert tool(staffing.agent, staffing.secret, 'turn_off_staff', id=member)['changed'] is False
    assert 'turned off' in refused(staffing.agent, staffing.secret, 'add_staff', email=email)
    assert record(staffing) == [('staff-off', {'name': email, 'active': True}, {'name': email, 'active': False})]
    assert staffing.office.change(staffing.admin, 'enable', member=member).status_code == 200
    assert world.sign_in(client, email).status_code == 200


def test_an_agent_cannot_touch_an_administrator_or_another_business(staffing):
    world, office = staffing.world, staffing.office  # noqa: F811
    other, elsewhere = world.member('admin'), world.email()
    with world.owner.engine.begin() as c:  # An account of no business here.
        c.execute(text('INSERT INTO openturn_identity.accounts(account_id,email) VALUES (:id,:email)'), {'id': uid(), 'email': elsewhere})
    try:
        for email in (staffing.admin.email, other, elsewhere):
            assert 'no staff account' in refused(staffing.agent, staffing.secret, 'turn_off_staff', id=office.id(email))
            told = refused(staffing.agent, staffing.secret, 'add_staff', email=email)
            assert 'turned off' not in told and email not in told
        assert 'no staff account' in refused(staffing.agent, staffing.secret, 'turn_off_staff', id=uid())
        for wrong in ({}, {'id': 'x'}, {'id': 7}, {'id': uid(), 'role': 'admin'}):
            assert 'Nothing was done' in refused(staffing.agent, staffing.secret, 'turn_off_staff', **wrong)
        for wrong in ({}, {'email': 'x'}, {'email': 'nobody'}, {'email': world.email(), 'role': 'admin'}):
            refused(staffing.agent, staffing.secret, 'add_staff', **wrong)
        assert staffing.people() == {} and record(staffing) == []
    finally:
        with world.owner.engine.begin() as c:
            c.execute(text('DELETE FROM openturn_identity.accounts WHERE email=:email'), {'email': elsewhere})


def test_the_database_itself_checks_a_staff_key(staffing):
    world, member = staffing.world, staffing.office.id(staffing.world.member('staff'))  # noqa: F811
    for secret in (staffing.make(), staffing.make(permission='manage'), NOTHING):
        with world.store.engine.begin() as c:
            known = {'secret': digest(secret), 'id': member}
            assert c.execute(text('SELECT count(*) FROM openturn_auth.agent_staff_list(:secret)'), known).scalar_one() == 0
            assert c.execute(text('SELECT openturn_auth.agent_staff_actor(:secret,:id)'), known).scalar_one() is None
            assert c.execute(text('SELECT openturn_auth.agent_staff_off(:secret,:id)'), known).scalar_one() == 'denied'
            assert c.execute(text("SELECT outcome FROM openturn_auth.agent_staff_add(:secret,gen_random_uuid(),'a@b')"),
                             known).scalar_one() == 'denied'
    with pytest.raises(DBAPIError) as stopped, world.store.engine.begin() as c:
        c.execute(text("SELECT * FROM openturn_auth.agent_staff_key('x')"))
    assert stopped.value.orig.sqlstate == '42501'
    staffing.office.change(staffing.admin, 'role', member=member, role='admin')
    assert 'no staff account' in refused(staffing.agent, staffing.secret, 'turn_off_staff', id=member)


def test_an_agent_and_an_administrator_changing_the_same_person_do_not_get_stuck(staffing):
    from concurrent.futures import ThreadPoolExecutor
    world, office = staffing.world, staffing.office  # noqa: F811
    members = [office.id(world.member('staff')) for _ in range(6)]  # Some sort before the maker's own ID, some after.
    clients = [world.client() for _ in members]
    with ThreadPoolExecutor(2) as pool:
        for member, client in zip(members, clients, strict=True):
            agent = pool.submit(tool, client, staffing.secret, 'turn_off_staff', id=member)
            person = pool.submit(office.change, staffing.admin, 'reset-two-step', member=member)
            assert agent.result(20)['done'] is True and person.result(20).status_code == 200
    assert not any(p['active'] for p in staffing.people().values())


def test_staff_changes_share_the_limit_on_changes(staffing, monkeypatch):
    from backend.abuse import Budgets, Limited
    real = Budgets.scoped

    def full(self, action, *args, **kwargs):
        if action == 'agent-change':
            raise Limited(1800)
        return real(self, action, *args, **kwargs)
    monkeypatch.setattr(Budgets, 'scoped', full)
    r = ask(staffing.agent, staffing.secret, 'tools/call', {'name': 'add_staff', 'arguments': {'email': staffing.world.email()}})
    assert r.status_code == 429 and staffing.people() == {}


# The protocol.

def test_the_current_revision(desk):
    secret = desk.make()
    found = ask(desk.agent, secret, 'server/discover').json()['result']
    assert found['resultType'] == 'complete' and found['supportedVersions'][0] == mcp.CURRENT
    assert found['capabilities'] == {'tools': {}} and found['cacheScope'] == 'private' and found['ttlMs'] > 0
    assert found['_meta'][mcp.META+'serverInfo'] == {'name': 'openturn', 'title': 'OpenTurn', 'version': about.VERSION}
    listed = ask(desk.agent, secret, 'tools/list').json()['result']
    assert [t['name'] for t in listed['tools']] == READS
    assert all(t['annotations']['readOnlyHint'] and t['description'] for t in listed['tools'])
    encoded = {'Mcp-Name': '=?base64?b3Blbl9iYXlz?='}
    assert ask(desk.agent, secret, 'tools/call', {'name': 'open_bays'}, sent=encoded).status_code == 200


def test_requests_the_current_revision_refuses(desk):
    secret = desk.make()

    def fault(r):
        return r.status_code, r.json()['error']['code']
    assert fault(ask(desk.agent, secret, 'resources/list')) == (404, -32601)
    assert fault(ask(desk.agent, secret, 'initialize')) == (404, -32601)
    assert fault(ask(desk.agent, secret, 'tools/call', {'name': 'delete_everything'})) == (400, -32602)
    for sent in ({'Mcp-Method': 'tools/call'}, {'MCP-Protocol-Version': '2025-11-25'}):
        assert fault(ask(desk.agent, secret, 'tools/list', sent=sent)) == (400, -32020)
    assert fault(ask(desk.agent, secret, 'tools/call', {'name': 'open_bays'}, sent={'Mcp-Name': 'queue_now'})) == (400, -32020)
    base = {'Authorization': 'Bearer '+secret, 'Mcp-Method': 'tools/list'}
    future = {'jsonrpc': '2.0', 'id': 'a', 'method': 'tools/list', 'params': {'_meta': {**META, mcp.META+'protocolVersion': '2030-01-01'}}}
    r = desk.agent.post('/mcp', headers={**base, 'MCP-Protocol-Version': '2030-01-01'}, json=future)
    assert fault(r) == (400, -32022) and r.json()['error']['data'] == {'supported': mcp.SUPPORTED, 'requested': '2030-01-01'}
    assert r.json()['id'] == 'a'
    bare = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
    assert fault(desk.agent.post('/mcp', headers={**base, 'MCP-Protocol-Version': mcp.CURRENT}, json=bare)) == (400, -32602)
    for wrong in ([], [bare], {}, {**bare, 'id': None}, {**bare, 'id': 1.5}, {**bare, 'id': True}, {**bare, 'params': []},
                  {**bare, 'method': 1}, {'jsonrpc': '2.0', 'id': 1, 'result': {}}):
        assert fault(desk.agent.post('/mcp', headers=base, json=wrong)) == (400, -32600)
    r = ask(desk.agent, secret, 'tools/call', {'name': 'open_bays', 'arguments': {'bay': 1}})
    assert r.status_code == 200 and r.json()['result']['isError'] is True


@pytest.mark.parametrize('asked,given', [('2025-11-25', '2025-11-25'), ('2025-06-18', '2025-06-18'), ('2024-11-05', '2025-11-25')])
def test_agents_that_open_with_a_greeting(desk, asked, given):
    sent = {'Authorization': 'Bearer '+desk.make()}

    def post(method, params=None, **more):
        return desk.agent.post('/mcp', headers=sent, json={'jsonrpc': '2.0', 'method': method, 'params': params or {}, **more})
    r = post('initialize', {'protocolVersion': asked, 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}, id=0)
    assert r.json()['id'] == 0 and r.json()['result']['protocolVersion'] == given and 'mcp-session-id' not in r.headers
    sent['MCP-Protocol-Version'] = given
    r = post('notifications/initialized')
    assert (r.status_code, r.content) == (202, b'')
    assert post('ping', id=1).json()['result'] == {}
    assert len(post('tools/list', id=2).json()['result']['tools']) == len(READS)
    r = post('tools/call', {'name': 'open_bays', 'arguments': {}}, id=3).json()['result']
    assert r['structuredContent']['bays'] and 'resultType' not in r
    assert post('prompts/list', id=4).json()['error']['code'] == -32601


def test_a_page_on_another_site_cannot_use_a_key(desk):
    secret = desk.make()
    for sent in ({'Origin': 'https://elsewhere.example'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}):
        assert ask(desk.agent, secret, 'tools/list', sent=sent).status_code == 403
    assert ask(desk.agent, secret, 'tools/list', sent={'Origin': ORIGIN}).status_code == 200
    assert desk.agent.get('/mcp').status_code == 405
    # The exemption is for this address alone.
    assert desk.agent.post('/api/agents', headers={'Authorization': 'Bearer '+secret}, json={}).status_code == 403
    assert desk.agent.get('/api/state', headers={'Authorization': 'Bearer '+secret}).status_code == 401


def test_old_keys_and_records_are_removed_when_the_next_key_is_made(desk):
    desk.make()
    desk.world.sql("""UPDATE openturn_auth.agent_keys SET created_at=now()-interval '500 days',
        expires_at=now()-interval '400 days'""")
    desk.world.sql("UPDATE openturn_auth.agent_changes SET at=now()-interval '400 days'")
    desk.make(name='New')
    assert [k['name'] for k in desk.world.sql('SELECT name FROM openturn_auth.agent_keys')] == ['New']
    assert [r['key'] for r in desk.shown()['changes']] == ['New']
    assert timedelta(days=agents.DAYS) == timedelta(days=90)


def test_a_key_reads_only_its_own_business(desk):
    from backend.domain import initial
    from backend.postgres import PostgresStore
    secret, world = desk.make(), desk.world  # noqa: F811
    other = PostgresStore(world.url, uid(), uid())
    try:
        state = initial(seed=False)
        state['lanes'][0]['name'] = 'Their bay'
        other.import_fixture(state)
        assert 'Their bay' not in json.dumps([tool(desk.agent, secret, name) for name in READS])
    finally:
        with other.atomic() as (c, _, _real):
            other._purge(c, configuration=True)
            c.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id'), other.scope)
            c.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), other.scope)
        other.close()


def test_the_version_is_the_one_the_package_names():
    from pathlib import Path
    assert json.loads((Path(__file__).parents[1]/'package.json').read_text())['version'] == about.VERSION
