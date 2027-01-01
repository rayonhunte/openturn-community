"""Offline SQL rendering must produce executable SQL, not driver-escaped SQL."""
import io
from pathlib import Path

import pytest

pytest.importorskip("alembic")

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
# Every test here replays migrations; their role-membership checks are server-wide.
pytestmark = pytest.mark.server_roles


def offline_sql(url):
    output = io.StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    config.attributes["url"] = url
    command.upgrade(config, "head", sql=True)
    return output.getvalue()


def test_offline_migration_sql_has_unescaped_row_declarations():
    # Deliberately unreachable port: rendering must not need a running database.
    sql = offline_sql("postgresql+psycopg://unused:unused@127.0.0.1:1/openturn_disposable_offline")
    assert "openturn.tickets%ROWTYPE" in sql
    assert "openturn.reservations%ROWTYPE" in sql
    assert "%%ROWTYPE" not in sql
    assert "CREATE SCHEMA IF NOT EXISTS openturn" in sql
    assert "'0003'" in sql


def test_generated_offline_sql_applies_to_disposable_postgres(postgres_url):
    from sqlalchemy import text

    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore

    name = "openturn_disposable_offline_" + uid().replace("-", "")
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {name}")
    engine = local_engine(url)
    store = None
    try:
        # The generated script contains its own BEGIN/COMMIT and is applied as a SQL file would be.
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as connection:
            # A SQL file has no DBAPI parameters; otherwise Psycopg parses literal percent signs as placeholders.
            connection.exec_driver_sql(offline_sql(url))
            assert connection.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() == "0024"
        real = 1792575000000
        store = PostgresStore(url, uid(), uid(), clock_source=lambda: real)
        fixture = initial(real=real)
        assert store.import_fixture(fixture) == fixture  # Exercises the generated functions/triggers too.
        assert store.get() == fixture
    finally:
        if store:
            store.close()
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


def test_auth_upgrade_preserves_legacy_core_state_and_unowned_receipts(postgres_url):
    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore

    name = 'openturn_disposable_auth_upgrade_' + uid().replace('-', '')
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    config = Config(str(ROOT / 'alembic.ini'))
    config.attributes['url'] = url
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
        connection.exec_driver_sql(f'CREATE DATABASE {name}')
    store = None
    try:
        command.upgrade(config, 'head')
        scope = dict(tenant_id=uid(), workspace_id=uid())
        real = 1792575000000
        store = PostgresStore(url, **scope, clock_source=lambda: real)
        store.import_fixture(initial(real=real))
        state = store.get()
        store.command({'type': 'join', 'serviceId': 'check'}, 'legacy-retry', state['version'], state['session'])
        expected = store.get()
        store.close()
        # Recreate a populated pre-auth revision with ordinary NULL-owner receipts.
        # This is an auxiliary disposable database, never one containing secure-mode records.
        command.downgrade(config, '0003')
        command.upgrade(config, 'head')
        store = PostgresStore(url, **scope, clock_source=lambda: real)
        assert store.get() == expected
        assert store.command({'type': 'join', 'serviceId': 'check'}, 'legacy-retry', state['version'],
                             state['session']) == expected['receipts']['legacy-retry']['result']
    finally:
        if store:
            store.close()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
            connection.exec_driver_sql(f'DROP DATABASE {name}')
        admin.dispose()


