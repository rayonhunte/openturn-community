"""Built-in staff accounts: the identity provider for installs with no outside sign-in service.

It has its own database login, so the web app's main login can never read password hashes. It also has its
own connections, because Auth calls a provider while holding locks in its own transaction. Lock order is
the OpenTurn actor first, then the account.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import unicodedata
from contextlib import contextmanager
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .auth_provider import Identity
from .domain import RuleError, uid
from .pg_config import local_engine
from .text import say

# Fixed rather than an address, so moving an install to another domain keeps its accounts.
LOCAL_ISSUER = 'urn:openturn:accounts'
SESSION = timedelta(hours=8, minutes=10)  # Just outlives the browser session, which sets the real limit.
MIN_PASSWORD = 12
MAX_PASSWORD = 1024
COST = (2**15, 8, 3)  # scrypt N, r, p: about 32 MB for each check.
HASHING = threading.BoundedSemaphore(2)  # Caps the memory and CPU that sign-in attempts can take.
HASH_WAIT = 5
STEP = 30


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def normal_email(value):
    return value.strip().lower()


def _scrypt(password, salt, cost):
    n, r, p = cost
    if not HASHING.acquire(timeout=HASH_WAIT):
        raise RuleError(say('signin.busy'), 503)
    try:
        return hashlib.scrypt(unicodedata.normalize('NFKC', password).encode('utf-8', 'surrogatepass'), salt=salt,
                              n=n, r=r, p=p, maxmem=256*n*r, dklen=32)
    finally:
        HASHING.release()


def hash_password(password):
    salt = secrets.token_bytes(16)
    return '$'.join(['scrypt', *map(str, COST), salt.hex(), _scrypt(password, salt, COST).hex()])


def check_password(password, stored):
    _, n, r, p, salt, expected = stored.split('$')
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), (int(n), int(r), int(p))),
                               bytes.fromhex(expected))


# Checked when there is no usable password, so every refusal costs the same. Nothing hashes to all zeros.
NO_PASSWORD = '$'.join(['scrypt', *map(str, COST), '00'*16, '00'*32])


def totp(secret, step):
    """RFC 6238 with the settings every authenticator app assumes: SHA-1, 30 seconds, six digits."""
    mac = hmac.new(base64.b32decode(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f'{(int.from_bytes(mac[at:at+4], "big") & 0x7fffffff) % 1000000:06d}'


def denied():
    return RuleError(say('signin.failed.operator'), 401)


def unusable_link():
    return RuleError(say('account.link.unusable'), 400)


class LocalProvider:
    issuer = LOCAL_ISSUER

    def __init__(self, url, keys, *, engine_factory=None):
        self.cipher = MultiFernet([Fernet(key.encode()) for key in keys])
        self.engine = (engine_factory or local_engine)(url)

    def close(self):
        self.engine.dispose()

    @contextmanager
    def database(self):
        try:
            with self.engine.begin() as connection:
                yield connection
        except SQLAlchemyError:
            raise RuleError(say('signin.unavailable'), 503) from None

    def validate_runtime(self):
        """Fail closed unless this login can do exactly the identity job and nothing else."""
        with self.database() as c:
            row = c.execute(text("""SELECT r.rolsuper,r.rolbypassrls,r.rolcreaterole,r.rolcreatedb,
                EXISTS (SELECT FROM pg_roles g WHERE g.rolname='openturn_identity'
                    AND pg_has_role(current_user,g.oid,'USAGE')) AS identity,
                EXISTS (SELECT FROM pg_roles g WHERE pg_has_role(current_user,g.oid,'MEMBER')
                    AND (g.rolsuper OR g.rolbypassrls OR g.rolcreaterole OR g.rolcreatedb OR g.rolname IN
                         ('openturn_api','openturn_maintenance','openturn_auth_cleanup','openturn_notifier'))) AS other,
                EXISTS (SELECT FROM pg_namespace n WHERE n.nspname IN ('openturn','openturn_auth','openturn_identity')
                    AND (pg_has_role(current_user,n.nspowner,'MEMBER')
                         OR has_schema_privilege(current_user,n.oid,'CREATE'))) AS owns,
                EXISTS (SELECT FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname IN ('openturn','openturn_auth','openturn_identity')
                    AND pg_has_role(current_user,t.relowner,'MEMBER')) AS owns_table,
                (SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname='openturn_identity' AND t.relkind='r'
                    AND t.relrowsecurity AND t.relforcerowsecurity) AS secured
                FROM pg_roles r WHERE r.rolname=current_user""")).mappings().one()
        if not row['identity'] or row['secured'] != 4 or any(row[k] for k in (
                'rolsuper', 'rolbypassrls', 'rolcreaterole', 'rolcreatedb', 'other', 'owns', 'owns_table')):
            raise ValueError('Built-in accounts require their own unprivileged openturn_identity login.')

    @staticmethod
    def _lock(c, account):
        """Serialize changes to one account, and re-read it after any wait."""
        return c.execute(text('SELECT account_id,email,password,enabled FROM openturn_identity.accounts '
                              'WHERE account_id=:id FOR UPDATE'), {'id': account}).mappings().one_or_none()

    @staticmethod
    def _session(c, token):
        row = c.execute(text('''SELECT s.session_id,s.account_id,s.aal,s.expires_at
            FROM openturn_identity.sessions s JOIN openturn_identity.accounts a USING (account_id)
            WHERE s.digest=:digest AND s.expires_at>clock_timestamp() AND a.enabled'''),
                        {'digest': digest(token)}).mappings().one_or_none()
        if row is None:
            raise denied()
        return row

    def _locked_session(self, c, token):
        self._lock(c, self._session(c, token)['account_id'])
        return self._session(c, token)

    @staticmethod
    def _identity(c, row, token):
        factors = c.execute(text('SELECT factor_id::text FROM openturn_identity.factors '
                                 'WHERE account_id=:id AND verified'), {'id': row['account_id']}).scalars().all()
        # One token that never rotates: a caller whose transaction rolls back still holds a working one.
        return Identity(str(row['account_id']), str(row['session_id']), row['aal'],
                        int(row['expires_at'].timestamp()), tuple(factors), token, token)

    def login(self, email, password):
        with self.database() as c:
            found = c.execute(text('SELECT account_id,password,enabled FROM openturn_identity.accounts '
                                   'WHERE email=:email'),
                              # PostgreSQL text cannot hold NUL, so such an address is simply unknown.
                              {'email': normal_email(email).replace('\0', ' ')}).mappings().one_or_none()
        stored = found['password'] if found and found['enabled'] else None
        # No connection is held during the deliberately slow check.
        if not check_password(password, stored or NO_PASSWORD) or not stored:
            raise denied()
        token = secrets.token_urlsafe(32)
        with self.database() as c:
            account = self._lock(c, found['account_id'])
            if account is None or not account['enabled'] or account['password'] != stored:
                raise denied()  # Disabled or reset while the password was being checked.
            c.execute(text('''DELETE FROM openturn_identity.sessions WHERE session_id IN (
                SELECT session_id FROM openturn_identity.sessions WHERE expires_at<=clock_timestamp()
                ORDER BY session_id FOR UPDATE SKIP LOCKED LIMIT 100)'''))
            c.execute(text('INSERT INTO openturn_identity.sessions(session_id,account_id,digest,expires_at) '
                           'VALUES (:id,:account,:digest,clock_timestamp()+:life)'),
                      {'id': uid(), 'account': account['account_id'], 'digest': digest(token), 'life': SESSION})
            return self._identity(c, self._session(c, token), token)

    def renew(self, refresh):
        with self.database() as c:
            return self._identity(c, self._session(c, refresh), refresh)

    def confirm(self, identity):
        """Auth calls this with the actor locked, so a reset that overtook a sign-in still ends it."""
        self.renew(identity.refresh)

    def logout(self, access, everywhere=False):
        with self.database() as c:
            c.execute(text('DELETE FROM openturn_identity.sessions WHERE ' + (
                'account_id=(SELECT account_id FROM openturn_identity.sessions WHERE digest=:digest)'
                if everywhere else 'digest=:digest')), {'digest': digest(access)})

    def enroll(self, access):
        factor, secret = uid(), base64.b32encode(secrets.token_bytes(20)).decode()
        sealed = self.cipher.encrypt(json.dumps({'factor': factor, 'secret': secret}).encode()).decode()
        with self.database() as c:
            account = self._locked_session(c, access)['account_id']
            # An abandoned setup is replaced; a verified authenticator only an operator can remove.
            c.execute(text('DELETE FROM openturn_identity.factors WHERE account_id=:id AND NOT verified'),
                      {'id': account})
            if c.execute(text('SELECT 1 FROM openturn_identity.factors WHERE account_id=:id'),
                         {'id': account}).first():
                raise RuleError(say('signin.authenticator.enrolled'), 409)
            c.execute(text('INSERT INTO openturn_identity.factors(account_id,factor_id,secret) '
                           'VALUES (:id,:factor,:secret)'), {'id': account, 'factor': factor, 'secret': sealed})
        return {'factor': factor, 'secret': secret}

    def verify(self, access, factor, code, refresh):
        with self.database() as c:
            session = self._locked_session(c, access)
            row = c.execute(text('SELECT secret,last_step FROM openturn_identity.factors '
                                 'WHERE account_id=:id AND factor_id=:factor'),
                            {'id': session['account_id'], 'factor': factor}).mappings().one_or_none()
            if row is None:
                raise denied()
            now = c.execute(text('SELECT floor(extract(epoch FROM clock_timestamp()))::bigint')).scalar_one()//STEP
            secret = self._unseal(row['secret'], factor)
            # One step either way allows for a slow typist or a slightly wrong phone clock.
            matched = [step for step in (now-1, now, now+1)
                       if hmac.compare_digest(totp(secret, step), code) and step > row['last_step']]
            if not matched:
                raise denied()
            c.execute(text('UPDATE openturn_identity.factors SET verified=true,last_step=:step '
                           'WHERE factor_id=:factor'), {'step': max(matched), 'factor': factor})
            c.execute(text("UPDATE openturn_identity.sessions SET aal='aal2' WHERE session_id=:id"),
                      {'id': session['session_id']})
            return self._identity(c, {**session, 'aal': 'aal2'}, refresh)

    def _unseal(self, sealed, factor):
        try:
            data = json.loads(self.cipher.decrypt(sealed.encode()))
            if data['factor'] != str(factor):
                raise ValueError
            return data['secret']
        except (InvalidToken, KeyError, ValueError, TypeError):
            # A missing identity key is the operator's problem, not a wrong code.
            raise RuleError(say('signin.authenticator.unavailable'), 503) from None

    def set_password(self, token, password):
        """Use a one-time link. Possession of the link is the whole authority, so it works exactly once."""
        find = '''SELECT l.account_id,a.email FROM openturn_identity.links l
            JOIN openturn_identity.accounts a USING (account_id)
            WHERE l.digest=:digest AND l.expires_at>clock_timestamp() AND a.enabled'''
        with self.database() as c:
            link = c.execute(text(find), {'digest': digest(token)}).mappings().one_or_none()
        if link is None:
            raise unusable_link()
        if len(password.strip()) < MIN_PASSWORD or len(password) > MAX_PASSWORD:
            raise RuleError(say('account.password.short', minimum=MIN_PASSWORD), 422)
        if normal_email(password) == link['email']:
            raise RuleError(say('account.password.email'), 422)
        hashed = hash_password(password)
        with self.database() as c:
            self._lock(c, link['account_id'])
            if c.execute(text(find), {'digest': digest(token)}).first() is None:
                raise unusable_link()  # Used, replaced or disabled while the password was being hashed.
            c.execute(text('DELETE FROM openturn_identity.links WHERE account_id=:id'), {'id': link['account_id']})
            c.execute(text('DELETE FROM openturn_identity.sessions WHERE account_id=:id'), {'id': link['account_id']})
            c.execute(text('UPDATE openturn_identity.accounts SET password=:password WHERE account_id=:id'),
                      {'id': link['account_id'], 'password': hashed})
