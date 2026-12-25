"""Secure-mode admission and session regression tests on explicit disposable PostgreSQL."""
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from cryptography.fernet import Fernet

from backend.app import create_app
from backend.auth import Auth, AuthConfig, digest
from backend.auth_provider import Identity
from backend.domain import RuleError, initial, uid
from backend.postgres import PostgresStore


def unit_app(store, auth, **kwargs):
    """Owner-backed auth unit tests inject SQL faults and control locks directly.
    Actual runtime privilege/RLS cases use create_app without this test-only mock.
    """
    from unittest.mock import patch
    with patch.object(auth, 'validate_runtime'):
        return create_app(store, auth=auth, **kwargs)


class Provider:
    issuer = 'http://127.0.0.1:55435/auth/v1'

    def __init__(self):
        self.subject, self.provider_session, self.factor = uid(), uid(), uid()
        self.aal, self.factors, self.failure = 'aal1', (), None
        self.renewals, self.signouts = 0, []

    def identity(self):
        if self.failure:
            raise RuleError('Authentication unavailable.', self.failure)
        return Identity(self.subject, self.provider_session, self.aal, int(time.time())+3600,
                        self.factors, 'test-access', 'test-refresh')

    def login(self, email, password):
        if password != 'correct-password':
            raise RuleError('Authentication failed.', 401)
        return self.identity()

    def renew(self, refresh):
        assert refresh == 'test-refresh'
        self.renewals += 1
        return self.identity()

    def logout(self, access, everywhere):
        self.signouts.append(everywhere)
        if self.failure:
            raise RuleError('Unavailable.', self.failure)

    def enroll(self, access):
        return {'factor': self.factor, 'secret': 'test-setup-secret'}

    def verify(self, access, factor, code, refresh):
        if factor != self.factor or code != '123456':
            raise RuleError('Wrong code.', 401)
        self.aal, self.factors = 'aal2', (self.factor,)
        return self.identity()


@pytest.fixture
def secured(postgres_url):
    store = PostgresStore(postgres_url, uid(), uid())
    store.import_fixture(initial(seed=False))
    provider = Provider()
    config = AuthConfig('http://127.0.0.1:4318', 'http://127.0.0.1:55435', provider.issuer,
                        'sb_publishable_disposable', (Fernet.generate_key().decode(),))
    auth = Auth(store, config, provider)
    actor = auth.provision(provider.subject, 'staff')
    app = unit_app(store, auth=auth)
    client = TestClient(app, base_url=config.origin)
    yield store, auth, provider, actor, client
    client.close()
    with store.engine.begin() as c:
        actors = c.execute(text('SELECT actor_id FROM openturn_auth.memberships WHERE tenant_id=:tenant_id '
                                'AND workspace_id=:workspace_id'), store.scope).scalars().all()
        c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id IN '
                       '(SELECT actor_id FROM openturn_auth.memberships WHERE tenant_id=:tenant_id '
                       'AND workspace_id=:workspace_id) OR actor_id IS NULL'), store.scope)
        c.execute(text('DELETE FROM openturn_auth.throttles'))
        with store.authorized(c, actor):
            with store.atomic() as (conn, _, _real):
                store._purge(conn, configuration=True)
                c.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                               'AND workspace_id=:workspace_id'), store.scope)
                c.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), store.scope)
        for identity in actors:
            c.execute(text('DELETE FROM openturn_auth.actors WHERE actor_id=:actor'), {'actor': identity})
    store.close()


def login(auth, client, password='correct-password'):
    csrf = client.get('/auth/csrf').json()['csrf']
    return client.post('/auth/login', headers={'Origin': auth.config.origin, 'x-openturn-csrf': csrf},
                       json={'email': 'operator@example.test', 'password': password})


