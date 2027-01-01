"""An administrator manages built-in accounts from the app, through two narrow database functions."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_auth import Provider, headers
from test_local_identity import ORIGIN, PASSWORD, totp, world  # noqa: F401

from backend import accounts, auth
from backend.app import create_app
from backend.auth import Auth, AuthConfig, digest
from backend.domain import uid


@pytest.fixture
def office(world):  # noqa: F811
    """A signed-in administrator and a colleague."""
    def admin():
        email, client = world.member('admin'), world.client()
        assert world.sign_in(client, email).status_code == 200
        factor = world.enroll(client)
        r = world.verify(client, factor, totp(factor['secret']))
        assert r.status_code == 200 and r.json()['team'] is True
        return SimpleNamespace(email=email, client=client)

    def change(who, action, **body):
        return who.client.post('/api/team', headers=headers(world.auth, who.client), json={'action': action, **body})

    def member(email):
        return next((p for p in accounts_by_email(world, email)), None)
    return SimpleNamespace(world=world, admin=admin, change=change, id=member)


def accounts_by_email(world, email):  # noqa: F811
    return [str(r['account_id']) for r in world.sql(
        'SELECT account_id FROM openturn_identity.accounts WHERE email=:email', email=email)]


def listed(who):
    r = who.client.get('/api/team')
    assert r.status_code == 200, r.text
    assert r.headers['x-openturn-role'] == 'admin' and r.headers['x-openturn-session']
    return {p['email']: p for p in r.json()['team']}


def test_an_administrator_adds_someone_who_can_then_sign_in(office):
    world, admin = office.world, office.admin()  # noqa: F811
    email = world.email()
    r = office.change(admin, 'add', email=' '+email.upper(), role='staff')
    assert r.status_code == 200, r.text
    assert r.json()['link'].startswith(ORIGIN+'/#password=')
    assert listed(admin)[email] == {'id': office.id(email), 'email': email, 'role': 'staff', 'enabled': True,
                                    'passwordSet': False, 'twoStep': False, 'self': False}
    token = r.json()['link'].split('=')[1]
    assert token not in str(world.sql('SELECT * FROM openturn_identity.links'))
    client = world.client()
    assert client.post('/auth/password', headers={'Origin': ORIGIN},
                       json={'token': token, 'password': PASSWORD}).status_code == 200
    signed = world.sign_in(client, email)
    assert signed.json()['role'] == 'staff' and signed.json()['team'] is False
    assert office.change(admin, 'add', email=email, role='admin').status_code == 409
    for wrong in ({'email': 'nobody', 'role': 'staff'}, {'email': world.email(), 'role': 'owner'}, {'email': world.email()}):
        assert office.change(admin, 'add', **wrong).status_code == 422


@pytest.mark.parametrize('action,extra', [('role', {'role': 'admin'}), ('disable', {}), ('reset-password', {}),
                                          ('reset-two-step', {})])
def test_every_change_takes_effect_and_signs_the_person_out(office, action, extra):
    world, admin = office.world, office.admin()  # noqa: F811
    email, client = world.member(), world.client()
    assert world.sign_in(client, email).status_code == 200
    r = office.change(admin, action, member=office.id(email), **extra)
    assert r.status_code == 200, r.text
    assert client.get('/auth/session').status_code == 401
    again = world.sign_in(client, email)
    if action == 'role':
        assert again.json()['role'] == 'admin'
    elif action == 'reset-two-step':
        assert again.status_code == 200
    else:
        assert again.status_code == 401
    if action == 'reset-password':
        world.provider.set_password(r.json()['link'].split('=')[1], 'another long phrase')
        assert world.sign_in(client, email, 'another long phrase').status_code == 200
    if action == 'disable':
        assert office.change(admin, 'reset-password', member=office.id(email)).status_code == 409
        assert office.change(admin, 'enable', member=office.id(email)).status_code == 200
        assert world.sign_in(client, email).status_code == 200


def test_a_lost_authenticator_can_be_replaced(office):
    world, admin, other = office.world, office.admin(), office.admin()  # noqa: F811
    assert listed(admin)[other.email]['twoStep'] is True
    assert office.change(admin, 'reset-two-step', member=office.id(other.email)).status_code == 200
    r = world.sign_in(other.client, other.email)
    assert r.json()['mfaRequired'] and not r.json()['factors']


def test_nobody_can_change_their_own_access_so_an_administrator_always_remains(office):
    admin = office.admin()
    me = office.id(admin.email)
    for action, extra in (('role', {'role': 'staff'}), ('disable', {}), ('reset-password', {}), ('reset-two-step', {})):
        assert office.change(admin, action, member=me, **extra).status_code == 409
    assert listed(admin)[admin.email]['self'] is True


def test_two_administrators_cannot_remove_each_other(office):
    first, second = office.admin(), office.admin()
    ids = [office.id(second.email), office.id(first.email)]
    # Prepared first: once one of them is demoted, the other's session no longer gives out what a request needs.
    prepared = [headers(office.world.auth, who.client) for who in (first, second)]
    start = threading.Barrier(2)

    def demote(who, sent, target):
        start.wait()
        return who.client.post('/api/team', headers=sent, json={
            'action': 'role', 'member': target, 'role': 'staff'}).status_code
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(demote, (first, second), prepared, ids))
    assert codes[0] == 200 and codes[1] in {401, 403}
    assert office.world.sql("""SELECT count(*) AS n FROM openturn_auth.memberships
        WHERE tenant_id=:tenant_id AND role='admin'""", **office.world.owner.scope)[0]['n'] == 1


def test_only_a_verified_administrator_may_look_or_change(office):
    world, admin = office.world, office.admin()  # noqa: F811
    email, staff, half = world.member(), world.client(), world.client()
    world.sign_in(staff, email)
    world.sign_in(half, world.member('admin'))  # Password only.
    target = office.id(email)
    for client in (staff, half):
        assert client.get('/api/team').status_code == 403
        r = client.post('/api/team', headers=headers(world.auth, client), json={'action': 'disable', 'member': target})
        assert r.status_code == 403
    assert world.client().get('/api/team').status_code == 401
    r = admin.client.post('/api/team', headers={'Origin': ORIGIN, 'x-openturn-csrf': 'wrong'},
                          json={'action': 'disable', 'member': target})
    assert r.status_code == 403 and listed(admin)[email]['enabled']
    assert office.change(admin, 'disable', member=uid()).status_code == 404


def test_only_a_checked_administrator_waits_for_the_team_lock(office):
    """Otherwise anyone could hold up every administrator by sending requests that will be refused."""
    world, admin = office.world, office.admin()  # noqa: F811
    email, staff = world.member(), world.client()
    world.sign_in(staff, email)
    body = {'action': 'disable', 'member': office.id(email)}
    with world.owner.engine.begin() as c:
        c.execute(text('SELECT pg_advisory_xact_lock(1330925618)'))
        # A request that waited for the lock would get none of these answers: the database gives up on it first.
        assert world.client().post('/api/team', headers={'Origin': ORIGIN}, json=body).status_code == 401
        assert staff.post('/api/team', headers=headers(world.auth, staff), json=body).status_code == 403
        assert admin.client.post('/api/team', headers={'Origin': ORIGIN, 'x-openturn-csrf': 'wrong'}, json=body).status_code == 403


def test_accounts_are_locked_in_the_same_order_as_everywhere_else(office, monkeypatch):
    """Signing everyone out locks accounts by ID. A change that held a later one while waiting would deadlock."""
    world, admin = office.world, office.admin()  # noqa: F811
    actor = text("SELECT actor_id FROM openturn_auth.actors WHERE issuer='urn:openturn:accounts' AND subject=:subject")

    def actor_of(email):
        with world.owner.engine.begin() as c:
            return c.execute(actor, {'subject': office.id(email)}).scalar_one()
    mine = actor_of(admin.email)
    # IDs are random. Hand the colleague the IDs just before the administrator's, so the order is never left to luck.
    earlier = (str(UUID(int=UUID(str(mine)).int-step)) for step in range(1, 9))
    email = world.email()
    with monkeypatch.context() as patch:
        patch.setattr(auth, 'uid', lambda: next(earlier))
        accounts.add(world.owner, email, 'staff')
    assert actor_of(email) < mine
    lock = text('SELECT 1 FROM openturn_auth.actors WHERE actor_id=:id FOR UPDATE NOWAIT')
    with ThreadPoolExecutor(1) as pool:
        with world.owner.engine.begin() as c:
            c.execute(lock, {'id': actor_of(email)})
            answer = pool.submit(office.change, admin, 'disable', member=office.id(email))
            until = time.monotonic()+4
            while not c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' "
                                     "AND datname=current_database()")).scalar_one():
                assert time.monotonic() < until, 'The change never waited.'
                time.sleep(.02)
            c.execute(lock, {'id': mine})  # Free: the waiting change holds no later account.
        assert answer.result().status_code == 200


def test_the_database_checks_the_session_itself(office):
    """The web login gains no table access, and its functions refuse anything but a two-step administrator."""
    world, admin = office.world, office.admin()  # noqa: F811
    email, staff = world.member(), world.client()
    world.sign_in(staff, email)
    target = office.id(email)
    call = text("SELECT openturn_auth.team_change(:session,:action,:target,NULL,'admin',NULL)")
    sessions = {name: digest(client.cookies.get(world.config.cookie))
                for name, client in (('admin', admin.client), ('staff', staff))}
    with world.store.engine.begin() as c:
        for session in ('', 'x'*64, sessions['staff']):
            assert c.execute(call, {'session': session, 'action': 'role', 'target': target}).scalar_one() == 'denied'
            assert not c.execute(text('SELECT * FROM openturn_auth.team_list(:s)'), {'s': session}).all()
        for action in ('', 'drop', 'reset-password'):  # The last one has no link digest.
            assert c.execute(call, {'session': sessions['admin'], 'action': action, 'target': target}).scalar_one() == 'invalid'
    for statement in ('SELECT * FROM openturn_identity.accounts', "SELECT * FROM openturn_auth.team_admin('x')",
                      "UPDATE openturn_auth.memberships SET role='admin'",
                      "INSERT INTO openturn_auth.memberships SELECT * FROM openturn_auth.memberships"):
        with pytest.raises(DBAPIError, match='permission denied'), world.store.engine.begin() as c:
            c.execute(text(statement))
    with pytest.raises(DBAPIError, match='permission denied'), world.provider.engine.begin() as c:
        c.execute(call, {'session': sessions['admin'], 'action': 'role', 'target': target})


def test_another_business_is_out_of_reach(office):
    """One install has one business today; the functions still never cross that line."""
    from backend.domain import initial
    from backend.postgres import PostgresStore
    world, admin = office.world, office.admin()  # noqa: F811
    other = PostgresStore(world.url, uid(), uid())
    other.import_fixture(initial(seed=False))
    email = world.email()
    try:
        accounts.add(other, email, 'staff')
        assert email not in listed(admin)
        assert office.change(admin, 'disable', member=office.id(email)).status_code == 404
    finally:
        with other.engine.begin() as c:
            c.execute(text('DELETE FROM openturn_auth.memberships WHERE tenant_id=:tenant_id'), other.scope)
            with other.authorized(c, uid()), other.atomic() as (conn, _, _real):
                other._purge(conn, configuration=True)
                for table in ('workspaces', 'tenants'):
                    conn.execute(text(f'DELETE FROM openturn.{table} WHERE tenant_id=:tenant_id'), other.scope)
        other.close()


def test_outside_accounts_have_no_team_routes(world):  # noqa: F811
    provider = Provider()
    config = AuthConfig(ORIGIN, 'http://127.0.0.1:55435', provider.issuer, 'sb_publishable_disposable',
                        world.config.encryption_keys)
    outside = create_app(world.store, auth=Auth(world.store, config, provider))
    assert '/api/team' in {getattr(r, 'path', '') for r in world.app.routes}
    assert '/api/team' not in {getattr(r, 'path', '') for r in outside.routes}
