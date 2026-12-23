"""Consented ticket contacts, the transactional outbox and a restricted sending role (issue #12)."""
from alembic import op

revision = "0011"
down_revision = "0010"

TABLES = ("ticket_contacts", "outbox_messages")
SCOPE = """tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text = nullif(current_setting('openturn.workspace_id',true),'')"""
MEMBER = """EXISTS (SELECT 1 FROM openturn_auth.memberships m
 JOIN openturn_auth.actors a ON a.actor_id=m.actor_id
 WHERE a.enabled AND a.actor_id::text=nullif(current_setting('openturn.actor_id',true),'')
 AND m.tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
 AND m.workspace_id::text=nullif(current_setting('openturn.workspace_id',true),''))"""


def owned(table):
    """The guest holds a live grant for this row's ticket, as for tickets and events in 0006."""
    return f"""EXISTS (SELECT FROM openturn_auth.guest_sessions g
        WHERE g.guest_id::text=nullif(current_setting('openturn.guest_id',true),'')
        AND g.expires_at>clock_timestamp())
      AND EXISTS (SELECT FROM openturn_auth.guest_grants gg
        WHERE gg.tenant_id={table}.tenant_id AND gg.workspace_id={table}.workspace_id
        AND gg.ticket_id={table}.ticket_id
        AND gg.guest_id::text=current_setting('openturn.guest_id',true)
        AND gg.expires_at>clock_timestamp())"""


# The NOLOGIN group confers only the grants below; an operator creates the LOGIN user.
SQL = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_notifier') THEN
    CREATE ROLE openturn_notifier NOLOGIN;
  END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_notifier'
      AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin))
     OR EXISTS (SELECT FROM pg_auth_members WHERE member=
       (SELECT oid FROM pg_roles WHERE rolname='openturn_notifier')) THEN
    RAISE EXCEPTION 'Unsafe preexisting OpenTurn privilege group';
  END IF;
END $$;
-- Real delivery is off until an operator switches it on for a workspace.
ALTER TABLE openturn.workspaces ADD COLUMN notifications_enabled boolean NOT NULL DEFAULT false;
CREATE TABLE openturn.ticket_contacts (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  channel text NOT NULL CHECK (channel IN ('email','whatsapp')),
  destination text NOT NULL CHECK (length(destination) BETWEEN 3 AND 320),
  consent_at timestamptz(3) NOT NULL CHECK (isfinite(consent_at)),
  notice_version text NOT NULL CHECK (length(notice_version) BETWEEN 1 AND 40),
  PRIMARY KEY (tenant_id, workspace_id, ticket_id, channel),
  FOREIGN KEY (tenant_id, workspace_id, ticket_id) REFERENCES openturn.tickets ON DELETE CASCADE
);
-- The address lives only on the contact. Removing the contact or the ticket removes its messages.
CREATE TABLE openturn.outbox_messages (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  message_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  event_id uuid NOT NULL,
  channel text NOT NULL,
  kind text NOT NULL CHECK (length(kind) BETWEEN 1 AND 40),
  body text NOT NULL CHECK (length(body) BETWEEN 1 AND 1000),
  status text NOT NULL CHECK (status IN ('pending','sending','sent','delivered','bounced',
                                         'failed','expired','undeliverable')),
  attempts smallint NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  next_attempt_at timestamptz(3) NOT NULL CHECK (isfinite(next_attempt_at)),
  expires_at timestamptz(3) NOT NULL CHECK (isfinite(expires_at)),
  lease_until timestamptz(3),
  provider text CHECK (length(provider) BETWEEN 1 AND 40),
  provider_message_id text CHECK (length(provider_message_id) BETWEEN 1 AND 200),
  failure text CHECK (length(failure) BETWEEN 1 AND 40),
  created_at timestamptz(3) NOT NULL CHECK (isfinite(created_at)),
  sent_at timestamptz(3),
  PRIMARY KEY (tenant_id, workspace_id, message_id),
  UNIQUE (tenant_id, workspace_id, event_id, channel),
  CHECK (expires_at > created_at),
  CHECK ((status='sending') = (lease_until IS NOT NULL)),
  FOREIGN KEY (tenant_id, workspace_id, ticket_id, channel) REFERENCES openturn.ticket_contacts ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, workspace_id, event_id) REFERENCES openturn.events ON DELETE CASCADE
);
CREATE UNIQUE INDEX outbox_provider_message ON openturn.outbox_messages (provider, provider_message_id)
  WHERE provider_message_id IS NOT NULL;
