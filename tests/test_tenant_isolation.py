"""Two-tenant admission and actual non-owner PostgreSQL isolation regressions."""
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import Provider, headers, login, unit_app

from backend.app import create_app
from backend.auth import Auth, AuthConfig, digest
from backend.domain import initial, uid
from backend.pg_config import local_engine, local_url
from backend.postgres import PostgresStore


@pytest.fixture
def tenants(postgres_url):
    workspace = uid()  # Full scope is the identity: tenant-local IDs may deliberately overlap.
    a, b = [PostgresStore(postgres_url, uid(), workspace) for _ in range(2)]
    for store, name in [(a, 'Tenant A'), (b, 'Tenant B')]:
        store.import_fixture(initial(), tenant_name=name)
        state = store.get()
        store.command({'type': 'join', 'serviceId': 'check'}, 'fixture-retry', state['version'], state['session'])
    provider = Provider()
    from cryptography.fernet import Fernet
    config = AuthConfig('http://127.0.0.1:4328', 'http://127.0.0.1:55435', provider.issuer,
                        'sb_publishable_disposable', (Fernet.generate_key().decode(),))
    admin = Auth(a, config, provider)
    actor = admin.provision(provider.subject, 'staff')
    Auth(b, config, provider).provision(provider.subject, 'admin')
    auth = Auth(a, config, provider)
    client = TestClient(unit_app(a, auth=auth), base_url=config.origin)
    yield a, b, auth, provider, actor, client
    client.close()
    with a.engine.begin() as c:
        c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id=:actor'), {'actor': actor})
    for store in [a, b]:
        with store.engine.begin() as own, store.authorized(own, actor):
            with store.atomic() as (conn, _, _):
                store._purge(conn, configuration=True)
                conn.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id'), store.scope)
                conn.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), store.scope)
    with a.engine.begin() as c:
        c.execute(text('DELETE FROM openturn_auth.actors WHERE actor_id=:actor'), {'actor': actor})
        c.execute(text('DELETE FROM openturn_auth.throttles'))
    a.close()
    b.close()


def choose(auth, client, store):
    return client.post('/auth/workspace', headers=headers(auth, client), json=store.scope)


def test_multi_membership_login_has_no_implicit_workspace(tenants):
    a, b, auth, _, _, client = tenants
    response = login(auth, client)
    assert response.status_code == 200
    info = response.json()
    assert info['workspaceRequired'] and info['scope'] is None and info['role'] is None
    assert {x['name'] for x in info['workspaces']} == {'Tenant A', 'Tenant B'}
    assert client.get('/api/state').status_code == 403
    assert choose(auth, client, a).status_code == 200
    assert client.get('/auth/session').json()['scope'] == a.scope
    assert client.get('/api/state').status_code == 200


def test_scope_switch_rotates_cookie_preserves_deadlines_and_requires_target_mfa(tenants):
    a, b, auth, _, _, client = tenants
    assert login(auth, client).status_code == 200
    assert choose(auth, client, a).status_code == 200
    before = client.get('/auth/session').json()
    cookie = client.cookies.get(auth.config.cookie)
    response = choose(auth, client, b)
    assert response.status_code == 200
    info = response.json()
    assert info['scope'] == b.scope and info['role'] == 'admin' and info['mfaRequired']
    assert info['expiresAt'] == before['expiresAt'] and info['idleAt'] == before['idleAt']
    assert client.cookies.get(auth.config.cookie) != cookie and info['csrf'] != before['csrf']
    assert client.get('/api/state').status_code == 403


def test_foreign_workspace_selection_and_body_scope_cannot_redirect_a_command(tenants):
    a, b, auth, _, _, client = tenants
    assert login(auth, client).status_code == 200
    assert choose(auth, client, a).status_code == 200
    before = b.get()
    denied = client.post('/auth/workspace', headers=headers(auth, client),
                         json={'tenant_id': uid(), 'workspace_id': uid()})
    assert denied.status_code == 403
    state = client.get('/api/state').json()
    response = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': uid()},
        json={'command': {'type': 'join', 'serviceId': 'check', **b.scope},
              'version': state['version'], 'session': state['session']})
    assert response.status_code == 422
    assert b.get() == before


