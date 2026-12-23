"""Actual image smoke against uniquely owned local services; no hosted targets or demo data."""
import argparse
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.auth import Auth, AuthConfig
from backend.domain import initial, uid
from backend.pg_config import local_url
from backend.postgres import PostgresStore
from ci.common import ROOT
from ci.integration import services_module, validate_docker


def remove_owned_api(directory):
    directory = Path(directory)
    if directory.is_symlink() or not directory.resolve().is_relative_to((ROOT/'evidence').resolve()):
        raise ValueError('Unsafe container intent directory.')
    path = directory/'container-intent.json'
    if path.is_symlink():
        raise ValueError('Unsafe container intent.')
    intent = json.loads(path.read_text())
    owner, name, image = (intent[k] for k in ('owner', 'name', 'image'))
    if (not re.fullmatch('[a-f0-9]{32}', owner) or not re.fullmatch('openturn-container-[a-f0-9]{12}', name)
            or not re.fullmatch('sha256:[a-f0-9]{64}', image)):
        raise ValueError('Invalid recorded container ownership.')
    result = subprocess.run(['docker', 'inspect', name], capture_output=True, text=True, timeout=10)
    if result.returncode:
        if any('no such '+kind+': '+name in result.stderr.lower() for kind in ('object', 'container')):
            return
        raise RuntimeError('Container ownership inspection unavailable.')
    item = json.loads(result.stdout)[0]
    if (item['Name'].lstrip('/') != name or item['Config']['Labels'].get('openturn.container-check.owner') != owner
            or item['Image'] != image):
        raise RuntimeError('Container ownership mismatch; refusing removal.')
    subprocess.run(['docker', 'rm', '-f', '-v', item['Id']], capture_output=True, check=True, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='Explicit locally built image ID (sha256:...)')
    parser.add_argument('--operator-image', required=True, help='Exact locally built operator image ID')
    args = parser.parse_args()
    if any(not re.fullmatch('sha256:[a-f0-9]{64}', value) for value in (args.image, args.operator_image)):
        parser.error('Use the exact local image ID, not an arbitrary mutable tag.')
    validate_docker()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 4329))
    directory = ROOT/'evidence/issue10-container'/('smoke-'+uuid4().hex)
    directory.mkdir(parents=True, mode=0o700)
    service = services_module(directory)
    owner, name = uuid4().hex, 'openturn-container-'+uuid4().hex[:12]
    label = 'openturn.container-check.owner'
    intent = directory/'container-intent.json'

    def record_intent(image):
        temporary = intent.with_suffix('.tmp')
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(temporary, flags, 0o600), 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps({'owner': owner, 'name': name, 'image': image}))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, intent)
    record_intent(args.image)
    origin = 'http://127.0.0.1:4329'
    checks = []
    store = None

    def remove_api():
        remove_owned_api(directory)

    def start_api(env_file=None):
        command = ['run', '-d', '--pull=never', '--name', name, '--label', label+'='+owner,
                   '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                   '--memory=512m', '--cpus=1', '--tmpfs', '/tmp:size=16m,noexec,nosuid', '--network=host']
        if env_file:
            command += ['--env-file', str(env_file)]
        service.docker(*command, args.image)

    def wait_api():
        service.wait(lambda: httpx.get(origin+'/ready', timeout=5, trust_env=False).status_code == 200)

    def record(check):
        checks.append(check)
        print(check+': passed', flush=True)

    def interrupted(_signum, _frame):
        raise InterruptedError('Disposable image validation interrupted.')
    signal.signal(signal.SIGTERM, interrupted)
    try:
        # Exercise the actual image default: it must not create SQLite or enter demo mode.
        start_api()
        exit_code = int(service.docker('wait', name))
        assert exit_code != 0
        remove_api()
        record('missing-configuration-fails-closed')
        service.start()
        manifest = json.loads(service.MANIFEST.read_text())
        migration = Config(str(ROOT/'alembic.ini'))
        migration.attributes['url'] = manifest['postgres_url']
        command.upgrade(migration, 'head')
        store = PostgresStore(manifest['postgres_url'], uid(), uid())
        store.import_fixture(initial(seed=False))
        config = AuthConfig(origin, manifest['url'], manifest['issuer'], manifest['publishable'],
                            (manifest['session_key'],))
        auth = Auth(store, config)
        email, password = secrets.token_hex(10)+'@example.test', secrets.token_urlsafe(24)
        response = httpx.post(manifest['url']+'/admin/users', trust_env=False,
            headers={'Authorization': 'Bearer '+manifest['admin']},
            json={'email': email, 'password': password, 'email_confirm': True})
        response.raise_for_status()
        auth.provision(response.json()['id'], 'staff')
        role, role_password, entry = 'openturn_container_'+uuid4().hex, secrets.token_hex(24), secrets.token_hex(16)
        with store.engine.begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{role_password}'")
            c.exec_driver_sql(f'GRANT openturn_api TO {role}')
            c.execute(text('INSERT INTO openturn_auth.publications '
                '(tenant_id,workspace_id,entry_id,guest_enabled,board_enabled) VALUES '
                '(:tenant_id,:workspace_id,:entry,true,true)'), {**store.scope, 'entry': entry})
        url = local_url(manifest['postgres_url']).set(username=role, password=role_password)
        values = {'OPENTURN_RUNTIME': 'local', 'OPENTURN_AUTH_MODE': 'secure', 'OPENTURN_STORE': 'postgres',
                  'OPENTURN_AUTH_ORIGIN': origin, 'OPENTURN_AUTH_URL': manifest['url'],
                  'OPENTURN_AUTH_ISSUER': manifest['issuer'], 'OPENTURN_AUTH_PUBLISHABLE_KEY': manifest['publishable'],
                  'OPENTURN_SESSION_KEYS': manifest['session_key'],
                  'OPENTURN_POSTGRES_URL': url.render_as_string(hide_password=False), 'PORT': '4329'}
        env_file = directory/'web.env'
        env_file.write_text('\n'.join(k+'='+v for k, v in values.items())+'\n')
        os.chmod(env_file, 0o600)
        start_api(env_file)
        wait_api()
        assert service.docker('exec', name, 'python', '-c', 'import os; print(os.getuid())') == '10001'
        assert service.docker('exec', name, 'python', '-c',
            'from pathlib import Path; print(Path("/app/migrations").exists(), Path("/app/data").exists())') == 'False False'
        # The notices of other people's software travel with the image, also for what is minified into the page.
        assert service.docker('exec', name, 'python', '-c',
            'from pathlib import Path; import importlib.metadata as m; a = Path("/app"); '
            'print("| react |" in (a/"THIRD_PARTY.md").read_text(), '
            'sorted(p.name for p in (a/"licenses").iterdir() if "Copyright" in p.read_text()), '
            'any("licen" in str(f).lower() for f in m.files("psycopg")))'
            ) == "True ['lucide-react.txt', 'react-dom.txt', 'react.txt', 'scheduler.txt'] True"
        with httpx.Client(base_url=origin, trust_env=False, timeout=10) as staff:
            assert staff.get('/').status_code == 200
            assert staff.get('/assets/main.js').status_code == 200
            landing = staff.get('/welcome')  # the static landing page must ship in the image
            assert landing.status_code == 200 and 'Try the demo' in landing.text
            assert staff.get('/health').json()['mode'] == 'secure-local-validation'
            assert staff.get('/api/config', headers={'host': 'attacker.test'}).status_code == 403
            assert staff.get('/api/state').status_code == 401
            csrf = staff.get('/auth/csrf').json()['csrf']
            login = staff.post('/auth/login', headers={'origin': origin, 'x-openturn-csrf': csrf},
                               json={'email': email, 'password': password})
            assert login.status_code == 200 and login.json()['role'] == 'staff'
            csrf_staff = csrf = login.json()['csrf']
            snapshot = staff.get('/api/state').json()
            receipt = staff.post('/api/command', headers={'origin': origin, 'x-openturn-csrf': csrf,
                'idempotency-key': 'container-desk'}, json={'command': {'type': 'join', 'serviceId': 'check',
                'source': 'desk'}, 'version': snapshot['version'], 'session': snapshot['session']})
            assert receipt.status_code == 200
            record('nonroot-readonly-port-assets-authenticated-command')
            with httpx.Client(base_url=origin, trust_env=False, timeout=10) as guest:
                csrf = guest.get('/guest/csrf').json()['csrf']
                catalog = guest.get('/public/'+entry+'/catalog').json()
                result = guest.post('/guest/'+entry+'/command', headers={'origin': origin,
                    'x-openturn-csrf': csrf, 'idempotency-key': 'container-guest'},
                    json={'generation': catalog['generation'], 'command': {'type': 'join', 'serviceId': 'check'}})
                assert result.status_code == 200
                assert guest.get('/guest/'+entry+'/tickets').status_code == 200
            record('guest-cookie-and-command')
            before = staff.get('/api/state').json()
            # Terminate while a real admitted API command waits behind an operator workspace lock.
            with store.engine.begin() as lock, ThreadPoolExecutor(max_workers=1) as executor:
                lock.execute(text('SELECT workspace_id FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                                  'AND workspace_id=:workspace_id FOR UPDATE'), store.scope)
                pending = executor.submit(staff.post, '/api/command',
                    headers={'origin': origin, 'x-openturn-csrf': csrf_staff,
                             'idempotency-key': 'container-shutdown-wait'},
                    json={'command': {'type': 'join', 'serviceId': 'check', 'source': 'desk'},
                          'version': before['version'], 'session': before['session']})
                def command_waiting():
                    with store.engine.connect() as c:
                        return c.execute(text("SELECT EXISTS(SELECT FROM pg_stat_activity "
                            "WHERE usename=:role AND wait_event_type='Lock')"), {'role': role}).scalar_one()
                service.wait(command_waiting)
                then = time.monotonic()
                service.docker('stop', '--time', '9', name)
                assert time.monotonic()-then < 10
                assert pending.result(timeout=10).status_code == 503
            item = json.loads(service.docker('inspect', name))[0]
            assert item['State']['ExitCode'] != 137 and not item['State']['OOMKilled']
            remove_api()
            start_api(env_file)
            wait_api()
            after = staff.get('/api/state').json()
            assert [(t['id'], t['status']) for t in before['tickets']] == [(t['id'], t['status']) for t in after['tickets']]
            assert before['session'] == after['session'] and before['expiresAt'] == after['expiresAt']
            record('active-sigterm-and-container-replacement-persistence')
            service.docker('pause', service.PG)
            try:
                then = time.monotonic()
                assert staff.get('/ready').status_code == 503
                assert time.monotonic()-then < 6
                assert staff.get('/health').status_code == 200
            finally:
                service.docker('unpause', service.PG)
            wait_api()
            record('bounded-readiness-outage-and-liveness')
        remove_api()
        # Exercise the hosted TLS/profile boundary against the same owned PostgreSQL only.
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(UTC)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'OpenTurn disposable test CA')])
        certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(private.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(service.PG)]), critical=False)
            .sign(private, hashes.SHA256()))
        ca, key = directory/'test-ca.crt', directory/'test-server.key'
        ca.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        os.chmod(key, 0o600)
        service.docker('cp', str(ca), service.PG+':/tmp/openturn.crt')
        service.docker('cp', str(key), service.PG+':/tmp/openturn.key')
        service.docker('exec', '--user', '0', service.PG, 'chown', 'postgres:postgres', '/tmp/openturn.key')
        service.docker('exec', '--user', '0', service.PG, 'chmod', '600', '/tmp/openturn.key')
        with store.engine.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            c.exec_driver_sql("ALTER SYSTEM SET ssl_cert_file='/tmp/openturn.crt'")
            c.exec_driver_sql("ALTER SYSTEM SET ssl_key_file='/tmp/openturn.key'")
            c.exec_driver_sql("ALTER SYSTEM SET ssl=on")
            c.exec_driver_sql('SELECT pg_reload_conf()')
        values.update(OPENTURN_RUNTIME='hosted-private', PORT='8091',
                      OPENTURN_AUTH_ORIGIN='https://stage.example.test',
                      OPENTURN_AUTH_URL='https://identity.example.test/auth/v1',
                      OPENTURN_AUTH_ISSUER='https://identity.example.test/auth/v1',
                      OPENTURN_DB_HOST=service.PG, OPENTURN_DB_NAME=local_url(manifest['postgres_url']).database,
                      OPENTURN_DB_CA='/run/openturn-ca.crt',
                      OPENTURN_POSTGRES_URL=url.set(host=service.PG, port=5432).render_as_string(hide_password=False))

        def start_tls():
            env_file.write_text('\n'.join(k+'='+v for k, v in values.items())+'\n')
            service.docker('run', '-d', '--pull=never', '--name', name, '--label', label+'='+owner,
                '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--memory=512m', '--cpus=1',
                '--network', service.NETWORK, '-p', '127.0.0.1:4329:8091',
                '--mount', 'type=bind,source='+str(ca)+',target=/run/openturn-ca.crt,readonly',
                '--env-file', str(env_file), args.image)

        start_tls()
        with httpx.Client(base_url=origin, trust_env=False, timeout=10,
                          headers={'host': 'stage.example.test'}) as client:
            service.wait(lambda: client.get('/ready').status_code == 200)
            assert client.get('/health').json()['mode'] == 'secure-private-hosted'
            cookie = client.get('/auth/csrf').headers['set-cookie']
            assert '__Host-openturn-session=' in cookie and 'Secure' in cookie and 'HttpOnly' in cookie
            assert client.get('/api/config', headers={'host': 'attacker.test'}).status_code == 403
            assert service.docker('exec', name, 'python', '-c',
                'import os; from backend.runtime import hosted_engine; '
                'e=hosted_engine(os.environ["OPENTURN_POSTGRES_URL"]); '
                'c=e.connect(); print(c.exec_driver_sql("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").scalar_one()); '
                'c.close(); e.dispose()') == 'True'
        remove_api()
        record('actual-verified-tls-hosted-profile-and-secure-cookie')
        # Same trusted certificate, wrong hostname: must fail before the API becomes available.
        pg_ip = json.loads(service.docker('inspect', service.PG))[0]['NetworkSettings']['Networks'][service.NETWORK]['IPAddress']
        values.update(OPENTURN_DB_HOST=pg_ip,
                      OPENTURN_POSTGRES_URL=url.set(host=pg_ip, port=5432).render_as_string(hide_password=False))
        start_tls()
        assert int(service.docker('wait', name)) != 0
        remove_api()
        record('actual-tls-hostname-mismatch-rejected')
        values.update(OPENTURN_DB_HOST=service.PG,
                      OPENTURN_POSTGRES_URL=local_url(manifest['postgres_url']).set(
                          host=service.PG, port=5432).render_as_string(hide_password=False))
        start_tls()
        assert int(service.docker('wait', name)) != 0
        remove_api()
        record('actual-owner-credentials-rejected-by-hosted-runtime')
        # API is absent: run cleanup using independent role credentials and the operator image's code.
        with store.engine.begin() as c:
            c.execute(text('UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval \'1 second\' '
                'WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id'), store.scope)
        # Full restricted maintenance/overlap proofs also run in the ordinary integration suite.
        with store.engine.begin() as c:
            for group, setting in [('openturn_maintenance', 'OPENTURN_MAINTENANCE_POSTGRES_URL'),
                                   ('openturn_auth_cleanup', 'OPENTURN_AUTH_CLEANUP_POSTGRES_URL')]:
                cleanup_role = 'openturn_container_cleanup_'+uuid4().hex
                cleanup_password = secrets.token_hex(24)
                c.exec_driver_sql(f"CREATE ROLE {cleanup_role} LOGIN PASSWORD '{cleanup_password}'")
                c.exec_driver_sql(f'GRANT {group} TO {cleanup_role}')
                values[setting] = local_url(manifest['postgres_url']).set(username=cleanup_role,
                    password=cleanup_password, host=service.PG, port=5432).render_as_string(hide_password=False)
        values['OPENTURN_MIGRATION_POSTGRES_URL'] = values['OPENTURN_POSTGRES_URL']
        values['OPENTURN_OPERATOR_POSTGRES_URL'] = values['OPENTURN_POSTGRES_URL']
        env_file.write_text('\n'.join(k+'='+v for k, v in values.items())+'\n')
        record_intent(args.operator_image)
        workspace_file = directory/'workspace.json'
        workspace_file.write_text(json.dumps({'name': 'Container workshop', 'open': 8, 'close': 18,
            'services': [{'id': 'review', 'name': 'Review', 'description': 'Disposable', 'duration': 15, 'enabled': True}],
            'resources': [{'id': 'counter', 'name': 'Counter', 'staffed': True}]}))

        def operator(*command):
            service.docker('run', '-d', '--pull=never', '--name', name, '--label', label+'='+owner,
                '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--memory=512m', '--cpus=1',
                '--network', service.NETWORK,
                '--mount', 'type=bind,source='+str(ca)+',target=/run/openturn-ca.crt,readonly',
                '--mount', 'type=bind,source='+str(workspace_file)+',target=/run/workspace.json,readonly',
                '--env-file', str(env_file), args.operator_image, *command)
            assert int(service.docker('wait', name)) == 0
            remove_api()
        operator('python', '-m', 'alembic', '-x', 'openturn-hosted='+service.PG+'/'+values['OPENTURN_DB_NAME'], 'current')
        record('operator-image-and-explicit-migration-context')
        tenant, workspace = uid(), uid()
        target = ['--tenant', tenant, '--workspace', workspace,
                  '--confirm-target', service.PG+'/'+values['OPENTURN_DB_NAME']]
        operator('python', '-m', 'backend.workspace_cli', 'initialize', *target,
                 '--configuration', '/run/workspace.json')
        real_store = PostgresStore(manifest['postgres_url'], tenant, workspace)
        try:
            created = real_store.get()
            assert created['clockAt'] == created['clockBase'] and not created['tickets']
            operator('python', '-m', 'backend.workspace_cli', 'reset', *target)
            reset = real_store.get()
            assert reset['session'] != created['session'] and reset['clockAt'] == reset['clockBase']
            assert reset['services'] == created['services'] and reset['lanes'] == created['lanes']
        finally:
            real_store.close()
        record('operator-image-real-clock-initialization-and-reset')
        operator('python', '-m', 'backend.retention', 'run', '--job', 'all')
        with store.engine.connect() as c:
            assert not c.execute(text('SELECT count(*) FROM openturn.tickets WHERE tenant_id=:tenant_id'), store.scope).scalar_one()
        record('independent-cleanup-with-web-stopped')
        # The sending worker as the hosted job runs it: its own restricted login, hosted database rules, simulated email.
        with store.engine.begin() as c:
            notifier_role = 'openturn_container_notify_'+uuid4().hex
            notifier_password = secrets.token_hex(24)  # Generated per run; never stored.
            c.exec_driver_sql(f"CREATE ROLE {notifier_role} LOGIN PASSWORD '{notifier_password}'")
            c.exec_driver_sql(f'GRANT openturn_notifier TO {notifier_role}')
        values['OPENTURN_NOTIFIER_URL'] = local_url(manifest['postgres_url']).set(username=notifier_role,
            password=notifier_password, host=service.PG, port=5432).render_as_string(hide_password=False)
        env_file.write_text('\n'.join(k+'='+v for k, v in values.items())+'\n')
        operator('python', '-m', 'backend.notify', 'run')
        operator('python', '-m', 'backend.notify', 'status')
        record('operator-image-sending-worker-with-hosted-database-rules')
        (directory/'results.json').write_text(json.dumps({'image': args.image, 'operatorImage': args.operator_image,
                                                         'passed': checks}, indent=2)+'\n')
    finally:
        try:
            remove_api()
        finally:
            try:
                if store:
                    store.close()
            finally:
                if service.MANIFEST.exists():
                    service.stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