def test_tenant_upgrade_preserves_data_unbinds_legacy_sessions_and_revokes_data_api_grants(postgres_url):
    from sqlalchemy import text

    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore
    name='openturn_disposable_tenant_upgrade_'+uid().replace('-','')
    url=local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin=local_engine(postgres_url)
    created=[]
    with admin.begin() as c:
        for role in ('anon','authenticated','service_role'):
            if not c.execute(text('SELECT EXISTS(SELECT FROM pg_roles WHERE rolname=:name)'),{'name':role}).scalar_one():
                c.exec_driver_sql(f'CREATE ROLE {role} NOLOGIN'+(' BYPASSRLS' if role=='service_role' else ''))
                created.append(role)
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql(f'CREATE DATABASE {name}')
    config=Config(str(ROOT/'alembic.ini'))
    config.attributes['url']=url
    store=None
    engine=local_engine(url)
    actor,subject=uid(),uid()
    try:
        command.upgrade(config,'head')
        scope={'tenant_id':uid(),'workspace_id':uid()}
        store=PostgresStore(url,**scope)
        expected=store.import_fixture(initial())
        store.close()
        store=None
        command.downgrade(config,'0004')
        with engine.begin() as c:
            c.execute(text("INSERT INTO openturn_auth.actors(actor_id,issuer,subject) VALUES (:actor,'fictional',:subject)"),
                      {'actor':actor,'subject':subject})
            c.execute(text("""INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
                VALUES (:actor,:tenant_id,:workspace_id,'staff')"""),{**scope,'actor':actor})
            c.execute(text("""INSERT INTO openturn_auth.sessions(digest,actor_id,csrf_digest,expires_at,tokens)
                VALUES (:digest,:actor,:csrf,clock_timestamp()+interval '1 hour','fictional encrypted fixture')"""),
                      {'digest':'a'*64,'actor':actor,'csrf':'b'*64})
            original=c.execute(text('SELECT created_at,expires_at,tokens FROM openturn_auth.sessions')).one()
            c.exec_driver_sql('GRANT USAGE ON SCHEMA openturn,openturn_auth TO PUBLIC,anon,authenticated,service_role')
            c.exec_driver_sql('GRANT SELECT ON ALL TABLES IN SCHEMA openturn,openturn_auth TO PUBLIC,anon,authenticated,service_role')
        command.upgrade(config,'head')
        store=PostgresStore(url,**scope)
        assert store.get()==expected
        with engine.begin() as c:
            row=c.execute(text('SELECT * FROM openturn_auth.sessions')).mappings().one()
            assert row['tenant_id'] is None and row['workspace_id'] is None
            assert (row['created_at'],row['expires_at'],row['tokens'])==tuple(original)
            assert row['admission_at']==row['created_at']
            for role in ('anon','authenticated','service_role'):
                assert not c.execute(text("SELECT has_schema_privilege(:role,'openturn','USAGE')"),{'role':role}).scalar_one()
                for table in ('openturn.tickets','openturn_auth.sessions'):
                    assert not c.execute(text("SELECT has_table_privilege(:role,:table,'SELECT')"),
                                         {'role':role,'table':table}).scalar_one()
    finally:
        if store:
            store.close()
        engine.dispose()
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql(f'DROP DATABASE {name}')
        with admin.begin() as c:
            for role in created:
                c.exec_driver_sql(f'DROP ROLE {role}')
        admin.dispose()

def test_guest_upgrade_preserves_core_and_staff_session_with_default_opt_out(postgres_url):
    from sqlalchemy import text

    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore

    name = "openturn_disposable_guest_upgrade_" + uid().replace("-", "")
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    engine = local_engine(url)
    store = None
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["url"] = url
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql(f"CREATE DATABASE {name}")
    try:
        command.upgrade(config, "head")
        scope = {"tenant_id": uid(), "workspace_id": uid()}
        store = PostgresStore(url, **scope)
        state = store.import_fixture(initial())
        store.close()
        store = None
        command.downgrade(config, "0005")
        with engine.begin() as c:
            actor, subject = uid(), uid()
            c.execute(
                text("INSERT INTO openturn_auth.actors(actor_id,issuer,subject) VALUES (:actor,'fixture',:subject)"),
                {"actor": actor, "subject": subject},
            )
            c.execute(
                text("""INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
                VALUES (:actor,:tenant_id,:workspace_id,'staff')"""),
                {**scope, "actor": actor},
            )
            c.execute(
                text("""INSERT INTO openturn_auth.sessions
                (digest,actor_id,csrf_digest,expires_at,tokens,tenant_id,workspace_id)
                VALUES (:d,:actor,:csrf,clock_timestamp()+interval '1 hour','fictional protected tokens',
                        :tenant_id,:workspace_id)"""),
                {**scope, "d": "a" * 64, "csrf": "b" * 64, "actor": actor},
            )
            original = dict(c.execute(text("SELECT * FROM openturn_auth.sessions")).mappings().one())
        command.upgrade(config, "head")
        store = PostgresStore(url, **scope)
        assert store.get() == state
        with engine.begin() as c:
            assert dict(c.execute(text("SELECT * FROM openturn_auth.sessions")).mappings().one()) == original
            assert c.execute(text("SELECT count(*) FROM openturn_auth.publications")).scalar_one() == 0
            for table in ("guest_sessions", "guest_grants", "guest_links", "guest_receipts"):
                assert c.execute(text(f"SELECT count(*) FROM openturn_auth.{table}")).scalar_one() == 0
    finally:
        if store:
            store.close()
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()