def test_pending_selection_cannot_outlive_five_minutes_or_be_revived_by_activity(tenants):
    _, _, auth, _, _, client = tenants
    assert login(auth, client).status_code == 200
    with auth.database() as c:
        c.execute(text("UPDATE openturn_auth.sessions SET admission_at=admission_at-interval '6 minutes' WHERE digest=:d"),
                  {'d': digest(client.cookies.get(auth.config.cookie))})
    assert client.post('/auth/activity', headers={'Origin': auth.config.origin,
        'x-openturn-csrf': auth.csrf(client.cookies.get(auth.config.cookie))}, json={}).status_code == 401


@pytest.fixture
def restricted(tenants, postgres_url):
    a, _, auth, _, actor, _ = tenants
    name, password = 'openturn_test_api_'+uid().replace('-', ''), secrets.token_hex(24)
    owner = local_engine(postgres_url)
    with owner.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
        c.exec_driver_sql(f'GRANT openturn_api TO {name}')
    url = local_url(postgres_url).set(username=name, password=password).render_as_string(hide_password=False)
    store = PostgresStore(url, **a.scope)
    service = Auth(store, auth.config, auth.provider)
    client = TestClient(create_app(store, auth=service), base_url=auth.config.origin)
    yield store, service, client
    client.close()
    store.close()
    with owner.begin() as c:
        c.exec_driver_sql(f'DROP ROLE {name}')
    owner.dispose()


def test_actual_restricted_runtime_full_login_and_scope_admission(tenants, restricted):
    a, b, _, _, _, _ = tenants
    store, auth, client = restricted
    auth.validate_runtime()
    assert login(auth, client).status_code == 200
    assert choose(auth, client, a).status_code == 200
    response = client.get('/api/state')
    assert response.status_code == 200
    state = response.json()
    before = b.get()
    result = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': 'same-key'},
        json={'command': {'type': 'join', 'serviceId': 'check'}, 'version': state['version'], 'session': state['session']})
    assert result.status_code == 200
    assert b.get() == before
    with store.engine.begin() as c:
        assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0


def test_owner_cannot_be_a_secure_runtime(tenants):
    with pytest.raises(ValueError, match='runtime'):
        tenants[2].validate_runtime()


def context(c, scope, actor):
    c.execute(text("""SELECT set_config('openturn.actor_id',:actor,true),
        set_config('openturn.tenant_id',:tenant_id,true),
        set_config('openturn.workspace_id',:workspace_id,true)"""), {**scope, 'actor': actor})


BUSINESS = ('workspaces','services','resources','tickets','reservations',
            'active_sessions','events','command_receipts')


@pytest.mark.parametrize('table', BUSINESS)
def test_rls_blocks_foreign_reads_updates_and_deletes_even_without_app_filters(tenants, restricted, table):
    a, b, _, _, actor, _ = tenants
    store, _, _ = restricted
    before = b.get()
    with store.engine.begin() as c:
        context(c, a.scope, actor)
        assert c.execute(text(f'SELECT count(*) FROM openturn.{table}')).scalar_one() > 0
        assert c.execute(text(f'SELECT count(*) FROM openturn.{table} WHERE tenant_id=:tenant_id'),
                         b.scope).scalar_one() == 0
        assert c.execute(text(f'UPDATE openturn.{table} SET workspace_id=workspace_id WHERE tenant_id=:tenant_id'),
                         b.scope).rowcount == 0
        if table != 'workspaces':  # No runtime DELETE grant exists on workspace metadata.
            assert c.execute(text(f'DELETE FROM openturn.{table} WHERE tenant_id=:tenant_id'), b.scope).rowcount == 0
    assert b.get() == before


@pytest.mark.parametrize('table', BUSINESS)
def test_rls_rejects_cross_scope_insert_and_row_reassignment(tenants, restricted, table):
    a, b, _, _, actor, _ = tenants
    store, _, _ = restricted
    with pytest.raises(DBAPIError) as update_error, store.engine.begin() as c:
        context(c, a.scope, actor)
        c.execute(text(f'UPDATE openturn.{table} SET tenant_id=:tenant_id,workspace_id=:workspace_id'), b.scope)
    assert update_error.value.orig.sqlstate == '42501'
    with pytest.raises(DBAPIError) as insert_error, store.engine.begin() as c:
        context(c, a.scope, actor)
        # Use the owner solely to construct a correctly typed foreign row; the INSERT
        # is performed by a real restricted login and must fail before any commit.
        with b.engine.connect() as owner:
            row = owner.execute(text(f'SELECT * FROM openturn.{table} WHERE tenant_id=:tenant_id LIMIT 1'),
                                b.scope).mappings().one()
        columns = ','.join(row)
        from psycopg.types.json import Jsonb
        params = {k: Jsonb(v) if isinstance(v, dict) else v for k, v in row.items()}
        c.execute(text(f"INSERT INTO openturn.{table} ({columns}) VALUES ({','.join(':'+k for k in row)})"), params)
    assert insert_error.value.orig.sqlstate == '42501'


