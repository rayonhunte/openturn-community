"""Regressions found during PR #20 review, against a guarded disposable database."""
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytest.importorskip('jwt')
pytest.importorskip('psycopg')
from test_auth import age, headers, login, unit_app
from test_auth import secured as secured

from backend.auth import Auth, digest
from backend.domain import RuleError


def test_https_origin_canonicalization_cannot_select_an_insecure_cookie(secured):
    store, auth, provider, _, _ = secured
    config = replace(auth.config, origin='HTTPS://LOCALHOST:443')
    assert config.origin == 'https://localhost'
    assert config.cookie == '__Host-openturn-session'
    secure = Auth(store, config, provider)
    with TestClient(unit_app(store, auth=secure), base_url=config.origin) as client:
        response = login(secure, client)
        assert response.status_code == 200
        assert '; Secure' in response.headers['set-cookie']


@pytest.mark.parametrize('origin', [' https://localhost', 'https://localhost\n', 'https://localhost:invalid'])
def test_invalid_origins_fail_during_configuration(secured, origin):
    _, auth, _, _, _ = secured
    with pytest.raises(ValueError):
        replace(auth.config, origin=origin)


def test_mfa_attempt_budget_is_shared_by_all_sessions_for_an_actor(secured):
    _, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    assert login(auth, client).status_code == 200
    other = TestClient(client.app, base_url=auth.config.origin)
    try:
        assert login(auth, other).status_code == 200
        for _ in range(10):
            response = client.post('/auth/mfa/verify', headers=headers(auth, client),
                                    json={'factor': provider.factor, 'code': '000000'})
            assert response.status_code == 400
        response = other.post('/auth/mfa/verify', headers=headers(auth, other),
                               json={'factor': provider.factor, 'code': '000000'})
        assert response.status_code == 429
    finally:
        other.close()


@pytest.mark.parametrize('deadline', ["admission_at=clock_timestamp()-interval '5 minutes'+interval '100 milliseconds'",
                                    "expires_at=clock_timestamp()+interval '100 milliseconds'",
                                    "activity_at=clock_timestamp()-interval '30 minutes'+interval '100 milliseconds'"])
def test_mfa_deadline_is_rechecked_after_provider_verification(secured, deadline):
    _, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    assert login(auth, client).status_code == 200
    old_cookie = client.cookies.get(auth.config.cookie)
    original = provider.verify

    def delayed(*args):
        time.sleep(.2)
        return original(*args)

    provider.verify = delayed
    age(auth, client, deadline)
    csrf = auth.csrf(old_cookie)
    response = client.post('/auth/mfa/verify', headers={'Origin': auth.config.origin, 'x-openturn-csrf': csrf},
                            json={'factor': provider.factor, 'code': '123456'})
    assert response.status_code == 401
    assert client.cookies.get(auth.config.cookie) == old_cookie
    assert client.get('/api/state').status_code == 401
    with auth.database() as c:
        row = c.execute(text('SELECT aal FROM openturn_auth.sessions WHERE digest=:digest'),
                        {'digest': digest(old_cookie)}).one_or_none()
        assert row is not None and row.aal == 'aal1'


def test_cleanup_skips_sessions_locked_by_an_admitted_request(secured):
    store, auth, _, _, client = secured
    assert login(auth, client).status_code == 200
    age(auth, client, "activity_at=clock_timestamp()-interval '31 minutes'")
    params = {'digest': digest(client.cookies.get(auth.config.cookie))}
    with store.engine.begin() as holder:
        holder.execute(text('SELECT digest FROM openturn_auth.sessions WHERE digest=:digest FOR UPDATE'), params).all()
        with store.engine.begin() as sweep:
            sweep.exec_driver_sql("SET LOCAL lock_timeout='100ms'")
            auth.cleanup(sweep)
        assert holder.execute(text('SELECT count(*) FROM openturn_auth.sessions WHERE digest=:digest'),
                              params).scalar_one() == 1
    auth.sweep()
    with auth.database() as c:
        assert c.execute(text('SELECT count(*) FROM openturn_auth.sessions WHERE digest=:digest'), params).scalar_one() == 0


def test_bootstrap_replaces_a_timed_out_aal2_session_with_no_admin_factor(secured):
    _, auth, provider, _, client = secured
    auth.provision(provider.subject, 'admin')
    login(auth, client)
    old = client.cookies.get(auth.config.cookie)
    # Out-of-band factor removal can leave AAL2 in a still-unexpired provider JWT.
    age(auth, client, "aal='aal2', factors='[]', admission_at=clock_timestamp()-interval '6 minutes'")
    assert client.get('/auth/session').status_code == 401
    client.get('/auth/csrf')
    assert client.cookies.get(auth.config.cookie) != old
    assert login(auth, client).status_code == 200


def test_unknown_database_errors_do_not_become_retryable_auth_outages(secured):
    store, auth, _, _, client = secured
    login(auth, client)
    token = client.cookies.get(auth.config.cookie)

    def broken_read():
        with store.atomic() as (c, _, _):
            c.exec_driver_sql('SELECT 1/0')

    with pytest.raises(RuleError) as error:
        auth.perform(token, None, broken_read)
    assert error.value.status == 500
    assert 'division' not in str(error.value)


def test_authorized_maintenance_accepts_database_uuid_objects(secured):
    from uuid import UUID

    store, _, _, actor, _ = secured
    with store.engine.begin() as c:
        with store.authorized(c, UUID(actor)):
            assert store._admission.get()[1] == actor


def test_secure_snapshots_are_tagged_with_the_admitted_login(secured):
    _, auth, _, _, client = secured
    info = login(auth, client).json()
    for path in ['/api/state', '/api/slots']:
        assert client.get(path).headers['x-openturn-session'] == info['csrf']
    summary = client.get('/auth/session').json()
    assert 0 < summary['idleAt']-summary['serverNow'] <= 30*60*1000
    assert summary['mfaExpiresAt'] is None
