"""Operator commands for built-in staff accounts (OPENTURN_AUTH_PROVIDER=local).

    python -m backend.accounts add EMAIL --role staff|admin    # prints a one-time set-password link
    python -m backend.accounts role EMAIL --role staff|admin
    python -m backend.accounts reset-password EMAIL            # ends sessions, prints a new link
    python -m backend.accounts reset-two-step EMAIL            # ends sessions, removes the authenticator
    python -m backend.accounts disable|enable EMAIL
    python -m backend.accounts list
    python -m backend.accounts sign-out-all

Run with the database owner's URL in OPENTURN_POSTGRES_URL, never the web app's. No command accepts or
prints a password. Anyone holding a printed link can set that account's password until it is used or expires.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .agents import cancel_all
from .auth import checked_url, provision
from .domain import Exists, uid
from .local_identity import LOCAL_ISSUER, digest, normal_email
from .postgres import PostgresStore
from .text import say

LINK_LIFE = timedelta(hours=24)
EMAIL = re.compile(r'[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+')


def new_token():
    return secrets.token_urlsafe(32)


def _link(c, account):
    token = new_token()
    expires = c.execute(text('''INSERT INTO openturn_identity.links(account_id,digest,expires_at)
        VALUES (:id,:digest,clock_timestamp()+:life) ON CONFLICT (account_id)
        DO UPDATE SET digest=EXCLUDED.digest,expires_at=EXCLUDED.expires_at RETURNING expires_at'''),
                        {'id': account, 'digest': digest(token), 'life': LINK_LIFE}).scalar_one()
    return {'token': token, 'expiresAt': expires.isoformat(timespec='seconds')}


def _locked(c, email):
    """Find an account, then lock the actor and the account in the same order as the running app."""
    account = c.execute(text('SELECT account_id FROM openturn_identity.accounts WHERE email=:email'),
                        {'email': normal_email(email)}).scalar_one_or_none()
    if account is None:
        raise ValueError('No account uses that email address.')
    actor = c.execute(text('SELECT actor_id FROM openturn_auth.actors WHERE issuer=:issuer AND subject=:id FOR UPDATE'),
                      {'issuer': LOCAL_ISSUER, 'id': account}).scalar_one_or_none()
    enabled = c.execute(text('SELECT enabled FROM openturn_identity.accounts WHERE account_id=:id FOR UPDATE'),
                        {'id': account}).scalar_one()
    return account, actor, enabled


def _sign_out(c, account, actor):
    c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id=:actor'), {'actor': actor})
    c.execute(text('DELETE FROM openturn_identity.sessions WHERE account_id=:id'), {'id': account})


class Refused(ValueError):
    """A refusal worded from the catalogue, fit to show on a page."""


class Taken(Refused, Exists):
    pass


def valid_email(email):
    email = normal_email(email)
    if not EMAIL.fullmatch(email) or len(email) > 254:
        raise Refused(say('request.email.invalid'))
    return email


def create(c, scope, email, role):
    """Add an account inside the caller's transaction and return its one-time link."""
    email = valid_email(email)
    if c.execute(text('SELECT 1 FROM openturn.workspaces WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id'),
                 scope).first() is None:
        raise ValueError('The configured business does not exist. Create it first.')
    account = uid()
    if not c.execute(text('INSERT INTO openturn_identity.accounts(account_id,email) VALUES (:id,:email) '
                          'ON CONFLICT (email) DO NOTHING'), {'id': account, 'email': email}).rowcount:
        raise Taken(say('team.exists'))
    provision(c, LOCAL_ISSUER, account, role, scope)
    return _link(c, account)


def add(store, email, role):
    with store.engine.begin() as c:
        return create(c, store.scope, email, role)


def set_role(store, email, role):
    with store.engine.begin() as c:
        account, actor, _ = _locked(c, email)
        provision(c, LOCAL_ISSUER, str(account), role, store.scope)
        _sign_out(c, account, actor)


def set_enabled(store, email, enabled):
    with store.engine.begin() as c:
        account, actor, _ = _locked(c, email)
        c.execute(text('UPDATE openturn_identity.accounts SET enabled=:enabled WHERE account_id=:id'),
                  {'id': account, 'enabled': enabled})
        c.execute(text('UPDATE openturn_auth.actors SET enabled=:enabled WHERE actor_id=:actor'),
                  {'actor': actor, 'enabled': enabled})
        if not enabled:
            c.execute(text('DELETE FROM openturn_identity.links WHERE account_id=:id'), {'id': account})
        _sign_out(c, account, actor)


