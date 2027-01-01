"""The real self-hosted stack, end to end, as its own disposable Compose project with fictional data."""
import argparse
import hashlib
import io
import json
import re
import secrets
import signal
import ssl
import subprocess
import tarfile
import time
from pathlib import Path
from uuid import uuid4

import httpx

from backend.pg_config import REVISION
from ci.common import ROOT, environment
from ci.integration import validate_docker

PROJECT = re.compile('openturn-selfhost-[a-f0-9]{12}')
HTTPS_PORT, HTTP_PORT = 4343, 4344
ORIGIN = f'https://localhost:{HTTPS_PORT}'


# A mail server that accepts everything and prints it. It is on the stack's own network, so it needs no TLS.
MAIL_SINK = """
import socketserver
class Sink(socketserver.StreamRequestHandler):
    def handle(self):
        reply = lambda text: self.wfile.write(text.encode()+b'\\r\\n')
        reply('220 sink')
        while line := self.rfile.readline():
            verb = line[:4].upper()
            if verb != b'DATA':
                reply('250 ok')
                continue
            reply('354 go')
            while (line := self.rfile.readline()) not in (b'.\\r\\n', b''):
                print(line.decode().rstrip(), flush=True)
            reply('250 stored')
socketserver.ThreadingTCPServer(('0.0.0.0', 2525), Sink).serve_forever()
"""
# Takes the database back to how an install looked before finished tickets were dated and deleted.
BEFORE_RETENTION = """
from alembic import command
from alembic.config import Config
from backend.selfhost import ROOT
config = Config(str(ROOT/'alembic.ini'))
config.set_main_option('script_location', str(ROOT/'migrations'))
command.downgrade(config, '0017')
"""
# Finished tickets of one age, each with the event it left, as the earlier version stored them.
OLD_TICKETS = """
WITH w AS (SELECT tenant_id,workspace_id FROM openturn.workspaces), made AS (INSERT INTO openturn.tickets
  (tenant_id,workspace_id,ticket_id,number,service_id,kind,status,duration_minutes,version,source,created_at,completed_at,creation_order)
  SELECT tenant_id,workspace_id,gen_random_uuid(),'OT-'||(%(days)d*1000000+n),(SELECT min(service_id) FROM openturn.services),
    'walkin','%(status)s',15,1,'desk',now()-make_interval(days=>%(days)d),%(done)s,
    (SELECT max(creation_order) FROM openturn.tickets)+n
  FROM w, generate_series(1,%(amount)d) n RETURNING tenant_id,workspace_id,ticket_id,number)
INSERT INTO openturn.events (tenant_id,workspace_id,event_id,event_order,at,ticket_id,ticket_number,type,message,delivery)
SELECT tenant_id,workspace_id,gen_random_uuid(),(SELECT coalesce(max(event_order),0) FROM openturn.events)+row_number() OVER (),
  now()-make_interval(days=>%(days)d),ticket_id,number,'%(status)s','done','simulated' FROM made
"""
# Adds a customer's consented address to a ticket the way the guest page does.
CAPTURE = """
import os, sys
from backend import contacts
from backend.postgres import PostgresStore
store = PostgresStore.from_environment()
with store.engine.begin() as c:
    now = c.exec_driver_sql('SELECT clock_timestamp()').scalar_one()
    print(contacts.capture(c, store.scope, sys.argv[1], sys.argv[2], 'draft-4-hosted', None, now))
"""


def compose_environment():
    return {k: v for k, v in environment().items() if not k.startswith('COMPOSE_')}