def test_hosted_idle_budget_allows_bounded_multi_request_provider_refresh(secured, postgres_url, tmp_path, monkeypatch):
    """Use actual hosted timeout options on owned PG; TLS has its separate actual-image proof."""
    from unittest.mock import Mock

    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    from backend import runtime
    from backend.pg_config import local_url
    store, auth, provider, _actor, client = secured
    ca = tmp_path/'unit-ca.crt'
    ca.write_text('Public unit certificate placeholder; this test uses the owned local transport.')
    for key, value in [('OPENTURN_DB_HOST', 'pool.example.test'), ('OPENTURN_DB_NAME', 'postgres'),
                       ('OPENTURN_DB_CA', str(ca))]:
        monkeypatch.setenv(key, value)
    with monkeypatch.context() as patch:
        factory = Mock()
        patch.setattr(runtime, 'create_engine', factory)
        runtime.hosted_engine(URL.create('postgresql+psycopg', username='unit', password=uid(),
                                        host='pool.example.test', port=5432, database='postgres'))
    options = dict(factory.call_args.kwargs['connect_args'])
    options.pop('sslmode')
    options.pop('sslrootcert')
    store.close()
    store.engine = create_engine(local_url(postgres_url), connect_args=options)
    store.budget_engine = create_engine(local_url(postgres_url), connect_args=options)
    assert login(auth, client).status_code == 200
    with store.engine.begin() as c:
        c.execute(text('UPDATE openturn_auth.sessions SET provider_until=clock_timestamp()-interval \'1 second\' '
                       'WHERE actor_id=:actor'), {'actor': _actor})
    original = provider.renew

    def slow_refresh(token):
        # The provider can make several individually bounded five-second HTTP calls.
        time.sleep(10.2)
        return original(token)
    monkeypatch.setattr(provider, 'renew', slow_refresh)
    response = client.get('/auth/session')
    assert response.status_code == 200, 'A supported provider refresh must not lose its database transaction.'
    assert provider.renewals == 1


def headers(auth, client):
    return {'Origin': auth.config.origin, 'x-openturn-csrf': client.get('/auth/session').json()['csrf']}


def send(store, auth, client, kind='join', *, key=None, snapshot=None, **fields):
    state = snapshot or store.get()
    return client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': key or uid()},
                       json={'command': {'type': kind, **fields}, 'version': state['version'],
                             'session': state['session']})


def age(auth, client, expression):
    token = client.cookies.get(auth.config.cookie)
    with auth.database() as c:
        c.execute(text('UPDATE openturn_auth.sessions SET '+expression+' WHERE digest=:digest'),
                  {'digest': digest(token)})


@pytest.mark.parametrize('path', ['/api/state', '/api/slots'])
def test_anonymous_and_forged_browser_sessions_cannot_read(secured, path):
    store, auth, _, _, client = secured
    before = store.get()
    assert client.get(path).status_code == 401
    client.cookies.set(auth.config.cookie, 'forged-identity')
    assert client.get(path).status_code == 401
    assert store.get() == before


def test_login_rotates_cookie_and_tokens_are_encrypted_and_private(secured):
    _, auth, provider, actor, client = secured
    csrf = client.get('/auth/csrf').json()['csrf']
    before = client.cookies.get(auth.config.cookie)
    r = client.post('/auth/login', headers={'Origin': auth.config.origin, 'x-openturn-csrf': csrf},
                    json={'email': 'operator@example.test', 'password': 'correct-password'})
    assert r.status_code == 200
    after = client.cookies.get(auth.config.cookie)
    assert after != before and r.json()['actor'] == actor
    assert 'httponly' in r.headers['set-cookie'].lower()
    assert 'samesite=lax' in r.headers['set-cookie'].lower()
    assert r.headers['cache-control'] == 'no-store'
    with auth.database() as c:
        rows = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE actor_id=:actor'),
                         {'actor': actor}).mappings().all()
        assert len(rows) == 1
        assert rows[0]['digest'] == digest(after)
        assert 'test-access' not in rows[0]['tokens'] and 'test-refresh' not in rows[0]['tokens']
        assert auth.unseal(rows[0])['access'] == provider.identity().access
    body = client.get('/api/state').text
    assert all(secret not in body for secret in [after, 'test-access', 'test-refresh', 'csrf_digest', 'actorId'])
    assert client.get('/openapi.json').status_code == 404


@pytest.mark.parametrize('change', ['missing', 'wrong', 'origin', 'demo-header', 'form'])
def test_login_csrf_and_origin_are_enforced(secured, change):
    _, auth, _, _, client = secured
    csrf = client.get('/auth/csrf').json()['csrf']
    h = {'Origin': auth.config.origin, 'x-openturn-csrf': csrf}
    if change == 'missing':
        h.pop('x-openturn-csrf')
    if change == 'wrong':
        h['x-openturn-csrf'] = 'wrong'
    if change == 'origin':
        h['Origin'] = 'https://evil.example'
    if change == 'demo-header':
        h = {'Origin': auth.config.origin, 'x-openturn-demo': 'local'}
    r = (client.post('/auth/login', headers=h, data={'email': 'operator@example.test', 'password': 'correct-password'})
         if change == 'form' else client.post('/auth/login', headers=h,
         json={'email': 'operator@example.test', 'password': 'correct-password'}))
    assert r.status_code in {403, 415}


