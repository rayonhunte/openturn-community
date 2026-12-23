"""Hosted fail-closed boundaries and real-clock lifecycle; no hosted connection or setup."""
import copy
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import URL
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from backend import runtime
from backend.app import create_app
from backend.domain import initial, uid
from backend.http_boundary import Boundary
from backend.workspace_cli import WorkspaceConfig

CONFIG = {'name': 'Test workshop', 'open': 7, 'close': 19,
          'services': [{'id': 'inspection', 'name': 'Inspection', 'description': 'Test service',
                        'duration': 15, 'enabled': True}],
          'resources': [{'id': 'counter', 'name': 'Counter 1', 'staffed': True}]}


@pytest.mark.parametrize('settings', [
    {'K_SERVICE': 'cloud', 'OPENTURN_RUNTIME': 'local'},
    {'CLOUD_RUN_JOB': 'cleanup', 'OPENTURN_RUNTIME': 'local'},
    {'OPENTURN_RUNTIME': 'unknown'},
    {'OPENTURN_RUNTIME': 'hosted-private'},
    {'OPENTURN_RUNTIME': 'hosted-private', 'OPENTURN_AUTH_MODE': 'demo', 'OPENTURN_STORE': 'postgres'},
])
def test_hosted_misconfiguration_never_opens_sqlite(monkeypatch, settings):
    factory = Mock(side_effect=AssertionError('SQLite must never open'))
    monkeypatch.setattr('backend.app.SandboxRegistry', factory)
    for key in ('K_SERVICE', 'CLOUD_RUN_JOB', 'OPENTURN_RUNTIME', 'OPENTURN_AUTH_MODE', 'OPENTURN_STORE'):
        monkeypatch.delenv(key, raising=False)
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        create_app()
    factory.assert_not_called()


@pytest.fixture
def tls_settings(monkeypatch, tmp_path):
    ca = tmp_path/'ca.crt'
    ca.write_text('Public test certificate placeholder; no connection is made')
    monkeypatch.setenv('OPENTURN_DB_HOST', 'pool.example.test')
    monkeypatch.setenv('OPENTURN_DB_NAME', 'postgres')
    monkeypatch.setenv('OPENTURN_DB_CA', str(ca))
    return ca


@pytest.fixture
def tls_url():
    return URL.create('postgresql+psycopg', username='unit-user', password=secrets.token_hex(24),
                      host='pool.example.test', port=5432, database='postgres')


@pytest.mark.parametrize('change', [
    {'host': 'other.test'}, {'port': 6543}, {'database': 'foreign'}, {'query': {'sslmode': 'disable'}},
    {'query': {'host': 'foreign'}}, {'password': ''}, {'drivername': 'sqlite'}, {'malformed': True},
])
def test_hosted_target_overrides_fail_before_engine_creation(monkeypatch, tls_settings, tls_url, change):
    factory = Mock()
    monkeypatch.setattr(runtime, 'create_engine', factory)
    url = 'malformed URL' if 'malformed' in change else tls_url.set(**change)
    with pytest.raises(ValueError) as error:
        runtime.hosted_engine(url)
    assert tls_url.password not in str(error.value)
    factory.assert_not_called()


def test_bounded_independent_pools_and_verified_tls(monkeypatch, tls_settings, tls_url):
    factory = Mock()
    monkeypatch.setattr(runtime, 'create_engine', factory)
    for kwargs, size in [({}, 3), ({'budget': True}, 2), ({'worker': True}, 1)]:
        runtime.hosted_engine(tls_url, **kwargs)
        options = factory.call_args.kwargs
        assert options['pool_size'] == size and options['max_overflow'] == 0
        assert options['connect_args']['sslmode'] == 'verify-full'
        assert options['connect_args']['sslrootcert'] == str(tls_settings)
    tls_settings.unlink()
    with pytest.raises(ValueError):
        runtime.hosted_engine(tls_url)


@pytest.fixture
def private_boundary(monkeypatch):
    monkeypatch.setenv('OPENTURN_RUNTIME', 'hosted-private')
    budget = Mock()
    auth = SimpleNamespace(config=SimpleNamespace(origin='https://stage.example.test'), budgets=budget)

    async def route(request):
        from backend.abuse import PEER
        return JSONResponse({'peer': PEER.get(), 'client': request.client.host})
    app = Starlette(routes=[Route(p, route, methods=['GET', 'POST']) for p in ['/health', '/ready', '/api/config']])
    return TestClient(Boundary(app, auth), base_url='http://stage.example.test'), budget