@pytest.mark.parametrize('field,value', [('actor_id',''),('actor_id','malformed'),('actor_id',None),
                                        ('tenant_id','malformed'),('workspace_id','')])
def test_missing_or_malformed_context_fails_closed(tenants, restricted, field, value):
    a, _, _, _, actor, _ = tenants
    store, _, _ = restricted
    with store.engine.begin() as c:
        context(c, a.scope, actor)
        c.execute(text("SELECT set_config(:field,:value,true)"), {'field': 'openturn.'+field, 'value': value or ''})
        assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0


def test_pool_commit_rollback_and_savepoint_do_not_leak_scope(tenants, restricted):
    a, b, _, _, actor, _ = tenants
    store, _, _ = restricted
    for scope in [a.scope, b.scope, a.scope]:
        with store.engine.begin() as c:
            context(c, scope, actor)
            assert str(c.execute(text('SELECT DISTINCT tenant_id FROM openturn.tickets')).scalar_one()) == scope['tenant_id']
        with store.engine.begin() as c:
            assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0
    with store.engine.connect() as c:
        tx = c.begin()
        context(c, a.scope, actor)
        tx.rollback()
        assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0
        c.rollback()
        with c.begin():
            savepoint = c.begin_nested()
            context(c, a.scope, actor)
            savepoint.rollback()
            assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0


@pytest.mark.parametrize('sql', [
    'TRUNCATE openturn.tickets',
    "UPDATE openturn.tenants SET name='forbidden'",
    'DELETE FROM openturn.tenants',
    "INSERT INTO openturn.tenants(tenant_id,name) VALUES (gen_random_uuid(),'forbidden')",
    'ALTER TABLE openturn.tickets DISABLE ROW LEVEL SECURITY',
    'CREATE TABLE openturn.forbidden (id int)',
    'SET ROLE openturn_maintenance',
    "UPDATE openturn_auth.memberships SET role='admin'",
    'UPDATE openturn_auth.actors SET enabled=false',
    'UPDATE openturn_auth.actors SET actor_id=actor_id',
    "UPDATE openturn.alembic_version SET version_num='bad'",
])
def test_api_role_cannot_gain_operator_or_worker_privileges(restricted, sql):
    store, _, _ = restricted
    with pytest.raises(DBAPIError), store.engine.begin() as c:
        c.exec_driver_sql(sql)


@pytest.mark.parametrize('kind', ['cancel','checkin','start','complete','noshow'])
def test_foreign_ticket_commands_never_read_or_write_another_tenant(tenants, restricted, kind):
    a, b, _, _, _, _ = tenants
    _, auth, client = restricted
    assert login(auth, client).status_code == 200
    assert choose(auth, client, a).status_code == 200
    original_a, original_b = a.get(), b.get()
    ticket = original_b['tickets'][0]
    response = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': uid()},
        json={'command': {'type': kind, 'ticketId': ticket['id'], 'ticketVersion': ticket['version']},
              'version': original_a['version'], 'session': original_a['session']})
    assert response.status_code == 404
    assert a.get() == original_a and b.get() == original_b


def test_two_tenants_have_independent_receipts_events_and_roles(tenants, restricted):
    a, b, _, provider, _, _ = tenants
    _, auth, client = restricted
    provider.aal, provider.factors = 'aal2', (provider.factor,)
    assert login(auth, client).status_code == 200
    results = []
    for target, other, role in [(a,b,'staff'),(b,a,'admin')]:
        info = choose(auth, client, target).json()
        assert info['role'] == role
        before = other.get()
        state = client.get('/api/state').json()
        assert state['session'] == target.get()['session']
        response = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': 'overlap'},
            json={'command': {'type': 'join', 'serviceId': 'check'}, 'version': state['version'], 'session': state['session']})
        assert response.status_code == 200
        results.append(response.json()['ticketId'])
        replay = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': 'overlap'},
            json={'command': {'type': 'join', 'serviceId': 'check'}, 'version': state['version'], 'session': state['session']})
        assert replay.json() == response.json()
        assert other.get() == before
        state = client.get('/api/state').json()
        changed = client.post('/api/command', headers={**headers(auth, client), 'idempotency-key': uid()},
            json={'command': {'type': 'lane', 'laneId': 'bay-2', 'staffed': True},
                  'version': state['version'], 'session': state['session']})
        assert changed.status_code == (200 if role == 'admin' else 403)
    assert results[0] != results[1]