def test_unknown_identity_and_missing_membership_never_gain_access(secured):
    _, auth, provider, actor, client = secured
    original = provider.subject
    provider.subject = uid()
    assert login(auth, client).status_code == 403
    provider.subject = original
    with auth.database() as c:
        c.execute(text('DELETE FROM openturn_auth.memberships WHERE actor_id=:actor'), {'actor': actor})
    assert login(auth, client).status_code == 403
    # Restore membership so fixture owns cleanup.
    auth.provision(original, 'staff')


@pytest.mark.parametrize('kind', ['settings', 'lane', 'advance', 'reschedule', 'unknown', 'service_upsert', 'service_remove',
                                  'lane_upsert', 'lane_remove', 'limits'])
def test_staff_cannot_run_admin_or_demo_commands(secured, kind):
    store, auth, _, _, client = secured
    assert login(auth, client).status_code == 200
    before = store.get()
    payloads = {
        'settings': {'serviceId': 'check', 'name': 'Check', 'duration': 10, 'open': 8, 'close': 18},
        'lane': {'laneId': 'bay-1', 'staffed': False}, 'advance': {'minutes': 1}, 'unknown': {},
        'service_upsert': {'name': 'Brake check', 'duration': 20}, 'service_remove': {'serviceId': 'fit'},
        'lane_upsert': {'name': 'Bay 3'}, 'lane_remove': {'laneId': 'bay-2'}, 'limits': {'services': 20, 'bays': 12},
        # Moving a ticket to a booked time is demo-only until the guest/staff paths support it.
        'reschedule': {'ticketId': str(uuid.uuid4()), 'ticketVersion': 1, 'laneId': 'bay-1', 'at': 0},
    }
    assert send(store, auth, client, kind, **payloads[kind]).status_code == (422 if kind == 'unknown' else 403)
    assert store.get() == before


def test_an_admin_adds_changes_and_removes_services_and_bays(secured):
    store, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    assert login(auth, client).status_code == 200
    client.post('/auth/mfa/enroll', headers=headers(auth, client), json={})
    assert client.post('/auth/mfa/verify', headers=headers(auth, client),
                       json={'factor': provider.factor, 'code': '123456'}).status_code == 200

    def done(kind, **fields):
        r = send(store, auth, client, kind, **fields)
        assert r.status_code == 200, r.text
        return r.json()

    def stored(table, column):
        with store.engine.begin() as c:
            return set(c.execute(text(f'SELECT {column} FROM openturn.{table} WHERE tenant_id=:tenant_id '
                                      'AND workspace_id=:workspace_id'), store.scope).scalars())
    service = done('service_upsert', name='Brake check', duration=20)['serviceId']
    bay = done('lane_upsert', name='Bay 3')['laneId']
    done('lane_upsert', laneId=bay, name='Outdoor bay')
    done('service_upsert', serviceId=service, name='Brake check', description='', duration=25, enabled=False)
    state = store.get()
    assert {'id': service, 'name': 'Brake check', 'description': '', 'duration': 25, 'enabled': False} in state['services']
    assert [x['id'] for x in state['lanes']] == ['bay-1', 'bay-2', bay] and state['lanes'][-1]['name'] == 'Outdoor bay'
    assert service in stored('services', 'service_id') and bay in stored('resources', 'resource_id')
    # A new service takes tickets like any other.
    done('service_upsert', serviceId=service, name='Brake check', description='', duration=25, enabled=True)
    assert done('join', serviceId=service, source='desk')['ticketId']
    refused = send(store, auth, client, 'service_remove', serviceId=service)
    assert refused.status_code == 409 and 'Turn it off instead' in refused.json()['error']
    done('service_remove', serviceId='fit')
    done('lane_remove', laneId=bay)
    assert stored('services', 'service_id') == {'tune', 'check', service}
    assert stored('resources', 'resource_id') == {'bay-1', 'bay-2'}
    assert [x['id'] for x in store.get()['lanes']] == ['bay-1', 'bay-2']
    # The administrator raises the limits, and the desk is told the new ones.
    assert client.get('/api/state').json()['limits'] == {'services': 8, 'bays': 6}
    with store.engine.begin() as c:  # This fixture is a workspace with an end date; a business has none.
        c.execute(text("UPDATE openturn.workspaces SET clock_policy='real',expires_at=NULL WHERE tenant_id=:tenant_id "
                       'AND workspace_id=:workspace_id'), store.scope)
    done('limits', services=9, bays=7)
    assert client.get('/api/state').json()['limits'] == {'services': 9, 'bays': 7}
    for n in range(6):
        done('service_upsert', name=f'Extra {n}', duration=10)
    full = send(store, auth, client, 'service_upsert', name='One too many', duration=10)
    assert full.status_code == 409 and full.json()['error'] == 'You can have up to 9 services.'


