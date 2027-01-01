"""Database-authoritative browser sessions and actor admission for secure mode only."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from . import brand
from .auth_provider import IdentityProvider, SupabaseProvider
from .domain import STRUCTURAL, RuleError, uid
from .local_identity import LOCAL_ISSUER, LocalProvider
from .pg_config import validate_scope_security
from .runtime import engine_factory
from .text import say

IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=8)
REVALIDATE = timedelta(minutes=10)
PENDING = timedelta(minutes=5)
DESK = frozenset({'join', 'book', 'call', 'checkin', 'start', 'complete', 'cancel', 'noshow', 'guest_access'})
ADMIN = frozenset({'lane', 'settings', 'calendar', 'limits'} | STRUCTURAL)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def checked_url(name, value):
    """Validate a configured URL; an origin is returned in canonical form."""
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError(f'Invalid secure authentication {name} URL.')
    try:
        url = urlsplit(value)
        port = url.port  # Validate port syntax/range now, not on the first provider request.
    except ValueError:
        raise ValueError(f'Invalid secure authentication {name} URL.') from None
    if (url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password
            or url.query or url.fragment or (url.scheme == 'http' and url.hostname not in
                                             {'localhost', '127.0.0.1', '::1'})):
        raise ValueError(f'Invalid secure authentication {name} URL.')
    if name != 'origin':
        return value
    if url.path or value.endswith('/'):
        raise ValueError('Authentication origin must have no path or trailing slash.')
    host = url.hostname.encode('idna').decode('ascii').lower()
    authority = f'[{host}]' if ':' in host else host
    if port is not None and port != (443 if url.scheme == 'https' else 80):
        authority += f':{port}'
    return f'{url.scheme}://{authority}'


@dataclass(frozen=True)
class AuthConfig:
    origin: str
    provider_url: str
    issuer: str
    publishable_key: str
    encryption_keys: tuple[str, ...] = field(repr=False)
    provider: str = 'supabase'
    # Built-in accounts only: their own database login, and keys kept apart from the session keys so that
    # rotating those does not break every authenticator.
    identity_url: str = field(default='', repr=False)
    identity_keys: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self):
        object.__setattr__(self, 'origin', checked_url('origin', self.origin))
        if self.provider not in {'supabase', 'local'}:
            raise ValueError('Unknown authentication provider.')
        if self.provider == 'local':
            if self.issuer != LOCAL_ISSUER or not (self.encryption_keys and self.identity_url and self.identity_keys):
                raise ValueError('Built-in accounts require session keys, identity keys and their own database login.')
            for key in self.identity_keys:
                Fernet(key.encode())
        else:
            checked_url('provider', self.provider_url)
            checked_url('issuer', self.issuer)
        for key in self.encryption_keys:
            Fernet(key.encode())
        if self.provider == 'local':
            return
        if not self.publishable_key or not self.encryption_keys:
            raise ValueError('Secure authentication requires explicit provider and session keys.')
        # New publishable keys are preferred. Legacy secret/service-role keys are never accepted here.
        if self.publishable_key.startswith('sb_secret_'):
            raise ValueError('A publishable provider key is required.')
        if self.publishable_key.count('.') == 2:
            import jwt
            try:
                role = jwt.decode(self.publishable_key, options={'verify_signature': False}).get('role')
            except jwt.PyJWTError:
                raise ValueError('Invalid publishable provider key.') from None
            if role != 'anon':
                raise ValueError('A publishable provider key is required.')

    @property
    def cookie(self):
        return '__Host-openturn-session' if self.secure else 'openturn-dev-session'

    @property
    def secure(self):
        return urlsplit(self.origin).scheme == 'https'

    @classmethod
    def from_environment(cls):
        provider = os.environ.get('OPENTURN_AUTH_PROVIDER', 'supabase')
        if provider not in {'supabase', 'local'}:
            raise ValueError('OPENTURN_AUTH_PROVIDER must be supabase or local.')
        try:
            if provider == 'local':
                from .runtime import hosted
                if hosted():
                    raise ValueError('Built-in accounts are not available in the hosted-private profile.')
                return cls(os.environ['OPENTURN_AUTH_ORIGIN'], '', LOCAL_ISSUER, '',
                           tuple(os.environ['OPENTURN_SESSION_KEYS'].split(',')), provider='local',
                           identity_url=os.environ['OPENTURN_IDENTITY_POSTGRES_URL'],
                           identity_keys=tuple(os.environ['OPENTURN_IDENTITY_KEYS'].split(',')))
            return cls(os.environ['OPENTURN_AUTH_ORIGIN'], os.environ['OPENTURN_AUTH_URL'],
                       os.environ['OPENTURN_AUTH_ISSUER'], os.environ['OPENTURN_AUTH_PUBLISHABLE_KEY'],
                       tuple(os.environ['OPENTURN_SESSION_KEYS'].split(',')))
        except KeyError:
            raise ValueError('Secure authentication configuration is incomplete.') from None


def provision(c, issuer, subject, role, scope, *, enabled=None):
    """Map a provider's subject to a role in one workspace, ending the sessions that change affects."""
    subject = str(UUID(subject))
    if role not in {'staff', 'admin'}:
        raise ValueError('Only staff/admin membership may be explicitly provisioned.')
    c.execute(text('''INSERT INTO openturn_auth.actors(actor_id,issuer,subject,enabled)
        VALUES (:id,:issuer,:subject,:enabled) ON CONFLICT (issuer,subject) DO NOTHING'''),
              {'id': uid(), 'issuer': issuer, 'subject': subject, 'enabled': True if enabled is None else enabled})
    actor = c.execute(text('SELECT actor_id FROM openturn_auth.actors WHERE issuer=:issuer AND subject=:subject '
                          'FOR UPDATE'), {'issuer': issuer, 'subject': subject}).scalar_one()
    if enabled is not None:
        c.execute(text('UPDATE openturn_auth.actors SET enabled=:enabled WHERE actor_id=:actor'),
                  {'actor': actor, 'enabled': enabled})
    c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id=:actor AND '
                   '(:global_change OR tenant_id IS NULL OR (tenant_id=:tenant_id AND workspace_id=:workspace_id))'),
              {**scope, 'actor': actor, 'global_change': enabled is not None})
    c.execute(text('''INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
        VALUES (:actor,:tenant_id,:workspace_id,:role) ON CONFLICT (actor_id,tenant_id,workspace_id)
        DO UPDATE SET role=EXCLUDED.role'''), {**scope, 'actor': actor, 'role': role})
    return str(actor)


