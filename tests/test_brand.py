"""A business shows its own name and colour. Only its two-step administrator changes them."""
import re
import secrets
from pathlib import Path

import pytest
from sqlalchemy import text

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_auth import headers
from test_local_identity import World, totp, world  # noqa: F401
from test_team import office  # noqa: F401

from backend import brand
from backend.domain import uid

DARK, LIGHT = '#7a1f3d', '#ffcc00'


def change(world, client, **body):  # noqa: F811
    return client.post('/api/brand', headers=headers(world.auth, client), json=body)


def test_an_administrator_names_and_colours_the_business(office):  # noqa: F811
    world, admin = office.world, office.admin()  # noqa: F811
    assert admin.client.get('/auth/session').json()['brand'] == {'name': 'Harbor Cycle', 'color': None}
    r = change(world, admin.client, name='  Corner Barbers ', color=DARK.upper())
    assert r.status_code == 200, r.text
    assert r.json() == {'ok': True, 'brand': {'name': 'Corner Barbers', 'color': DARK}}
    assert r.headers['x-openturn-role'] == 'admin' and r.headers['x-openturn-session']
    assert admin.client.get('/auth/session').json()['brand'] == {'name': 'Corner Barbers', 'color': DARK}
    assert world.sql('SELECT name,brand_color FROM openturn.tenants WHERE tenant_id=:tenant_id',
                     **world.owner.scope) == [{'name': 'Corner Barbers', 'brand_color': DARK}]
    # No colour puts the default back and keeps the name.
    assert change(world, admin.client, name='Corner Barbers').json()['brand'] == {'name': 'Corner Barbers', 'color': None}
    assert admin.client.get('/auth/session').json()['workspaces'][0]['name'] == 'Corner Barbers'


@pytest.mark.parametrize('body,words', [
    ({'name': 'Shop', 'color': LIGHT}, 'too light'), ({'name': 'Shop', 'color': 'red'}, 'picker'),
    ({'name': 'Shop', 'color': '#12345'}, 'picker'), ({'name': '   '}, 'name'), ({'name': 'Shop\x07'}, 'name'),
    ({'name': 'x'*101}, ''), ({'name': ''}, ''), ({'name': 'Shop', 'logo': 'x'}, ''), ({'color': DARK}, '')])
def test_a_name_or_colour_that_would_not_work_is_refused(office, body, words):  # noqa: F811
    world, admin = office.world, office.admin()  # noqa: F811
    r = change(world, admin.client, **body)
    assert r.status_code == 422 and words in r.text
    assert admin.client.get('/auth/session').json()['brand'] == {'name': 'Harbor Cycle', 'color': None}


def test_only_a_two_step_administrator_may_change_it(office):  # noqa: F811
    world = office.world  # noqa: F811
    staff, half, nobody = world.client(), world.client(), world.client()
    world.sign_in(staff, world.member())
    assert staff.get('/auth/session').json()['brand'] == {'name': 'Harbor Cycle', 'color': None}  # Staff see it.
    assert change(world, staff, name='Mine').status_code == 403
    world.sign_in(half, world.member('admin'))  # An administrator who has not yet passed the second step.
    assert change(world, half, name='Mine').status_code in {401, 403}
    assert nobody.post('/api/brand', headers={'Origin': world.auth.config.origin}, json={'name': 'Mine'}).status_code == 401
    admin = office.admin()
    assert admin.client.post('/api/brand', headers={'Origin': world.auth.config.origin},
                             json={'name': 'Mine'}).status_code in {401, 403}  # No request token.
    assert world.sql('SELECT name FROM openturn.tenants WHERE tenant_id=:tenant_id', **world.owner.scope) == [{'name': 'Harbor Cycle'}]


