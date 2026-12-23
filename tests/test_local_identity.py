"""Built-in staff accounts on explicit disposable PostgreSQL: no outside identity service."""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from cryptography.fernet import Fernet
from test_auth import headers, send

from backend import accounts, local_identity
from backend.app import create_app
from backend.auth import Auth, AuthConfig
from backend.domain import RuleError, initial, uid
from backend.local_identity import LOCAL_ISSUER, LocalProvider
from backend.pg_config import local_engine, local_url
from backend.postgres import PostgresStore

ORIGIN = 'http://127.0.0.1:4318'
PASSWORD = 'correct horse battery'


def totp(secret, offset=0):
    key = base64.b32decode(secret + '='*(-len(secret) % 8))
    mac = hmac.new(key, struct.pack('>Q', int(time.time())//30+offset), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f'{(int.from_bytes(mac[at:at+4], "big") & 0x7fffffff) % 1000000:06d}'


class World:
    """A business, two separate restricted logins as a real deployment has, and the operator's store."""

    def __init__(self, url):
        self.url, self.roles = url, {}
        self.owner = PostgresStore(url, uid(), uid())
        self.owner.import_fixture(initial(seed=False))
        for group in ('openturn_api', 'openturn_identity'):
            self.login_role(group)
        self.keys = (Fernet.generate_key().decode(),)
        self.config = AuthConfig(ORIGIN, '', LOCAL_ISSUER, '', (Fernet.generate_key().decode(),),
                                 provider='local', identity_url=self.roles['openturn_identity'][1],
                                 identity_keys=self.keys)
        self.store = PostgresStore(self.roles['openturn_api'][1], **self.owner.scope)
        self.auth = Auth(self.store, self.config)
        self.provider = self.auth.provider
        self.app = create_app(self.store, auth=self.auth)
        self.clients, self.emails = [], []

    def login_role(self, *groups, options=''):
        name, password = 'openturn_test_'+uid().replace('-', ''), secrets.token_hex(24)
        with self.owner.engine.begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {name} LOGIN PASSWORD '{password}' {options}")
            for group in groups:
                c.exec_driver_sql(f'GRANT {group} TO {name}')
        url = local_url(self.url).set(username=name, password=password).render_as_string(hide_password=False)
        self.roles['+'.join(groups) + options] = (name, url)
        return url

    def client(self):
        client = TestClient(self.app, base_url=ORIGIN)
        self.clients.append(client)
        return client

    def email(self):
        self.emails.append(secrets.token_hex(8)+'@example.test')
        return self.emails[-1]

    def member(self, role='staff', password=PASSWORD):
        email = self.email()
        link = accounts.add(self.owner, email, role)
        self.provider.set_password(link['token'], password)
        return email

    def sign_in(self, client, email, password=PASSWORD):
        csrf = client.get('/auth/csrf').json()['csrf']
        return client.post('/auth/login', headers={'Origin': ORIGIN, 'x-openturn-csrf': csrf},
                           json={'email': email, 'password': password})

    def enroll(self, client):
        r = client.post('/auth/mfa/enroll', headers=headers(self.auth, client), json={})
        assert r.status_code == 200, r.text
        return r.json()

    def verify(self, client, factor, code):
        return client.post('/auth/mfa/verify', headers=headers(self.auth, client),
                           json={'factor': factor['factor'], 'code': code})

    def sql(self, statement, **params):
        with self.owner.engine.begin() as c:
            result = c.execute(text(statement), params)
            return result.mappings().all() if result.returns_rows else result.rowcount

    def close(self):
        for client in self.clients:
            client.close()
        self.provider.close()
        self.store.close()
        with self.owner.engine.begin() as c:
            actors = c.execute(text('SELECT actor_id,subject FROM openturn_auth.actors WHERE issuer=:issuer'),
                               {'issuer': LOCAL_ISSUER}).all()
            c.execute(text('DELETE FROM openturn_auth.sessions'))
            c.execute(text('DELETE FROM openturn_auth.throttles'))
            c.execute(text('DELETE FROM openturn_identity.accounts'))
            with self.owner.authorized(c, actors[0][0] if actors else uid()):
                with self.owner.atomic() as (conn, _, _real):
                    self.owner._purge(conn, configuration=True)
                    conn.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id'), self.owner.scope)
                    conn.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), self.owner.scope)
            c.execute(text('DELETE FROM openturn_auth.actors WHERE issuer=:issuer'), {'issuer': LOCAL_ISSUER})
            for name, _ in self.roles.values():
                c.exec_driver_sql(f'DROP ROLE {name}')
        self.owner.close()


