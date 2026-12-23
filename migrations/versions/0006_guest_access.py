"""Opt-in public projections and private scoped guest ownership/capability records."""

from alembic import op

revision = "0006"
down_revision = "0005"

PRIVATE = ("publications", "guest_sessions", "guest_grants", "guest_links", "guest_receipts")
READ = ("workspaces", "services", "resources", "tickets", "reservations", "active_sessions", "events")
WRITE = ("tickets", "reservations", "active_sessions", "events")
SCOPE = """tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text=nullif(current_setting('openturn.workspace_id',true),'')"""
GUEST = """EXISTS (SELECT FROM openturn_auth.guest_sessions g
 WHERE g.guest_id::text=nullif(current_setting('openturn.guest_id',true),'')
 AND g.expires_at>clock_timestamp())"""
GUEST_SCOPE = (
    GUEST
    + """ AND EXISTS (SELECT FROM openturn_auth.publications p
 WHERE p.tenant_id::text=current_setting('openturn.tenant_id',true)
 AND p.workspace_id::text=current_setting('openturn.workspace_id',true)
 AND (p.guest_enabled OR EXISTS (SELECT FROM openturn_auth.guest_grants gg
 WHERE gg.tenant_id=p.tenant_id AND gg.workspace_id=p.workspace_id
 AND gg.guest_id::text=current_setting('openturn.guest_id',true)
 AND gg.expires_at>clock_timestamp()) OR EXISTS (SELECT FROM openturn_auth.guest_links gl
 WHERE gl.tenant_id=p.tenant_id AND gl.workspace_id=p.workspace_id
 AND gl.digest=nullif(current_setting('openturn.claim_digest',true),'')
 AND gl.used_at IS NULL AND gl.expires_at>clock_timestamp())))"""
)
PUBLIC = """EXISTS (SELECT FROM openturn_auth.publications p
 WHERE p.entry_id=nullif(current_setting('openturn.public_id',true),'')
 AND p.tenant_id::text=current_setting('openturn.tenant_id',true)
 AND p.workspace_id::text=current_setting('openturn.workspace_id',true)
 AND (p.guest_enabled OR p.board_enabled))"""


def owned(table):
    return (
        GUEST
        + f""" AND EXISTS (SELECT FROM openturn_auth.guest_grants gg
        WHERE gg.tenant_id={table}.tenant_id AND gg.workspace_id={table}.workspace_id
        AND gg.ticket_id={table}.ticket_id
        AND gg.guest_id::text=current_setting('openturn.guest_id',true)
        AND gg.expires_at>clock_timestamp())"""
    )