def test_removed_membership_and_scope_forgery_cannot_replay_a_receipt(tenants, restricted):
    a, b, _, _, actor, _ = tenants
    store, auth, client = restricted
    assert login(auth, client).status_code == 200
    assert choose(auth, client, a).status_code == 200
    state = client.get('/api/state').json()
    body = {'command': {'type': 'join', 'serviceId': 'check'}, 'version': state['version'], 'session': state['session']}
    csrf = headers(auth, client)
    assert client.post('/api/command', headers={**csrf, 'idempotency-key': 'replay'}, json=body).status_code == 200
    with a.engine.begin() as c:
        c.execute(text('DELETE FROM openturn_auth.memberships WHERE actor_id=:actor AND tenant_id=:tenant_id'),
                  {**a.scope, 'actor': actor})
    before = a.get()
    assert client.post('/api/command', headers={**csrf, 'idempotency-key': 'replay'}, json=body).status_code == 403
    assert client.get('/api/state?tenant_id='+b.scope['tenant_id']).status_code == 422
    with store.engine.begin() as c:
        context(c, a.scope, actor)
        assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0
    assert a.get() == before


def test_actual_maintenance_role_cleans_only_expired_workspace_without_auth_access(tenants, postgres_url):
    from backend.maintenance import Maintenance
    a, b, _, _, _, _ = tenants
    name, password = 'openturn_test_worker_'+uid().replace('-', ''), secrets.token_hex(24)
    with a.engine.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
        c.exec_driver_sql(f'GRANT openturn_maintenance TO {name}')
        c.execute(text("UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval '1 second' "
                       'WHERE tenant_id=:tenant_id'), a.scope)
    worker = Maintenance(local_url(postgres_url).set(username=name,password=password).render_as_string(hide_password=False))
    before_b = b.get()
    try:
        with worker.engine.begin() as c:
            context(c, a.scope, uid())
            assert c.execute(text('UPDATE openturn.workspaces SET version=version WHERE tenant_id=:tenant_id'),
                             b.scope).rowcount == 0
        assert worker.sweep() >= 1
        assert worker.sweep() == 0
        assert a.get()['expired'] and not a.get()['tickets'] and not a.get()['events'] and not a.get()['receipts']
        assert b.get() == before_b
        for sql in ('SELECT tokens FROM openturn_auth.sessions', 'SET ROLE openturn_api',
                    "UPDATE openturn_auth.memberships SET role='admin'"):
            with pytest.raises(DBAPIError), worker.engine.begin() as c:
                c.exec_driver_sql(sql)
    finally:
        worker.close()
        with a.engine.begin() as c:
            c.exec_driver_sql(f'DROP ROLE {name}')


def test_two_restricted_processes_use_session_scope_instead_of_constructor_scope(tenants, restricted):
    from auth_workers import AuthWorker
    a, b, _, provider, _, _ = tenants
    store, auth, first = restricted
    provider.aal, provider.factors = 'aal2', (provider.factor,)
    assert login(auth, first).status_code == 200
    assert choose(auth, first, a).status_code == 200
    second = TestClient(first.app, base_url=auth.config.origin)
    workers = []
    try:
        assert login(auth, second).status_code == 200
        assert choose(auth, second, b).status_code == 200
        for client in [first, second]:
            workers.append(AuthWorker(store, auth, provider, client.cookies.get(auth.config.cookie)))
        for worker, target in zip(workers, [a,b], strict=True):
            state = target.get()
            worker.pipe.send({'op': 'command','key': 'cross-process-overlap',
                'json': {'command': {'type': 'join','serviceId': 'check'},
                         'version': state['version'],'session': state['session']}})
        for worker in workers:
            worker.receive('ready')
            worker.pipe.send('go')
        results = [w.receive('response') for w in workers]
        assert all(r['status'] == 200 for r in results)
        for result, target in zip(results, [a,b], strict=True):
            assert result['body']['ticketId'] in {t['id'] for t in target.get()['tickets']}
    finally:
        for worker in workers:
            worker.close()
        second.close()


