"""An app, such as one on a phone, connects by sending an administrator to sign in and approve it."""
import base64
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_agents import READS, STAFF, ask, desk, tool  # noqa: F401
from test_auth import headers
from test_local_identity import ORIGIN, world  # noqa: F401
from test_team import office  # noqa: F401

from backend import connect
from backend.agents import ACCESS, cancel_all
from backend.domain import DAY, uid
from backend.local_identity import digest

BACK = 'https://assistant.example.test/callback'
FORM = {'Content-Type': 'application/x-www-form-urlencoded'}


@pytest.fixture
def phone(desk):  # noqa: F811
    """A business that lets apps ask, and an app that knows only the address of /mcp."""
    app = desk.agent

    def allow(on=True, who=desk.admin):
        r = desk.change(who, 'apps', allow=on)
        assert r.status_code == 200, r.text

    def register(*addresses, name='Pocket assistant'):
        r = app.post('/connect/register', json={'redirect_uris': list(addresses) or [BACK], 'client_name': name})
        assert r.status_code == 201, r.text
        return r.json()['client_id']

    def request(client=None, verifier=None, **changed):
        verifier = verifier or secrets.token_urlsafe(48)
        hashed = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        asked = {'client_id': client or register(), 'redirect_uri': BACK, 'response_type': 'code', 'state': 'a b&c',
                 'code_challenge': hashed, 'code_challenge_method': 'S256', 'resource': ORIGIN+'/mcp', **changed}
        return {k: v for k, v in asked.items() if v is not None}, verifier

    def answer(action, asked, who=desk.admin, **body):
        return who.client.post('/api/connect', headers=headers(desk.world.auth, who.client),
                               json={'action': action, 'asked': asked, **body})

    def exchange(**fields):
        return app.post('/connect/token', data=fields, headers=FORM)

    def code(asked, **body):
        r = answer('approve', asked, **body)
        assert r.status_code == 200, r.text
        sent = parse_qs(urlsplit(r.json()['return']).query)
        assert sent['state'] == ['a b&c'] and sent['iss'] == [ORIGIN]
        return sent['code'][0]

    def redeem(asked, verifier, given, **changed):
        return exchange(**{'grant_type': 'authorization_code', 'code': given, 'client_id': asked['client_id'],
                           'redirect_uri': asked['redirect_uri'], 'code_verifier': verifier, 'resource': ORIGIN+'/mcp', **changed})

    def connected(**body):
        asked, verifier = request()
        r = redeem(asked, verifier, code(asked, **body))
        assert r.status_code == 200, r.text
        return SimpleNamespace(**r.json(), client=asked['client_id'])

    def renew(token, client):
        return exchange(grant_type='refresh_token', refresh_token=token, client_id=client)
    allow()
    return SimpleNamespace(**vars(desk), app=app, allow=allow, register=register, request=request, answer=answer,
                           exchange=exchange, code=code, redeem=redeem, connected=connected, renew=renew)


def test_nothing_answers_until_an_administrator_lets_apps_ask(desk):  # noqa: F811
    addresses = ('/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp',
                 '/.well-known/oauth-authorization-server')
    assert desk.shown()['apps'] is False
    assert [desk.agent.get(a).status_code for a in addresses] == [404]*3
    assert desk.agent.post('/connect/register', json={'redirect_uris': [BACK]}).status_code == 404
    assert desk.agent.post('/connect/token', data={'grant_type': 'refresh_token'}, headers=FORM).status_code == 404
    assert desk.agent.post('/mcp', json={}).status_code == 404
    desk.make()  # A key alone does not open the way for apps, nor say there is one.
    assert desk.agent.post('/mcp', json={}).headers['www-authenticate'] == 'Bearer'
    assert desk.change(desk.admin, 'apps', allow=True).status_code == 200
    assert desk.shown()['apps'] is True and [desk.agent.get(a).status_code for a in addresses] == [200]*3


