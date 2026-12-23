"""Explicit offline operator initialization/reset; never invoked by server startup."""
import argparse
import json
import os
from pathlib import Path

from .configuration import Resource, Service, WorkspaceConfig  # noqa: F401  (re-exported)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['initialize', 'reset'])
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--configuration', type=Path)
    parser.add_argument('--confirm-target', required=True, help='Exact configured host/database')
    args = parser.parse_args()
    from .postgres import PostgresStore
    from .runtime import engine_factory, profile
    if profile() == 'local' or args.confirm_target != os.environ.get('OPENTURN_DB_HOST', '')+'/'+os.environ.get('OPENTURN_DB_NAME', ''):
        parser.error('An explicit hosted or self-hosted profile and matching target confirmation are required.')
    if args.action == 'initialize' and not args.configuration or args.action == 'reset' and args.configuration:
        parser.error('Only initialize requires --configuration.')
    store = None
    try:
        configuration = (WorkspaceConfig.model_validate_json(args.configuration.read_text()).model_dump()
                         if args.configuration else None)
        store = PostgresStore(os.environ['OPENTURN_OPERATOR_POSTGRES_URL'], args.tenant, args.workspace,
                              engine_factory=engine_factory())
        if configuration is not None:
            store.initialize(configuration)
        else:
            with store.engine.connect() as c:
                from sqlalchemy import text
                policy = c.execute(text('SELECT clock_policy FROM openturn.workspaces WHERE tenant_id=:tenant_id '
                    'AND workspace_id=:workspace_id'), store.scope).scalar_one()
            if policy != 'real':
                raise ValueError('This operator reset requires a real-clock workspace.')
            store.reset(seed=False)
        print(json.dumps({'ok': True, 'action': args.action}))
        return 0
    except Exception:
        print(json.dumps({'ok': False, 'error': 'Operator action failed; verify target, grants and configuration.'}))
        return 1
    finally:
        if store:
            store.close()


if __name__ == '__main__':
    raise SystemExit(main())
