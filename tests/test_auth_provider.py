"""Real cryptographic verification with a deterministic provider transport."""
import time

import httpx
import pytest

pytest.importorskip('jwt')
import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from backend.auth_provider import SupabaseProvider
from backend.domain import RuleError, uid


@pytest.fixture
def signed_provider():
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = jwt.algorithms.ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update(kid='trusted-key', alg='ES256', use='sig')
    subject, session = uid(), uid()
    claims = {'sub': subject, 'session_id': session, 'iss': 'https://auth.example/auth/v1',
              'aud': 'authenticated', 'iat': int(time.time()), 'exp': int(time.time())+3600,
              'aal': 'aal1', 'role': 'authenticated', 'amr': [{'method': 'password'}]}

    def transport(request):
        if request.url.path.endswith('/.well-known/jwks.json'):
            return httpx.Response(200, json={'keys': [jwk]})
        if request.url.path.endswith('/user'):
            return httpx.Response(200, json={'id': subject, 'email_confirmed_at': '2026-10-22T00:00:00Z',
                                           'user_metadata': {'role': 'admin'}, 'factors': []})
        return httpx.Response(500, json={'error': 'private details must not leak'})
    provider = SupabaseProvider('https://auth.example/auth/v1', claims['iss'], 'sb_publishable_test',
                                transport=httpx.MockTransport(transport))

    def token(**overrides):
        return jwt.encode({**claims, **overrides}, private, algorithm='ES256', headers={'kid': 'trusted-key'})
    return provider, token, claims, private


def test_verified_identity_ignores_user_editable_roles(signed_provider):
    provider, token, claims, _ = signed_provider
    identity = provider.identity({'access_token': token(), 'refresh_token': 'refresh'})
    assert identity.subject == claims['sub'] and identity.aal == 'aal1'
    assert not hasattr(identity, 'role')


@pytest.mark.parametrize('override', [{'iss': 'https://evil.example'}, {'aud': 'service_role'},
                                    {'exp': 1}, {'iat': 9999999999}, {'sub': 'not-a-user'},
                                    {'session_id': 'not-a-session'}, {'aal': 'admin'},
                                    {'is_anonymous': True}, {'amr': [{'method': 'recovery'}]},
                                    {'amr': [{'method': 'otp'}]}, {'amr': []}, {'role': 'service_role'}])
def test_invalid_signed_claims_fail_closed(signed_provider, override):
    provider, token, _, _ = signed_provider
    with pytest.raises(RuleError) as error:
        provider.identity({'access_token': token(**override), 'refresh_token': 'refresh'})
    assert error.value.status == 401


@pytest.mark.parametrize('kind', ['signature', 'none', 'symmetric', 'unknown-key', 'missing-exp'])
def test_forged_or_unsupported_tokens_are_rejected(signed_provider, kind):
    provider, _, claims, private = signed_provider
    if kind == 'signature':
        token = jwt.encode(claims, ec.generate_private_key(ec.SECP256R1()), algorithm='ES256',
                           headers={'kid': 'trusted-key'})
    elif kind == 'none':
        token = jwt.encode(claims, '', algorithm='none', headers={'kid': 'trusted-key'})
    elif kind == 'symmetric':
        token = jwt.encode(claims, 'a'*64, algorithm='HS256', headers={'kid': 'trusted-key'})
    elif kind == 'unknown-key':
        token = jwt.encode(claims, private, algorithm='ES256', headers={'kid': 'attacker-key'})
    else:
        claims.pop('exp')
        token = jwt.encode(claims, private, algorithm='ES256', headers={'kid': 'trusted-key'})
    with pytest.raises(RuleError) as error:
        provider.claims(token)
    assert error.value.status == 401


def test_provider_errors_are_redacted(signed_provider):
    provider, _, _, _ = signed_provider
    with pytest.raises(RuleError) as error:
        provider.request('POST', '/anything')
    assert error.value.status == 503
    assert 'private' not in str(error.value)