def test_the_database_checks_the_session_and_the_values_itself(office):  # noqa: F811
    """The web login gains no access to the business row, and the function refuses what the app would refuse."""
    world, admin = office.world, office.admin()  # noqa: F811
    staff = world.client()
    world.sign_in(staff, world.member())
    from backend.auth import digest
    sessions = {name: digest(client.cookies.get(world.config.cookie)) for name, client in (('admin', admin.client), ('staff', staff))}
    call = text('SELECT openturn_auth.brand_change(:session,:name,:color)')
    with world.store.engine.begin() as c:
        for session in ('', 'x'*64, sessions['staff']):
            assert c.execute(call, {'session': session, 'name': 'Mine', 'color': None}).scalar_one() == 'denied'
        for name, color in ((None, None), ('', None), (' Mine', None), ('Mine ', None), ('x'*101, None), ('Mi\nne', None),
                            ('Mine', 'red'), ('Mine', '#ABCDEF'), ('Mine', '#12345')):
            assert c.execute(call, {'session': sessions['admin'], 'name': name, 'color': color}).scalar_one() == 'invalid'
        assert c.execute(text('SELECT count(*) FROM openturn.tenants')).scalar_one() == 0  # Nobody is named here.
    actor = str(world.sql('SELECT actor_id FROM openturn_auth.sessions WHERE digest=:d', d=sessions['admin'])[0]['actor_id'])
    with pytest.raises(Exception, match='permission denied'), world.store.engine.begin() as c:
        # Even named as the administrator, the web login may read its business row but never write it.
        c.execute(text("SELECT set_config('openturn.actor_id',:actor,true)"), {'actor': actor})
        assert c.execute(text('SELECT count(*) FROM openturn.tenants')).scalar_one() == 1
        c.execute(text("UPDATE openturn.tenants SET name='Mine'"))
    assert world.sql('SELECT name,brand_color FROM openturn.tenants WHERE tenant_id=:tenant_id',
                     **world.owner.scope) == [{'name': 'Harbor Cycle', 'brand_color': None}]


def test_a_customer_link_carries_its_own_business_only_while_published(office):  # noqa: F811
    world, admin = office.world, office.admin()  # noqa: F811
    assert change(world, admin.client, name='Corner Barbers', color=DARK).status_code == 200
    entry = secrets.token_hex(16)
    world.sql("""INSERT INTO openturn_auth.publications (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
                 VALUES (:tenant_id,:workspace_id,:entry,true,false)""", **world.owner.scope, entry=entry)
    with world.store.engine.begin() as c:
        assert brand.of_entry(c, entry) == {'name': 'Corner Barbers', 'color': DARK}
        assert brand.of_entry(c, secrets.token_hex(16)) is None and brand.of_entry(c, '') is None
    world.sql('UPDATE openturn_auth.publications SET guest_enabled=false WHERE entry_id=:entry', entry=entry)
    with world.store.engine.begin() as c:
        assert brand.of_entry(c, entry) is None


def test_the_colour_rule_matches_white_text():
    assert brand.contrast_with_white('#000000') == pytest.approx(21) and brand.contrast_with_white('#ffffff') == pytest.approx(1)
    assert brand.contrast_with_white('#1c5847') > 4.5 > brand.contrast_with_white('#3aa17e')  # The default passes.


