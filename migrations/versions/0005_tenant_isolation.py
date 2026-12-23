"""Tenant-bound sessions, business RLS and explicit API/maintenance privilege groups."""
from alembic import op

revision = "0005"
down_revision = "0004"

BUSINESS = ('tenants', 'workspaces', 'services', 'resources', 'tickets', 'reservations',
            'active_sessions', 'events', 'command_receipts')
AUTH = ('actors', 'memberships', 'sessions', 'throttles')

# These NOLOGIN groups confer only the grants below. A separate explicit local operator
# creates LOGIN users. Never reuse a preexisting privileged group under the same name.
SQL = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_api') THEN
    CREATE ROLE openturn_api NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_maintenance') THEN
    CREATE ROLE openturn_maintenance NOLOGIN;
  END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname IN ('openturn_api','openturn_maintenance')
      AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin))
     OR EXISTS (SELECT FROM pg_auth_members WHERE member IN
       (SELECT oid FROM pg_roles WHERE rolname IN ('openturn_api','openturn_maintenance'))) THEN
    RAISE EXCEPTION 'Unsafe preexisting OpenTurn privilege group';
  END IF;
END $$;
ALTER TABLE openturn_auth.sessions
  ADD COLUMN tenant_id uuid,
  ADD COLUMN workspace_id uuid,
  ADD COLUMN admission_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  ADD CONSTRAINT session_scope_pair CHECK ((tenant_id IS NULL)=(workspace_id IS NULL)),
  ADD CONSTRAINT session_scope_actor CHECK (tenant_id IS NULL OR actor_id IS NOT NULL),
  ADD CONSTRAINT session_scope_workspace FOREIGN KEY (tenant_id,workspace_id)
    REFERENCES openturn.workspaces;
UPDATE openturn_auth.sessions SET admission_at=created_at;
CREATE INDEX sessions_scope ON openturn_auth.sessions(actor_id,tenant_id,workspace_id);

REVOKE ALL ON SCHEMA openturn,openturn_auth FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA openturn,openturn_auth FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn,openturn_auth FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA openturn,openturn_auth REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
GRANT USAGE ON SCHEMA openturn,openturn_auth TO openturn_api;
GRANT SELECT ON openturn.alembic_version TO openturn_api,openturn_maintenance;
GRANT SELECT ON openturn.tenants TO openturn_api;
GRANT SELECT,UPDATE ON openturn.workspaces TO openturn_api;
GRANT SELECT,INSERT,UPDATE,DELETE ON openturn.services,openturn.resources,openturn.tickets,
  openturn.reservations,openturn.active_sessions,openturn.events,openturn.command_receipts TO openturn_api;
GRANT SELECT ON openturn_auth.actors,openturn_auth.memberships TO openturn_api;
-- Membership admission takes row locks, which require UPDATE privilege. Column-only
-- self-assignment is rejected by the UPDATE policy write check on both tables.
GRANT UPDATE(actor_id) ON openturn_auth.actors,openturn_auth.memberships TO openturn_api;
GRANT SELECT,INSERT,UPDATE,DELETE ON openturn_auth.sessions,openturn_auth.throttles TO openturn_api;
GRANT USAGE ON SCHEMA openturn TO openturn_maintenance;
GRANT SELECT ON openturn.workspaces TO openturn_maintenance;
GRANT UPDATE(expired,version) ON openturn.workspaces TO openturn_maintenance;
GRANT SELECT,DELETE ON openturn.tickets,openturn.events,openturn.command_receipts,
  openturn.reservations,openturn.active_sessions TO openturn_maintenance;
