"""Self-hosted mode: its boundaries, restricted database logins, jobs and shipped Compose settings."""
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import URL
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from backend import jobs, runtime, selfhost
from backend.http_boundary import Boundary

ROOT = Path(__file__).resolve().parents[1]
ORIGIN, PROXY = 'https://queue.example.test', '10.231.77.6'
WEB = {'OPENTURN_RUNTIME': 'self-hosted', 'OPENTURN_AUTH_MODE': 'secure', 'OPENTURN_STORE': 'postgres',
       'OPENTURN_AUTH_PROVIDER': 'local', 'OPENTURN_AUTH_ORIGIN': ORIGIN, 'OPENTURN_TRUSTED_PROXY': PROXY}


def configure(monkeypatch, **changes):
    for key in list(os.environ):
        if key.startswith('OPENTURN_') and not key.startswith('OPENTURN_TEST_'):
            monkeypatch.delenv(key)
    for key, value in {**WEB, **changes}.items():
        if value is not None:
            monkeypatch.setenv(key, value)


@pytest.mark.parametrize('changes', [
    {'OPENTURN_AUTH_MODE': 'demo'}, {'OPENTURN_STORE': 'sqlite'}, {'OPENTURN_AUTH_ORIGIN': 'http://127.0.0.1:8080'},
    {'OPENTURN_TRUSTED_PROXY': None}, {'OPENTURN_TRUSTED_PROXY': 'proxy'}, {'OPENTURN_TRUSTED_PROXY': '0.0.0.0'},
    {'OPENTURN_TRUSTED_PROXY': '10.0.0.0/8'}, {'OPENTURN_TENANT_ID': 'x'},
    {'OPENTURN_AUTH_PROVIDER': None},  # An outside provider still needs its own addresses.
])
def test_unsafe_self_hosted_settings_fail_at_startup(monkeypatch, changes):
    configure(monkeypatch)
    runtime.validate_web()
    configure(monkeypatch, **changes)
    with pytest.raises(ValueError):
        runtime.validate_web()


def bundled(**changes):
    return URL.create('postgresql+psycopg', **{'username': 'unit', 'password': 'generated-for-test', 'host': 'db',
                                               'port': 5432, 'database': 'openturn', **changes})


def test_unencrypted_connections_reach_only_the_bundled_database(monkeypatch, tmp_path):
    factory = Mock()
    monkeypatch.setattr(runtime, 'create_engine', factory)
    configure(monkeypatch, OPENTURN_DB_HOST='db', OPENTURN_DB_NAME='openturn')
    build = runtime.engine_factory()
    for kwargs, size in [({}, 3), ({'budget': True}, 2), ({'worker': True}, 1)]:
        build(bundled(), **kwargs)
        assert factory.call_args.kwargs['connect_args']['sslmode'] == 'disable'
        assert factory.call_args.kwargs['pool_size'] == size
    factory.reset_mock()
    for url in (bundled(host='db.example.test'), bundled(host='127.0.0.1'), bundled(port=6543),
                bundled(database='other'), bundled(password=''), bundled(query={'host': 'elsewhere'}), 'malformed'):
        with pytest.raises(ValueError) as error:
            build(url)
        assert 'generated-for-test' not in str(error.value)
    # Any other server needs verified TLS: without a certificate nothing is opened.
    outside = bundled(host='db.example.test')
    configure(monkeypatch, OPENTURN_DB_HOST='db.example.test', OPENTURN_DB_NAME='openturn')
    with pytest.raises(ValueError):
        build(outside)
    factory.assert_not_called()
    certificate = tmp_path/'ca.crt'
    certificate.write_text('Public test certificate placeholder; no connection is made')
    monkeypatch.setenv('OPENTURN_DB_CA', str(certificate))
    build(outside)
    assert factory.call_args.kwargs['connect_args']['sslmode'] == 'verify-full'