def test_an_app_finds_its_way_from_the_address_alone(phone):
    refused = phone.app.post('/mcp', json={})
    told = refused.headers['www-authenticate']
    assert refused.status_code == 401 and told.startswith('Bearer ') and 'scope="read"' in told and 'error' not in told
    where = told.split('resource_metadata="')[1].split('"')[0]
    assert where == ORIGIN+'/.well-known/oauth-protected-resource/mcp'
    resource = phone.app.get(urlsplit(where).path).json()
    assert resource == phone.app.get('/.well-known/oauth-protected-resource').json()
    assert (resource['resource'], resource['authorization_servers']) == (ORIGIN+'/mcp', [ORIGIN])
    server = phone.app.get('/.well-known/oauth-authorization-server').json()
    assert server['issuer'] == ORIGIN and server['code_challenge_methods_supported'] == ['S256']
    assert server['token_endpoint_auth_methods_supported'] == ['none']
    assert server['authorization_response_iss_parameter_supported'] is True
    assert urlsplit(server['authorization_endpoint']).path == '/connect'
    page = phone.app.get('/connect?client_id='+'x'*5000)
    assert page.status_code == 200 and 'text/html' in page.headers['content-type']
    assert "frame-ancestors 'none'" in page.headers['content-security-policy']


def test_an_approved_app_works_like_a_key(phone):
    asked, verifier = phone.request()
    assert phone.answer('look', asked).json() == {'host': 'assistant.example.test', 'name': 'Pocket assistant', 'device': False}
    assert phone.shown()['keys'] == []  # Looking gives nothing away.
    r = phone.redeem(asked, verifier, phone.code(asked))
    given = r.json()
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    assert (given['token_type'], given['scope']) == ('Bearer', 'read') and 3590 <= given['expires_in'] <= 3600
    access = given['access_token']
    assert tool(phone.app, access, 'open_bays')['bays']
    listed = ask(phone.app, access, 'tools/list').json()['result']['tools']
    assert [t['name'] for t in listed] == READS
    seen = phone.shown()
    [key] = seen['keys']
    assert (key['name'], key['app'], key['mine'], key['permissions']) == (
        'Pocket assistant (assistant.example.test)', True, True, ['read'])
    assert key['lastUsedAt'] and abs(key['expiresAt']-key['createdAt']-90*DAY) < 60_000
    assert [(c['action'], c['who']) for c in seen['changes']] == [('app-connected', 'me'), ('apps-on', 'me')]
    # Only digests are kept, and none of what the app holds is shown.
    kept = str([phone.world.sql(f'SELECT * FROM openturn_auth.{t}') for t in ('agent_keys', 'agent_codes', 'agent_tokens')])
    assert not any(x in kept+json.dumps(seen) for x in (access, given['refresh_token'], verifier))
    assert phone.change(phone.admin, 'cancel', key=key['id']).status_code == 200
    assert ask(phone.app, access, 'tools/list').status_code == 401
    assert phone.renew(given['refresh_token'], asked['client_id']).json() == {'error': 'invalid_grant'}


def test_the_administrator_decides_what_an_app_may_do(phone):
    email = phone.world.member('staff')
    app = phone.connected(permission='all', expiresAt=int(datetime.now(UTC).timestamp()*1000)+DAY)
    assert app.scope == 'read manage staff'
    assert [p['email'] for p in tool(phone.app, app.access_token, 'list_staff')['staff']] == [email]
    version = tool(phone.app, app.access_token, 'business_settings')['settingsVersion']
    tool(phone.app, app.access_token, 'save_bay', settingsVersion=version, name='Bay by phone')
    record = phone.shown()['changes'][0]
    assert (record['action'], record['key'], record['after']['name']) == (
        'bay-added', 'Pocket assistant (assistant.example.test)', 'Bay by phone')
    reading = phone.connected()
    for name in STAFF:
        assert ask(phone.app, reading.access_token, 'tools/call', {'name': name}).status_code == 400
    asked, _ = phone.request()
    for wrong in ({'permission': 'admin'}, {'expiresAt': 5}, {'expiresAt': 4_000_000_000_000}, {'more': 1}):
        assert phone.answer('approve', asked, **wrong).status_code == 422