GRANT SELECT ON openturn.services,openturn.resources TO openturn_maintenance;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA openturn FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA openturn TO openturn_api,openturn_maintenance;
"""
# Text comparisons avoid casting attacker-controlled or absent settings to UUIDs.
SCOPE = """tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text = nullif(current_setting('openturn.workspace_id',true),'')"""
MEMBER = """EXISTS (SELECT 1 FROM openturn_auth.memberships m
 JOIN openturn_auth.actors a ON a.actor_id=m.actor_id
 WHERE a.enabled AND a.actor_id::text=nullif(current_setting('openturn.actor_id',true),'')
 AND m.tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
 AND m.workspace_id::text=nullif(current_setting('openturn.workspace_id',true),''))"""


def upgrade():
    op.execute(SQL)
    for table in AUTH:
        op.execute(f"ALTER TABLE openturn_auth.{table} FORCE ROW LEVEL SECURITY")
        if table in ('actors', 'memberships'):
            op.execute(f"CREATE POLICY api_read ON openturn_auth.{table} FOR SELECT TO openturn_api USING (true)")
            op.execute(f"CREATE POLICY api_lock ON openturn_auth.{table} FOR UPDATE TO openturn_api "
                       "USING (true) WITH CHECK (false)")
        else:
            op.execute(f"CREATE POLICY api_auth ON openturn_auth.{table} TO openturn_api "
                       "USING (true) WITH CHECK (true)")
    for table in BUSINESS:
        scope = ("tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')"
                 if table == 'tenants' else SCOPE)
        op.execute(f"ALTER TABLE openturn.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE openturn.{table} FORCE ROW LEVEL SECURITY")
        predicate = (f"({scope}) AND ({MEMBER})" if table != 'tenants' else
                     "EXISTS (SELECT 1 FROM openturn_auth.memberships m "
                     "JOIN openturn_auth.actors a ON a.actor_id=m.actor_id WHERE a.enabled "
                     "AND a.actor_id::text=nullif(current_setting('openturn.actor_id',true),'') "
                     "AND m.tenant_id=tenants.tenant_id)")
        op.execute(f"CREATE POLICY api_scope ON openturn.{table} TO openturn_api "
                   f"USING ({predicate}) WITH CHECK ({predicate})")
        if table != 'tenants':
            # Enumeration is intentional and limited to workspace metadata. Child
            # cleanup is always scoped; this role cannot access auth secrets.
            if table == 'workspaces':
                op.execute("CREATE POLICY maintenance_list ON openturn.workspaces FOR SELECT "
                           "TO openturn_maintenance USING (true)")
                op.execute(f"CREATE POLICY maintenance_scope ON openturn.workspaces FOR UPDATE "
                           f"TO openturn_maintenance USING ({SCOPE}) WITH CHECK ({SCOPE})")
            else:
                op.execute(f"CREATE POLICY maintenance_scope ON openturn.{table} TO openturn_maintenance "
                           f"USING ({SCOPE}) WITH CHECK ({SCOPE})")
    # Never expose BFF schemas through default Supabase role grants, if those roles exist.
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON SCHEMA openturn,openturn_auth FROM %I',r);
          EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA openturn,openturn_auth FROM %I',r);
          EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn,openturn_auth FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    for table in BUSINESS:
        op.execute(f"DROP POLICY api_scope ON openturn.{table}")
        if table != 'tenants':
            op.execute(f"DROP POLICY maintenance_scope ON openturn.{table}")
        if table == 'workspaces':
            op.execute("DROP POLICY maintenance_list ON openturn.workspaces")
        op.execute(f"ALTER TABLE openturn.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE openturn.{table} DISABLE ROW LEVEL SECURITY")
    for table in AUTH:
        policy = 'api_read' if table in ('actors', 'memberships') else 'api_auth'
        op.execute(f"DROP POLICY {policy} ON openturn_auth.{table}")
        if table in ('actors', 'memberships'):
            op.execute(f"DROP POLICY api_lock ON openturn_auth.{table}")
        op.execute(f"ALTER TABLE openturn_auth.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute("""REVOKE ALL ON ALL TABLES IN SCHEMA openturn,openturn_auth
                  FROM openturn_api,openturn_maintenance;
                  REVOKE UPDATE(actor_id) ON openturn_auth.actors,openturn_auth.memberships FROM openturn_api;
                  REVOKE UPDATE(expired,version) ON openturn.workspaces FROM openturn_maintenance;
                  REVOKE ALL ON SCHEMA openturn,openturn_auth FROM openturn_api,openturn_maintenance;
                  GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA openturn TO PUBLIC;
                  ALTER TABLE openturn_auth.sessions DROP COLUMN tenant_id,DROP COLUMN workspace_id,
                    DROP COLUMN admission_at""")
    # Roles can have grants in other databases on the disposable cluster. Leave
    # empty NOLOGIN groups in place rather than cascading across databases.