@pytest.mark.parametrize('operation', ['enroll','renew'])
def test_workspace_selection_deadline_is_rechecked_after_provider_calls(tenants, monkeypatch, operation):
    import time
    _, _, auth, provider, _, client = tenants
    assert login(auth, client).status_code == 200
    cookie = client.cookies.get(auth.config.cookie)
    with auth.database() as c:
        c.execute(text("""UPDATE openturn_auth.sessions SET admission_at=clock_timestamp()-interval '5 minutes'
            +interval '100 milliseconds',provider_until=CASE WHEN :renew THEN clock_timestamp()-interval '1 second'
            ELSE provider_until END WHERE digest=:d"""), {'d': digest(cookie),'renew': operation == 'renew'})
    def delayed(*_):
        time.sleep(.2)
        return {'factor': provider.factor,'secret': 'fictional'} if operation == 'enroll' else provider.identity()
    monkeypatch.setattr(provider, 'enroll' if operation == 'enroll' else 'renew', delayed)
    response = (client.post('/auth/mfa/enroll',headers={'Origin': auth.config.origin,'x-openturn-csrf': auth.csrf(cookie)},
                            json={}) if operation == 'enroll' else client.get('/auth/session'))
    assert response.status_code == 401


def test_tenant_directory_and_nonmember_scope_are_private(tenants, restricted):
    a, b, admin, _, _, _ = tenants
    store, auth, client = restricted
    provider = Provider()
    actor = admin.provision(provider.subject, 'staff')
    single = Auth(store, auth.config, provider)
    client = TestClient(create_app(store,auth=single),base_url=single.config.origin)
    try:
        info = login(single,client).json()
        assert not info['workspaceRequired'] and info['scope'] == a.scope
        assert [m['name'] for m in info['workspaces']] == ['Tenant A']
        assert choose(single,client,b).status_code == 403
        with store.engine.begin() as c:
            context(c,b.scope,actor)
            assert c.execute(text('SELECT count(*) FROM openturn.tenants WHERE tenant_id=:tenant_id'),
                             b.scope).scalar_one() == 0
            assert c.execute(text('SELECT count(*) FROM openturn.tickets')).scalar_one() == 0
    finally:
        client.close()
        with a.engine.begin() as c:
            c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id=:actor'),{'actor': actor})
            c.execute(text('DELETE FROM openturn_auth.memberships WHERE actor_id=:actor'),{'actor': actor})
            c.execute(text('DELETE FROM openturn_auth.actors WHERE actor_id=:actor'),{'actor': actor})


@pytest.mark.parametrize('path', ['/api/state','/api/slots?service=check','/auth/session'])
def test_unauthenticated_routes_cannot_expose_tenants_or_scrub_foreign_data(tenants, restricted, path):
    a,b,_,_,_,_ = tenants
    _,_,client = restricted
    before_a,before_b=a.get(),b.get()
    assert client.get(path).status_code == 401
    assert a.get() == before_a and b.get() == before_b


@pytest.mark.parametrize('path', ['/api/reset','/api/expire'])
def test_secure_lifecycle_controls_stay_disabled_for_actual_runtime(tenants, restricted, path):
    a,b,_,provider,_,_ = tenants
    _,auth,client=restricted
    provider.aal,provider.factors='aal2',(provider.factor,)
    assert login(auth,client).status_code == 200
    assert choose(auth,client,b).status_code == 200
    before_a,before_b=a.get(),b.get()
    assert client.post(path,headers=headers(auth,client),json={}).status_code == 403
    assert a.get() == before_a and b.get() == before_b


def test_secure_environment_startup_rejects_owner_credentials(tenants, monkeypatch):
    a,_,auth,_,_,_ = tenants
    monkeypatch.setenv('OPENTURN_AUTH_MODE','secure')
    for key,value in {'OPENTURN_AUTH_ORIGIN':auth.config.origin,'OPENTURN_AUTH_URL':auth.config.provider_url,
                      'OPENTURN_AUTH_ISSUER':auth.config.issuer,'OPENTURN_AUTH_PUBLISHABLE_KEY':auth.config.publishable_key,
                      'OPENTURN_SESSION_KEYS':auth.config.encryption_keys[0]}.items():
        monkeypatch.setenv(key,value)
    with pytest.raises(ValueError,match='runtime'):
        create_app(a)