def test_only_a_verified_administrator_can_approve(phone):
    world = phone.world  # noqa: F811
    asked, _ = phone.request()
    staff, half, nobody = world.client(), world.client(), world.client()
    world.sign_in(staff, world.member())
    world.sign_in(half, world.member('admin'))  # Password only.
    for client, status in ((staff, 403), (half, 403)):
        for action in ('look', 'approve', 'refuse'):
            assert phone.answer(action, asked, SimpleNamespace(client=client)).status_code == status
    body = {'action': 'approve', 'asked': asked}
    assert nobody.post('/api/connect', headers={'Origin': ORIGIN}, json=body).status_code == 401
    # Another site cannot approve with the administrator's cookies, nor without the page's own tag.
    signed = phone.admin.client
    assert signed.post('/api/connect', headers={'Origin': 'https://evil.example.test'}, json=body).status_code == 403
    assert signed.post('/api/connect', json=body).status_code == 403
    assert signed.post('/api/connect', headers={'Origin': ORIGIN, 'x-openturn-csrf': 'wrong'}, json=body).status_code == 403
    assert world.sql('SELECT * FROM openturn_auth.agent_codes') == []


def test_nothing_is_sent_to_an_address_the_app_did_not_register(phone):
    client = phone.register()
    body, signed = client.removeprefix('openturn_app_').split('.')
    swapped = base64.urlsafe_b64encode(json.dumps(['x', ['https://evil.example.test/']]).encode()).decode().rstrip('=')
    for changed in ({'redirect_uri': 'https://evil.example.test/callback'}, {'redirect_uri': BACK+'/'}, {'redirect_uri': BACK+'?x=1'},
                    {'redirect_uri': 'http://assistant.example.test/callback'}, {'redirect_uri': 'https://assistant.example.test:8443/callback'},
                    {'client': 'openturn_app_'+swapped+'.'+signed, 'redirect_uri': 'https://evil.example.test/'},
                    {'client': client[:-1]}, {'client': 'https://assistant.example.test/app.json'}, {'client': body}):
        asked, _ = phone.request(**{'client': client, **changed})
        for action in ('look', 'approve', 'refuse'):
            r = phone.answer(action, asked)
            assert r.status_code == 422 and 'return' not in r.json(), changed


@pytest.mark.parametrize('changed,error', [
    ({'response_type': 'token'}, 'unsupported_response_type'), ({'response_type': None}, 'unsupported_response_type'),
    ({'code_challenge': None}, 'invalid_request'), ({'code_challenge_method': 'plain'}, 'invalid_request'),
    ({'code_challenge_method': None}, 'invalid_request'), ({'code_challenge': 'short'}, 'invalid_request'),
    ({'resource': 'https://other.example.test/mcp'}, 'invalid_target'), ({'resource': ORIGIN}, 'invalid_target')])
def test_a_request_that_cannot_be_met_is_explained_and_can_go_back(phone, changed, error):
    asked, _ = phone.request(**changed)
    for action in ('look', 'approve'):
        r = phone.answer(action, asked)
        assert r.status_code == 200 and r.json()['problem']
        assert r.json()['return'].startswith(BACK+'?error='+error+'&state=a+b%26c&iss=')
    assert phone.world.sql('SELECT * FROM openturn_auth.agent_codes') == []


def test_refusing_tells_the_app(phone):
    asked, _ = phone.request(state=None)
    assert phone.answer('refuse', asked).json() == {'return': BACK+'?error=access_denied&iss=http%3A%2F%2F127.0.0.1%3A4318'}


def test_an_app_on_the_same_device_may_pick_its_port(phone):
    client = phone.register('http://127.0.0.1/callback', 'http://localhost/callback')
    for address in ('http://127.0.0.1:50123/callback', 'http://localhost:4000/callback'):
        asked, verifier = phone.request(client, redirect_uri=address)
        assert phone.answer('look', asked).json()['device'] is True
        assert phone.redeem(asked, verifier, phone.code(asked)).status_code == 200
    for address in ('http://127.0.0.1:50123/other', 'http://[::1]:50123/callback', 'https://127.0.0.1:50123/callback'):
        assert phone.answer('look', phone.request(client, redirect_uri=address)[0]).status_code == 422