def test_each_profile_keeps_its_own_connection_rules(monkeypatch):
    configure(monkeypatch, OPENTURN_RUNTIME='local')
    assert runtime.engine_factory() is None and runtime.trusted_proxy() is None
    configure(monkeypatch, OPENTURN_RUNTIME='hosted-private')
    assert runtime.engine_factory() is runtime.hosted_engine and runtime.trusted_proxy() is None
    configure(monkeypatch)
    assert runtime.engine_factory() is runtime.self_hosted_engine
    assert runtime.engine_factory(worker=True).keywords == {'worker': True}
    monkeypatch.setenv('K_SERVICE', 'cloud')
    with pytest.raises(ValueError, match='hosted-private'):
        runtime.profile()


@pytest.fixture
def boundary(monkeypatch):
    configure(monkeypatch)
    budget = Mock()
    auth = SimpleNamespace(config=SimpleNamespace(origin=ORIGIN), budgets=budget)

    async def route(request):
        from backend.abuse import PEER
        return JSONResponse({'peer': PEER.get(), 'client': request.client.host})
    app = Boundary(Starlette(routes=[Route(p, route, methods=['GET', 'POST'])
                                     for p in ('/health', '/ready', '/api/config')]), auth)

    def client(source, **kwargs):
        return TestClient(app, base_url='http://queue.example.test', client=(source, 50000), **kwargs)
    return client, budget


def test_only_the_proxy_can_name_a_visitor(boundary):
    client, budget = boundary
    proxy = client(PROXY)
    for sent, counted in [('192.0.2.5', '192.0.2.5'), ('::ffff:192.0.2.5', '192.0.2.5'),
                          ('2001:db8:1:2:3:4:5:6', '2001:db8:1:2::/64'), ('2001:db8:1:2::9', '2001:db8:1:2::/64')]:
        r = proxy.get('/api/config', headers={'x-openturn-client': sent, 'x-forwarded-for': '198.51.100.1'})
        assert r.status_code == 200 and r.json() == {'peer': counted, 'client': counted}
        assert budget.peer.call_args.args[0] == counted
    budget.reset_mock()
    for headers in ({}, {'x-openturn-client': 'nobody'}, {'x-forwarded-for': '192.0.2.5'},
                    [('x-openturn-client', '192.0.2.5'), ('x-openturn-client', '192.0.2.6')]):
        assert proxy.get('/api/config', headers=headers).status_code in {400, 403}
    for source in ('10.231.77.2', '127.0.0.1', '192.0.2.5'):  # Right header, wrong sender.
        assert client(source).get('/api/config', headers={'x-openturn-client': '192.0.2.5'}).status_code == 403
    budget.peer.assert_not_called()


def test_health_probes_work_only_from_inside_the_container(boundary):
    client, _ = boundary
    local = {'host': '127.0.0.1'}
    assert client('127.0.0.1').get('/ready', headers=local).status_code == 200
    assert client('127.0.0.1').get('/api/config', headers=local).status_code == 403
    assert client('10.231.77.2').get('/ready', headers=local).status_code == 403


def test_same_origin_and_host_rules_still_apply_behind_the_proxy(boundary):
    client, _ = boundary
    proxy = client(PROXY, headers={'x-openturn-client': '192.0.2.5'})
    assert proxy.post('/api/config', headers={'origin': ORIGIN}, json={}).status_code == 200
    assert proxy.post('/api/config', headers={'origin': 'https://attacker.test'}, json={}).status_code == 403
    assert proxy.get('/api/config', headers={'host': 'attacker.test'}).status_code == 403


def test_migrations_use_the_configured_database(monkeypatch):
    pytest.importorskip('alembic')
    from alembic import command
    from alembic.config import Config
    factory = Mock(side_effect=InterruptedError('No connection is made here'))
    monkeypatch.setattr(runtime, 'create_engine', factory)
    configure(monkeypatch, OPENTURN_DB_HOST='db', OPENTURN_DB_NAME='openturn',
              OPENTURN_MIGRATION_POSTGRES_URL=bundled().render_as_string(hide_password=False))
    with pytest.raises(InterruptedError):
        command.upgrade(Config(str(ROOT/'alembic.ini')), 'head')
    monkeypatch.setenv('OPENTURN_MIGRATION_POSTGRES_URL', '')
    with pytest.raises(ValueError, match='Bundled database target'):
        command.upgrade(Config(str(ROOT/'alembic.ini')), 'head')