def test_grant_change_revokes_only_affected_scope_and_global_disable_revokes_both(tenants, restricted):
    a,b,admin,provider,_,_ = tenants
    _,auth,first=restricted
    provider.aal,provider.factors='aal2',(provider.factor,)
    assert login(auth,first).status_code == 200
    assert choose(auth,first,a).status_code == 200
    second=TestClient(first.app,base_url=auth.config.origin)
    try:
        assert login(auth,second).status_code == 200
        assert choose(auth,second,b).status_code == 200
        admin.provision(provider.subject,'staff')
        assert first.get('/auth/session').status_code == 401
        assert second.get('/api/state').status_code == 200
        admin.provision(provider.subject,'staff',enabled=False)
        assert second.get('/auth/session').status_code == 401
    finally:
        second.close()


def test_authorized_scope_is_immutable_and_cannot_change_within_a_transaction(tenants, restricted):
    a,b,_,_,actor,_=tenants
    store,_,_=restricted
    copy=store.scope
    copy.update(b.scope)
    assert store.scope == a.scope
    with store.engine.begin() as c:
        with store.authorized(c,actor,scope=a.scope):
            assert store.scope == a.scope
        with pytest.raises(ValueError,match='cannot change'):
            with store.authorized(c,actor,scope=b.scope):
                pass
    with store.engine.begin() as c,store.authorized(c,actor,scope=b.scope):
        assert store.scope == b.scope


@pytest.mark.parametrize('kind', ['join','book','call','checkin','start','complete','cancel','noshow','lane','settings'])
def test_every_command_path_uses_selected_scope_with_a_restricted_login(tenants, restricted, kind):
    from backend.domain import slots
    a,b,_,provider,_,_=tenants
    _,auth,client=restricted
    provider.aal,provider.factors='aal2',(provider.factor,)
    target,other=(b,a) if kind in {'lane','settings'} else (a,b)
    assert login(auth,client).status_code == 200
    assert choose(auth,client,target).status_code == 200
    before_other=other.get()
    if kind in {'checkin','noshow'}:
        state=target.get()
        target.command({'type':'advance','minutes':16 if kind=='checkin' else 41},uid(),state['version'],state['session'])
    if kind=='start':
        state=target.get()
        result=target.command({'type':'call','laneId':'bay-2'},uid(),state['version'],state['session'])
    state=client.get('/api/state').json()
    command={'type':kind}
    if kind=='join':
        command.update(serviceId='check')
    elif kind=='book':
        slot=slots(state,'check')[0]
        command.update(serviceId='check',at=slot['at'],laneId=slot['laneId'])
    elif kind=='call':
        command.update(laneId='bay-2')
    elif kind in {'lane','settings'}:
        command.update({'laneId':'bay-2','staffed':True} if kind=='lane' else
                       {'serviceId':'check','name':'Updated service','duration':10,'open':8,'close':18})
    else:
        if kind=='start':
            ticket=next(t for t in state['tickets'] if t['id']==result['ticketId'])
        else:
            status='booked' if kind in {'checkin','noshow'} else 'serving' if kind=='complete' else 'waiting'
            ticket=next(t for t in state['tickets'] if t['status']==status)
        command.update(ticketId=ticket['id'],ticketVersion=ticket['version'])
    response=client.post('/api/command',headers={**headers(auth,client),'idempotency-key':uid()},
                         json={'command':command,'version':state['version'],'session':state['session']})
    assert response.status_code == 200,response.json()
    assert other.get()==before_other


def test_query_and_header_scope_selectors_have_no_authority(tenants, restricted):
    a,b,_,_,_,_=tenants
    _,auth,client=restricted
    assert login(auth,client).status_code == 200
    assert choose(auth,client,a).status_code == 200
    forged={'x-tenant-id':b.scope['tenant_id'],'x-workspace-id':b.scope['workspace_id'],
            'x-openturn-role':'admin','Authorization':'Bearer fictional-forged-token'}
    query='?tenant_id='+b.scope['tenant_id']+'&workspace_id='+b.scope['workspace_id']
    assert client.get('/api/state'+query,headers=forged).status_code == 422
    assert client.get('/api/slots'+query,headers=forged).status_code == 422
    response=client.get('/api/state',headers=forged)
    assert response.status_code==200 and response.json()['session']==a.get()['session']
    assert response.headers['x-openturn-workspace']==a.scope['workspace_id']
    assert response.headers['x-openturn-tenant']==a.scope['tenant_id']
    assert client.get('/api/slots',headers=forged).headers['x-openturn-workspace']==a.scope['workspace_id']
    before_a,before_b=a.get(),b.get()
    state=response.json()
    assert client.post('/api/command',headers={**headers(auth,client),'idempotency-key':uid()},
        json={'command':{'type':'advance','minutes':15},'version':state['version'],'session':state['session']}).status_code==403
    assert a.get()==before_a and b.get()==before_b