@pytest.fixture
def world(postgres_url):
    value = World(postgres_url)
    yield value
    value.close()


def test_invited_staff_choose_a_password_sign_in_and_work(world):
    email = world.email()
    link = accounts.add(world.owner, '  '+email.upper()+' ', 'staff')
    client = world.client()
    assert world.sign_in(client, email).status_code == 401  # No password exists before the link is used.
    r = client.post('/auth/password', headers={'Origin': ORIGIN}, json={'token': link['token'], 'password': PASSWORD})
    assert r.status_code == 200, r.text
    r = world.sign_in(client, email.upper())
    assert r.status_code == 200 and r.json()['role'] == 'staff'
    assert send(world.owner, world.auth, client, serviceId='check').status_code == 200
    assert client.post('/auth/logout', headers=headers(world.auth, client), json={}).status_code == 200
    assert client.get('/api/state').status_code == 401
    assert world.sql('SELECT count(*) AS n FROM openturn_identity.sessions')[0]['n'] == 0


def test_a_link_works_once_expires_and_is_replaced_by_a_newer_one(world):
    email = world.email()
    link = accounts.add(world.owner, email, 'staff')
    world.provider.set_password(link['token'], PASSWORD)
    with pytest.raises(RuleError, match='expired or was already used'):
        world.provider.set_password(link['token'], 'another long password')
    assert world.sign_in(world.client(), email).status_code == 200
    first = accounts.reset_password(world.owner, email)
    second = accounts.reset_password(world.owner, email)
    with pytest.raises(RuleError, match='expired or was already used'):
        world.provider.set_password(first['token'], 'another long password')
    world.sql("UPDATE openturn_identity.links SET expires_at=clock_timestamp()-interval '1 second'")
    with pytest.raises(RuleError, match='expired or was already used'):
        world.provider.set_password(second['token'], 'another long password')
    assert world.sign_in(world.client(), email).status_code == 401


def test_simultaneous_use_of_one_link_sets_one_password(world):
    email = world.email()
    link = accounts.add(world.owner, email, 'staff')

    def use(password):
        try:
            world.provider.set_password(link['token'], password)
            return password
        except RuleError as error:
            assert error.status == 400
    with ThreadPoolExecutor(2) as pool:
        won = [p for p in pool.map(use, ['first long password', 'second long password']) if p]
    assert len(won) == 1
    assert world.sign_in(world.client(), email, won[0]).status_code == 200


@pytest.mark.parametrize('password', ['short', 'elevenchars', ' '*20])
def test_weak_passwords_are_refused_and_keep_the_link_usable(world, password):
    email = world.email()
    link = accounts.add(world.owner, email, 'staff')
    r = world.client().post('/auth/password', headers={'Origin': ORIGIN},
                            json={'token': link['token'], 'password': password})
    assert r.status_code == 422 and 'at least 12' in r.text and password not in r.text
    with pytest.raises(RuleError, match='email'):
        world.provider.set_password(link['token'], email.upper())
    world.provider.set_password(link['token'], PASSWORD)


def test_password_route_needs_same_origin_and_is_limited_per_visitor(world):
    client = world.client()
    body = {'token': secrets.token_urlsafe(32), 'password': PASSWORD}
    assert client.post('/auth/password', json=body).status_code == 403
    assert client.post('/auth/password', headers={'Origin': 'https://evil.example'}, json=body).status_code == 403
    codes = [client.post('/auth/password', headers={'Origin': ORIGIN}, json=body).status_code for _ in range(31)]
    assert codes[0] == 400 and codes[-1] == 429