def test_what_an_app_may_register(phone):
    for wrong in ('http://assistant.example.test/', 'https://user@assistant.example.test/', 'https://assistant.example.test/#x',
                  'assistant://callback', 'javascript:alert(1)', 'https:///callback', 'https://10.0.0.1:x/', 'https://a b.example.test/',
                  'https://ассистент.example.test/', 'https://good.example.test\\@evil.example.test/', 'https://intranet/', '', 7, None,
                  'https://a.example.test/'+'x'*500):
        r = phone.app.post('/connect/register', json={'redirect_uris': [BACK, wrong]})
        assert r.status_code == 400 and r.json() == {'error': 'invalid_redirect_uri'}, wrong
    for body in ([], {}, {'redirect_uris': []}, {'redirect_uris': BACK}, {'redirect_uris': [BACK]*11}):
        assert phone.app.post('/connect/register', json=body).status_code == 400
    # Whatever else it says about itself is not used; what it calls itself is made fit to show.
    r = phone.app.post('/connect/register', json={'redirect_uris': [BACK], 'client_name': '\u202e\x00 '+'n'*80,
                                                  'token_endpoint_auth_method': 'client_secret_post', 'scope': 'everything'})
    assert r.status_code == 201 and r.json()['token_endpoint_auth_method'] == 'none'
    assert len(r.json()['client_name']) <= 40 and '\x00' not in r.json()['client_name'] and '\u202e' not in r.json()['client_name']
    assert phone.app.post('/connect/register', headers={'Origin': 'https://evil.example.test'},
                          json={'redirect_uris': [BACK]}).status_code == 403


def test_a_code_works_once_for_the_app_that_asked(phone):
    asked, verifier = phone.request()
    code = phone.code(asked)
    other = phone.register(name='Someone else')
    for changed in ({'code_verifier': 'v'*43}, {'code_verifier': 'short'}, {'client_id': other}, {'code': connect.CODE+'x'*43},
                    {'redirect_uri': BACK+'?x'}):
        assert phone.redeem(asked, verifier, code, **changed).json() == {'error': 'invalid_grant'}, changed
    assert phone.redeem(asked, verifier, code, resource='https://other.example.test/mcp').json() == {'error': 'invalid_target'}
    access = phone.redeem(asked, verifier, code).json()['access_token']
    assert ask(phone.app, access, 'tools/list').status_code == 200
    # Used again, someone may have copied it: the app stops, and the page says why.
    assert phone.redeem(asked, verifier, code).json() == {'error': 'invalid_grant'}
    assert ask(phone.app, access, 'tools/list').status_code == 401
    assert phone.shown()['keys'] == [] and phone.shown()['changes'][0]['action'] == 'app-stopped'


def test_a_code_ends_after_two_minutes(phone):
    asked, verifier = phone.request()
    code = phone.code(asked)
    phone.world.sql("UPDATE openturn_auth.agent_codes SET expires_at=now()-interval '1 second'")
    assert phone.redeem(asked, verifier, code).json() == {'error': 'invalid_grant'}


def test_access_ends_in_an_hour_and_is_renewed(phone):
    app = phone.connected()
    phone.world.sql("UPDATE openturn_auth.agent_tokens SET expires_at=now()-interval '1 second' WHERE NOT refresh")
    ended = ask(phone.app, app.access_token, 'tools/list')
    assert ended.status_code == 401 and 'error="invalid_token"' in ended.headers['www-authenticate']
    assert phone.shown()['keys'][0]['state'] == 'working'  # The app itself has not ended.
    # A refresh token is not access, and access is not a refresh token.
    assert ask(phone.app, app.refresh_token, 'tools/list').status_code == 401
    assert phone.renew(app.access_token, app.client).json() == {'error': 'invalid_grant'}
    assert phone.renew(app.refresh_token, phone.register(name='Someone else')).json() == {'error': 'invalid_grant'}
    new = phone.renew(app.refresh_token, app.client).json()
    assert new['refresh_token'] != app.refresh_token and ask(phone.app, new['access_token'], 'tools/list').status_code == 200
    # Asked twice at once, both answers work.
    again = phone.renew(app.refresh_token, app.client).json()
    assert all(ask(phone.app, x['access_token'], 'tools/list').status_code == 200 for x in (new, again))
    assert phone.renew(new['refresh_token'], app.client).status_code == 200