def secrets_for(monkeypatch, **changes):
    for number, (_, key) in enumerate(selfhost.LOGINS.values()):
        monkeypatch.setenv(key, changes.get(key, f'{number}'*40))


def test_setup_refuses_weak_reused_or_unsafe_passwords(monkeypatch, capsys):
    secrets_for(monkeypatch)
    assert len(selfhost.passwords()) == 5
    for value in ('', 'short', 'x'*31, "'; DROP ROLE x; --"+'x'*40, '1'*40):
        secrets_for(monkeypatch, OPENTURN_WEB_DB_PASSWORD=value)
        with pytest.raises(ValueError) as error:
            selfhost.passwords()
        assert not value or value not in str(error.value)
    monkeypatch.setenv('OPENTURN_RUNTIME', 'local')
    assert selfhost.main() == 1 and 'self-hosted' in capsys.readouterr().err


@pytest.mark.server_roles
def test_setup_creates_single_purpose_logins_and_can_run_again(postgres_url, monkeypatch):
    pytest.importorskip('psycopg')
    from backend.pg_config import local_engine, local_url
    from backend.retention import AuthCleanup
    secrets_for(monkeypatch)
    owner, values = local_engine(postgres_url), selfhost.passwords()

    def url(login, password):
        return local_url(postgres_url).set(username=login, password=password).render_as_string(hide_password=False)

    def signs_in(login, password):
        engine = local_engine(url(login, password))
        try:
            with engine.connect() as c:
                return c.execute(text("SELECT array_agg(g.rolname::text) FROM pg_roles g WHERE "
                                      "g.rolname<>current_user AND pg_has_role(current_user,g.oid,'MEMBER')")).scalar_one()
        except Exception:
            return None
        finally:
            engine.dispose()
    try:
        selfhost.create_logins(owner, values)
        for login, (group, _) in selfhost.LOGINS.items():
            assert signs_in(login, values[login]) == [group]
        AuthCleanup(url('openturn_auth_cleanup_login', values['openturn_auth_cleanup_login'])).close()
        # Someone widened a login by hand, and the settings file has a new password.
        with owner.begin() as c:
            c.exec_driver_sql('GRANT openturn_maintenance TO openturn_web_login')
        changed = {**values, 'openturn_web_login': 'n'*40}
        selfhost.create_logins(owner, changed)
        assert signs_in('openturn_web_login', 'n'*40) == ['openturn_api']
        assert signs_in('openturn_web_login', values['openturn_web_login']) is None
        with owner.begin() as c:
            c.exec_driver_sql('ALTER ROLE openturn_web_login BYPASSRLS')
        with pytest.raises(ValueError, match='extra rights'):
            selfhost.create_logins(owner, changed)
    finally:
        with owner.begin() as c:
            for login in selfhost.LOGINS:
                c.exec_driver_sql(f'DROP ROLE IF EXISTS {login}')
        owner.dispose()


