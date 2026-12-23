"""PR #21 regressions: real restricted-role configuration and maintenance failures."""
import secrets

import pytest
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend.app import create_app
from backend.domain import RuleError, uid
from backend.maintenance import Maintenance
from backend.pg_config import local_url


@pytest.mark.parametrize('authority', ['truncate', 'schema-create'])
@pytest.mark.parametrize('via_group', [False, True])
def test_api_startup_rejects_unsafe_authority_even_through_set_role(tenants, restricted, authority, via_group):
    owner, _, _, _, _, _ = tenants
    store, auth, _ = restricted
    role = store.engine.url.username
    group = 'openturn_review_' + uid().replace('-', '')
    target = group if via_group else role
    privilege = 'TRUNCATE ON openturn.events' if authority == 'truncate' else 'CREATE ON SCHEMA openturn'
    with owner.engine.begin() as c:
        if via_group:
            c.exec_driver_sql(f'CREATE ROLE {group} NOLOGIN')
            c.exec_driver_sql(f'GRANT {group} TO {role} WITH INHERIT FALSE')
        c.exec_driver_sql(f'GRANT {privilege} TO {target}')
    try:
        with pytest.raises(ValueError, match='runtime'):
            create_app(store, auth=auth)
    finally:
        with owner.engine.begin() as c:
            c.exec_driver_sql(f'REVOKE {privilege} FROM {target}')
            if via_group:
                c.exec_driver_sql(f'DROP ROLE {group}')


@pytest.fixture
def worker_role(tenants, postgres_url):
    owner = tenants[0]
    role, password = 'openturn_review_worker_' + uid().replace('-', ''), secrets.token_hex(24)
    with owner.engine.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        c.exec_driver_sql(f'GRANT openturn_maintenance TO {role}')
    url = local_url(postgres_url).set(username=role, password=password).render_as_string(hide_password=False)
    yield role, url
    with owner.engine.begin() as c:
        c.exec_driver_sql(f'DROP ROLE {role}')


@pytest.mark.parametrize('unsafe', ['truncate', 'schema-create', 'set-role-truncate', 'set-role-create', 'missing-rls'])
def test_maintenance_startup_rejects_unsafe_grants_and_disabled_rls(tenants, worker_role, unsafe):
    owner = tenants[0]
    role, url = worker_role
    group = 'openturn_review_' + uid().replace('-', '')
    via_group = unsafe.startswith('set-role')
    target = group if via_group else role
    privilege = 'TRUNCATE ON openturn.events' if 'truncate' in unsafe else 'CREATE ON SCHEMA openturn'
    with owner.engine.begin() as c:
        if via_group:
            c.exec_driver_sql(f'CREATE ROLE {group} NOLOGIN')
            c.exec_driver_sql(f'GRANT {group} TO {role} WITH INHERIT FALSE')
        if unsafe == 'missing-rls':
            c.exec_driver_sql('ALTER TABLE openturn.tickets NO FORCE ROW LEVEL SECURITY')
        else:
            c.exec_driver_sql(f'GRANT {privilege} TO {target}')
    try:
        with pytest.raises(ValueError, match='[Mm]aintenance'):
            worker = Maintenance(url)
            worker.close()
    finally:
        with owner.engine.begin() as c:
            if unsafe == 'missing-rls':
                c.exec_driver_sql('ALTER TABLE openturn.tickets FORCE ROW LEVEL SECURITY')
            else:
                c.exec_driver_sql(f'REVOKE {privilege} FROM {target}')
            if via_group:
                c.exec_driver_sql(f'DROP ROLE {group}')


@pytest.mark.parametrize('sqlstate,status', [
    ('22012', 500), ('23514', 409), ('40001', 503), ('08006', 503),
    ('40P01', 503), ('55P03', 503), ('57014', 503),
])
def test_maintenance_distinguishes_permanent_conflicts_and_retryable_failures(worker_role, sqlstate, status):
    worker = Maintenance(worker_role[1])

    class DatabaseFailure(Exception):
        pass

    original = DatabaseFailure('fictional private driver detail')
    original.sqlstate = sqlstate

    def fail(*_):
        error = IntegrityError if sqlstate.startswith('23') else DBAPIError
        raise error('private test SQL', {}, original)

    event.listen(worker.engine, 'before_cursor_execute', fail)
    try:
        with pytest.raises(RuleError) as error:
            worker.sweep()
        assert error.value.status == status
        assert 'private' not in str(error.value)
    finally:
        event.remove(worker.engine, 'before_cursor_execute', fail)
        worker.close()