def test_unknown_unset_disabled_and_wrong_all_look_the_same_and_do_the_same_work(world, monkeypatch):
    known, disabled, unset = world.member(), world.member(), world.email()
    accounts.add(world.owner, unset, 'staff')
    accounts.set_enabled(world.owner, disabled, False)
    work = []
    original = hashlib.scrypt

    def counted(*args, **kwargs):
        work.append((kwargs['n'], kwargs['r'], kwargs['p']))
        return original(*args, **kwargs)
    monkeypatch.setattr(local_identity.hashlib, 'scrypt', counted)
    answers = set()
    for email, password in [(known, 'wrong password here'), (disabled, PASSWORD), (unset, PASSWORD),
                            ('nobody@example.test', PASSWORD), ('nobody\x00@example.test', PASSWORD)]:
        r = world.sign_in(world.client(), email, password)
        answers.add((r.status_code, r.text))
    assert len(answers) == 1 and next(iter(answers))[0] == 401
    assert len(work) == 5 and len(set(work)) == 1


def test_repeated_wrong_passwords_lock_the_account_out_for_a_while(world):
    email = world.member()
    time.sleep(301-time.time() % 300 if time.time() % 300 > 275 else 0)  # Counted per five clock minutes: stay in one.
    codes = [world.sign_in(world.client(), email, 'wrong password here').status_code for _ in range(11)]
    assert codes[:10] == [401]*10 and codes[10] == 429
    assert world.sign_in(world.client(), email).status_code == 429


def test_password_checks_are_bounded_and_fail_as_busy(world, monkeypatch):
    email = world.member()
    monkeypatch.setattr(local_identity, 'HASH_WAIT', 0.05)
    monkeypatch.setattr(local_identity, 'HASHING', threading.BoundedSemaphore(1))
    with local_identity.HASHING:
        assert world.sign_in(world.client(), email).status_code == 503
    assert world.sign_in(world.client(), email).status_code == 200


def test_admin_enrolls_signs_in_again_and_a_code_is_never_reused(world):
    email = world.member('admin')
    client = world.client()
    assert world.sign_in(client, email).json()['mfaRequired'] is True
    assert client.get('/api/state').status_code == 403
    abandoned = world.enroll(client)  # A reload during setup must not strand the administrator.
    factor = world.enroll(client)
    assert world.verify(client, abandoned, totp(abandoned['secret'])).status_code == 400
    code = totp(factor['secret'])
    wrong = f'{(int(code)+1) % 1000000:06d}'
    assert wrong in {totp(factor['secret'], 1), totp(factor['secret'], -1)} or \
        world.verify(client, factor, wrong).status_code == 400
    r = world.verify(client, factor, code)
    assert r.status_code == 200 and not r.json()['mfaRequired']
    assert send(world.owner, world.auth, client, 'settings', serviceId='check', name='Local accounts',
                duration=15, open=9, close=17).status_code == 200
    other = world.client()
    r = world.sign_in(other, email)
    assert r.json()['mfaRequired'] is True and r.json()['factors'] == [factor['factor']]
    assert world.verify(other, factor, code).status_code == 400  # Seen over a shoulder, then replayed.
    assert other.get('/api/state').status_code == 403
    assert world.verify(other, factor, totp(factor['secret'], 1)).status_code == 200
    assert other.post('/auth/mfa/enroll', headers=headers(world.auth, other), json={}).status_code == 409


def test_one_code_used_twice_at_once_succeeds_once(world):
    email = world.member()
    sessions = [world.provider.login(email, PASSWORD) for _ in range(2)]
    factor = world.provider.enroll(sessions[0].access)
    code = totp(factor['secret'])

    def use(identity):
        try:
            return world.provider.verify(identity.access, factor['factor'], code, identity.refresh).aal
        except RuleError as error:
            return error.status
    with ThreadPoolExecutor(2) as pool:
        assert sorted(map(str, pool.map(use, sessions))) == ['401', 'aal2']


def test_a_password_only_session_cannot_replace_a_verified_authenticator(world):
    email = world.member()
    identity = world.provider.login(email, PASSWORD)
    factor = world.provider.enroll(identity.access)
    world.provider.verify(identity.access, factor['factor'], totp(factor['secret']), identity.refresh)
    later = world.provider.login(email, PASSWORD)
    assert later.aal == 'aal1' and later.factors == (factor['factor'],)
    with pytest.raises(RuleError) as error:
        world.provider.enroll(later.access)
    assert error.value.status == 409