def test_each_job_gets_only_its_own_database_login(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('OPENTURN_JOBS_STATE', str(tmp_path))
    logins = [keys[0] for _, keys in jobs.JOBS.values()]
    for key in (*logins, 'OPENTURN_POSTGRES_URL', 'OPENTURN_SESSION_KEYS', 'OPENTURN_RUNTIME'):
        monkeypatch.setenv(key, 'value of '+key)
    seen = {}

    def run(command, *, env, **_):
        name = next(n for n, (arguments, _) in jobs.JOBS.items() if command[2:] == list(arguments))
        seen[name] = env
        if name == 'business-cleanup':
            raise subprocess.TimeoutExpired(command, 1)
        return SimpleNamespace(returncode=name == 'messages', stdout='', stderr='{"error": "transient"}\n')
    monkeypatch.setattr(jobs.subprocess, 'run', run)
    assert [jobs.run(name) for name in jobs.JOBS] == [False, True, False]
    for name, (_, keys) in jobs.JOBS.items():
        assert [key for key in logins if key in seen[name]] == [keys[0]]
        assert seen[name]['OPENTURN_RUNTIME'] and not {'OPENTURN_POSTGRES_URL', 'OPENTURN_SESSION_KEYS'} & set(seen[name])
    assert 'transient' in capsys.readouterr().out
    assert not jobs.healthy()  # One job has never worked.


def test_jobs_are_healthy_only_while_every_job_keeps_working(monkeypatch, tmp_path):
    monkeypatch.setenv('OPENTURN_JOBS_STATE', str(tmp_path))
    assert jobs.main(['healthy']) == 1
    for name in jobs.JOBS:
        (tmp_path/f'openturn-job-{name}').touch()
    assert jobs.main(['healthy']) == 0
    old = time.time()-jobs.STALE-1
    os.utime(tmp_path/'openturn-job-messages', (old, old))
    assert jobs.main(['healthy']) == 1


def test_shipped_stack_gives_each_service_only_what_it_needs():
    import json
    yaml = pytest.importorskip('yaml')
    raw = (ROOT/'selfhost/compose.yaml').read_text()
    stack = yaml.safe_load(raw)
    services = stack['services']
    assert [name for name, service in services.items() if 'ports' in service] == ['proxy']
    assert {name for name, service in services.items() if 'OWNER_DB_PASSWORD' in json.dumps(service)} == {'setup', 'setup-page', 'db'}
    assert services['setup-page']['profiles'] == ['setup']  # Never part of a normal start.
    assert stack['networks']['data']['internal'] and stack['networks']['edge']['internal']
    for name, service in services.items():
        assert service['read_only'] and service['cap_drop'] == ['ALL'], name
        assert service['security_opt'] == ['no-new-privileges:true'], name
        assert 'network_mode' not in service and 'privileged' not in service and 'docker.sock' not in json.dumps(service)
    pinned = json.loads((ROOT/'ci/toolchain.json').read_text())['images']['postgres:17-alpine'].split('@')[1]
    assert services['db']['image'].endswith('@'+pinned)  # The same build every test runs against.
    for login, (_, key) in selfhost.LOGINS.items():
        assert raw.count(f'//{login}:${{{key}:?') == 1, login
        assert key in services['setup']['environment']
    # Every setting the stack needs is in the template, and the template holds no values that are secret.
    template = dict(line.split('=', 1) for line in (ROOT/'selfhost/settings.example.env').read_text().splitlines()
                    if line and not line.startswith('#'))
    assert set(re.findall(r'\$\{(\w+):\?', raw)) <= set(template)
    assert not any(value for key, value in template.items() if key.endswith(('_PASSWORD', '_KEYS', '_KEY', '_ID')))


def test_docs_do_not_promise_isolation_an_outside_database_removes():
    """The outside-database file opens the network, so the guide must say so where the owner chooses it."""
    assert 'data: {internal: false}' in (ROOT/'selfhost/external-database.yaml').read_text()
    guide = (ROOT/'docs/self-hosting.md').read_text()
    section = guide.split('## Using your own PostgreSQL')[1].split('\n## ')[0]
    assert '`web`, `jobs`, `setup` and `setup-page` then get outbound network access' in section
    assert 'while the bundled database is used' in (ROOT/'docs/security-boundaries.md').read_text()


def test_every_mail_setting_the_job_accepts_can_be_set():
    accepted = {name for _, names in jobs.JOBS.values() for name in names if name.startswith('OPENTURN_SMTP_')}
    overlay, example = ((ROOT/'selfhost'/name).read_text() for name in ('email.yaml', 'settings.example.env'))
    assert accepted and all(f'      {name}: ' in overlay for name in accepted)
    used = set(re.findall(r'\$\{(OPENTURN_SMTP_[A-Z_]+)', overlay))
    assert used and all(f'#{name}=' in example for name in used)