def upgrade():
    op.execute("""
    CREATE TABLE openturn_auth.publications (
        tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
        entry_id text NOT NULL UNIQUE CHECK (entry_id ~ '^[a-f0-9]{32}$'),
        guest_enabled boolean NOT NULL DEFAULT false,
        board_enabled boolean NOT NULL DEFAULT false,
        PRIMARY KEY (tenant_id,workspace_id),
        FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
    );
    CREATE TABLE openturn_auth.guest_sessions (
        guest_id uuid PRIMARY KEY,
        digest text NOT NULL UNIQUE CHECK (length(digest)=64),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at timestamptz NOT NULL,
        CHECK (expires_at>created_at AND expires_at<=created_at+interval '48 hours')
    );
    CREATE INDEX guest_sessions_expiry ON openturn_auth.guest_sessions(expires_at);
    CREATE TABLE openturn_auth.guest_grants (
        tenant_id uuid NOT NULL, workspace_id uuid NOT NULL, ticket_id uuid NOT NULL,
        guest_id uuid NOT NULL REFERENCES openturn_auth.guest_sessions ON DELETE CASCADE,
        expires_at timestamptz NOT NULL,
        PRIMARY KEY (tenant_id,workspace_id,ticket_id,guest_id),
        FOREIGN KEY (tenant_id,workspace_id,ticket_id) REFERENCES openturn.tickets
            ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
    );
    CREATE INDEX guest_grants_session ON openturn_auth.guest_grants(guest_id,tenant_id,workspace_id);
    CREATE TABLE openturn_auth.guest_links (
        digest text PRIMARY KEY CHECK (length(digest)=64),
        tenant_id uuid NOT NULL, workspace_id uuid NOT NULL, ticket_id uuid NOT NULL,
        kind text NOT NULL CHECK (kind IN ('claim','recovery')),
        expires_at timestamptz NOT NULL,
        used_at timestamptz,
        FOREIGN KEY (tenant_id,workspace_id,ticket_id) REFERENCES openturn.tickets ON DELETE CASCADE
    );
    CREATE INDEX guest_links_ticket ON openturn_auth.guest_links(tenant_id,workspace_id,ticket_id);
    CREATE INDEX guest_links_expiry ON openturn_auth.guest_links(expires_at);
    CREATE TABLE openturn_auth.guest_receipts (
        tenant_id uuid NOT NULL, workspace_id uuid NOT NULL, generation_token uuid NOT NULL,
        guest_id uuid NOT NULL REFERENCES openturn_auth.guest_sessions ON DELETE CASCADE,
        idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 100),
        fingerprint text NOT NULL, ticket_id uuid NOT NULL,
        PRIMARY KEY (tenant_id,workspace_id,generation_token,guest_id,idempotency_key),
        FOREIGN KEY (tenant_id,workspace_id,ticket_id) REFERENCES openturn.tickets ON DELETE CASCADE
    );
    REVOKE ALL ON openturn_auth.publications,openturn_auth.guest_sessions,
        openturn_auth.guest_grants,openturn_auth.guest_links,openturn_auth.guest_receipts FROM PUBLIC;
    GRANT SELECT,INSERT,UPDATE,DELETE ON openturn_auth.publications,openturn_auth.guest_sessions,
        openturn_auth.guest_grants,openturn_auth.guest_links,openturn_auth.guest_receipts TO openturn_api;
    """)
    op.execute(
        """CREATE FUNCTION openturn.guard_guest_workspace() RETURNS trigger LANGUAGE plpgsql
SECURITY INVOKER SET search_path=pg_catalog AS $$
BEGIN
  IF nullif(current_setting('openturn.guest_id',true),'') IS NOT NULL
     AND (to_jsonb(NEW)-ARRAY['version','ticket_sequence']) IS DISTINCT FROM
         (to_jsonb(OLD)-ARRAY['version','ticket_sequence']) THEN
    RAISE EXCEPTION USING ERRCODE='23514', MESSAGE='Guest workspace configuration is immutable';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION openturn.guard_guest_workspace() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION openturn.guard_guest_workspace() TO openturn_api,openturn_maintenance;
CREATE TRIGGER guard_guest_workspace BEFORE UPDATE ON openturn.workspaces
FOR EACH ROW EXECUTE FUNCTION openturn.guard_guest_workspace();"""
    )
    for table in PRIVATE:
        op.execute(f"ALTER TABLE openturn_auth.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE openturn_auth.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY api_auth ON openturn_auth.{table} TO openturn_api USING (true) WITH CHECK (true)")
    for table in READ:
        op.execute(
            f"CREATE POLICY guest_read ON openturn.{table} FOR SELECT TO openturn_api "
            f"USING ({SCOPE} AND ({GUEST_SCOPE}))"
        )
        if table not in ("events", "active_sessions"):
            op.execute(
                f"CREATE POLICY public_read ON openturn.{table} FOR SELECT TO openturn_api "
                f"USING ({SCOPE} AND ({PUBLIC}))"
            )
    for table in WRITE:
        check = f"{SCOPE} AND ({owned(table)})"
        for verb in ("INSERT", "UPDATE"):
            using = f"USING ({check})" if verb == "UPDATE" else ""
            op.execute(
                f"CREATE POLICY guest_{verb.lower()} ON openturn.{table} FOR {verb} TO openturn_api "
                f"{using} WITH CHECK ({check})"
            )
    op.execute(f"""CREATE POLICY guest_workspace ON openturn.workspaces FOR UPDATE TO openturn_api
        USING ({SCOPE} AND ({GUEST_SCOPE})) WITH CHECK ({SCOPE} AND ({GUEST_SCOPE}))""")
    # Revoke direct grants even on clusters with pre-existing Supabase roles/default privileges.
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON openturn_auth.publications,openturn_auth.guest_sessions,
            openturn_auth.guest_grants,openturn_auth.guest_links,openturn_auth.guest_receipts FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    op.execute(
        "DROP TRIGGER guard_guest_workspace ON openturn.workspaces; DROP FUNCTION openturn.guard_guest_workspace()"
    )
    for table in READ:
        op.execute(f"DROP POLICY guest_read ON openturn.{table}")
        if table not in ("events", "active_sessions"):
            op.execute(f"DROP POLICY public_read ON openturn.{table}")
    for table in WRITE:
        for verb in ("insert", "update"):
            op.execute(f"DROP POLICY guest_{verb} ON openturn.{table}")
    op.execute("DROP POLICY guest_workspace ON openturn.workspaces")
    for table in reversed(PRIVATE):
        op.execute(f"DROP TABLE openturn_auth.{table}")
