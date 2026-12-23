"""A per-business returning-customer fingerprint kept after ticket data is deleted (issue #12, slice 3)."""
from alembic import op

revision = "0013"
down_revision = "0012"

SCOPE = """tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text = nullif(current_setting('openturn.workspace_id',true),'')"""
MEMBER = """EXISTS (SELECT 1 FROM openturn_auth.memberships m
 JOIN openturn_auth.actors a ON a.actor_id=m.actor_id
 WHERE a.enabled AND a.actor_id::text=nullif(current_setting('openturn.actor_id',true),'')
 AND m.tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
 AND m.workspace_id::text=nullif(current_setting('openturn.workspace_id',true),''))"""

SQL = f"""
-- A keyed hash of the address, computed by the API with a secret that is never stored here.
-- NULL when the deployment keeps no fingerprints.
ALTER TABLE openturn.ticket_contacts ADD COLUMN fingerprint text CHECK (fingerprint ~ '^[0-9a-f]{{64}}$');
-- No address and no ticket: what remains of a customer after the 48-hour deletion.
CREATE TABLE openturn.customer_fingerprints (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{{64}}$'),
  first_seen timestamptz(3) NOT NULL CHECK (isfinite(first_seen)),
  last_seen timestamptz(3) NOT NULL CHECK (isfinite(last_seen)),
  visits integer NOT NULL CHECK (visits >= 1),
  services text[] NOT NULL DEFAULT '{{}}' CHECK (cardinality(services) <= 50),
  PRIMARY KEY (tenant_id, workspace_id, fingerprint),
  CHECK (last_seen >= first_seen),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
REVOKE ALL ON openturn.customer_fingerprints FROM PUBLIC;
ALTER TABLE openturn.customer_fingerprints ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn.customer_fingerprints FORCE ROW LEVEL SECURITY;
-- Staff of the business read it and record visits when they scrub an expired workspace. Guests have no policy.
GRANT SELECT,INSERT,UPDATE ON openturn.customer_fingerprints TO openturn_api;
CREATE POLICY api_scope ON openturn.customer_fingerprints TO openturn_api
  USING (({SCOPE}) AND ({MEMBER})) WITH CHECK (({SCOPE}) AND ({MEMBER}));
-- Cleanup records visits before deleting contacts, and removes a customer's records on request.
GRANT SELECT,INSERT,UPDATE,DELETE ON openturn.customer_fingerprints TO openturn_maintenance;
CREATE POLICY maintenance_scope ON openturn.customer_fingerprints TO openturn_maintenance
  USING ({SCOPE}) WITH CHECK ({SCOPE});
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('REVOKE ALL ON openturn.customer_fingerprints FROM %I',r);
    END IF;
  END LOOP;
END $$;
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    op.execute("""DROP TABLE openturn.customer_fingerprints;
                  ALTER TABLE openturn.ticket_contacts DROP COLUMN fingerprint""")