def due(world):
    world.sql("UPDATE openturn_auth.sessions SET provider_until=clock_timestamp()-interval '1 second'")


def test_renewal_keeps_working_after_a_rolled_back_request(world):
    email, client = world.member(), world.client()
    assert world.sign_in(client, email).status_code == 200
    original = world.provider.renew

    def lose_response(refresh):
        original(refresh)
        world.provider.renew = original
        raise RuleError('Authentication temporarily unavailable.', 503)
    world.provider.renew = lose_response
    due(world)
    assert client.get('/api/state').status_code == 503
    assert client.get('/api/state').status_code == 200
    due(world)
    world.sql("UPDATE openturn_identity.sessions SET expires_at=clock_timestamp()-interval '1 second'")
    assert client.get('/api/state').status_code == 401


def test_sign_out_everywhere_ends_every_session(world):
    email = world.member()
    first, second = world.client(), world.client()
    assert world.sign_in(first, email).status_code == world.sign_in(second, email).status_code == 200
    assert first.post('/auth/logout-all', headers=headers(world.auth, first), json={}).status_code == 200
    assert second.get('/api/state').status_code == 401
    assert world.sql('SELECT count(*) AS n FROM openturn_identity.sessions')[0]['n'] == 0


@pytest.mark.parametrize('change', ['disable', 'password', 'two-step', 'role', 'all'])
def test_operator_changes_end_open_sessions_at_once(world, change):
    email, client = world.member(), world.client()
    assert world.sign_in(client, email).status_code == 200
    assert client.get('/api/state').status_code == 200
    {'disable': lambda: accounts.set_enabled(world.owner, email, False),
     'password': lambda: accounts.reset_password(world.owner, email),
     'two-step': lambda: accounts.reset_two_step(world.owner, email),
     'role': lambda: accounts.set_role(world.owner, email, 'admin'),
     'all': lambda: accounts.sign_out_all(world.owner)}[change]()
    assert client.get('/api/state').status_code == 401
    allowed = change in {'two-step', 'role', 'all'}
    assert world.sign_in(world.client(), email).status_code == (200 if allowed else 401)
    if change == 'disable':
        with pytest.raises(ValueError, match='Enable'):
            accounts.reset_password(world.owner, email)
        accounts.set_enabled(world.owner, email, True)
        assert world.sign_in(world.client(), email).status_code == 200


def test_reset_two_step_lets_an_admin_enroll_a_new_device(world):
    email, client = world.member('admin'), world.client()
    world.sign_in(client, email)
    factor = world.enroll(client)
    assert world.verify(client, factor, totp(factor['secret'])).status_code == 200
    accounts.reset_two_step(world.owner, email)
    again = world.client()
    r = world.sign_in(again, email)
    assert r.json()['mfaRequired'] is True and r.json()['factors'] == []
    replacement = world.enroll(again)
    assert replacement['secret'] != factor['secret']
    assert world.verify(again, replacement, totp(replacement['secret'])).status_code == 200


def test_password_reset_during_sign_in_leaves_no_session(world, monkeypatch):
    """The old password was accepted, then the reset committed before the browser session was stored."""
    email, client = world.member(), world.client()
    original = world.provider.login

    def reset_after(*args):
        identity = original(*args)
        accounts.reset_password(world.owner, email)
        return identity
    monkeypatch.setattr(world.provider, 'login', reset_after)
    assert world.sign_in(client, email).status_code == 401
    assert client.get('/api/state').status_code == 401