def test_injected_owner_connection_is_rejected_too(tenants):
    a,_,auth,_,_,_=tenants
    with pytest.raises(ValueError,match='runtime'):
        create_app(a,auth=auth)


def test_denied_or_other_scope_reads_cannot_scrub_expired_neighbor(tenants, restricted):
    a,b,_,_,_,_=tenants
    _,auth,client=restricted
    with b.engine.begin() as c:
        c.execute(text("UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval '1 second' "
                       'WHERE tenant_id=:tenant_id'),b.scope)
        before=c.execute(text('SELECT count(*) FROM openturn.tickets WHERE tenant_id=:tenant_id'),b.scope).scalar_one()
    assert client.get('/api/state').status_code==401
    assert login(auth,client).status_code==200
    assert choose(auth,client,a).status_code==200
    assert client.get('/api/state').status_code==200
    assert choose(auth,client,b).status_code==200
    assert client.get('/api/state').status_code==403  # Target-admin MFA is still required.
    with b.engine.begin() as c:
        assert c.execute(text('SELECT count(*) FROM openturn.tickets WHERE tenant_id=:tenant_id'),b.scope).scalar_one()==before
        assert not c.execute(text('SELECT expired FROM openturn.workspaces WHERE tenant_id=:tenant_id'),b.scope).scalar_one()


def test_owned_store_is_closed_after_unsafe_startup(tenants,monkeypatch):
    a,_,auth,_,_,_=tenants
    monkeypatch.setenv('OPENTURN_AUTH_MODE','secure')
    monkeypatch.setenv('OPENTURN_STORE','postgres')
    for key,value in {'OPENTURN_AUTH_ORIGIN':auth.config.origin,'OPENTURN_AUTH_URL':auth.config.provider_url,
                      'OPENTURN_AUTH_ISSUER':auth.config.issuer,'OPENTURN_AUTH_PUBLISHABLE_KEY':auth.config.publishable_key,
                      'OPENTURN_SESSION_KEYS':auth.config.encryption_keys[0]}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr(PostgresStore,'from_environment',lambda:a)
    closed=[]
    close=a.close
    def record_close():
        closed.append(True)
        close()
    monkeypatch.setattr(a,'close',record_close)
    with pytest.raises(ValueError,match='runtime'):
        create_app()
    assert closed==[True]


def test_inherited_bypass_role_is_rejected_even_when_login_itself_is_unprivileged(tenants,restricted):
    a,_,_,_,_,_=tenants
    store,auth,_=restricted
    group='openturn_test_bypass_'+uid().replace('-','')
    username=store.engine.url.username
    with a.engine.begin() as c:
        c.exec_driver_sql(f'CREATE ROLE {group} NOLOGIN BYPASSRLS')
        c.exec_driver_sql(f'GRANT {group} TO {username}')
    try:
        with pytest.raises(ValueError,match='runtime'):
            auth.validate_runtime()
    finally:
        with a.engine.begin() as c:
            c.exec_driver_sql(f'REVOKE {group} FROM {username}')
            c.exec_driver_sql(f'DROP ROLE {group}')


def test_membership_grant_does_not_implicitly_reenable_a_disabled_global_identity(tenants):
    a,b,admin,provider,actor,client=tenants
    admin.provision(provider.subject,'staff',enabled=False)
    Auth(b,admin.config,provider).provision(provider.subject,'admin')
    with a.engine.begin() as c:
        assert not c.execute(text('SELECT enabled FROM openturn_auth.actors WHERE actor_id=:actor'),
                             {'actor':actor}).scalar_one()
    assert login(admin,client).status_code==401
    admin.provision(provider.subject,'staff',enabled=True)
    assert login(admin,client).status_code==200