class Auth:
    def __init__(self, store, config: AuthConfig, provider: IdentityProvider | None = None):
        self.store, self.config = store, config
        self.provider = provider or (
            LocalProvider(config.identity_url, config.identity_keys, engine_factory=engine_factory()) if config.provider == 'local'
            else SupabaseProvider(config.provider_url, config.issuer, config.publishable_key))
        if self.provider.issuer != config.issuer:
            raise ValueError('Provider issuer mismatch.')
        self.cipher = MultiFernet([Fernet(k.encode()) for k in config.encryption_keys])
        self.csrf_key = config.encryption_keys[0].encode()
        from .abuse import Budgets
        self.budgets = Budgets(self)

    def close(self):
        """Release a provider's own connections; the store belongs to the caller."""
        if hasattr(self.provider, 'close'):
            self.provider.close()

    @contextmanager
    def database(self, engine=None):
        try:
            with (engine if engine is not None else self.store.engine).begin() as connection:
                yield connection
        except IntegrityError:
            raise RuleError(say('signin.database.conflict'), 409) from None
        except PoolTimeoutError:
            raise RuleError(say('signin.database.unavailable'), 503) from None
        except DBAPIError as error:
            code = getattr(error.orig, 'sqlstate', None) or ''
            if code == '53000':
                from .abuse import Capacity
                raise Capacity() from None
            if (error.connection_invalidated or code.startswith('08')
                    or isinstance(error, OperationalError) and not code
                    or code in {'40P01', '40001', '55P03', '57014', '57P01', '57P02', '57P03', '53300', '53000'}):
                raise RuleError(say('signin.database.unavailable'), 503) from None
            raise RuleError(say('request.failed'), 500) from None

    def counter_database(self):
        return self.database(self.store.budget_engine)

    def now(self, connection):
        return connection.execute(text('SELECT clock_timestamp()')).scalar_one()

    def csrf(self, token):
        return hmac.new(self.csrf_key, b'csrf\0' + token.encode(), hashlib.sha256).hexdigest()

    def check_csrf(self, row, token, supplied):
        if not supplied or not hmac.compare_digest(digest(supplied), row['csrf_digest']):
            raise RuleError(say('request.verification'), 403)

    def throttle(self, value, limit=10):
        self.budgets.consume([(value, limit, 300)])

    def seal(self, actor, token, identity):
        return self.cipher.encrypt(json.dumps({'actor': str(actor), 'digest': digest(token),
                                              'access': identity.access, 'refresh': identity.refresh}).encode()).decode()

    def unseal(self, row):
        try:
            data = json.loads(self.cipher.decrypt(row['tokens'].encode()))
            if data['actor'] != str(row['actor_id']) or data['digest'] != row['digest']:
                raise ValueError
            return data
        except (InvalidToken, KeyError, ValueError, TypeError):
            raise RuleError(say('signin.session.unavailable'), 401) from None

    EXPIRED = """expires_at <= clock_timestamp()
            OR activity_at <= clock_timestamp()-interval '30 minutes'
            OR (admission_at <= clock_timestamp()-interval '5 minutes'
                AND (tenant_id IS NULL
                     OR (aal='aal1' AND jsonb_array_length(factors)>0)
                     OR ((aal='aal1' OR jsonb_array_length(factors)=0) AND EXISTS (
                         SELECT 1 FROM openturn_auth.memberships m WHERE m.actor_id=s.actor_id
                         AND m.tenant_id=s.tenant_id AND m.workspace_id=s.workspace_id AND m.role='admin'))))
            OR EXISTS (SELECT 1 FROM openturn_auth.actors a WHERE a.actor_id=s.actor_id AND NOT a.enabled)"""

    def cleanup(self, c):
        # Delete only rows we can lock without waiting. Otherwise a sweep can hold one
        # session and wait on another while logout-all holds them in the opposite order.
        c.execute(text(f"""WITH expired AS (
            SELECT digest FROM openturn_auth.sessions s WHERE {self.EXPIRED}
            ORDER BY digest FOR UPDATE OF s SKIP LOCKED LIMIT 100
        ) DELETE FROM openturn_auth.sessions s USING expired WHERE s.digest=expired.digest"""))

    def sweep(self):
        with self.database() as c:
            self.cleanup(c)
            c.execute(text('''DELETE FROM openturn_auth.throttles WHERE bucket IN (
                SELECT bucket FROM openturn_auth.throttles WHERE until_at<=clock_timestamp()
                ORDER BY bucket FOR UPDATE SKIP LOCKED LIMIT 100)'''))
            for table,column in (('guest_links','digest'),('guest_sessions','guest_id')):
                c.execute(text(f"""WITH expired AS (
                    SELECT {column} FROM openturn_auth.{table} WHERE expires_at <= clock_timestamp()
                    ORDER BY {column} FOR UPDATE SKIP LOCKED LIMIT 100
                ) DELETE FROM openturn_auth.{table} WHERE {column} IN (SELECT {column} FROM expired)"""))

    def bootstrap(self, token, client):
        self.throttle('bootstrap:' + client, 100)
        with self.database() as c:
            # Do not delete other actors' rows while holding an actor lock elsewhere.
            self.cleanup(c)
            row = c.execute(text('SELECT * FROM openturn_auth.sessions s WHERE digest=:digest '
                                 f'AND NOT ({self.EXPIRED})'),
                            {'digest': digest(token or '')}).mappings().one_or_none()
            if row is None:
                token = secrets.token_urlsafe(32)
                c.execute(text('''INSERT INTO openturn_auth.sessions(digest,csrf_digest,expires_at)
                    VALUES (:digest,:csrf,clock_timestamp()+interval '5 minutes')'''),
                          {'digest': digest(token), 'csrf': digest(self.csrf(token))})
        return token, self.csrf(token)

    def membership(self, c, actor, scope=None):
        return c.execute(text('''SELECT role FROM openturn_auth.memberships WHERE actor_id=:actor
            AND tenant_id=:tenant_id AND workspace_id=:workspace_id FOR UPDATE'''),
                         {**(scope or self.store.scope), 'actor': actor}).scalar_one_or_none()

    def memberships(self, c, actor):
        c.execute(text("SELECT set_config('openturn.actor_id',:actor,true)"), {'actor': str(actor)})
        return [dict(row) for row in c.execute(text("""SELECT m.tenant_id::text,m.workspace_id::text,
            m.role,t.name FROM openturn_auth.memberships m JOIN openturn.tenants t USING (tenant_id)
            WHERE m.actor_id=:actor ORDER BY t.name,m.tenant_id,m.workspace_id"""),
            {'actor': actor}).mappings()]

    def validate_runtime(self):
        """Fail closed on unsafe normal API credentials; owner tools use a separate boundary."""
        with self.database() as c:
            row = c.execute(text("""SELECT r.rolsuper,r.rolbypassrls,r.rolcreaterole,r.rolcreatedb,
                pg_has_role(current_user,'openturn_api','USAGE') AS api,
                (pg_has_role(current_user,'openturn_maintenance','MEMBER')
                 OR pg_has_role(current_user,'openturn_auth_cleanup','MEMBER')
                 OR EXISTS (SELECT FROM pg_roles i WHERE i.rolname='openturn_identity'
                     AND pg_has_role(current_user,i.oid,'MEMBER'))) AS worker,
                EXISTS (SELECT FROM pg_roles inherited WHERE
                    pg_has_role(current_user,inherited.oid,'MEMBER')
                    AND (inherited.rolsuper OR inherited.rolbypassrls OR inherited.rolcreaterole
                         OR inherited.rolcreatedb)) AS privileged,
                EXISTS (SELECT 1 FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname IN ('openturn','openturn_auth')
                    AND pg_has_role(current_user,t.relowner,'MEMBER')) AS owns
                FROM pg_roles r WHERE r.rolname=current_user""")).mappings().one()
            if not row['api'] or any(row[k] for k in
                    ('rolsuper','rolbypassrls','rolcreaterole','rolcreatedb','worker','owns','privileged')):
                raise ValueError('Secure runtime requires an unprivileged openturn_api role.')
            validate_scope_security(c, 'Secure runtime')
            if c.execute(text("""SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                WHERE n.nspname='openturn_auth' AND t.relname IN
                ('actors','memberships','sessions','throttles','publications','guest_sessions','guest_grants',
                 'guest_links','guest_receipts','guest_creations','agent_keys','agent_changes',
                 'agent_apps','agent_codes','agent_tokens') AND t.relrowsecurity AND t.relforcerowsecurity""")).scalar_one() != 15:
                raise ValueError('Secure runtime requires enforced authentication row security.')
        if hasattr(self.provider, 'validate_runtime'):
            self.provider.validate_runtime()

    def actor(self, c, actor):
        row = c.execute(text('SELECT * FROM openturn_auth.actors WHERE actor_id=:actor FOR UPDATE'),
                        {'actor': actor}).mappings().one_or_none()
        if row is None or not row['enabled']:
            raise RuleError(say('signin.required'), 401)
        return row

    def login(self, token, csrf, email, password, client):
        self.throttle('login-ip:' + client, 60)
        self.throttle('login-account:' + email.strip().lower())
        # Authenticate to the provider without holding any application/workspace locks.
        with self.database() as c:
            row = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE digest=:digest'),
                            {'digest': digest(token or '')}).mappings().one_or_none()
            if not row or row['actor_id'] or row['expires_at'] <= self.now(c):
                raise RuleError(say('signin.reload'), 401)
            self.check_csrf(row, token, csrf)
        identity = self.provider.login(email, password)
        new_token = secrets.token_urlsafe(32)
        with self.database() as c:
            actor = c.execute(text('SELECT actor_id FROM openturn_auth.actors WHERE issuer=:issuer AND subject=:subject'),
                              {'issuer': self.config.issuer, 'subject': identity.subject}).scalar_one_or_none()
            if actor is None:
                raise RuleError(say('signin.workspace.none'), 403)
            self.throttle('session-actor:' + str(actor), 30)
            self.actor(c, actor)
            if hasattr(self.provider, 'confirm'):
                self.provider.confirm(identity)
            memberships = self.memberships(c, actor)
            if not memberships:
                raise RuleError(say('signin.workspace.none'), 403)
            scope = memberships[0] if len(memberships) == 1 else None
            if scope:
                self.membership(c, actor, scope)
            # Consume the pre-session once, even across concurrent login workers.
            row = c.execute(text('DELETE FROM openturn_auth.sessions WHERE digest=:digest AND actor_id IS NULL '
                                 'AND expires_at > clock_timestamp() RETURNING digest'),
                            {'digest': digest(token)}).one_or_none()
            if row is None:
                raise RuleError(say('signin.reload'), 401)
            now = self.now(c)
            c.execute(text('''INSERT INTO openturn_auth.sessions
                (digest,actor_id,csrf_digest,expires_at,tokens,provider_session,provider_until,aal,factors,tenant_id,workspace_id)
                VALUES (:digest,:actor,:csrf,:expires,:tokens,:session,:until,:aal,CAST(:factors AS jsonb),
                        :tenant_id,:workspace_id)'''),
                      {'digest': digest(new_token), 'actor': actor, 'csrf': digest(self.csrf(new_token)),
                       'expires': now + ABSOLUTE,
                       'tenant_id': scope['tenant_id'] if scope else None,
                       'workspace_id': scope['workspace_id'] if scope else None,
                       **self.identity_values(actor, new_token, identity, now)})
        return new_token

    def identity_values(self, actor, token, identity, now):
        from datetime import UTC, datetime
        return {'tokens': self.seal(actor, token, identity), 'session': identity.session,
                'until': min(now + REVALIDATE, datetime.fromtimestamp(identity.expires, UTC)),
                'aal': identity.aal, 'factors': json.dumps(identity.factors)}

    def session(self, c, token, csrf=None, *, write=False, limited=False):
        if not token or len(token) > 100:
            raise RuleError(say('signin.required'), 401)
        hint = c.execute(text('SELECT actor_id FROM openturn_auth.sessions WHERE digest=:digest'),
                         {'digest': digest(token)}).scalar_one_or_none()
        if hint is None:
            raise RuleError(say('signin.required'), 401)
        actor = self.actor(c, hint)  # Shared lock order: actor -> session -> membership -> workspace.
        row = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE digest=:digest FOR UPDATE'),
                        {'digest': digest(token)}).mappings().one_or_none()
        now = self.now(c)
        if row is None or row['expires_at'] <= now or row['activity_at'] + IDLE <= now:
            raise RuleError(say('signin.session.expired'), 401)
        if write:
            self.check_csrf(row, token, csrf)
        scope = ({'tenant_id': str(row['tenant_id']), 'workspace_id': str(row['workspace_id'])}
                 if row['tenant_id'] else None)
        role = self.membership(c, hint, scope) if scope else None
        if scope and role is None:
            raise RuleError(say('signin.workspace.permission'), 403)
        selecting = scope is None
        if selecting and row['admission_at'] + PENDING <= self.now(c):
            raise RuleError(say('signin.workspace.timeout'), 401)
        now = self.now(c)
        self.check_deadlines(row, now)
        if row['provider_until'] <= now:
            data = self.unseal(row)
            identity = self.provider.renew(data['refresh'])
            if identity.subject != str(actor['subject']) or identity.session != str(row['provider_session']):
                raise RuleError(say('signin.session.changed'), 401)
            c.execute(text('''UPDATE openturn_auth.sessions SET tokens=:tokens,provider_until=:until,
                aal=:aal,factors=CAST(:factors AS jsonb) WHERE digest=:digest'''),
                      {'digest': row['digest'], **self.identity_values(hint, token, identity, self.now(c))})
            row = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE digest=:digest'),
                            {'digest': row['digest']}).mappings().one()
        needs_mfa = ((role == 'admin' and (row['aal'] != 'aal2' or not row['factors']))
                     or (bool(row['factors']) and row['aal'] != 'aal2'))
        self.check_deadlines(row, self.now(c), needs_mfa or selecting)
        if not limited:
            if selecting:
                raise RuleError(say('signin.workspace.select'), 403)
            if needs_mfa:
                raise RuleError(say('signin.authenticator.required'), 403)
        return row, role, needs_mfa

    @staticmethod
    def check_deadlines(row, now, pending=False):
        if row['expires_at'] <= now or row['activity_at'] + IDLE <= now:
            raise RuleError(say('signin.session.expired'), 401)
        if pending and row['admission_at'] + PENDING <= now:
            raise RuleError(say('signin.mfa.timeout'), 401)

    def info(self, token):
        with self.database() as c:
            row, role, pending = self.session(c, token, limited=True)
            now = self.now(c)
            scope = ({'tenant_id': str(row['tenant_id']), 'workspace_id': str(row['workspace_id'])}
                     if row['tenant_id'] else None)
            return {'mode': 'secure', 'actor': str(row['actor_id']), 'role': role, 'mfaRequired': pending,
                    'scope': scope, 'workspaceRequired': scope is None,
                    'workspaces': (workspaces := self.memberships(c, row['actor_id'])),
                    'brand': brand.of_session(c, scope) if workspaces else None,
                    'team': role == 'admin' and self.config.provider == 'local',
                    'agents': role == 'admin',
                    'factors': row['factors'], 'csrf': self.csrf(token),
                    'serverNow': int(now.timestamp()*1000),
                    'mfaExpiresAt': int((row['admission_at']+PENDING).timestamp()*1000) if pending or row['tenant_id'] is None else None,
                    'expiresAt': int(row['expires_at'].timestamp()*1000),
                    'idleAt': int((row['activity_at']+IDLE).timestamp()*1000)}

    def select_workspace(self, token, csrf, scope):
        scope = {k: str(UUID(str(scope[k]))) for k in ('tenant_id', 'workspace_id')}
        with self.database() as c:
            row, _, pending = self.session(c, token, csrf, write=True, limited=True)
            if self.membership(c, row['actor_id'], scope) is None:
                raise RuleError(say('signin.workspace.permission'), 403)
            self.check_deadlines(row, self.now(c), pending or row['tenant_id'] is None)
            new_token = secrets.token_urlsafe(32)
            data = self.unseal(row)
            data['digest'] = digest(new_token)
            tokens = self.cipher.encrypt(json.dumps(data).encode()).decode()
            c.execute(text("""UPDATE openturn_auth.sessions SET digest=:new,csrf_digest=:csrf,tokens=:tokens,
                tenant_id=:tenant_id,workspace_id=:workspace_id,
                admission_at=CASE WHEN :admitted THEN clock_timestamp() ELSE admission_at END
                WHERE digest=:old"""), {**scope, 'new': digest(new_token), 'old': row['digest'],
                    'csrf': digest(self.csrf(new_token)), 'tokens': tokens,
                    'admitted': not pending and row['tenant_id'] is not None})
        return new_token

    def perform(self, token, csrf, operation, *, command=None, activity=False, session_meta=None, budget_action=None):
        with self.database() as c:
            row, role, _ = self.session(c, token, csrf, write=command is not None or activity)
            if command is not None and command not in DESK and not (role == 'admin' and command in ADMIN):
                raise RuleError(say('request.not_permitted'), 403)
            if command is not None or activity:
                c.execute(text('UPDATE openturn_auth.sessions SET activity_at=clock_timestamp() WHERE digest=:digest'),
                          {'digest': row['digest']})
            def validate_admission(connection):
                current = connection.execute(text('SELECT expires_at,activity_at,provider_until '
                    'FROM openturn_auth.sessions WHERE digest=:digest'), {'digest': row['digest']}).mappings().one()
                now = self.now(connection)
                if current['expires_at'] <= now or current['activity_at'] + IDLE <= now:
                    raise RuleError(say('signin.session.expired'), 401)
                if current['provider_until'] <= now:
                    # Never call an external provider while holding a workspace lock.
                    raise RuleError(say('signin.session.verification_due'), 503)

            scope = {'tenant_id': str(row['tenant_id']), 'workspace_id': str(row['workspace_id'])}
            if budget_action:
                self.budgets.scoped(budget_action, scope, str(row['actor_id']))
                if budget_action == 'slots':
                    self.budgets.scoped('read', scope, str(row['actor_id']))
            with self.store.authorized(c, str(row['actor_id']), validate_admission, scope=scope):
                budget_token = self.store._budget.set(self.budgets)
                try:
                    result = operation()
                finally:
                    self.store._budget.reset(budget_token)
            if session_meta is not None:
                current = c.execute(text('SELECT expires_at,activity_at FROM openturn_auth.sessions '
                                         'WHERE digest=:digest'), {'digest': row['digest']}).mappings().one()
                remaining = min(current['expires_at'], current['activity_at']+IDLE)-self.now(c)
                session_meta['remainingMs'] = max(0, int(remaining.total_seconds()*1000))
                session_meta['role'] = role
                session_meta['scope'] = scope
            return result

    def enroll(self, token, csrf):
        with self.database() as c:
            row, _, pending = self.session(c, token, csrf, write=True, limited=True)
            self.throttle('mfa-actor:' + str(row['actor_id']))
            if row['factors']:
                raise RuleError(say('signin.authenticator.enrolled'), 409)
            result = self.provider.enroll(self.unseal(row)['access'])
            self.check_deadlines(row, self.now(c), pending or row['tenant_id'] is None)
            return result

    def verify(self, token, csrf, factor, code):
        with self.database() as c:
            row, _, pending = self.session(c, token, csrf, write=True, limited=True)
            self.throttle('mfa-actor:' + str(row['actor_id']))
            data = self.unseal(row)
            try:
                identity = self.provider.verify(data['access'], factor, code, data['refresh'])
            except RuleError as error:
                if error.status == 401:
                    raise RuleError(say('signin.authenticator.rejected'), 400) from None
                raise
            actor = self.actor(c, row['actor_id'])
            self.check_deadlines(row, self.now(c), pending or row['tenant_id'] is None)
            if (identity.aal != 'aal2' or identity.subject != str(actor['subject'])
                    or identity.session != str(row['provider_session'])):
                raise RuleError(say('signin.authenticator.failed'), 401)
            new_token = secrets.token_urlsafe(32)
            c.execute(text('''UPDATE openturn_auth.sessions SET digest=:new_digest,csrf_digest=:csrf,
                tokens=:tokens,provider_until=:until,aal=:aal,factors=CAST(:factors AS jsonb)
                WHERE digest=:digest'''), {'digest': row['digest'], 'new_digest': digest(new_token),
                'csrf': digest(self.csrf(new_token)),
                **self.identity_values(row['actor_id'], new_token, identity, self.now(c))})
        return new_token

    def logout(self, token, csrf, everywhere=False):
        access = None
        with self.database() as c:
            hint = c.execute(text('SELECT actor_id FROM openturn_auth.sessions WHERE digest=:digest'),
                             {'digest': digest(token or '')}).scalar_one_or_none()
            if hint:
                # Logout remains possible after idle/MFA expiry or account disabling.
                c.execute(text('SELECT actor_id FROM openturn_auth.actors WHERE actor_id=:actor FOR UPDATE'),
                          {'actor': hint})
            row = c.execute(text('SELECT * FROM openturn_auth.sessions WHERE digest=:digest FOR UPDATE'),
                            {'digest': digest(token or '')}).mappings().one_or_none()
            if row:
                self.check_csrf(row, token, csrf)
                if row['tokens']:
                    try:
                        access = self.unseal(row)['access']
                    except RuleError:
                        pass
                c.execute(text('DELETE FROM openturn_auth.sessions WHERE ' +
                               ('actor_id=:actor' if everywhere and hint else 'digest=:digest')),
                          {'actor': hint, 'digest': row['digest']})
        if access:
            try:
                self.provider.logout(access, everywhere)
            except RuleError:
                return {'ok': True, 'providerSignOutPending': True}
        return {'ok': True}

    def provision(self, subject, role, *, enabled=None):
        """Operator-only boundary. No API or startup caller. Never creates provider accounts."""
        with self.database() as c:
            return provision(c, self.config.issuer, subject, role, self.store.scope, enabled=enabled)

    def revoke_all(self):
        """Explicit operator action for emergency revocation and primary-key rotation."""
        with self.database() as c:
            c.execute(text('SELECT actor_id FROM openturn_auth.actors ORDER BY actor_id FOR UPDATE')).all()
            result = c.execute(text('DELETE FROM openturn_auth.sessions'))
            return result.rowcount