@pytest.mark.server_roles
def test_an_install_with_one_business_shows_it_before_sign_in_and_the_step_back_removes_it(postgres_url, monkeypatch):
    """On its own database, because the answer depends on how many businesses the whole database holds."""
    from alembic import command
    from alembic.config import Config

    from backend.pg_config import local_engine, local_url

    monkeypatch.setattr(brand, 'KEEP', 0)  # This test changes the row behind the app's back.
    name = 'openturn_disposable_brand_'+uid().replace('-', '')
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f'CREATE DATABASE {name}')
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.attributes['url'] = url
    first = second = None
    try:
        command.upgrade(config, 'head')
        first = World(url)
        client = first.client()
        assert client.get('/api/config').json()['brand'] == {'name': 'Harbor Cycle', 'color': None}
        first.sql("UPDATE openturn.tenants SET name='Corner Barbers',brand_color=:color", color=DARK)
        assert client.get('/api/config').json() == {'authMode': 'secure', 'source': client.get('/api/config').json()['source'],
                                                    'brand': {'name': 'Corner Barbers', 'color': DARK}}
        second = World(url)  # A second business: the sign-in page can no longer say whose it is.
        assert client.get('/api/config').json()['brand'] is None
        assert second.client().get('/api/config').json()['brand'] is None
        second.close()
        second = None
        assert client.get('/api/config').json()['brand'] == {'name': 'Corner Barbers', 'color': DARK}
        first.close()
        first = None
        command.downgrade(config, '0019')
        engine = local_engine(url)
        with engine.begin() as c:
            assert not c.execute(text("SELECT 1 FROM information_schema.columns WHERE table_schema='openturn' "
                                      "AND table_name='tenants' AND column_name='brand_color'")).first()
            assert not c.execute(text("SELECT 1 FROM pg_proc WHERE proname IN ('branding','entry_brand','brand_change')")).first()
            assert not c.execute(text("SELECT 1 FROM pg_policies WHERE policyname LIKE 'owner_brand%'")).first()
        engine.dispose()
        command.upgrade(config, 'head')
    finally:
        for value in (second, first):
            if value:
                value.close()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {name} WITH (FORCE)')
        admin.dispose()


@pytest.mark.server_roles
def test_it_works_where_the_database_owner_cannot_bypass_row_security(postgres_url, monkeypatch):
    """A hosted database often gives its owner no such right. The functions run as that owner and must still see."""
    from alembic import command
    from alembic.config import Config

    from backend.pg_config import local_engine, local_url

    suffix = uid().replace('-', '')
    name, owner, password = 'openturn_disposable_plain_'+suffix, 'brand_owner_'+suffix, uid()
    base = local_url(postgres_url)
    admin = local_engine(postgres_url)
    groups = [g for g, in admin.connect().execute(text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'openturn\\_%' "
                                                       "AND NOT rolcanlogin AND rolname NOT LIKE 'openturn\\_test\\_%'"))]
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f"CREATE ROLE {owner} LOGIN CREATEROLE PASSWORD '{password}'")
        c.exec_driver_sql(f'CREATE DATABASE {name} OWNER {owner}')
        for group in groups:
            c.exec_driver_sql(f'GRANT {group} TO {owner} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE')
    config = Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    config.attributes['url'] = base.set(database=name, username=owner, password=password).render_as_string(hide_password=False)
    data = None
    try:
        command.upgrade(config, 'head')
        # The business and its people are put there by the fixture's own login; only the functions belong to the plain owner.
        data = World(base.set(database=name).render_as_string(hide_password=False))
        assert data.sql("SELECT NOT (rolsuper OR rolbypassrls) AS plain FROM pg_roles WHERE rolname=:owner", owner=owner)[0]['plain']
        assert {r['owner'] for r in data.sql("SELECT pg_get_userbyid(proowner) AS owner FROM pg_proc "
                                             "WHERE proname IN ('branding','entry_brand','brand_change')")} == {owner}
        client = data.client()
        assert data.sign_in(client, data.member('admin')).status_code == 200
        factor = data.enroll(client)
        assert data.verify(client, factor, totp(factor['secret'])).status_code == 200
        assert change(data, client, name='Corner Barbers', color=DARK).status_code == 200
        assert client.get('/api/config').json()['brand'] == {'name': 'Corner Barbers', 'color': DARK}
        entry = secrets.token_hex(16)
        data.sql("""INSERT INTO openturn_auth.publications (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
                    VALUES (:tenant_id,:workspace_id,:entry,false,true)""", **data.owner.scope, entry=entry)
        with data.store.engine.begin() as c:
            assert brand.of_entry(c, entry) == {'name': 'Corner Barbers', 'color': DARK}
    finally:
        if data:
            data.close()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {name} WITH (FORCE)')
            c.exec_driver_sql(f'DROP ROLE {owner}')
        admin.dispose()


