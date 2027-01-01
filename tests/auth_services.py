"""Explicit owned, disposable Auth/PostgreSQL services. No pulls, existing services or cloud calls.

Run from repository root: .venv-postgres/bin/python tests/auth_services.py start|stop
Secrets are written only to ignored evidence/issue3-auth/services.json (0600).
"""
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / 'evidence/issue3-auth'
MANIFEST = DIRECTORY / 'services.json'
LABEL = 'openturn.issue3.disposable=true'
OWNER_LABEL = 'openturn.disposable.owner'
NETWORK = 'openturn-issue3-test'
PG = 'openturn-issue3-postgres'
AUTH = 'openturn-issue3-auth'
MAIL = 'openturn-issue3-mail'
PORTS = (55432, 55435, 55436)
IMAGES = ['postgres:17-alpine', 'public.ecr.aws/supabase/gotrue:v2.196.0',
          'public.ecr.aws/supabase/mailpit:v1.30.2']
MIRRORS = {}  # The other names an image may have been downloaded under; the digest is the same.


def docker(*args, input=None):
    try:
        p = subprocess.run(['docker', *args], input=input, text=True, capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        raise RuntimeError('Disposable Docker operation timed out; retry verified cleanup locally.') from None
    if p.returncode:
        # Docker errors can echo environment/URLs, so do not expose raw output here.
        raise RuntimeError('Disposable Docker operation failed; inspect the owned service locally.')
    return p.stdout.strip()


def wait(fn):
    deadline = time.monotonic()+40
    while time.monotonic() < deadline:
        try:
            if fn():
                return
        except (RuntimeError, httpx.HTTPError):
            pass
        time.sleep(.25)
    raise RuntimeError('Disposable service did not become ready within 40 seconds.')


def image_id(image):
    *others, last = [image, *MIRRORS.get(image, [])]
    for name in others:
        try:
            return json.loads(docker('image', 'inspect', name))[0]['Id']
        except RuntimeError:
            pass
    return json.loads(docker('image', 'inspect', last))[0]['Id']


def start():
    if MANIFEST.exists():
        raise RuntimeError('A service manifest already exists; stop its verified owned services first.')
    for name in (PG, AUTH, MAIL, NETWORK):
        p = subprocess.run(['docker', 'inspect', name], capture_output=True, timeout=15)
        if p.returncode == 0:
            raise RuntimeError('Refusing to reuse an existing Docker object.')
    for port in PORTS:
        with socket.socket() as sock:
            # A previous run's closed connections can leave TIME_WAIT on these ports. They are not a live
            # service and Docker's proxy binds through them, so only a real listener may fail this probe.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(('127.0.0.1', port))
    images = [image_id(image) for image in IMAGES]
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    password, legacy_secret = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = jwt.algorithms.ECAlgorithm.to_jwk(private, as_dict=True)
    jwk.update(kid=str(uuid4()), alg='ES256', use='sig', key_ops=['sign','verify'])
    issuer = 'http://127.0.0.1:55435/auth/v1'
    now = int(time.time())
    admin = jwt.encode({'role': 'service_role', 'aud': 'authenticated', 'iat': now, 'exp': now+86400},
                       private, algorithm='ES256', headers={'kid': jwk['kid']})
    env = {
        'GOTRUE_API_HOST': '0.0.0.0', 'GOTRUE_API_PORT': '9999',
        'API_EXTERNAL_URL': issuer, 'GOTRUE_SITE_URL': 'http://127.0.0.1:4318',
        'GOTRUE_DB_DRIVER': 'postgres', 'GOTRUE_DB_NAMESPACE': 'auth',
        'GOTRUE_DB_DATABASE_URL': f'postgres://postgres:{password}@{PG}:5432/openturn_disposable_auth',
        'GOTRUE_JWT_SECRET': legacy_secret, 'GOTRUE_JWT_KEYS': json.dumps([jwk]),
        'GOTRUE_JWT_ISSUER': issuer, 'GOTRUE_JWT_EXP': '3600', 'GOTRUE_JWT_AUD': 'authenticated',
        'GOTRUE_JWT_ADMIN_ROLES': 'service_role', 'GOTRUE_JWT_DEFAULT_GROUP_NAME': 'authenticated',
        'GOTRUE_DISABLE_SIGNUP': 'true', 'GOTRUE_EXTERNAL_EMAIL_ENABLED': 'true',
        'GOTRUE_EXTERNAL_PHONE_ENABLED': 'false', 'GOTRUE_MAILER_AUTOCONFIRM': 'false',
        'GOTRUE_SMTP_HOST': MAIL, 'GOTRUE_SMTP_PORT': '1025',
        'GOTRUE_SMTP_ADMIN_EMAIL': 'operator@example.test', 'GOTRUE_SMTP_SENDER_NAME': 'OpenTurn test',
        'GOTRUE_MFA_ENABLED': 'true', 'GOTRUE_MFA_TOTP_ENROLL_ENABLED': 'true',
        'GOTRUE_MFA_TOTP_VERIFY_ENABLED': 'true', 'GOTRUE_RATE_LIMIT_TOKEN_REFRESH': '1000',
        'GOTRUE_RATE_LIMIT_EMAIL_SENT': '1000',
    }
    env_path = DIRECTORY / 'auth.env'
    env_path.write_text('\n'.join(f'{k}={v}' for k,v in env.items())+'\n')
    os.chmod(env_path, 0o600)
    owner = uuid4().hex
    manifest = {'owner': owner, 'planned': {'containers': [PG, MAIL, AUTH], 'network': NETWORK}, 'containers': [], 'network': None, 'url': 'http://127.0.0.1:55435', 'issuer': issuer,
                'publishable': 'sb_publishable_disposable_test', 'admin': admin,
                'postgres_url': f'postgresql+psycopg://postgres:{password}@127.0.0.1:55432/openturn_disposable_issue3',
                'session_key': Fernet.generate_key().decode()}

    def record():
        temporary = MANIFEST.with_name(MANIFEST.name+'.tmp')
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(temporary, flags, 0o600), 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(manifest))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, MANIFEST)
    record()
    manifest['network'] = docker('network','create','--label',LABEL,'--label',OWNER_LABEL+'='+owner,NETWORK)
    record()
    manifest['containers'].append(docker('run','-d','--pull=never','--name',PG,'--label',LABEL,'--label',OWNER_LABEL+'='+owner,
        '--network',NETWORK,'--tmpfs','/var/lib/postgresql/data','-p','127.0.0.1:55432:5432',
        '-e',f'POSTGRES_PASSWORD={password}','-e','POSTGRES_DB=openturn_disposable_issue3',images[0]))
    record()
    wait(lambda: docker('exec',PG,'pg_isready','-h','127.0.0.1','-U','postgres','-d','openturn_disposable_issue3') is not None)
    docker('exec',PG,'psql','-U','postgres','-d','openturn_disposable_issue3','-c',
           'CREATE DATABASE openturn_disposable_auth;')
    docker('exec',PG,'psql','-U','postgres','-d','openturn_disposable_auth','-c',
           'CREATE SCHEMA auth; ALTER DATABASE openturn_disposable_auth SET search_path=auth,public;')
    manifest['containers'].append(docker('run','-d','--pull=never','--name',MAIL,'--label',LABEL,'--label',OWNER_LABEL+'='+owner,
        '--network',NETWORK,'-p','127.0.0.1:55436:8025',images[2]))
    record()
    manifest['containers'].append(docker('run','-d','--pull=never','--name',AUTH,'--label',LABEL,'--label',OWNER_LABEL+'='+owner,
        '--network',NETWORK,'-p','127.0.0.1:55435:9999','--env-file',str(env_path),images[1]))
    record()
    wait(lambda: httpx.get(manifest['url']+'/health',timeout=1,trust_env=False).status_code == 200)
    print('Owned disposable PostgreSQL/Auth/mail services ready. Credentials remain in the ignored manifest.')


