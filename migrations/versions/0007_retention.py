"""Independent, bounded retention and generation-fenced cleanup bookkeeping."""

from alembic import op

revision = "0007"
down_revision = "0006"

EXPIRED = "expires_at <= clock_timestamp() OR activity_at <= clock_timestamp()-interval '30 minutes' OR (admission_at <= clock_timestamp()-interval '5 minutes' AND (tenant_id IS NULL OR (aal='aal1' AND jsonb_array_length(factors)>0) OR ((aal='aal1' OR jsonb_array_length(factors)=0) AND EXISTS (SELECT FROM openturn_auth.memberships m WHERE m.actor_id=sessions.actor_id AND m.tenant_id=sessions.tenant_id AND m.workspace_id=sessions.workspace_id AND m.role='admin')))) OR EXISTS (SELECT FROM openturn_auth.actors a WHERE a.actor_id=sessions.actor_id AND NOT a.enabled)"
PRIVATE = {
    "sessions": ("digest", EXPIRED),
    "guest_sessions": ("guest_id", "expires_at<=clock_timestamp()"),
    "guest_links": ("digest", "expires_at<=clock_timestamp()"),
    "throttles": ("bucket", "until_at<=clock_timestamp()"),
}


def upgrade():
    op.execute("""
    DO $$ BEGIN
      IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_auth_cleanup') THEN
        CREATE ROLE openturn_auth_cleanup NOLOGIN;
      END IF;
      IF EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_auth_cleanup'
          AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin))
         OR EXISTS (SELECT FROM pg_auth_members
          WHERE member=(SELECT oid FROM pg_roles WHERE rolname='openturn_auth_cleanup')
             OR (roleid=(SELECT oid FROM pg_roles WHERE rolname='openturn_auth_cleanup')
                 -- PostgreSQL 16+ makes a non-superuser creator (Supabase's postgres) an ADMIN-only
                 -- member of each role it creates; that grant confers none of the role's authority.
                 AND NOT (member=(SELECT oid FROM pg_roles WHERE rolname=current_user)
                          AND admin_option AND NOT inherit_option AND NOT set_option))) THEN
        RAISE EXCEPTION 'Unsafe preexisting cleanup privilege group';
      END IF;
    END $$;
    ALTER TABLE openturn.workspaces
      ADD COLUMN cleanup_generation uuid,
      ADD COLUMN cleanup_attempts integer NOT NULL DEFAULT 0 CHECK (cleanup_attempts BETWEEN 0 AND 3),
      ADD COLUMN cleanup_retry_at timestamptz,
      ADD COLUMN cleanup_blocked boolean NOT NULL DEFAULT false;
    CREATE INDEX workspaces_cleanup_due ON openturn.workspaces(expires_at,tenant_id,workspace_id)
      WHERE cleanup_generation IS DISTINCT FROM generation_token;
    CREATE TABLE openturn.cleanup_runs (
      run_id uuid PRIMARY KEY, job text NOT NULL CHECK (job IN ('business','auth')),
      status text NOT NULL CHECK (status IN ('running','succeeded','failed','interrupted')),
      started_at timestamptz NOT NULL DEFAULT clock_timestamp(), finished_at timestamptz,
      processed integer NOT NULL DEFAULT 0 CHECK (processed>=0),
      failures integer NOT NULL DEFAULT 0 CHECK (failures>=0)
    );
    CREATE INDEX cleanup_runs_age ON openturn.cleanup_runs(started_at);
    CREATE TABLE openturn.cleanup_failures (
      failure_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
      generation_token uuid NOT NULL,
      category text NOT NULL CHECK (category IN ('transient','conflict','permanent')),
      failed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
    );
    CREATE INDEX cleanup_failures_age ON openturn.cleanup_failures(failed_at);
    ALTER TABLE openturn.cleanup_runs ENABLE ROW LEVEL SECURITY;
    ALTER TABLE openturn.cleanup_runs FORCE ROW LEVEL SECURITY;
    ALTER TABLE openturn.cleanup_failures ENABLE ROW LEVEL SECURITY;
    ALTER TABLE openturn.cleanup_failures FORCE ROW LEVEL SECURITY;
    REVOKE ALL ON openturn.cleanup_runs,openturn.cleanup_failures FROM PUBLIC;
    GRANT SELECT,INSERT,UPDATE,DELETE ON openturn.cleanup_runs TO openturn_maintenance,openturn_auth_cleanup;
    GRANT SELECT,INSERT,DELETE,UPDATE(failure_id) ON openturn.cleanup_failures TO openturn_maintenance;
    CREATE POLICY maintenance_diagnostics_read ON openturn.cleanup_failures FOR SELECT TO openturn_maintenance USING (true);
    CREATE POLICY maintenance_diagnostics_insert ON openturn.cleanup_failures FOR INSERT TO openturn_maintenance WITH CHECK (true);
    CREATE POLICY maintenance_diagnostics_delete ON openturn.cleanup_failures FOR DELETE TO openturn_maintenance USING (true);
    CREATE POLICY maintenance_diagnostics_lock ON openturn.cleanup_failures FOR UPDATE TO openturn_maintenance USING (true) WITH CHECK (false);
    CREATE POLICY business_runs ON openturn.cleanup_runs TO openturn_maintenance
      USING (job='business') WITH CHECK (job='business');
    CREATE POLICY auth_runs ON openturn.cleanup_runs TO openturn_auth_cleanup
      USING (job='auth') WITH CHECK (job='auth');
    GRANT UPDATE(cleanup_generation,cleanup_attempts,cleanup_retry_at,cleanup_blocked)
      ON openturn.workspaces TO openturn_maintenance;
    CREATE POLICY maintenance_lock_due ON openturn.workspaces FOR UPDATE TO openturn_maintenance
      USING (expires_at<=clock_timestamp()) WITH CHECK (false);
    GRANT USAGE ON SCHEMA openturn_auth TO openturn_maintenance;
    GRANT SELECT(tenant_id,workspace_id),DELETE ON openturn_auth.publications TO openturn_maintenance;
    CREATE POLICY maintenance_publication ON openturn_auth.publications TO openturn_maintenance
      USING (tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
        AND workspace_id::text=nullif(current_setting('openturn.workspace_id',true),''))
      WITH CHECK (false);
    CREATE FUNCTION openturn.fence_reset_publication() RETURNS trigger LANGUAGE plpgsql
      SECURITY INVOKER SET search_path=pg_catalog AS $$
    BEGIN
      IF NEW.generation_token IS DISTINCT FROM OLD.generation_token THEN
        NEW.cleanup_generation=NULL; NEW.cleanup_attempts=0;
        NEW.cleanup_retry_at=NULL; NEW.cleanup_blocked=false;
        DELETE FROM openturn_auth.publications
          WHERE tenant_id=OLD.tenant_id AND workspace_id=OLD.workspace_id;
      END IF;
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION openturn.fence_reset_publication() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION openturn.fence_reset_publication() TO openturn_api,openturn_maintenance;
    CREATE TRIGGER fence_reset_publication BEFORE UPDATE OF generation_token ON openturn.workspaces
      FOR EACH ROW EXECUTE FUNCTION openturn.fence_reset_publication();
    GRANT USAGE ON SCHEMA openturn,openturn_auth TO openturn_auth_cleanup;
    GRANT SELECT ON openturn.alembic_version TO openturn_auth_cleanup;
    GRANT SELECT(digest,actor_id,created_at,expires_at,activity_at,aal,factors,tenant_id,workspace_id,admission_at)
      ON openturn_auth.sessions TO openturn_auth_cleanup;
    GRANT SELECT(guest_id,expires_at) ON openturn_auth.guest_sessions TO openturn_auth_cleanup;
    GRANT SELECT(digest,expires_at) ON openturn_auth.guest_links TO openturn_auth_cleanup;
    GRANT SELECT(bucket,until_at) ON openturn_auth.throttles TO openturn_auth_cleanup;
    GRANT SELECT(actor_id,enabled) ON openturn_auth.actors TO openturn_auth_cleanup;
    GRANT SELECT(actor_id,tenant_id,workspace_id,role) ON openturn_auth.memberships TO openturn_auth_cleanup;
    CREATE POLICY cleanup_metadata ON openturn_auth.actors FOR SELECT TO openturn_auth_cleanup USING (true);
    CREATE POLICY cleanup_metadata ON openturn_auth.memberships FOR SELECT TO openturn_auth_cleanup USING (true);
    """)
    for table, (key, predicate) in PRIVATE.items():
        op.execute(f"GRANT DELETE,UPDATE({key}) ON openturn_auth.{table} TO openturn_auth_cleanup")
        op.execute(
            f"CREATE POLICY cleanup_metadata ON openturn_auth.{table} FOR SELECT TO openturn_auth_cleanup USING (true)"
        )
        op.execute(
            f"CREATE POLICY cleanup_delete ON openturn_auth.{table} FOR DELETE TO openturn_auth_cleanup USING ({predicate})"
        )
        # PostgreSQL row locks require UPDATE privilege; actual UPDATE remains forbidden.
        op.execute(
            f"CREATE POLICY cleanup_lock ON openturn_auth.{table} FOR UPDATE TO openturn_auth_cleanup USING ({predicate}) WITH CHECK (false)"
        )
    op.execute("""
    DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON openturn.cleanup_runs,openturn.cleanup_failures FROM %I',r);
        END IF;
      END LOOP;
    END $$;
    """)