def test_retention_upgrade_preserves_publication_guest_rights_and_roundtrip(postgres_url):
    import secrets

    from sqlalchemy import text

    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore

    name = "openturn_disposable_retention_upgrade_"+uid().replace("-", "")
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin, engine = local_engine(postgres_url), local_engine(url)
    config = Config(str(ROOT/"alembic.ini"))
    config.attributes["url"] = url
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql(f"CREATE DATABASE {name}")
    store = None
    try:
        command.upgrade(config, "head")
        store = PostgresStore(url, uid(), uid())
        state = store.import_fixture(initial())
        scope = store.scope
        store.close()
        store = None
        command.downgrade(config, "0006")
        with engine.begin() as c:
            guest, entry = uid(), secrets.token_hex(16)
            c.execute(text("""INSERT INTO openturn_auth.guest_sessions(guest_id,digest,expires_at)
                VALUES (:g,:d,clock_timestamp()+interval '1 hour')"""), {"g": guest, "d": "a"*64})
            c.execute(text("""INSERT INTO openturn_auth.publications
                (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
                VALUES (:tenant_id,:workspace_id,:entry,true,true)"""), {**scope, "entry": entry})
            c.execute(text("""INSERT INTO openturn_auth.guest_grants
                (tenant_id,workspace_id,ticket_id,guest_id,expires_at)
                VALUES (:tenant_id,:workspace_id,:ticket,:g,clock_timestamp()+interval '1 hour')"""),
                      {**scope, "ticket": state["tickets"][0]["id"], "g": guest})
            expected = {t: c.execute(text(f"SELECT * FROM openturn_auth.{t}")).all()
                        for t in ("publications", "guest_sessions", "guest_grants")}
        command.upgrade(config, "head")
        store = PostgresStore(url, **scope)
        assert store.get() == state
        with engine.begin() as c:
            for table, rows in expected.items():
                assert c.execute(text(f"SELECT * FROM openturn_auth.{table}")).all() == rows
            assert c.execute(text("SELECT cleanup_generation FROM openturn.workspaces")).scalar_one() is None
        store.close()
        store = None
        command.downgrade(config, "0006")
        with engine.begin() as c:
            for table, rows in expected.items():
                assert c.execute(text(f"SELECT * FROM openturn_auth.{table}")).all() == rows
            assert not c.execute(text("SELECT has_column_privilege('openturn_auth_cleanup','openturn_auth.sessions','digest','SELECT')")).scalar_one()
        command.upgrade(config, "head")
        store = PostgresStore(url, **scope)
        assert store.get() == state
    finally:
        if store:
            store.close()
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()