@pytest.mark.parametrize('role', ['staff', 'admin'])
def test_lifecycle_routes_unavailable_even_with_demo_header(secured, role):
    store, auth, provider, _, client = secured
    auth.provision(provider.subject, role)
    assert login(auth, client).status_code == 200
    before = store.get()
    for path in ['/api/reset', '/api/expire']:
        assert client.post(path, headers={**headers(auth, client), 'x-openturn-demo': 'local'},
                           json={'seed': True} if path.endswith('reset') else {}).status_code == 403
    assert store.get() == before


def test_admin_mfa_enrollment_verification_and_fixation(secured):
    store, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    r = login(auth, client)
    assert r.json()['mfaRequired'] is True
    old_token = client.cookies.get(auth.config.cookie)
    assert client.get('/api/state').status_code == 403
    assert send(store, auth, client, 'join', serviceId='check').status_code == 403
    enrolled = client.post('/auth/mfa/enroll', headers=headers(auth, client), json={}).json()
    assert enrolled['secret'] == 'test-setup-secret'
    assert client.post('/auth/mfa/verify', headers=headers(auth, client),
                       json={'factor': provider.factor, 'code': '000000'}).status_code == 400
    r = client.post('/auth/mfa/verify', headers=headers(auth, client),
                    json={'factor': provider.factor, 'code': '123456'})
    assert r.status_code == 200 and not r.json()['mfaRequired']
    assert client.cookies.get(auth.config.cookie) != old_token
    assert send(store, auth, client, 'lane', laneId='bay-2', staffed=False).status_code == 200
    with pytest.raises(RuleError) as e:
        auth.info(old_token)
    assert e.value.status == 401


@pytest.mark.parametrize('expression', ["activity_at=clock_timestamp()-interval '31 minutes'",
                                      "created_at=clock_timestamp()-interval '9 hours', "
                                      "expires_at=clock_timestamp()-interval '1 hour'"])
def test_idle_and_absolute_expiry_fail_closed(secured, expression):
    store, auth, _, _, client = secured
    assert login(auth, client).status_code == 200
    before = store.get()
    age(auth, client, expression)
    assert client.get('/api/state').status_code == 401
    assert client.post('/auth/activity', headers={'Origin': auth.config.origin, 'x-openturn-csrf': 'bad'},
                       json={}).status_code in {401, 403}
    assert store.get() == before


def test_polling_and_refresh_do_not_extend_idle_or_absolute_deadlines(secured):
    _, auth, provider, _, client = secured
    login(auth, client)
    age(auth, client, "activity_at=clock_timestamp()-interval '20 minutes', provider_until=clock_timestamp()")
    with auth.database() as c:
        before = c.execute(text('SELECT activity_at,expires_at FROM openturn_auth.sessions WHERE digest=:digest'),
                           {'digest': digest(client.cookies.get(auth.config.cookie))}).one()
    assert client.get('/api/state').status_code == 200
    assert client.get('/auth/session').status_code == 200
    assert provider.renewals == 1
    with auth.database() as c:
        after = c.execute(text('SELECT activity_at,expires_at FROM openturn_auth.sessions WHERE digest=:digest'),
                          {'digest': digest(client.cookies.get(auth.config.cookie))}).one()
    assert before == after
    assert client.post('/auth/activity', headers=headers(auth, client), json={}).status_code == 200
    with auth.database() as c:
        activity, absolute = c.execute(text('SELECT activity_at,expires_at FROM openturn_auth.sessions WHERE digest=:d'),
                                      {'d': digest(client.cookies.get(auth.config.cookie))}).one()
    assert activity > before.activity_at and absolute == before.expires_at