def test_tls_termination_does_not_trust_forwarded_identity(private_boundary):
    client, budget = private_boundary
    result = client.get('/api/config', headers={'x-forwarded-for': '192.0.2.5, 192.0.2.6',
                                               'x-forwarded-host': 'attacker.test', 'x-forwarded-proto': 'https'})
    assert result.status_code == 200
    assert result.json() == {'peer': 'hosted-private', 'client': 'hosted-private'}
    assert budget.peer.call_args.args[0] == 'hosted-private'
    assert client.get('/api/config', headers={'host': 'attacker.test'}).status_code == 403
    assert client.get('/api/config', headers={'host': 'stage.example.test:80'}).status_code == 403
    assert client.post('/api/config', headers={'origin': 'https://attacker.test'}, json={}).status_code == 403
    assert client.post('/api/config', headers={'origin': 'https://stage.example.test'}, json={}).status_code == 200


def test_probe_bypass_is_exact_and_cannot_reach_api(private_boundary):
    client, budget = private_boundary
    for path in ['/health', '/ready']:
        assert client.get(path, headers={'host': '127.0.0.1'}).status_code == 200
    budget.peer.assert_not_called()
    for path in ['/api/config', '/ready?bad=1', '/health/']:
        assert client.get(path, headers={'host': '127.0.0.1'}).status_code == 403
    assert client.post('/health', headers={'host': '127.0.0.1'}, json={}).status_code == 403
    assert client.get('/ready', headers={'host': 'attacker.test'}).status_code == 403


@pytest.mark.parametrize('damage', ['hours', 'duplicate', 'unknown', 'unbounded'])
def test_workspace_configuration_is_explicit_and_bounded(damage):
    config = copy.deepcopy(CONFIG)
    if damage == 'hours':
        config['close'] = config['open']
    elif damage == 'duplicate':
        config['services'] *= 2
    elif damage == 'unknown':
        config['tickets'] = []
    else:
        config['resources'] *= 21
    with pytest.raises(ValueError):
        WorkspaceConfig.model_validate(config)


@pytest.fixture
def empty_store(postgres_url):
    from backend.postgres import PostgresStore
    store = PostgresStore(postgres_url, uid(), uid())
    yield store
    with store.atomic() as (c, _, _):
        store._purge(c, configuration=True)
        c.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id'),
                  store.scope)
        c.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), store.scope)
    store.close()


