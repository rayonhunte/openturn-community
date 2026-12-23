"""Temporary API for browser checks, using only the owned Auth/PG fixture and separate assets."""
import argparse
import json
import os
import secrets
import signal
from pathlib import Path

import httpx
import uvicorn
from cryptography.fernet import Fernet
from sqlalchemy import text

from backend import accounts
from backend.app import create_app
from backend.auth import Auth, AuthConfig
from backend.domain import initial, uid
from backend.local_identity import LOCAL_ISSUER
from backend.pg_config import local_url
from backend.postgres import PostgresStore
from backend.storage import SandboxRegistry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['demo','secure','local'],
                        help='local is secure mode with built-in accounts instead of the Auth service.')
    parser.add_argument('--port', type=int, default=4328)
    parser.add_argument('--fixture-dir', type=Path, help='Owned fixture directory below evidence/.')
    parser.add_argument('--guests', action='store_true', help='Publish only the fictional browser fixtures.')
    parser.add_argument('--state-dir', type=Path, help='Own folder below evidence/ for this server\'s browser.json and '
                        'demo database; defaults to the fixture directory. Parallel servers each need their own.')
    parser.add_argument('--database', help='An openturn_disposable_* database (a copy of the migrated fixture '
                        'database) this server owns; defaults to the fixture database.')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.port in {4317, 4318}:
        parser.error('Use an unused explicit test port other than existing demo/test listeners.')
    root = Path(__file__).resolve().parents[1]
    directory = (args.fixture_dir or root/'evidence/issue3-auth').resolve()
    if not directory.is_relative_to((root/'evidence').resolve()):
        parser.error('Fixture files must stay below evidence/.')
    state = (args.state_dir or directory).resolve()
    if not state.is_relative_to((root/'evidence').resolve()):
        parser.error('Server state must stay below evidence/.')
    state.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((directory/'services.json').read_text())
    assert manifest['url'] == 'http://127.0.0.1:55435'
    database_url = manifest['postgres_url']
    if args.database:
        database_url = local_url(database_url).set(database=args.database).render_as_string(hide_password=False)
        local_url(database_url)
    store = PostgresStore(database_url, uid(), uid())
    # This helper exclusively owns the disposable test database while browser checks run.
    # Independent scenario groups must not inherit the previous group's peer attempt budgets.
    with store.engine.begin() as c:
        c.execute(text('DELETE FROM openturn_auth.throttles'))
    store.import_fixture(initial())
    users = []
    other = runtime = sandboxes = None
    runtime_role = identity_role = identity_auth = None
    credentials = {'api': {'url': f'http://127.0.0.1:{args.port}', 'instance': uid(),
                           'mode': 'demo' if args.mode == 'demo' else 'secure'}}
    admin_headers = {'Authorization': 'Bearer '+manifest['admin']}
    try:
        if args.mode != 'demo':
            if args.mode == 'local':
                identity_role, password = 'openturn_browser_id_'+uid().replace('-',''), secrets.token_hex(24)
                with store.engine.begin() as c:
                    c.exec_driver_sql(f"CREATE ROLE {identity_role} LOGIN PASSWORD '{password}'")
                    c.exec_driver_sql(f'GRANT openturn_identity TO {identity_role}')
                identity_url = local_url(database_url).set(username=identity_role, password=password)
                config = AuthConfig(credentials['api']['url'], '', LOCAL_ISSUER, '', (manifest['session_key'],),
                                    provider='local', identity_url=identity_url.render_as_string(hide_password=False),
                                    identity_keys=(Fernet.generate_key().decode(),))
            else:
                config = AuthConfig(credentials['api']['url'], manifest['url'], manifest['issuer'],
                                    manifest['publishable'], (manifest['session_key'],))
            auth = identity_auth = Auth(store, config)

            def account_id(email):
                with store.engine.begin() as c:
                    return str(c.execute(text('SELECT account_id FROM openturn_identity.accounts WHERE email=:email'),
                                         {'email': email}).scalar_one())
            other = PostgresStore(database_url, uid(), store.scope['workspace_id'])
            river = initial()
            river['services'][1]['name'] = 'River safety check'
            river['lanes'].append({'id': 'river-private-bay', 'name': 'River private bay', 'staffed': True})
            other.import_fixture(river, tenant_name='River Workshop')
            for role in ['staff','staff2','admin','multi']:
                email, password = secrets.token_hex(8)+'@example.test', secrets.token_urlsafe(24)
                if args.mode == 'local':
                    auth.provider.set_password(accounts.add(store, email, 'staff')['token'], password)
                    subject = account_id(email)
                else:
                    r = httpx.post(manifest['url']+'/admin/users', headers=admin_headers, trust_env=False,
                        json={'email': email, 'password': password, 'email_confirm': True})
                    r.raise_for_status()
                    subject = r.json()['id']
                users.append(subject)
                auth.provision(subject, 'staff' if role in {'staff2','multi'} else role)
                if role == 'multi':
                    Auth(other, config).provision(subject, 'admin')
                credentials[role] = {'email': email, 'password': password}
            if args.mode == 'local':
                # One account that has only its link, as an operator hands it over.
                email = secrets.token_hex(8)+'@example.test'
                credentials['invite'] = {'email': email, 'token': accounts.add(store, email, 'admin')['token']}
                users.append(account_id(email))
            if args.guests:
                credentials['publicEntries'] = []
                for target in (store,other):
                    entry = secrets.token_hex(16)
                    with target.engine.begin() as c:
                        c.execute(text('INSERT INTO openturn_auth.publications '
                            '(tenant_id,workspace_id,entry_id,guest_enabled,board_enabled) '
                            'VALUES (:tenant_id,:workspace_id,:entry,true,true)'), {**target.scope,'entry':entry})
                    credentials['publicEntries'].append(entry)
            credentials['scopes'] = [dict(store.scope, name='Harbor Cycle'), dict(other.scope, name='River Workshop')]
            runtime_role, password = 'openturn_browser_'+uid().replace('-',''), secrets.token_hex(24)
            with store.engine.begin() as c:
                c.exec_driver_sql(f"CREATE ROLE {runtime_role} LOGIN PASSWORD '{password}'")
                c.exec_driver_sql(f'GRANT openturn_api TO {runtime_role}')
            url = local_url(database_url).set(username=runtime_role,password=password)
            runtime = PostgresStore(url.render_as_string(hide_password=False))
            auth = Auth(runtime, config, identity_auth.provider)
            auth.validate_runtime()
            app = create_app(runtime, auth=auth, assets_dir=directory/'dist')
        else:
            # Demo browsers each create their own sandbox org, as visitors do. The owned file
            # is removed below; the per-peer limit is raised because every scenario is loopback.
            sandboxes = SandboxRegistry(state/'sandboxes.sqlite', per_peer_hour=1000)
            app = create_app(sandboxes, assets_dir=directory/'dist')
        p = state/'browser.json'
        p.write_text(json.dumps(credentials))
        os.chmod(p, 0o600)

        @app.middleware('http')
        async def test_identity(request, call_next):
            response = await call_next(request)
            response.headers['X-OpenTurn-Test-Instance'] = credentials['api']['instance']
            return response

        print(f'Disposable {args.mode} browser API ready on 127.0.0.1:{args.port}.', flush=True)
        def stop_signal(_signum, _frame):
            # Uvicorn replays captured signals after lifespan shutdown. Convert that replay
            # to Python unwinding so the fixture cleanup below still executes.
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, stop_signal)
        signal.signal(signal.SIGINT, stop_signal)
        uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False, log_level='warning', proxy_headers=False)
    finally:
        with store.engine.begin() as c:
            # People added through the Team screen are not in users, but work in the same workspace.
            actors = c.execute(text('SELECT actor_id FROM openturn_auth.actors WHERE subject=ANY(CAST(:users AS uuid[])) '
                                    'OR actor_id IN (SELECT actor_id FROM openturn_auth.memberships WHERE tenant_id=:tenant)'),
                               {'users': users, 'tenant': store.scope['tenant_id']}).scalars().all() if users else []
            for actor in actors:
                c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id=:actor'), {'actor': actor})
        for target in [store] + ([other] if other else []):
            with target.engine.begin() as c, target.authorized(c, actors[0] if actors else uid()):
                with target.atomic() as (conn, _, _):
                    target._purge(conn, configuration=True)
                    conn.execute(text('DELETE FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                                      'AND workspace_id=:workspace_id'), target.scope)
                    conn.execute(text('DELETE FROM openturn.tenants WHERE tenant_id=:tenant_id'), target.scope)
            if target is not store:
                target.close()
        with store.engine.begin() as c:
            for actor in actors:
                c.execute(text('DELETE FROM openturn_auth.actors WHERE actor_id=:actor'), {'actor': actor})
        if runtime:
            runtime.close()
        if identity_auth:
            identity_auth.close()
        for role in (runtime_role, identity_role):
            if role:
                with store.engine.begin() as c:
                    c.exec_driver_sql(f'DROP ROLE {role}')
        store.close()
        for subject in users if args.mode == 'secure' else []:
            httpx.delete(manifest['url']+'/admin/users/'+subject, headers=admin_headers, trust_env=False)
        (state/'browser.json').unlink(missing_ok=True)
        if sandboxes:
            sandboxes.close()
        for suffix in ('', '-wal', '-shm'):
            (state/('sandboxes.sqlite'+suffix)).unlink(missing_ok=True)


if __name__ == '__main__':
    main()