@pytest.mark.parametrize("membership", ["member", "noinherit_member", "admin_only_member", "indirect_member", "parent"])
def test_retention_upgrade_rejects_preexisting_cleanup_memberships(postgres_url, membership):
    """An existing group must not silently confer new authority on existing accounts."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from backend.domain import uid
    from backend.pg_config import local_engine, local_url

    suffix = uid().replace("-", "")
    name, role, intermediate = "openturn_disposable_unsafe_" + suffix, "cleanup_login_" + suffix, "cleanup_group_" + suffix
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin, engine = local_engine(postgres_url), local_engine(url)
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["url"] = url
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql(f"CREATE DATABASE {name}")
    try:
        command.upgrade(config, "0006")
        with admin.begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {role} LOGIN")
            c.exec_driver_sql(f"CREATE ROLE {intermediate} NOLOGIN")
            if membership == "parent":
                c.exec_driver_sql(f"GRANT {role} TO openturn_auth_cleanup")
            elif membership == "indirect_member":
                c.exec_driver_sql(f"GRANT openturn_auth_cleanup TO {intermediate}")
                c.exec_driver_sql(f"GRANT {intermediate} TO {role}")
            else:
                options = {"noinherit_member": " WITH INHERIT FALSE",
                           # Shaped like a creator's implicit grant, but held by another account.
                           "admin_only_member": " WITH ADMIN TRUE, INHERIT FALSE, SET FALSE"}.get(membership, "")
                c.exec_driver_sql(f"GRANT openturn_auth_cleanup TO {role}{options}")
        with pytest.raises(DBAPIError, match="Unsafe preexisting cleanup privilege group"):
            command.upgrade(config, "head")
        with engine.begin() as c:
            assert c.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() == "0006"
            assert not c.execute(text("SELECT has_column_privilege(:role,'openturn_auth.sessions','expires_at','SELECT')"),
                                 {"role": role}).scalar_one()
            assert c.execute(text("SELECT to_regclass('openturn.cleanup_runs')")).scalar_one() is None
        # Explicitly removing the unexpected memberships makes the same migration safe to retry.
        with admin.begin() as c:
            c.exec_driver_sql(f"REVOKE {role} FROM openturn_auth_cleanup")
            c.exec_driver_sql(f"REVOKE openturn_auth_cleanup FROM {role},{intermediate}")
            c.exec_driver_sql(f"REVOKE {intermediate} FROM {role}")
        command.upgrade(config, "head")
    finally:
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"DROP DATABASE {name}")
        with admin.begin() as c:
            c.exec_driver_sql(f"DROP ROLE IF EXISTS {role},{intermediate}")
        admin.dispose()

def test_abuse_upgrade_preserves_legacy_receipts_and_supports_roundtrip(postgres_url):
    from sqlalchemy import text

    from backend.domain import initial, uid
    from backend.pg_config import local_engine, local_url
    from backend.postgres import PostgresStore

    name = "openturn_disposable_abuse_upgrade_" + uid().replace("-", "")
    url = local_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    admin, engine = local_engine(postgres_url), local_engine(url)
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["url"] = url
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql(f"CREATE DATABASE {name}")
    store = None
    try:
        command.upgrade(config, "head")
        scope = {"tenant_id": uid(), "workspace_id": uid()}
        store = PostgresStore(url, **scope)
        state = store.import_fixture(initial())
        expected = store.command({"type": "join", "serviceId": "check"}, "legacy-no-source",
                                 state["version"], state["session"])
        before = store.get()
        store.close()
        store = None
        command.downgrade(config, "0007")
        guest = uid()
        with engine.begin() as c:
            c.execute(text("""INSERT INTO openturn_auth.guest_sessions(guest_id,digest,expires_at)
                VALUES (:guest,repeat('a',64),clock_timestamp()+interval '1 hour')"""), {"guest": guest})
            c.execute(text("""INSERT INTO openturn_auth.guest_receipts
                (tenant_id,workspace_id,generation_token,guest_id,idempotency_key,fingerprint,ticket_id)
                VALUES (:tenant_id,:workspace_id,:generation,:guest,'legacy-guest',:fp,:ticket)"""),
                {**scope, "guest": guest, "generation": state["session"], "ticket": expected["ticketId"],
                 "fp": '{"type":"join","serviceId":"check"}'})
            c.execute(text("""INSERT INTO openturn_auth.guest_grants
                (tenant_id,workspace_id,ticket_id,guest_id,expires_at)
                VALUES (:tenant_id,:workspace_id,:ticket,:guest,clock_timestamp()+interval '1 hour')"""),
                {**scope, "guest": guest, "ticket": expected["ticketId"]})
        command.upgrade(config, "head")
        store = PostgresStore(url, **scope)
        assert store.get() == before
        assert store.command({"type": "join", "serviceId": "check"}, "legacy-no-source",
                             state["version"], state["session"]) == expected
        with engine.begin() as c:
            assert c.execute(text("SELECT pool FROM openturn.command_receipts")).scalar_one() == "general"
            assert str(c.execute(text("SELECT guest_id FROM openturn_auth.guest_creations")).scalar_one()) == guest
            assert c.execute(text("SELECT count(*) FROM openturn_auth.guest_grants")).scalar_one() == 1
        store.close()
        store = None
        command.downgrade(config, "0007")
        command.upgrade(config, "head")
    finally:
        if store:
            store.close()
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


def test_migrations_run_as_a_createrole_owner_without_superuser(postgres_url):
    """Supabase migrates as `postgres`: CREATEROLE but not superuser. PostgreSQL 16+ then makes the creator
    an ADMIN-only member (no INHERIT/SET) of every role it creates, which must not count as unsafe."""
    from sqlalchemy import text

    from backend.domain import uid
    from backend.pg_config import local_engine, local_url

    suffix = uid().replace("-", "")
    name, owner, password = "openturn_disposable_owner_" + suffix, "migration_owner_" + suffix, uid()
    base = local_url(postgres_url)
    url = base.set(database=name, username=owner, password=password).render_as_string(hide_password=False)
    admin = local_engine(postgres_url)
    groups = ("openturn_api", "openturn_maintenance", "openturn_auth_cleanup", "openturn_notifier")
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["url"] = url
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql(f"CREATE ROLE {owner} LOGIN CREATEROLE PASSWORD '{password}'")
        c.exec_driver_sql(f"CREATE DATABASE {name} OWNER {owner}")
        # The groups are server-wide and usually exist already; give the owner exactly the membership
        # PostgreSQL grants a non-superuser creator, so the run matches a fresh Supabase project.
        for group in groups:
            if not c.execute(text("SELECT 1 FROM pg_roles WHERE rolname=:g"), {"g": group}).first():
                c.exec_driver_sql(f"CREATE ROLE {group} NOLOGIN")
            c.exec_driver_sql(f"GRANT {group} TO {owner} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE")
    engine = local_engine(url)
    data_engine = local_engine(base.set(database=name).render_as_string(hide_password=False))
    try:
        command.upgrade(config, "0014")
        scopes = []
        for policy in ('fictional', 'real'):
            scope = {'tenant_id': uid(), 'workspace_id': uid(), 'generation': uid(), 'policy': policy}
            scopes.append(scope)
            with data_engine.begin() as c:
                c.execute(text("SELECT set_config('openturn.tenant_id',:tenant_id,true), "
                               "set_config('openturn.workspace_id',:workspace_id,true)"), scope)
                c.execute(text("INSERT INTO openturn.tenants(tenant_id,name) VALUES(:tenant_id,'Migration test')"), scope)
                c.execute(text("""INSERT INTO openturn.workspaces
                    (tenant_id,workspace_id,generation_token,version,expires_at,expired,clock_at,clock_base,
                     opening_hour_utc,closing_hour_utc,ticket_sequence,clock_policy)
                    VALUES(:tenant_id,:workspace_id,:generation,0,clock_timestamp()+interval '48 hours',false,
                           clock_timestamp(),clock_timestamp(),8,18,100,:policy)"""), scope)
                c.execute(text("""INSERT INTO openturn.services
                    (tenant_id,workspace_id,service_id,name,duration_minutes,description,enabled,display_order)
                    VALUES(:tenant_id,:workspace_id,'check','Visit',15,'',true,0)"""), scope)
                for n, status, done in ((1, 'completed', '2026-01-05'), (2, 'cancelled', None), (3, 'waiting', None)):
                    ticket = {**scope, 'id': uid(), 'event': uid(), 'n': n, 'number': f'OT-{n}', 'status': status, 'done': done}
                    c.execute(text("""INSERT INTO openturn.tickets
                        (tenant_id,workspace_id,ticket_id,number,service_id,kind,status,duration_minutes,version,source,
                         created_at,completed_at,creation_order)
                        VALUES(:tenant_id,:workspace_id,:id,:number,'check','walkin',:status,15,1,'desk',
                               '2026-01-01',CAST(:done AS timestamptz),:n)"""), ticket)
                    c.execute(text("""INSERT INTO openturn.events
                        (tenant_id,workspace_id,event_id,event_order,at,ticket_id,ticket_number,type,message,delivery)
                        VALUES(:tenant_id,:workspace_id,:event,:n,'2026-01-03',:id,:number,'joined','x','simulated')"""), ticket)
        command.upgrade(config, "head")
        for scope in scopes:
            with data_engine.begin() as c:
                c.execute(text("SELECT set_config('openturn.tenant_id',:tenant_id,true), "
                               "set_config('openturn.workspace_id',:workspace_id,true)"), scope)
                row = c.execute(text('SELECT expires_at,clock_policy FROM openturn.workspaces '
                                     'WHERE workspace_id=:workspace_id'), scope).one()
                assert (row.expires_at is None) == (scope['policy'] == 'real')
                assert row.clock_policy == scope['policy']
                assert c.execute(text("SELECT bool_and(relforcerowsecurity) FROM pg_class WHERE oid IN "
                                      "('openturn.workspaces'::regclass,'openturn.tickets'::regclass,"
                                      "'openturn.events'::regclass)")).scalar_one()
                # Tickets from before revision 0018 get the best date there is; open ones get none.
                assert c.execute(text("SELECT to_char(finished_at,'DD') FROM openturn.tickets "
                                      "WHERE workspace_id=:workspace_id ORDER BY number"), scope).scalars().all() == ['05', '03', None]
        with engine.begin() as c:
            assert c.execute(text("SELECT version_num FROM openturn.alembic_version")).scalar_one() == "0024"
            assert not c.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")).scalar_one()
    finally:
        data_engine.dispose()
        engine.dispose()
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"DROP DATABASE {name}")
            c.exec_driver_sql(f"DROP ROLE {owner}")
        admin.dispose()