def remove_owned_stack(directory):
    """Remove exactly the recorded project, its networks and its data, and nothing else."""
    path = Path(directory)/'project'
    if path.is_symlink() or not path.resolve().is_relative_to((ROOT/'evidence').resolve()):
        raise ValueError('Unsafe project record.')
    name = path.read_text().strip()
    if not PROJECT.fullmatch(name):
        raise ValueError('Invalid project record.')
    subprocess.run(['docker', 'rm', '--force', name+'-mail'], cwd='/', capture_output=True, timeout=30)  # May not exist.
    subprocess.run(['docker', 'compose', '-p', name, 'down', '--volumes', '--remove-orphans', '--timeout', '10'],
                   cwd='/', env=compose_environment(), capture_output=True, check=True, timeout=90)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('web', 'operator', 'proxy'):
        parser.add_argument(f'--{name}-image', required=True, help='Exact locally built image ID (sha256:...)')
    args = parser.parse_args()
    images = {'OPENTURN_WEB_IMAGE': args.web_image, 'OPENTURN_OPERATOR_IMAGE': args.operator_image,
              'OPENTURN_PROXY_IMAGE': args.proxy_image}
    if any(not re.fullmatch('sha256:[a-f0-9]{64}', value) for value in images.values()):
        parser.error('Use the exact local image IDs, not arbitrary mutable tags.')
    validate_docker()
    directory = ROOT/'evidence/selfhost'/('smoke-'+uuid4().hex)
    directory.mkdir(parents=True, mode=0o700)
    project = 'openturn-selfhost-'+uuid4().hex[:12]
    (directory/'project').write_text(project)
    settings = directory/'settings.env'
    third = secrets.randbelow(256)  # A fresh range, so a leftover network cannot block this run.
    env = {**compose_environment(), **images, 'COMPOSE_PROJECT_NAME': project, 'OPENTURN_SKIP_BUILD': '1',
           'OPENTURN_SETTINGS_FILE': str(settings), 'OPENTURN_EDGE_SUBNET': f'10.231.{third}.0/29',
           'OPENTURN_PROXY_ADDRESS': f'10.231.{third}.6'}
    checks = []

    def openturn(*command, check=True):
        """The owner's own command, exactly as they would run it."""
        result = subprocess.run([str(ROOT/'selfhost/openturn'), *command], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=300)
        if check and result.returncode:
            raise RuntimeError(f'openturn {command[0]} failed: {result.stdout[-2000:]} {result.stderr[-2000:]}')
        return result

    def compose(*command, stdin=None, check=True, timeout=180):
        result = subprocess.run(['docker', 'compose', '-f', str(ROOT/'selfhost/compose.yaml'),
                                 '--env-file', str(settings), *command], env=env, input=stdin,
                                capture_output=True, text=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(f'compose {command[0]} failed: {result.stdout[-1000:]} {result.stderr[-2000:]}')
        return result.stdout.strip() if check else result

    def inside(service, script):
        return compose('exec', '-T', service, 'python', '-c', script)

    def record(check):
        checks.append(check)
        print(check+': passed', flush=True)

    def interrupted(_signum, _frame):
        raise InterruptedError('Disposable self-hosted validation interrupted.')
    signal.signal(signal.SIGTERM, interrupted)
    try:
        installed = openturn('install', '--local', 'localhost', '--https-port', str(HTTPS_PORT), '--http-port',
                             str(HTTP_PORT)).stdout
        link = re.search(re.escape(ORIGIN)+'/setup#code=([a-f0-9]{40})', installed)
        assert link and settings.stat().st_mode & 0o777 == 0o600
        record('one-command-install-from-empty')
        # The variant for an outside database must drop the bundled one and hand every service the certificate.
        outside = json.loads(subprocess.check_output(
            ['docker', 'compose', '-f', str(ROOT/'selfhost/compose.yaml'), '-f',
             str(ROOT/'selfhost/external-database.yaml'), '--env-file', str(settings), '--profile', 'setup', 'config', '--format', 'json'],
            env={**env, 'OPENTURN_DB_CA_FILE': str(settings), 'OPENTURN_DB_HOST': 'db.example.test'},
            text=True, stderr=subprocess.DEVNULL, timeout=30))
        assert set(outside['services']) == {'proxy', 'web', 'jobs', 'setup', 'setup-page'}
        assert not outside['networks']['data'].get('internal') and outside['networks']['edge']['internal']
        assert all(outside['services'][name]['environment']['OPENTURN_DB_CA'] for name in ('web', 'jobs', 'setup', 'setup-page'))
        record('outside-database-variant-is-valid')
        openturn('certificate', str(directory/'root.crt'))
        trust = ssl.create_default_context(cafile=str(directory/'root.crt'))

        def browser(**kwargs):
            return httpx.Client(base_url=ORIGIN, verify=trust, trust_env=False, timeout=20, **kwargs)
        with browser() as visitor:
            assert visitor.get('/health').json()['mode'] == 'secure-self-hosted'
            assert visitor.get('/').status_code == 200 and visitor.get('/assets/main.js').status_code == 200
            assert [visitor.get(path).status_code for path in ('/welcome', '/privacy', '/waitlist')] == [404]*3
            moved = httpx.get(f'http://localhost:{HTTP_PORT}/', trust_env=False)
            assert moved.status_code in {301, 308} and moved.headers['location'].startswith(ORIGIN)
        record('https-redirect-and-no-hunteinvest-pages')

        with browser(headers={'origin': ORIGIN}) as stranger:
            form = {'code': 'f'*40, 'email': 'owner@example.test', 'business': {'name': 'Wrong', 'open': 8, 'close': 9,
                    'services': [{'id': 's', 'name': 'S', 'description': '', 'duration': 5, 'enabled': True}],
                    'resources': [{'id': 'r', 'name': 'R', 'staffed': True}]}}
            assert stranger.post('/setup', json=form).status_code == 403
        # The owner's own path in a real browser: the link, the form, a password, an authenticator, the desk.
        subprocess.run(['node', 'tests/setup-browser.mjs'], cwd=ROOT, check=True, timeout=120, env={
            **compose_environment(), 'OPENTURN_TEST_SETUP_LINK': link.group(0), 'OPENTURN_TEST_EVIDENCE_DIR': str(directory)})
        until = time.monotonic()+20
        while 'exited' not in compose('ps', '-a', '--format', '{{.State}}', 'setup-page'):
            assert time.monotonic() < until, 'The setup page kept running with the owner login.'
            time.sleep(.5)
        with browser() as visitor:
            assert visitor.get('/setup').status_code == 404
            # One business on this install, so even the sign-in page carries its name in place of the product's.
            # The web server remembers its answer for a few seconds, and may have given one before the business existed.
            until = time.monotonic()+15
            while (brand := visitor.get('/api/config').json()['brand']) is None and time.monotonic() < until:
                time.sleep(1)
            assert brand == {'name': 'Fictional workshop', 'color': None}
        again = openturn('install').stdout
        assert 'OpenTurn is running at '+ORIGIN in again and 'setup#code' not in again
        assert compose('run', '--rm', '-T', 'setup-page', check=False).returncode != 0  # Never again once a business exists.
        record('setup-page-creates-the-business-once-and-closes')

        link = openturn('staff', 'add', 'desk@example.test', 'staff').stdout.split()[-1]
        assert link.startswith(ORIGIN+'/#password=')
        assert 'owner@example.test  admin  active, authenticator on' in openturn('staff', 'list').stdout
        password = secrets.token_urlsafe(24)
        staff = browser(headers={'origin': ORIGIN})
        assert staff.post('/auth/password', json={'token': link.split('=', 1)[1], 'password': password}).status_code == 200

        def sign_in():
            csrf = staff.get('/auth/csrf').json()['csrf']
            return staff.post('/auth/login', headers={'x-openturn-csrf': csrf},
                              json={'email': 'desk@example.test', 'password': password})
        login = sign_in()
        assert login.status_code == 200 and login.json()['role'] == 'staff'
        assert staff.get('/auth/session').json()['brand'] == {'name': 'Fictional workshop', 'color': None}
        assert '__Host-openturn-session=' in login.headers['set-cookie'] and 'Secure' in login.headers['set-cookie']
        before = staff.get('/api/state').json()
        issued = staff.post('/api/command', headers={'x-openturn-csrf': login.json()['csrf'], 'idempotency-key': 'smoke'},
                            json={'command': {'type': 'join', 'serviceId': 'svc-1', 'source': 'desk'},
                                  'version': before['version'], 'session': before['session']})
        assert issued.status_code == 200, issued.text
        record('business-account-sign-in-and-ticket-without-outside-services')

        # A visitor cannot choose the address their limits are counted under, and nobody else can speak for them.
        time.sleep(60-time.time() % 60 if time.time() % 60 > 45 else 0)  # Limits count per clock minute: do not straddle two.
        statuses = [httpx.get(ORIGIN+'/api/slots', verify=trust, trust_env=False,
                              headers={'x-openturn-client': f'203.0.113.{n}', 'x-forwarded-for': f'203.0.113.{n}'}
                              ).status_code for n in range(1, 64)]
        # The browser above shares this address, so it may already have used some of the 60 a minute.
        assert 429 not in statuses[:40] and statuses[-1] == 429, statuses
        assert staff.get('/api/state').status_code == 200
        direct = ("import http.client as h; c=h.HTTPConnection('web',8080,timeout=5); "
                  f"c.request('GET','/api/config',headers={{'Host':'localhost:{HTTPS_PORT}','X-OpenTurn-Client':'203.0.113.9'}}); "
                  "print(c.getresponse().status)")
        assert inside('jobs', direct) == '403'
        record('visitor-address-comes-only-from-the-proxy')

        # Nothing but the proxy is published, and the app, its jobs and its database cannot reach the internet.
        published = [item['Service'] for item in map(json.loads, compose('ps', '--format', 'json').splitlines())
                     if any(port.get('PublishedPort') for port in item.get('Publishers') or [])]
        assert published == ['proxy'], published
        outside = ("import socket\ntry: socket.create_connection(('1.1.1.1',443),3); print('reached')\n"
                   "except OSError: print('blocked')")
        assert [inside(service, outside) for service in ('web', 'jobs')] == ['blocked']*2
        for service in ('proxy', 'web', 'jobs', 'db'):
            item = json.loads(subprocess.check_output(['docker', 'inspect', compose('ps', '-q', service)],
                                                      text=True, timeout=15))[0]
            assert compose('exec', '-T', service, 'id', '-u') != '0', service
            assert item['HostConfig']['ReadonlyRootfs'] and item['HostConfig']['CapDrop'] == ['ALL'], service
        names = inside('jobs', 'import os; print(sorted(k for k in os.environ if k.startswith("OPENTURN_") and any(x in k for x in ("URL","KEY","PASSWORD"))))')
        assert names == str(sorted(['OPENTURN_MAINTENANCE_POSTGRES_URL', 'OPENTURN_AUTH_CLEANUP_POSTGRES_URL',
                                    'OPENTURN_NOTIFIER_URL']))
        assert setting(settings, 'OPENTURN_OWNER_DB_PASSWORD') not in inside('web', 'import os; print(dict(os.environ))')
        record('only-the-proxy-is-reachable-and-every-service-is-restricted')

        # Recreate everything with a changed database password: data, accounts and certificate must survive.
        settings.write_text(settings.read_text().replace(setting(settings, 'OPENTURN_WEB_DB_PASSWORD'), secrets.token_hex(24)))
        openturn('stop')
        openturn('start')
        healthy = openturn('doctor')
        assert 'No problems found.' in healthy.stdout, healthy.stdout
        after = staff.get('/api/state').json()
        assert issued.json()['ticketId'] in [t['id'] for t in after['tickets']] and after['session'] == before['session']
        record('restart-keeps-data-sign-in-and-certificate-and-applies-a-new-password')

        # Email through the owner's own mail server: nothing is sent until it is set up and switched on.
        assert openturn('email', 'on', check=False).returncode == 1
        subprocess.run(['docker', 'run', '--detach', '--name', project+'-mail', '--network', project+'_public',
                        '--network-alias', 'mail', '--read-only', '--cap-drop', 'ALL', args.operator_image,
                        'python', '-c', MAIL_SINK], env=env, check=True, capture_output=True, timeout=60)

        def mailbox():
            return subprocess.run(['docker', 'logs', project+'-mail'], capture_output=True, text=True, timeout=15).stdout
        authority = directory/'own authority.crt'
        authority.write_text('the authority\n')
        authority.chmod(0o644)
        read_authority = "print(open('/run/openturn-smtp-ca.crt').read())"
        with settings.open('a') as file:
            file.write(f'OPENTURN_SMTP_CA_FILE={authority}\n'
                       'OPENTURN_SMTP_HOST=mail\nOPENTURN_SMTP_PORT=2525\nOPENTURN_SMTP_SECURITY=none\n'
                       'OPENTURN_EMAIL_FROM=queue@example.test\n')
        openturn('start')
        assert inside('jobs', read_authority) == 'the authority'
        assert 'accepted the test email' in openturn('email', 'test', 'owner@example.test').stdout
        assert 'To: owner@example.test' in mailbox()
        openturn('email', 'on')
        assert inside('web', outside) == 'blocked'  # Only the sending job gained a way out.
        assert compose('run', '--rm', '--no-deps', '-T', 'setup', 'python', '-c', CAPTURE, issued.json()['ticketId'],
                       'riley@example.test') == 'r•••@example.test'
        until = time.monotonic()+100  # Jobs run once a minute.
        while 'To: riley@example.test' not in mailbox():
            assert time.monotonic() < until, 'The customer email was not sent.'
            time.sleep(1)
        # The address is not shown to staff in full, and the link in the email removes it.
        assert 'riley@example.test' not in staff.get('/api/notifications').text
        content = mailbox().split('To: riley@example.test')[1].replace('=\n', '')
        stop = re.search(re.escape(ORIGIN)+r'(/stop/[A-Za-z0-9_.\-\s]+)>', content)
        with browser() as customer:
            assert customer.post(re.sub(r'\s', '', stop.group(1)), data={'List-Unsubscribe': 'One-Click'}).status_code == 200
        assert not staff.get('/api/notifications').json()['tickets']
        record('email-through-the-owners-mail-server-and-its-stop-link')

        # A backup holds everything: changes made after it are undone, and a wiped machine comes back from the file alone.
        kept = directory/'kept.tar'
        openturn('backup', str(kept))
        assert kept.stat().st_mode & 0o777 == 0o600
        openturn('staff', 'add', 'later@example.test', 'staff')
        broken = directory/'broken.tar'
        with tarfile.open(kept) as archive:
            files = {name: archive.extractfile(name).read() for name in archive.getnames()}
        good = hashlib.sha256(files['database.dump']).hexdigest()
        files['database.dump'] = files['database.dump'][:len(files['database.dump'])//2]
        files['manifest'] = files['manifest'].replace(good.encode(), hashlib.sha256(files['database.dump']).hexdigest().encode())
        with tarfile.open(broken, 'w') as archive:
            for name, data in files.items():
                item = tarfile.TarInfo(name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        refused = openturn('restore', '--yes', '--discard-current', str(broken), check=False)
        assert refused.returncode == 1 and 'was not changed' in refused.stderr, refused.stderr
        assert staff.get('/api/state').status_code == 200 and 'later@example.test' in openturn('staff', 'list').stdout
        record('unreadable-backup-changes-nothing')

        def restored():
            assert staff.get('/api/state').status_code == 401  # Old sign-ins do not return with the data.
            assert sign_in().status_code == 200
            assert issued.json()['ticketId'] in [t['id'] for t in staff.get('/api/state').json()['tickets']]
            assert staff.get('/api/notifications').json()['enabled'] is False
            assert 'later@example.test' not in openturn('staff', 'list').stdout
        openturn('restore', '--yes', str(kept))
        restored()
        assert len(list((directory/'backups').glob('before-restore-*.tar'))) == 1
        record('restore-replaces-data-ends-sign-ins-and-keeps-a-way-back')
        subprocess.run(['docker', 'rm', '--force', project+'-mail'], check=True, capture_output=True, timeout=30)
        compose('--profile', 'setup', 'down', '--volumes')
        settings.unlink()
        authority.unlink()
        openturn('restore', '--yes', str(kept))
        assert inside('jobs', read_authority) == 'the authority'  # The mail server's private certificate came back too.
        restored()  # Over the same trusted certificate: devices need not trust a new one.
        assert 'No problems found.' in openturn('doctor').stdout

        # The upgrade an existing business faces: an install from before retention, holding years of finished tickets.
        def psql(query):
            return compose('exec', '-T', 'db', 'psql', '-X', '-q', '-At', '-v', 'ON_ERROR_STOP=1', '-U',
                           'openturn_owner', '-d', 'openturn', '-c', query)  # The bundled database's own names.

        def tickets(where='true'):
            return int(psql('SELECT count(*) FROM openturn.tickets WHERE '+where))
        compose('stop', 'web', 'jobs')
        compose('run', '--rm', '--no-deps', '-T', 'setup', 'python', '-c', BEFORE_RETENTION)
        assert psql('SELECT version_num FROM openturn.alembic_version') == '0017'
        current = tickets()
        for days, status, amount in ((9, 'completed', 50), (30, 'cancelled', 30), (95, 'completed', 2000),
                                     (120, 'cancelled', 500), (400, 'completed', 2000)):
            psql(OLD_TICKETS % {'days': days, 'status': status, 'amount': amount,
                                'done': f'now()-make_interval(days=>{days})' if status == 'completed' else 'NULL'})
        unfinished = tickets("status NOT IN ('completed','cancelled')")
        assert tickets() == current+4580 and unfinished >= 1
        openturn('upgrade')
        assert psql('SELECT version_num FROM openturn.alembic_version') == REVISION
        assert tickets("(finished_at IS NULL) = (status IN ('completed','cancelled'))") == 0
        # A cancelled ticket takes the date it was cancelled, so the newer ones are kept for now.
        assert tickets("number LIKE 'OT-30%' AND finished_at BETWEEN now()-interval '31 days' AND now()-interval '29 days'") == 30
        until = time.monotonic()+240  # The cleanup job runs every minute.
        while tickets("finished_at<now()-interval '90 days'"):
            assert time.monotonic() < until, 'The cleanup job left tickets older than the retention time.'
            time.sleep(5)
        assert tickets() == current+80 and tickets("status NOT IN ('completed','cancelled')") == unfinished
        assert staff.get('/api/state').status_code == 200
        assert len(list((directory/'backups').glob('before-upgrade-*.tar'))) == 1
        assert 'No problems found.' in openturn('doctor').stdout
        record('wiped-machine-returns-from-the-backup-alone-and-upgrades')
        record('upgrade-from-before-retention-dates-old-tickets-and-deletes-only-the-expired')

        # Losing the database is reported as unavailable, not as an error page, and recovers by itself.
        compose('stop', 'db')
        assert staff.get('/ready').status_code == 503 and staff.get('/health').status_code == 200
        found = openturn('doctor', check=False)
        assert found.returncode == 1 and 'PROBLEM  db is not running' in found.stdout, found.stdout
        compose('start', 'db')
        until = time.monotonic()+60
        while staff.get('/ready').status_code != 200:
            assert time.monotonic() < until, 'The app did not recover after its database returned.'
            time.sleep(1)
        assert staff.get('/api/state').status_code == 200
        logs = compose('logs', '--no-color')
        for line in settings.read_text().splitlines():
            key, _, value = line.partition('=')
            if not key.startswith('#') and key.endswith(('_PASSWORD', '_KEYS', '_KEY')):
                assert value and value not in logs, key
        assert password not in logs and link.split('=', 1)[1] not in logs
        record('database-outage-recovery-and-no-secrets-in-logs')
        staff.close()

        # An empty machine again, set up from a file by a program: no browser, and an answer it can read.
        compose('--profile', 'setup', 'down', '--volumes')
        settings.unlink()
        openturn('install', '--local', 'localhost', '--https-port', str(HTTPS_PORT), '--http-port', str(HTTP_PORT))
        described = {'name': 'Fictional barbers', 'administrator': 'owner@example.test', 'timeZone': 'America/Toronto',
                     'openDays': ['Monday', 'Saturday'], 'opens': '09:00', 'closes': '17:30',
                     'services': [{'name': 'Haircut', 'minutes': 30}], 'bays': [{'name': 'Chair 1'}]}
        file = directory/'business.json'
        file.write_text(json.dumps({**described, 'opens': '18:00'}))
        refused = openturn('create-business', str(file), '--json', check=False)
        assert refused.returncode == 1 and json.loads(refused.stdout)['problems'], refused.stdout
        file.write_text(json.dumps(described))
        created = json.loads(openturn('create-business', str(file), '--json').stdout)
        assert created['ok'] and re.fullmatch(re.escape(ORIGIN)+'/#password=[A-Za-z0-9_-]{43}', created['link'])
        assert openturn('staff', 'list').stdout.strip() == 'owner@example.test  admin  active, no password yet'
        assert 'exited' in compose('ps', '-a', '--format', '{{.State}}', 'setup-page')
        again = openturn('create-business', str(file), '--json', check=False)
        assert again.returncode == 1 and 'already has a business' in json.loads(again.stdout)['error']
        health = json.loads(openturn('doctor', '--json').stdout)
        assert health['ok'] and {'docker', 'db', 'web', 'jobs', 'proxy', 'app', 'backup'} <= {c['check'] for c in health['checks']}
        record('a-program-creates-the-business-from-a-file-and-reads-the-health-check')
        (directory/'results.json').write_text(json.dumps({**images, 'passed': checks}, indent=2)+'\n')
    except BaseException:
        (directory/'failure.log').write_text(compose('--profile', 'setup', 'logs', '--no-color', '--tail', '200', check=False).stdout)
        raise
    finally:
        remove_owned_stack(directory)
        settings.unlink(missing_ok=True)
    return 0


def setting(path, key):
    return next(line.split('=', 1)[1] for line in path.read_text().splitlines() if line.startswith(key+'='))


if __name__ == '__main__':
    raise SystemExit(main())