@pytest.mark.parametrize('status', [401, 503])
def test_provider_rejection_or_outage_at_renewal_never_authorizes(secured, status):
    store, auth, provider, _, client = secured
    login(auth, client)
    provider.failure = status
    assert client.get('/api/state').status_code == 200  # Still within verified window.
    age(auth, client, 'provider_until=clock_timestamp()')
    before = store.get()
    r = client.get('/api/state')
    assert r.status_code == status
    assert 'test-refresh' not in r.text
    assert store.get() == before


def test_logout_all_devices_and_provider_outage(secured):
    _, auth, provider, _, client = secured
    login(auth, client)
    other = TestClient(client.app, base_url=auth.config.origin)
    login(auth, other)
    assert other.get('/api/state').status_code == 200
    provider.failure = 503
    r = client.post('/auth/logout-all', headers=headers(auth, client), json={})
    assert r.json() == {'ok': True, 'providerSignOutPending': True}
    assert other.get('/api/state').status_code == 401
    assert provider.signouts == [True]
    other.close()


def test_revocation_role_changes_and_actor_bound_receipts(secured):
    store, auth, provider, _, client = secured
    login(auth, client)
    key, state = uid(), store.get()
    first = send(store, auth, client, key=key, snapshot=state, serviceId='check')
    assert first.status_code == 200
    assert send(store, auth, client, key=key, snapshot=state, serviceId='check').json() == first.json()
    other_provider = Provider()
    other_auth = Auth(store, auth.config, other_provider)
    other_auth.provision(other_provider.subject, 'staff')
    other = TestClient(unit_app(store, auth=other_auth), base_url=auth.config.origin)
    login(other_auth, other)
    assert send(store, other_auth, other, key=key, snapshot=state, serviceId='check').status_code == 409
    auth.provision(provider.subject, 'admin')  # Revoke old sessions; new admin login must satisfy MFA.
    assert client.get('/api/state').status_code == 401
    r = client.post('/api/command', headers={'Origin': auth.config.origin, 'x-openturn-csrf': 'old',
                                          'idempotency-key': key},
                    json={'command': {'type': 'join', 'serviceId': 'check'},
                          'version': state['version'], 'session': state['session']})
    assert r.status_code == 401
    assert len(store.get()['tickets']) == 1
    other.close()


def test_renewal_serialized_across_independent_auth_instances(secured):
    store, auth, provider, _, client = secured
    login(auth, client)
    token = client.cookies.get(auth.config.cookie)
    age(auth, client, 'provider_until=clock_timestamp()')
    other_store = PostgresStore(store.engine.url.render_as_string(hide_password=False),
                                store.scope['tenant_id'], store.scope['workspace_id'])
    other_auth = Auth(other_store, auth.config, provider)
    try:
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda a: a.info(token), [auth, other_auth]))
        assert all(x['role'] == 'staff' for x in results)
        assert provider.renewals == 1
    finally:
        other_store.close()


def test_csrf_throttle_validation_and_secure_cookie_config(secured):
    _, auth, _, _, client = secured
    for _ in range(10):
        assert login(auth, client, 'wrong-password').status_code == 401
    assert login(auth, client).status_code == 429
    csrf = client.get('/auth/csrf').json()['csrf']
    r = client.post('/auth/login', headers={'Origin': auth.config.origin, 'x-openturn-csrf': csrf},
                    json={'email': 'x', 'password': 'private-password'})
    assert r.status_code == 422 and 'private-password' not in r.text
    assert replace(auth.config, origin='https://openturn.example').cookie.startswith('__Host-')


@pytest.mark.parametrize('kwargs', [{'origin': 'http://public.example'}, {'origin': 'https://example.test/path'},
                                  {'provider_url': 'http://external.example'},
                                  {'publishable_key': 'sb_secret_private'}, {'encryption_keys': ()}])
def test_insecure_or_incomplete_configuration_is_rejected(kwargs):
    values = dict(origin='http://127.0.0.1:4318', provider_url='http://127.0.0.1:55435',
                  issuer=Provider.issuer, publishable_key='sb_publishable_disposable',
                  encryption_keys=(Fernet.generate_key().decode(),))
    values.update(kwargs)
    with pytest.raises(ValueError):
        AuthConfig(**values)