CREATE INDEX outbox_due ON openturn.outbox_messages (next_attempt_at) WHERE status IN ('pending','sending');
CREATE INDEX outbox_ticket ON openturn.outbox_messages (tenant_id, workspace_id, ticket_id);

REVOKE ALL ON openturn.ticket_contacts, openturn.outbox_messages FROM PUBLIC;
GRANT SELECT,INSERT,DELETE ON openturn.ticket_contacts, openturn.outbox_messages TO openturn_api;
GRANT SELECT,DELETE ON openturn.ticket_contacts, openturn.outbox_messages TO openturn_maintenance;
GRANT USAGE ON SCHEMA openturn TO openturn_notifier;
GRANT SELECT ON openturn.alembic_version TO openturn_notifier;
GRANT SELECT ON openturn.outbox_messages TO openturn_notifier;
GRANT UPDATE(status,attempts,next_attempt_at,lease_until,provider,provider_message_id,failure,sent_at)
  ON openturn.outbox_messages TO openturn_notifier;
GRANT SELECT ON openturn.ticket_contacts TO openturn_notifier;
GRANT SELECT(tenant_id,name) ON openturn.tenants TO openturn_notifier;
CREATE POLICY notifier_name ON openturn.tenants FOR SELECT TO openturn_notifier USING (true);
"""


def upgrade():
    op.execute(SQL)
    for table in TABLES:
        op.execute(f"ALTER TABLE openturn.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE openturn.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY api_scope ON openturn.{table} TO openturn_api "
                   f"USING (({SCOPE}) AND ({MEMBER})) WITH CHECK (({SCOPE}) AND ({MEMBER}))")
        op.execute(f"CREATE POLICY maintenance_scope ON openturn.{table} TO openturn_maintenance "
                   f"USING ({SCOPE}) WITH CHECK ({SCOPE})")
        guest = f"{SCOPE} AND ({owned(table)})"
        op.execute(f"CREATE POLICY guest_read ON openturn.{table} FOR SELECT TO openturn_api USING ({guest})")
        op.execute(f"CREATE POLICY guest_insert ON openturn.{table} FOR INSERT TO openturn_api WITH CHECK ({guest})")
    op.execute(f"CREATE POLICY guest_delete ON openturn.ticket_contacts FOR DELETE TO openturn_api "
               f"USING ({SCOPE} AND ({owned('ticket_contacts')}))")
    # The worker sends for every business; it can read what it sends and move a message's state, nothing else.
    op.execute("CREATE POLICY notifier_read ON openturn.ticket_contacts FOR SELECT TO openturn_notifier USING (true)")
    op.execute("CREATE POLICY notifier_read ON openturn.outbox_messages FOR SELECT TO openturn_notifier USING (true)")
    op.execute("CREATE POLICY notifier_state ON openturn.outbox_messages FOR UPDATE TO openturn_notifier "
               "USING (true) WITH CHECK (true)")
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON openturn.ticket_contacts,openturn.outbox_messages FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    op.execute("""DROP POLICY notifier_name ON openturn.tenants;
                  REVOKE SELECT(tenant_id,name) ON openturn.tenants FROM openturn_notifier;
                  DROP TABLE openturn.outbox_messages, openturn.ticket_contacts;
                  ALTER TABLE openturn.workspaces DROP COLUMN notifications_enabled;
                  REVOKE SELECT ON openturn.alembic_version FROM openturn_notifier;
                  REVOKE USAGE ON SCHEMA openturn FROM openturn_notifier""")
    # As in 0005, leave the empty NOLOGIN group: it can hold grants in other databases on the cluster.