def test_an_old_refresh_token_used_again_stops_the_app(phone):
    app, other = phone.connected(), phone.connected()
    new = phone.renew(app.refresh_token, app.client).json()
    phone.world.sql("UPDATE openturn_auth.agent_tokens SET used_at=now()-interval '2 minutes' WHERE used_at IS NOT NULL")
    assert phone.renew(app.refresh_token, app.client).json() == {'error': 'invalid_grant'}
    assert ask(phone.app, new['access_token'], 'tools/list').status_code == 401
    assert phone.renew(new['refresh_token'], app.client).json() == {'error': 'invalid_grant'}
    assert ask(phone.app, other.access_token, 'tools/list').status_code == 200


def test_the_last_day_binds_access_too(phone):
    ends = int(datetime.now(UTC).timestamp()*1000)+600_000
    app = phone.connected(expiresAt=ends)
    assert 590 <= app.expires_in <= 600
    phone.world.sql("UPDATE openturn_auth.agent_keys SET created_at=now()-interval '2 days',expires_at=now()-interval '1 second'")
    assert ask(phone.app, app.access_token, 'tools/list').status_code == 401
    assert phone.renew(app.refresh_token, app.client).json() == {'error': 'invalid_grant'}


def test_turning_apps_off_stops_them_all_and_keeps_keys(phone):
    app, secret = phone.connected(), phone.make()
    waiting, verifier = phone.request()
    code = phone.code(waiting)
    phone.allow(False)
    assert ask(phone.app, app.access_token, 'tools/list').status_code == 401
    assert ask(phone.app, secret, 'tools/list').status_code == 200
    seen = phone.shown()
    assert seen['apps'] is False and [k['app'] for k in seen['keys']] == [False]
    assert [c['action'] for c in seen['changes'][:2]] == ['apps-off', 'key-cancelled']
    assert phone.answer('look', waiting).status_code == 409 and phone.answer('approve', waiting).status_code == 409
    phone.allow()
    phone.allow()  # Already on: nothing to record.
    assert [c['action'] for c in phone.shown()['changes'][:2]] == ['apps-on', 'apps-off']
    assert phone.redeem(waiting, verifier, code).json() == {'error': 'invalid_grant'}  # Nor does it come back.
    assert ask(phone.app, app.access_token, 'tools/list').status_code == 401


def test_an_app_stops_with_the_administrator_who_approved_it(phone):
    other = phone.office.admin()
    asked, verifier = phone.request()
    waiting, held = phone.request()
    r = phone.answer('approve', asked, other)
    app = phone.redeem(asked, verifier, parse_qs(urlsplit(r.json()['return']).query)['code'][0]).json()
    code = parse_qs(urlsplit(phone.answer('approve', waiting, other).json()['return']).query)['code'][0]
    assert ask(phone.app, app['access_token'], 'tools/list').status_code == 200
    assert phone.office.change(phone.admin, 'disable', member=phone.office.id(other.email)).status_code == 200
    assert ask(phone.app, app['access_token'], 'tools/list').status_code == 401
    assert phone.renew(app['refresh_token'], asked['client_id']).json() == {'error': 'invalid_grant'}
    assert phone.redeem(waiting, held, code).json() == {'error': 'invalid_grant'}


def test_apps_and_keys_share_one_limit(phone):
    for _ in range(18):
        phone.make()
    phone.connected()
    phone.code(phone.request()[0])  # On its way, so it counts.
    assert phone.answer('approve', phone.request()[0]).status_code == 409
    assert phone.change(phone.admin, 'create', name='x').status_code == 200


def test_the_token_address_speaks_oauth(phone):
    for fields, error in (({}, 'invalid_request'), ({'grant_type': 'password'}, 'unsupported_grant_type'),
                          ({'grant_type': 'refresh_token'}, 'invalid_request'), ({'grant_type': 'authorization_code', 'code': 'x'}, 'invalid_request')):
        r = phone.exchange(**fields)
        assert (r.status_code, r.json()) == (400, {'error': error})
    twice = phone.app.post('/connect/token', content='grant_type=refresh_token&grant_type=password', headers=FORM)
    assert twice.json() == {'error': 'invalid_request'}
    assert phone.app.post('/connect/token', content='%FF=\u00e9'.encode(), headers=FORM).status_code == 400
    assert phone.app.post('/connect/token', json={'grant_type': 'refresh_token'}).status_code == 415
    assert phone.app.post('/connect/token', data={}, headers={**FORM, 'Origin': 'https://evil.example.test'}).status_code == 403


