"""Integration with the explicit owned local Supabase Auth fixture; no cloud projects."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_auth import headers, send, unit_app
from test_auth import secured as secured

from backend.auth import Auth
from backend.auth_provider import SupabaseProvider
from backend.domain import RuleError


def totp(secret):
    key = base64.b32decode(secret + '='*((8-len(secret)%8)%8))
    mac = hmac.new(key, struct.pack('>Q', int(time.time())//30), hashlib.sha1).digest()
    offset = mac[-1]&15
    return f'{(int.from_bytes(mac[offset:offset+4], "big")&0x7fffffff)%1000000:06d}'


@pytest.fixture
def real_auth(secured):
    path = os.environ.get('OPENTURN_TEST_AUTH_MANIFEST')
    if not path:
        pytest.skip('Explicit owned Auth service manifest required.')
    data = json.loads(Path(path).read_text())
    assert data['url'] == 'http://127.0.0.1:55435'
    assert data['issuer'] == data['url']+'/auth/v1'
    store, old_auth, _, _, _ = secured
    config = replace(old_auth.config, provider_url=data['url'], issuer=data['issuer'], publishable_key=data['publishable'])
    provider = SupabaseProvider(config.provider_url, config.issuer, config.publishable_key)
    email, password = secrets.token_hex(8)+'@example.test', secrets.token_urlsafe(24)
    admin_headers = {'Authorization': 'Bearer '+data['admin']}
    r = httpx.post(data['url']+'/admin/users', headers=admin_headers,
                   json={'email': email, 'password': password, 'email_confirm': True}, trust_env=False)
    assert r.status_code == 200, r.text
    subject = r.json()['id']
    auth = Auth(store, config, provider)
    auth.provision(subject, 'staff')
    client = TestClient(unit_app(store, auth=auth), base_url=config.origin)

    def sign_in():
        csrf = client.get('/auth/csrf').json()['csrf']
        return client.post('/auth/login', headers={'Origin': config.origin, 'x-openturn-csrf': csrf},
                           json={'email': email, 'password': password})
    yield store, auth, client, subject, sign_in, data, admin_headers
    client.close()
    r = httpx.delete(data['url']+'/admin/users/'+subject, headers=admin_headers, trust_env=False)
    assert r.status_code == 200


def test_real_password_refresh_rotation_logout_and_disallowed_signup(real_auth):
    store, auth, client, subject, sign_in, data, _ = real_auth
    assert httpx.post(data['url']+'/signup', json={'email': 'no-signup@example.test', 'password': 'irrelevant-password'},
                      trust_env=False).status_code >= 400
    assert sign_in().status_code == 200
    assert client.get('/api/state').status_code == 200
    assert send(store, auth, client, serviceId='check').status_code == 200
    with auth.database() as c:
        c.execute(text('UPDATE openturn_auth.sessions SET provider_until=clock_timestamp() WHERE actor_id IN '
                       '(SELECT actor_id FROM openturn_auth.actors WHERE subject=:subject)'),
                  {'subject': subject})
    assert client.get('/api/state').status_code == 200
    assert client.post('/auth/logout', headers=headers(auth, client), json={}).status_code == 200
    assert client.get('/api/state').status_code == 401


def test_real_totp_admin_enroll_restart_setup_and_verify(real_auth):
    store, auth, client, subject, sign_in, _, _ = real_auth
    auth.provision(subject, 'admin')
    r = sign_in()
    assert r.status_code == 200 and r.json()['mfaRequired']
    assert client.get('/api/state').status_code == 403
    assert client.post('/auth/mfa/enroll', headers=headers(auth, client), json={}).status_code == 200
    # Recover an interrupted setup without disabling a verified factor.
    enrolled = client.post('/auth/mfa/enroll', headers=headers(auth, client), json={})
    assert enrolled.status_code == 200, enrolled.text
    factor = enrolled.json()
    r = client.post('/auth/mfa/verify', headers=headers(auth, client),
                    json={'factor': factor['factor'], 'code': totp(factor['secret'])})
    assert r.status_code == 200, r.text
    assert not r.json()['mfaRequired']
    assert send(store, auth, client, 'settings', serviceId='check', name='Auth-tested service',
                duration=15, open=9, close=17).status_code == 200
    assert client.post('/auth/logout', headers=headers(auth, client), json={}).status_code == 200
    assert sign_in().json()['mfaRequired'] is True


def test_provider_only_revocation_detected_at_renewal(real_auth):
    _, auth, client, _, sign_in, _, _ = real_auth
    assert sign_in().status_code == 200
    with auth.database() as c:
        row = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE actor_id IN '
                             '(SELECT actor_id FROM openturn_auth.actors WHERE subject=:subject)'),
                        {'subject': real_auth[3]}).mappings().one()
        access = auth.unseal(row)['access']
    auth.provider.logout(access, False)
    with auth.database() as c:
        c.execute(text('UPDATE openturn_auth.sessions SET provider_until=clock_timestamp() WHERE digest=:d'),
                  {'d': row['digest']})
    assert client.get('/api/state').status_code == 401


def test_recovery_token_cannot_become_an_administrator(real_auth):
    _, auth, _, subject, _, data, admin_headers = real_auth
    user = httpx.get(data['url']+'/admin/users/'+subject, headers=admin_headers, trust_env=False).json()
    response = httpx.post(data['url']+'/admin/generate_link', headers=admin_headers,
                          json={'type': 'recovery', 'email': user['email']}, trust_env=False)
    assert response.status_code == 200
    result = response.json()
    token_hash = result.get('hashed_token') or result.get('properties', {}).get('hashed_token')
    response = httpx.post(data['url']+'/verify', json={'token_hash': token_hash, 'type': 'recovery'}, trust_env=False)
    assert response.status_code == 200
    with pytest.raises(RuleError) as error:
        auth.provider.identity(response.json())
    assert error.value.status == 401


def test_lost_provider_refresh_response_recovers_with_original_token(real_auth):
    _, auth, client, subject, sign_in, _, _ = real_auth
    assert sign_in().status_code == 200
    original = auth.provider.renew

    def lose_response(refresh):
        original(refresh)  # Provider rotated the refresh token, but the backend lost the response.
        auth.provider.renew = original
        raise RuleError('Authentication temporarily unavailable.', 503)

    auth.provider.renew = lose_response
    with auth.database() as c:
        c.execute(text('UPDATE openturn_auth.sessions SET provider_until=clock_timestamp() WHERE actor_id IN '
                       '(SELECT actor_id FROM openturn_auth.actors WHERE subject=:subject)'), {'subject': subject})
    assert client.get('/api/state').status_code == 503
    assert client.get('/api/state').status_code == 200