def test_the_two_runtime_logins_cannot_reach_each_other(world):
    """A flaw in the web app's main database login must not expose password hashes, nor the reverse."""
    world.member()
    for table in ('accounts', 'sessions', 'factors', 'links'):
        with pytest.raises(DBAPIError) as error, world.store.engine.begin() as c:
            c.execute(text(f'SELECT * FROM openturn_identity.{table}'))
        assert error.value.orig.sqlstate == '42501'
    for statement in ('SELECT * FROM openturn_auth.sessions', 'SELECT * FROM openturn.tickets',
                      "INSERT INTO openturn_identity.accounts(account_id,email) VALUES "
                      "(gen_random_uuid(),'intruder@example.test')",
                      'UPDATE openturn_identity.accounts SET enabled=true',
                      "UPDATE openturn_identity.accounts SET email='intruder@example.test'",
                      'DELETE FROM openturn_identity.accounts',
                      "INSERT INTO openturn_identity.links(account_id,digest,expires_at) SELECT account_id,"
                      "repeat('a',64),clock_timestamp()+interval '1 day' FROM openturn_identity.accounts"):
        with pytest.raises(DBAPIError) as error, world.provider.engine.begin() as c:
            c.execute(text(statement))
        assert error.value.orig.sqlstate == '42501', statement


def test_unsafe_database_logins_are_refused_at_startup(world):
    world.auth.validate_runtime()
    shared = world.login_role('openturn_api', 'openturn_identity')
    for url in (world.url, shared, world.roles['openturn_api'][1],
                world.login_role('openturn_identity', options='CREATEDB')):
        provider = LocalProvider(url, world.keys)
        try:
            with pytest.raises(ValueError, match='Built-in accounts'):
                provider.validate_runtime()
        finally:
            provider.close()
    store = PostgresStore(shared, **world.owner.scope)
    try:
        with pytest.raises(ValueError, match='Secure runtime'):
            Auth(store, world.config, world.provider).validate_runtime()
    finally:
        store.close()


def test_stored_secrets_are_not_readable_and_need_the_identity_key(world):
    email = world.member()
    identity = world.provider.login(email, PASSWORD)
    factor = world.provider.enroll(identity.access)
    stored = json.dumps([[dict(r) for r in world.sql(f'SELECT * FROM openturn_identity.{t}')]
                         for t in ('accounts', 'sessions', 'factors', 'links')], default=str)
    for secret in (PASSWORD, identity.access, factor['secret']):
        assert secret not in stored
    assert identity.access not in repr(identity)
    rotated = LocalProvider(world.config.identity_url, (Fernet.generate_key().decode(), *world.keys))
    wrong = LocalProvider(world.config.identity_url, (Fernet.generate_key().decode(),))
    try:
        with pytest.raises(RuleError) as error:
            wrong.verify(identity.access, factor['factor'], totp(factor['secret']), identity.refresh)
        assert error.value.status == 503
        assert rotated.verify(identity.access, factor['factor'], totp(factor['secret']), identity.refresh).aal == 'aal2'
    finally:
        rotated.close()
        wrong.close()


def test_database_outage_is_retryable_and_says_nothing_private(world):
    email = world.member()
    url = local_url(world.config.identity_url).set(port=1).render_as_string(hide_password=False)
    broken = LocalProvider(url, world.keys)
    try:
        with pytest.raises(RuleError) as error:
            broken.login(email, PASSWORD)
        assert error.value.status == 503 and email not in str(error.value)
    finally:
        broken.close()


def test_account_commands_print_a_link_and_never_take_a_password(world, monkeypatch, capsys):
    monkeypatch.setenv('OPENTURN_POSTGRES_URL', world.url)
    monkeypatch.setenv('OPENTURN_TENANT_ID', world.owner.scope['tenant_id'])
    monkeypatch.setenv('OPENTURN_WORKSPACE_ID', world.owner.scope['workspace_id'])
    monkeypatch.setenv('OPENTURN_AUTH_ORIGIN', 'HTTP://127.0.0.1:4318')
    email = world.email()
    assert accounts.main(['add', email, '--role', 'admin']) == 0
    output = json.loads(capsys.readouterr().out)
    base, token = output['link'].split('/#password=')
    assert base == ORIGIN and output['email'] == email and 'token' not in output
    world.provider.set_password(token, PASSWORD)
    assert accounts.main(['list']) == 0
    assert json.loads(capsys.readouterr().out) == {'accounts': [
        {'email': email, 'role': 'admin', 'enabled': True, 'passwordSet': True, 'twoStep': False}]}
    for command in (['add', email, '--role', 'staff'], ['disable', 'nobody@example.test'], ['add', 'not-an-email', '--role', 'staff']):
        assert accounts.main(command) == 1
        captured = capsys.readouterr()
        assert captured.out == '' and 'Traceback' not in captured.err and captured.err.strip()
    for command in (['add', email], ['list', email], ['disable'], ['disable', email, '--role', 'staff']):
        with pytest.raises(SystemExit):
            accounts.main(command)
    with pytest.raises(SystemExit):
        accounts.main(['add', email, '--role', 'staff', '--password', 'x'])