def test_the_page_still_opens_when_the_database_cannot_answer(world, monkeypatch):  # noqa: F811
    """Every page asks for this first, signed in or not. A database fault must not leave it blank."""
    from contextlib import contextmanager

    from backend.abuse import Capacity
    from backend.domain import RuleError

    client, real, calls = world.client(), world.auth.database, []
    monkeypatch.setattr(brand, 'KEEP', 0)
    before = client.get('/api/config').json()
    for fault in (RuleError('Authentication database unavailable. Try again.', 503),
                  RuleError('Request could not be completed.', 500), Capacity()):
        @contextmanager
        def broken(engine=None, fault=fault):
            calls.append(fault)
            raise fault
            yield
        monkeypatch.setattr(world.auth, 'database', broken)
        answer = client.get('/api/config')
        assert answer.status_code == 200 and answer.json() == before, answer.text  # What it last said.
        world.auth.brand_kept = None  # A server that has never had an answer.
        answer = client.get('/api/config')
        assert answer.status_code == 200 and answer.json() == {**before, 'brand': None}, answer.text
        world.auth.brand_kept = (0, before['brand'])
    assert len(calls) == 6
    # Nobody is limited on this route, so it must not reach the database on every request.
    monkeypatch.setattr(brand, 'KEEP', 60)

    @contextmanager
    def counted(engine=None):
        calls.append('asked')
        with real(engine) as c:
            yield c
    monkeypatch.setattr(world.auth, 'database', counted)
    del calls[:]
    assert [client.get('/api/config').status_code for _ in range(5)] == [200]*5
    assert calls == ['asked']


def guides_behind(root, revision):
    """What is wrong with the revision the guides under root name, as a list of words."""
    docs = root/'docs'
    patterns = (r'head`? \((\d{4})\)', r'current head (\d{4})', r'requires revision \*\*(\d{4})\*\*',
                r'should end at revision `(\d{4})`')
    named = {(path.name, found) for path in [*docs.glob('*.md'), *docs.glob('testing/*.md')]
             for pattern in patterns for found in re.findall(pattern, path.read_text())}
    wrong = [f'{name} names {found}' for name, found in sorted(named) if found != revision]
    # The public copy carries four guides and not the tool that makes it. Everywhere else, every guide is expected.
    if (root/'ops/public_release.py').is_file():
        deployment = docs/'container-deployment.md'
        if len(named) < 9:
            wrong.append(f'only {len(named)} guides name the revision')
        if not deployment.is_file() or f'Revision {revision} ' not in deployment.read_text():
            wrong.append('container-deployment.md does not describe the revision')
    return wrong


def test_the_guides_name_the_revision_the_code_requires(tmp_path):
    """An operator checks the revision a guide names; one behind, the secure API refuses to start."""
    import shutil

    from backend.pg_config import REVISION

    root = Path(__file__).resolve().parents[1]
    assert guides_behind(root, REVISION) == []
    if not (root/'ops/public_release.py').is_file():
        return
    # A guide that goes missing here must be noticed; the same folder as a public copy is complete.
    shutil.copytree(root/'docs', tmp_path/'docs')
    (tmp_path/'ops').mkdir()
    (tmp_path/'ops/public_release.py').write_text('')
    (tmp_path/'docs'/'container-deployment.md').unlink()
    assert guides_behind(tmp_path, REVISION) == ['container-deployment.md does not describe the revision']
    for guide in (tmp_path/'docs').glob('*.md'):
        if guide.name not in {'accounts.md', 'agent-setup.md', 'api.md', 'security-boundaries.md', 'self-hosting.md'}:
            guide.unlink()
    assert any(words.startswith('only ') for words in guides_behind(tmp_path, REVISION))
    (tmp_path/'ops/public_release.py').unlink()
    assert guides_behind(tmp_path, REVISION) == []
    (tmp_path/'docs/api.md').write_text('Apply current head (0001).')
    assert guides_behind(tmp_path, REVISION) == ['api.md names 0001']