def test_real_clock_initialization_reset_and_reopen_preserve_policy(empty_store, postgres_url):
    from backend.postgres import PostgresStore
    store = empty_store
    state = store.initialize(CONFIG)
    assert state['clockAt'] == state['clockBase']
    assert state['expiresAt'] is None
    assert not any(state[k] for k in ('tickets', 'events', 'receipts'))
    assert state['services'] == CONFIG['services'] and state['lanes'] == CONFIG['resources']
    with pytest.raises(ValueError):
        store.initialize(CONFIG)
    with pytest.raises(ValueError):
        store.import_fixture(initial(seed=False))
    with pytest.raises(ValueError):
        store.reset(seed=True)
    with store.engine.begin() as c:
        assert not c.execute(text('SELECT count(*) FROM openturn_auth.publications WHERE tenant_id=:tenant_id'),
                             store.scope).scalar_one()
        c.execute(text('INSERT INTO openturn_auth.publications '
            '(tenant_id,workspace_id,entry_id,guest_enabled,board_enabled) VALUES '
            '(:tenant_id,:workspace_id,:entry,true,true)'), {**store.scope, 'entry': uid().replace('-', '')})
    store.command({'type': 'join', 'serviceId': 'inspection'}, uid(), state['version'], state['session'])
    reopened = PostgresStore(postgres_url, **store.scope)
    try:
        reset = reopened.reset(seed=False)
        assert reset['session'] != state['session']
        assert reset['clockAt'] == reset['clockBase'] >= state['clockBase']
        assert reset['services'] == CONFIG['services'] and reset['lanes'] == CONFIG['resources']
        assert not reset['tickets'] and not reset['events']
        with reopened.engine.connect() as c:
            assert c.execute(text('SELECT clock_policy FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                                 'AND workspace_id=:workspace_id'), store.scope).scalar_one() == 'real'
            assert not c.execute(text('SELECT count(*) FROM openturn_auth.publications WHERE tenant_id=:tenant_id'),
                                 store.scope).scalar_one()
    finally:
        reopened.close()


def test_readiness_is_read_only_and_liveness_survives_database_outage(empty_store, monkeypatch):
    store = empty_store
    state = store.initialize(CONFIG)
    monkeypatch.setattr(store, 'snapshot', Mock(side_effect=AssertionError('No business reads in probes')))
    client = TestClient(create_app(store))
    assert client.get('/ready').status_code == 200
    with store.engine.connect() as c:
        row = c.execute(text('SELECT version,expires_at FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                             'AND workspace_id=:workspace_id'), store.scope).one()
    assert row.version == state['version']
    with monkeypatch.context() as patch:
        patch.setattr(store.engine, 'connect', Mock(side_effect=RuntimeError('synthetic private URL')))
        response = client.get('/ready')
        assert response.status_code == 503 and response.json() == {'ok': False}
        assert client.get('/health').status_code == 200


def test_initialization_refuses_silently_ignored_existing_tenant_name(empty_store, postgres_url):
    # A tenant may be provisioned before its one allowed workspace is initialized.
    with empty_store.engine.begin() as c:
        c.execute(text('INSERT INTO openturn.tenants(tenant_id,name) VALUES (:tenant_id,:name)'),
                  {**empty_store.scope, 'name': CONFIG['name']})
    with pytest.raises(ValueError, match='existing tenant display name'):
        empty_store.initialize({**CONFIG, 'name': 'Different display name'})
    with empty_store.engine.connect() as c:
        assert not c.execute(text('SELECT count(*) FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                                  'AND workspace_id=:workspace_id'), empty_store.scope).scalar_one()
        assert c.execute(text('SELECT name FROM openturn.tenants WHERE tenant_id=:tenant_id'),
                         empty_store.scope).scalar_one() == CONFIG['name']
    created = empty_store.initialize(CONFIG)
    assert created['clockAt'] == created['clockBase']


def test_api_credentials_cannot_initialize_a_workspace(empty_store, postgres_url):
    from backend.pg_config import local_url
    from backend.postgres import PostgresStore
    role, password = 'openturn_init_test_'+uid().replace('-', ''), uid()
    with empty_store.engine.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        c.exec_driver_sql(f'GRANT openturn_api TO {role}')
    url = local_url(postgres_url).set(username=role, password=password).render_as_string(hide_password=False)
    api = PostgresStore(url, **empty_store.scope)
    try:
        with pytest.raises(ValueError, match='separate application-object owner'):
            api.initialize(CONFIG)
        # Teardown is also checked against a legitimate real-clock target.
        empty_store.initialize(CONFIG)
    finally:
        api.close()
        with empty_store.engine.begin() as c:
            c.exec_driver_sql(f'DROP ROLE {role}')


@pytest.mark.server_roles
def test_real_clock_migration_preserves_populated_fixtures_and_refuses_unsafe_downgrade(postgres_url):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy.exc import DBAPIError

    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore
    database = 'openturn_disposable_clock_'+uid().replace('-', '')
    url = local_url(postgres_url).set(database=database).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.attributes['url'] = url
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f'CREATE DATABASE {database}')
    store = real_store = None
    owner_role = 'openturn_clock_owner_'+uid().replace('-', '')
    owner_password = uid()
    role_created = False
    try:
        command.upgrade(config, 'head')
        store = PostgresStore(url, uid(), uid())
        before = store.import_fixture(initial())
        store.close()
        command.downgrade(config, '0008')
        command.upgrade(config, 'head')
        store = PostgresStore(url, **store.scope)
        assert store.get() == before
        # More services than the earlier version allows must stop the step back from 0019.
        with store.engine.begin() as c:
            c.exec_driver_sql("INSERT INTO openturn.services SELECT tenant_id,workspace_id,'extra-'||n,'Extra '||n,15,'',"
                              "true,100+n FROM openturn.workspaces, generate_series(1,6) n")
        with pytest.raises(DBAPIError, match='more services or bays'):
            command.downgrade(config, '0018')
        with store.engine.begin() as c:
            c.exec_driver_sql("DELETE FROM openturn.services WHERE service_id LIKE 'extra-%%'")
        assert store.get() == before
        real_store = PostgresStore(url, uid(), uid())
        initialized = real_store.initialize(CONFIG)
        with pytest.raises(DBAPIError, match='calendar and persistent workspaces'):
            command.downgrade(config, '0008')
        assert store.get() == before
        assert real_store.get() == initialized
        command.downgrade(config, '0015')  # Built-in accounts are not part of this check.
        # A non-bypassing object owner must not see a filtered empty result and drop the policy.
        with admin.begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {owner_role} LOGIN PASSWORD '{owner_password}'")
        role_created = True
        with store.engine.begin() as c:
            c.exec_driver_sql(f'GRANT CREATE ON DATABASE {database} TO {owner_role}')
            c.exec_driver_sql(f'GRANT USAGE,CREATE ON SCHEMA openturn TO {owner_role}')
            c.exec_driver_sql(f'GRANT ALL ON openturn.alembic_version TO {owner_role}')
            c.exec_driver_sql(f'ALTER TABLE openturn.workspaces OWNER TO {owner_role}')
            # Later revisions' downgrades (0010 drops tickets.completed_at) run first and need ownership too.
            c.exec_driver_sql(f'ALTER TABLE openturn.tickets OWNER TO {owner_role}')
            # The 0011 to 0013 downgrades drop the notification tables and policies on tenants and workspaces.
            for table in ('tenants', 'ticket_contacts', 'outbox_messages', 'message_usage', 'delivery_reports',
                          'customer_fingerprints'):
                c.exec_driver_sql(f'ALTER TABLE openturn.{table} OWNER TO {owner_role}')
        config.attributes['url'] = local_url(url).set(username=owner_role, password=owner_password).render_as_string(
            hide_password=False)
        with pytest.raises(DBAPIError, match='row-level security'):
            command.downgrade(config, '0008')
        config.attributes['url'] = url
        command.upgrade(config, 'head')  # The store reads only the current schema.
        assert real_store.get() == initialized and store.get() == before
        # The same owner must not count zero services through row security and drop the limits.
        with store.engine.begin() as c:
            for table in ('services', 'resources'):
                c.exec_driver_sql(f'ALTER TABLE openturn.{table} OWNER TO {owner_role}')
        command.downgrade(config, '0019')  # Names and colours are not part of this check.
        config.attributes['url'] = local_url(url).set(username=owner_role, password=owner_password).render_as_string(
            hide_password=False)
        with pytest.raises(DBAPIError, match='row-level security'):
            command.downgrade(config, '0018')
        config.attributes['url'] = url
        command.upgrade(config, 'head')
        assert real_store.get() == initialized and store.get() == before
    finally:
        for value in (store, real_store):
            if value:
                value.close()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {database}')
        if role_created:
            with admin.begin() as c:
                c.exec_driver_sql(f'DROP ROLE {owner_role}')
        admin.dispose()


def test_hosted_migration_requires_separate_target_confirmation(monkeypatch):
    from pathlib import Path

    pytest.importorskip('alembic')
    from alembic import command
    from alembic.config import Config
    monkeypatch.setenv('OPENTURN_RUNTIME', 'hosted-private')
    monkeypatch.setenv('OPENTURN_DB_HOST', 'approved.example.test')
    monkeypatch.setenv('OPENTURN_DB_NAME', 'postgres')
    factory = Mock(side_effect=AssertionError('No engine before explicit migration confirmation'))
    monkeypatch.setattr(runtime, 'hosted_engine', factory)
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.cmd_opts = SimpleNamespace(x=[])
    with pytest.raises(ValueError, match='explicit -x'):
        command.upgrade(config, 'head')
    factory.assert_not_called()


def test_image_runtime_dependencies_are_covered_by_the_existing_ci_audit():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]

    def pins(path):
        return {(name.lower().replace('_', '-'), version)
                for name, version in re.findall(r'^([a-zA-Z0-9_-]+)==([^\s]+)', path.read_text(), re.MULTILINE)}
    runtime_pins = pins(root/'requirements-runtime.lock.txt')
    assert runtime_pins and runtime_pins <= pins(root/'requirements-ci.lock.txt')