def test_a_failed_add_leaves_nothing_behind(world):
    email = world.email()
    missing = PostgresStore(world.url, uid(), uid())
    try:
        with pytest.raises(ValueError, match='business'):
            accounts.add(missing, email, 'staff')
    finally:
        missing.close()
    assert world.sql('SELECT count(*) AS n FROM openturn_identity.accounts WHERE email=:e', e=email)[0]['n'] == 0


def local_environment(monkeypatch, world, **changes):
    values = {'OPENTURN_AUTH_PROVIDER': 'local', 'OPENTURN_AUTH_ORIGIN': ORIGIN,
              'OPENTURN_SESSION_KEYS': world.config.encryption_keys[0],
              'OPENTURN_IDENTITY_POSTGRES_URL': world.config.identity_url,
              'OPENTURN_IDENTITY_KEYS': world.keys[0], **changes}
    for name in ('OPENTURN_AUTH_URL', 'OPENTURN_AUTH_ISSUER', 'OPENTURN_AUTH_PUBLISHABLE_KEY'):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_environment_selects_built_in_accounts_without_any_provider_settings(world, monkeypatch):
    local_environment(monkeypatch, world)
    config = AuthConfig.from_environment()
    assert config == world.config
    for secret in (config.identity_url, world.keys[0]):
        assert secret not in repr(config)
    for changes in ({'OPENTURN_AUTH_PROVIDER': 'other'}, {'OPENTURN_IDENTITY_KEYS': None},
                    {'OPENTURN_IDENTITY_KEYS': 'not-a-key'}, {'OPENTURN_IDENTITY_POSTGRES_URL': None},
                    {'OPENTURN_AUTH_PROVIDER': None}):  # Unset still means Supabase, whose settings are absent.
        local_environment(monkeypatch, world, **changes)
        with pytest.raises(ValueError):
            AuthConfig.from_environment()


def test_hosted_profile_still_requires_the_outside_provider(world, monkeypatch):
    local_environment(monkeypatch, world, OPENTURN_RUNTIME='hosted-private')
    with pytest.raises(ValueError, match='Built-in accounts'):
        AuthConfig.from_environment()


def test_supabase_mode_has_no_password_route(world):
    from unittest.mock import patch

    from test_auth import Provider
    provider = Provider()
    config = AuthConfig(ORIGIN, 'http://127.0.0.1:55435', provider.issuer, 'sb_publishable_disposable',
                        world.config.encryption_keys)
    auth = Auth(world.store, config, provider)
    with patch.object(auth, 'validate_runtime'):
        client = TestClient(create_app(world.store, auth=auth), base_url=ORIGIN)
    world.clients.append(client)
    body = {'token': secrets.token_urlsafe(32), 'password': PASSWORD}
    assert client.post('/auth/password', headers={'Origin': ORIGIN}, json=body).status_code in {404, 405}


def test_provider_command_line_points_to_account_commands(world, monkeypatch, capsys):
    from backend import auth_cli
    local_environment(monkeypatch, world)
    monkeypatch.setattr('sys.argv', ['auth_cli', uid(), '--role', 'staff'])
    with pytest.raises(SystemExit):
        auth_cli.main()
    assert 'backend.accounts' in capsys.readouterr().err


def test_identity_engine_uses_the_guarded_local_database():
    with pytest.raises(ValueError):
        LocalProvider('postgresql+psycopg://u:p@db.example.test:5432/openturn', (Fernet.generate_key().decode(),))
    assert local_engine  # The same loopback-only guard as every other local connection.