def reset_password(store, email):
    """The old password stops working now, not when the link is used."""
    with store.engine.begin() as c:
        account, actor, enabled = _locked(c, email)
        if not enabled:
            raise ValueError('Enable this account before resetting its password.')
        c.execute(text('UPDATE openturn_identity.accounts SET password=NULL WHERE account_id=:id'), {'id': account})
        _sign_out(c, account, actor)
        return _link(c, account)


def reset_two_step(store, email):
    with store.engine.begin() as c:
        account, actor, _ = _locked(c, email)
        c.execute(text('DELETE FROM openturn_identity.factors WHERE account_id=:id'), {'id': account})
        _sign_out(c, account, actor)


def sign_out_all(store):
    """Ends every sign-in and cancels every agent's key: after a restored backup neither may come back."""
    with store.engine.begin() as c:
        c.execute(text('SELECT actor_id FROM openturn_auth.actors ORDER BY actor_id FOR UPDATE')).all()
        count = c.execute(text('DELETE FROM openturn_auth.sessions WHERE actor_id IS NOT NULL')).rowcount
        c.execute(text('DELETE FROM openturn_identity.sessions'))
        cancel_all(c)
        return count


def members(store):
    with store.engine.begin() as c:
        return [dict(row) for row in c.execute(text('''SELECT i.email,m.role,i.enabled,
            i.password IS NOT NULL AS "passwordSet",
            EXISTS (SELECT FROM openturn_identity.factors f WHERE f.account_id=i.account_id AND f.verified) AS "twoStep"
            FROM openturn_identity.accounts i
            JOIN openturn_auth.actors a ON a.issuer=:issuer AND a.subject=i.account_id
            JOIN openturn_auth.memberships m ON m.actor_id=a.actor_id
            WHERE m.tenant_id=:tenant_id AND m.workspace_id=:workspace_id ORDER BY i.email'''),
            {**store.scope, 'issuer': LOCAL_ISSUER}).mappings()]


def readable(result):
    """The same result as the JSON, for a person reading a terminal."""
    if 'accounts' in result:
        return '\n'.join(f"{a['email']}  {a['role']}  " + ', '.join(
            ['active' if a['enabled'] else 'disabled'] + (['no password yet'] if not a['passwordSet'] else [])
            + (['authenticator on'] if a['twoStep'] else [])) for a in result['accounts']) or 'No accounts yet.'
    if 'sessionsEnded' in result:
        return f"Signed out {result['sessionsEnded']} session(s)."
    if 'link' in result:
        return (f"Send this link to {result['email']} privately. It sets their password, works once, and ends "
                f"{result['expiresAt']}:\n\n{result['link']}")
    return f"Done: {result['email']}" + (f" is now {result['role']}." if 'role' in result else '.')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Operator commands for built-in staff accounts.')
    parser.add_argument('--text', action='store_true', help='Print plain sentences instead of JSON')
    parser.add_argument('action', choices=['add', 'role', 'reset-password', 'reset-two-step', 'disable', 'enable',
                                           'list', 'sign-out-all'])
    parser.add_argument('email', nargs='?')
    parser.add_argument('--role', choices=['staff', 'admin'])
    args = parser.parse_args(argv)
    if (args.action in {'list', 'sign-out-all'}) == bool(args.email):
        parser.error('Give an email address for every command except list and sign-out-all.')
    if (args.action in {'add', 'role'}) != bool(args.role):
        parser.error('Give --role staff or --role admin with add and role only.')
    store = None
    try:
        origin = checked_url('origin', os.environ.get('OPENTURN_AUTH_ORIGIN', ''))
        store = PostgresStore.from_environment()
        result = {'email': normal_email(args.email)} if args.email else {}
        link = None
        if args.action == 'add':
            link = add(store, args.email, args.role)
        elif args.action == 'reset-password':
            link = reset_password(store, args.email)
        elif args.action == 'role':
            set_role(store, args.email, args.role)
        elif args.action == 'reset-two-step':
            reset_two_step(store, args.email)
        elif args.action == 'list':
            result['accounts'] = members(store)
        elif args.action == 'sign-out-all':
            result['sessionsEnded'] = sign_out_all(store)
        else:
            set_enabled(store, args.email, args.action == 'enable')
        if args.role:
            result['role'] = args.role
        if link:
            # After '#', so the secret never reaches a server or proxy log.
            result |= {'link': f"{origin}/#password={link['token']}", 'expiresAt': link['expiresAt']}
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except IntegrityError:
        print('The account changed at the same time. Try again.', file=sys.stderr)
        return 1
    except Exception:
        print('Account command failed; check the owner database URL, business and schema revision.', file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()
    print(readable(result) if args.text else json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