def recover_created(manifest):
    owner = manifest.get('owner')
    if owner is None:
        return  # Legacy manifests authorize recorded IDs only, never name/label discovery.
    planned = manifest.get('planned', {})
    names, network = planned.get('containers'), planned.get('network')
    if (not isinstance(owner, str) or not re.fullmatch('[a-f0-9]{32}', owner)
            or not isinstance(names, list) or len(names) != 3 or len(set(names)) != 3
            or any(not isinstance(n, str) or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', n)
                   for n in [*names, network])):
        raise RuntimeError('Invalid recorded creation intent.')
    label = 'label='+OWNER_LABEL+'='+owner
    containers = docker('ps','--all','--quiet','--no-trunc','--filter',label).splitlines()
    networks = docker('network','ls','--quiet','--no-trunc','--filter',label).splitlines()
    for identity in containers:
        if not re.fullmatch('[a-f0-9]{64}', identity):
            raise RuntimeError('Invalid discovered container ID.')
        item = json.loads(docker('inspect',identity))[0]
        if (item['Id'] != identity or item['Name'].lstrip('/') not in names
                or item['Config']['Labels'].get(OWNER_LABEL) != owner
                or item['Config']['Labels'].get('openturn.issue3.disposable') != 'true'):
            raise RuntimeError('Discovered object does not match recorded ownership/intent.')
        if identity not in manifest['containers']:
            manifest['containers'].append(identity)
    for identity in networks:
        if not re.fullmatch('[a-f0-9]{64}', identity):
            raise RuntimeError('Invalid discovered network ID.')
        item = json.loads(docker('network','inspect',identity))[0]
        if (item['Id'] != identity or item['Name'] != network or item['Labels'].get(OWNER_LABEL) != owner
                or item['Labels'].get('openturn.issue3.disposable') != 'true'
                or manifest['network'] not in {None, identity}):
            raise RuntimeError('Discovered network does not match recorded ownership/intent.')
        manifest['network'] = identity