def test_the_operator_can_stop_every_app_and_approval(phone):
    app = phone.connected()
    asked, verifier = phone.request()
    code = phone.code(asked)
    with phone.world.owner.engine.begin() as c:
        cancel_all(c)
    assert ask(phone.app, app.access_token, 'tools/list').status_code == 401
    assert phone.redeem(asked, verifier, code).json() == {'error': 'invalid_grant'}


def test_the_app_login_reaches_none_of_it_except_through_the_functions(phone):
    phone.connected()
    store = phone.world.store
    for statement in ('SELECT * FROM openturn_auth.agent_tokens', 'SELECT * FROM openturn_auth.agent_codes',
                      'INSERT INTO openturn_auth.agent_apps VALUES (gen_random_uuid(),gen_random_uuid())',
                      'SELECT openturn_auth.agent_app_stop(gen_random_uuid())'):
        with pytest.raises(DBAPIError) as stopped, store.engine.begin() as c:
            c.execute(text(statement))
        assert stopped.value.orig.sqlstate == '42501'
    with store.engine.begin() as c:
        assert c.execute(text("SELECT openturn_auth.agent_apps_set('x',false)")).scalar_one() == 'denied'
        assert c.execute(text("""SELECT openturn_auth.agent_app_approve('x',repeat('a',64),'n',repeat('b',64),'https://a.b',
            repeat('c',43),now()+interval '1 day','{read}')""")).scalar_one() == 'denied'
        assert c.execute(text("SELECT count(*) FROM openturn_auth.agent_apps_shown('x')")).scalar_one() == 0
        assert c.execute(text('SELECT openturn_auth.agent_token_key(:x)'), {'x': digest(ACCESS+'x'*43)}).scalar_one() is None


def test_renewing_using_and_cancelling_at_once_do_not_get_stuck(phone):
    for _ in range(4):
        app = phone.connected()
        key = phone.shown()['keys'][0]['id']
        phone.world.sql("UPDATE openturn_auth.agent_tokens SET used_at=now()-interval '2 minutes' WHERE refresh")  # So it stops.
        clients = [phone.world.client() for _ in range(3)]
        with ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(ask, clients[0], app.access_token, 'tools/list'), pool.submit(ask, clients[1], app.access_token, 'tools/list'),
                    pool.submit(clients[2].post, '/connect/token', data={'grant_type': 'refresh_token', 'refresh_token': app.refresh_token,
                                                                       'client_id': app.client}, headers=FORM),
                    pool.submit(phone.change, phone.admin, 'cancel', key=key)]
            assert all(job.result(20).status_code < 500 for job in jobs)
        assert ask(phone.app, app.access_token, 'tools/list').status_code == 401


@pytest.mark.server_roles
def test_stepping_back_stops_every_app(postgres_url):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    from backend.pg_config import local_engine, local_url
    name = 'openturn_disposable_apps_'+uid().replace('-', '')
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f'CREATE DATABASE {name}')
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.attributes['url'] = url
    engine = local_engine(url)
    try:
        command.upgrade(config, 'head')
        with engine.begin() as c:
            c.execute(text('SET session_replication_role=replica'))
            for app in (True, False):
                key = uid()
                c.execute(text("""INSERT INTO openturn_auth.agent_keys(key_id,tenant_id,workspace_id,actor_id,name,digest,expires_at)
                    VALUES (:key,gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),:name,:digest,now()+interval '1 day')"""),
                          {'key': key, 'name': 'app' if app else 'key', 'digest': digest(key)})
                if app:
                    c.execute(text("INSERT INTO openturn_auth.agent_tokens VALUES (:digest,:key,repeat('c',64),true,now())"),
                              {'key': key, 'digest': digest(uid())})
        command.downgrade(config, '0023')
        with engine.begin() as c:
            assert dict(c.execute(text('SELECT name,cancelled_at IS NULL FROM openturn_auth.agent_keys')).all()) == {'app': False, 'key': True}
            assert c.execute(text("SELECT count(*) FROM pg_proc WHERE proname LIKE 'agent_app%' OR proname LIKE 'agent_token%'")).scalar_one() == 0
        command.upgrade(config, 'head')
    finally:
        engine.dispose()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {name} WITH (FORCE)')
        admin.dispose()
