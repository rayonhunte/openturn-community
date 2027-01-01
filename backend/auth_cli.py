"""Explicit local operator membership/revocation. Never creates a provider account or sends mail."""
import argparse
import json
import os

from .agents import cancel_all
from .auth import Auth, AuthConfig
from .postgres import PostgresStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('subject', nargs='?', help='Verified provider user UUID, never an email or browser claim')
    parser.add_argument('--role', choices=['staff', 'admin'])
    status = parser.add_mutually_exclusive_group()
    status.add_argument('--disable', action='store_true', help='Explicitly disable the global identity')
    status.add_argument('--enable', action='store_true', help='Explicitly re-enable the global identity')
    parser.add_argument('--revoke-all', action='store_true', help='Explicit emergency/key-rotation session revocation')
    args = parser.parse_args()
    if args.revoke_all and (args.subject or args.role or args.disable or args.enable):
        parser.error('--revoke-all cannot be combined with account changes')
    if not args.revoke_all and (not args.subject or not args.role):
        parser.error('Account changes require a verified subject and --role')
    if os.environ.get('OPENTURN_AUTH_PROVIDER') == 'local':
        parser.error('Built-in accounts are managed with: python -m backend.accounts')
    config = AuthConfig.from_environment()
    store = PostgresStore.from_environment()
    try:
        auth = Auth(store, config)
        if args.revoke_all:
            revoked = auth.revoke_all()
            with store.engine.begin() as c:
                print(json.dumps({'sessionsRevoked': revoked, 'agentKeysCancelled': cancel_all(c)}))
        else:
            enabled = False if args.disable else True if args.enable else None
            actor = auth.provision(args.subject, args.role, enabled=enabled)
            print(json.dumps({'actor': actor, 'role': args.role, 'globalEnabledChangedTo': enabled, 'sessionsRevoked': True}))
    finally:
        store.close()


if __name__ == '__main__':
    main()