def test_secure_mode_never_opens_default_sqlite(monkeypatch):
    monkeypatch.setenv('OPENTURN_AUTH_MODE', 'secure')
    monkeypatch.delenv('OPENTURN_STORE', raising=False)
    with pytest.raises(ValueError, match='PostgreSQL'):
        create_app()


def wait_blocked(store, waiter, holder):
    deadline = time.monotonic()+4
    while time.monotonic() < deadline:
        with store.engine.connect() as c:
            blocked = c.execute(text('SELECT :holder=ANY(pg_blocking_pids(:waiter))'),
                                {'holder': holder.backend_pid, 'waiter': waiter.backend_pid}).scalar_one()
        if blocked:
            return
        time.sleep(.01)
    raise AssertionError('Expected independent PostgreSQL worker lock wait was not observed')


@pytest.mark.parametrize('first', ['command', 'revoke'])
def test_revocation_and_command_admission_race_across_processes(secured, first):
    from auth_workers import AuthWorker

    store, auth, provider, _, client = secured
    login(auth, client)
    cookie = client.cookies.get(auth.config.cookie)
    state = store.get()
    request = {'op': 'command', 'key': uid(), 'json': {'command': {'type': 'join', 'serviceId': 'check'},
               'version': state['version'], 'session': state['session']}}
    workers = []
    try:
        workers = [AuthWorker(store, auth, provider, cookie) for _ in range(2)]
        assert workers[0].pid != workers[1].pid
        leader, follower = workers
        leader.prepare({**(request if first == 'command' else {'op': 'revoke'}), 'hold': True})
        leader.start()
        leader.receive('held')
        follower.prepare({'op': 'revoke'} if first == 'command' else request)
        follower.start()
        wait_blocked(store, follower, leader)
        leader.resume()
        a, b = leader.receive(), follower.receive()
        assert a['status'] == 200
        assert b['status'] == (200 if first == 'command' else 401)
        assert len(store.get()['tickets']) == (1 if first == 'command' else 0)
        assert client.get('/api/state').status_code == 401
    finally:
        for worker in workers:
            worker.close()


def test_refresh_rotation_across_processes_has_one_provider_call(secured):
    from auth_workers import AuthWorker

    store, auth, provider, _, client = secured
    login(auth, client)
    age(auth, client, 'provider_until=clock_timestamp()')
    cookie = client.cookies.get(auth.config.cookie)
    workers = []
    try:
        workers = [AuthWorker(store, auth, provider, cookie) for _ in range(2)]
        for worker in workers:
            worker.prepare({'op': 'session'})
        for worker in workers:
            worker.start()
        results = [worker.receive() for worker in workers]
        assert all(r['status'] == 200 for r in results)
        assert sum(r['renewals'] for r in results) == 1
    finally:
        for worker in workers:
            worker.close()


@pytest.mark.parametrize('kind', sorted(['join', 'book', 'call', 'checkin', 'start', 'complete', 'cancel', 'noshow']))
def test_every_desk_command_is_admitted_for_staff(secured, kind):
    store, auth, _, _, client = secured
    assert login(auth, client).status_code == 200
    r = send(store, auth, client, kind)
    # Missing domain fields may fail validation; they must reach the domain boundary, not role denial.
    assert r.status_code not in {401, 403, 500}


def test_current_membership_downgrade_and_disable_are_enforced_before_replay(secured):
    store, auth, provider, actor, client = secured
    auth.provision(provider.subject, 'admin')
    login(auth, client)
    client.post('/auth/mfa/verify', headers=headers(auth, client),
                json={'factor': provider.factor, 'code': '123456'})
    key, state = uid(), store.get()
    assert send(store, auth, client, 'lane', key=key, snapshot=state, laneId='bay-2', staffed=False).status_code == 200
    # Even a direct server-owned role update cannot leave a stale JWT role authorized.
    with auth.database() as c:
        c.execute(text("UPDATE openturn_auth.memberships SET role='staff' WHERE actor_id=:actor"), {'actor': actor})
    before = store.get()
    assert send(store, auth, client, 'lane', key=key, snapshot=state, laneId='bay-2', staffed=False).status_code == 403
    assert store.get() == before
    with auth.database() as c:
        c.execute(text('UPDATE openturn_auth.actors SET enabled=false WHERE actor_id=:actor'), {'actor': actor})
    assert client.get('/api/state').status_code == 401