def downgrade():
    for table, (key, _) in PRIVATE.items():
        for policy in ("cleanup_metadata", "cleanup_delete", "cleanup_lock"):
            op.execute(f"DROP POLICY {policy} ON openturn_auth.{table}")
        op.execute(f"REVOKE ALL ON openturn_auth.{table} FROM openturn_auth_cleanup")
        op.execute(f"REVOKE UPDATE({key}) ON openturn_auth.{table} FROM openturn_auth_cleanup")
    for table in ("actors", "memberships"):
        op.execute(f"DROP POLICY cleanup_metadata ON openturn_auth.{table}")
        op.execute(f"REVOKE ALL ON openturn_auth.{table} FROM openturn_auth_cleanup")
    # Explicit column grants are not removed by table-level REVOKE ALL.
    for table, columns in {
        "sessions": "digest,actor_id,created_at,expires_at,activity_at,aal,factors,tenant_id,workspace_id,admission_at",
        "guest_sessions": "guest_id,expires_at",
        "guest_links": "digest,expires_at",
        "throttles": "bucket,until_at",
        "actors": "actor_id,enabled",
        "memberships": "actor_id,tenant_id,workspace_id,role",
    }.items():
        op.execute(f"REVOKE SELECT({columns}) ON openturn_auth.{table} FROM openturn_auth_cleanup")
    op.execute("""
    DROP TRIGGER fence_reset_publication ON openturn.workspaces;
    DROP FUNCTION openturn.fence_reset_publication();
    DROP POLICY maintenance_lock_due ON openturn.workspaces;
    DROP POLICY maintenance_publication ON openturn_auth.publications;
    REVOKE DELETE ON openturn_auth.publications FROM openturn_maintenance;
    REVOKE SELECT(tenant_id,workspace_id) ON openturn_auth.publications FROM openturn_maintenance;
    REVOKE USAGE ON SCHEMA openturn_auth FROM openturn_maintenance;
    DROP TABLE openturn.cleanup_failures,openturn.cleanup_runs;
    DROP INDEX openturn.workspaces_cleanup_due;
    REVOKE UPDATE(cleanup_generation,cleanup_attempts,cleanup_retry_at,cleanup_blocked)
      ON openturn.workspaces FROM openturn_maintenance;
    ALTER TABLE openturn.workspaces DROP COLUMN cleanup_generation,DROP COLUMN cleanup_attempts,
      DROP COLUMN cleanup_retry_at,DROP COLUMN cleanup_blocked;
    REVOKE ALL ON openturn.alembic_version FROM openturn_auth_cleanup;
    REVOKE ALL ON SCHEMA openturn,openturn_auth FROM openturn_auth_cleanup;
    """)