def stop():
    manifest = json.loads(MANIFEST.read_text())
    recover_created(manifest)
    for identity in reversed(manifest['containers']):
        if not re.fullmatch('[a-f0-9]{64}', identity):
            raise RuntimeError('Invalid recorded container ID.')
        if not docker('ps','--all','--quiet','--no-trunc','--filter','id='+identity):
            continue  # A prior teardown may already have removed this exact recorded object.
        item = json.loads(docker('inspect',identity))[0]
        if (item['Id'] != identity or item['Config']['Labels'].get('openturn.issue3.disposable') != 'true'
                or manifest.get('owner') is not None and item['Config']['Labels'].get(OWNER_LABEL) != manifest['owner']):
            raise RuntimeError('Refusing to remove an unverified Docker object.')
        docker('rm','-f','-v',identity)
    if manifest['network']:
        if not re.fullmatch('[a-f0-9]{64}', manifest['network']):
            raise RuntimeError('Invalid recorded network ID.')
        networks = docker('network','ls','--quiet','--no-trunc').splitlines()
        if manifest['network'] not in networks:
            manifest['network'] = None
    if manifest['network']:
        item = json.loads(docker('network','inspect',manifest['network']))[0]
        if (item['Labels'].get('openturn.issue3.disposable') != 'true'
                or manifest.get('owner') is not None and item['Labels'].get(OWNER_LABEL) != manifest['owner']):
            raise RuntimeError('Refusing to remove an unverified network.')
        docker('network','rm',manifest['network'])
    MANIFEST.unlink()
    MANIFEST.with_name(MANIFEST.name+'.tmp').unlink(missing_ok=True)
    (DIRECTORY/'auth.env').unlink(missing_ok=True)
    (DIRECTORY/'browser.json').unlink(missing_ok=True)
    print('Removed only verified issue #3 services and their ephemeral secrets.')


if __name__ == '__main__':
    {'start': start, 'stop': stop}[sys.argv[1]]()