def test_https_cookie_and_mfa_pending_expiry_restart(secured):
    store, auth, provider, _, client = secured
    secure_auth = Auth(store, replace(auth.config, origin='https://127.0.0.1:4328'), provider)
    secure_client = TestClient(unit_app(store, auth=secure_auth), base_url=secure_auth.config.origin)
    r = login(secure_auth, secure_client)
    assert r.status_code == 200
    assert '__Host-openturn-session=' in r.headers['set-cookie']
    assert '; Secure' in r.headers['set-cookie'] and '; HttpOnly' in r.headers['set-cookie']
    secure_client.close()
    auth.provision(provider.subject, 'admin')
    assert login(auth, client).json()['mfaRequired']
    age(auth, client, "admission_at=clock_timestamp()-interval '6 minutes'")
    assert client.get('/auth/session').status_code == 401
    # Bootstrap removes timed-out MFA sessions, allowing a clean login rather than stranding the cookie.
    assert login(auth, client).status_code == 200


def test_session_token_ciphertext_cannot_be_swapped_between_actors(secured):
    _, auth, provider, actor, client = secured
    login(auth, client)
    with auth.database() as c:
        row = dict(c.execute(text('SELECT * FROM openturn_auth.sessions WHERE actor_id=:actor'),
                             {'actor': actor}).mappings().one())
    row['actor_id'] = uid()
    with pytest.raises(RuleError) as error:
        auth.unseal(row)
    assert error.value.status == 401


def test_absolute_expiry_during_provider_renewal_rejects_admission(secured):
    store, auth, provider, _, client = secured
    login(auth, client)
    original = provider.renew

    def delayed(refresh):
        time.sleep(.2)
        return original(refresh)

    provider.renew = delayed
    age(auth, client, "expires_at=clock_timestamp()+interval '100 milliseconds',provider_until=clock_timestamp()")
    before = store.get()
    assert client.get('/api/state').status_code == 401
    assert store.get() == before


def test_absolute_expiry_while_waiting_for_workspace_rejects_command(secured):
    from auth_workers import AuthWorker

    store, auth, provider, _, client = secured
    login(auth, client)
    state = store.get()
    worker = AuthWorker(store, auth, provider, client.cookies.get(auth.config.cookie))
    try:
        worker.prepare({'op': 'command', 'key': uid(), 'json': {'command': {'type': 'join', 'serviceId': 'check'},
                        'version': state['version'], 'session': state['session']}})
        with store.engine.begin() as c:
            c.execute(text('SELECT * FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                           'AND workspace_id=:workspace_id FOR UPDATE'), store.scope)
            holder_pid = c.execute(text('SELECT pg_backend_pid()')).scalar_one()
            # Long enough for a slow machine to reach the lock first, and shorter than the wait for a lock may last.
            age(auth, client, "expires_at=clock_timestamp()+interval '3 seconds'")
            expired = time.monotonic()+3.1
            worker.start()
            class Holder:
                backend_pid = holder_pid
            wait_blocked(store, worker, Holder())
            time.sleep(max(0, expired-time.monotonic()))
        assert worker.receive()['status'] == 401
        assert store.get() == state
    finally:
        worker.close()


def test_emergency_revoke_all_and_encryption_key_rotation(secured):
    store, auth, _, _, client = secured
    assert login(auth, client).status_code == 200
    old = client.cookies.get(auth.config.cookie)
    assert auth.revoke_all() == 1
    assert client.get('/api/state').status_code == 401
    new = Auth(store, replace(auth.config, encryption_keys=(Fernet.generate_key().decode(),
                                                           *auth.config.encryption_keys)), auth.provider)
    with pytest.raises(RuleError):
        new.info(old)
    rotated = TestClient(unit_app(store, auth=new), base_url=new.config.origin)
    assert login(new, rotated).status_code == 200
    assert rotated.get('/api/state').status_code == 200
    rotated.close()


def test_admin_factor_removal_is_enforced_at_provider_renewal(secured):
    _, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    login(auth, client)
    assert client.post('/auth/mfa/verify', headers=headers(auth, client),
                       json={'factor': provider.factor, 'code': '123456'}).status_code == 200
    provider.factors = ()  # Simulate a provider-side factor change while an old AAL2 claim remains.
    age(auth, client, 'provider_until=clock_timestamp()')
    assert client.get('/api/state').status_code == 403
    assert client.get('/auth/session').json()['mfaRequired'] is True
