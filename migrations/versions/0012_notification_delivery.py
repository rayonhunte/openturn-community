"""Per-business message counts, a daily cap and provider delivery reports (issue #12, slice 2)."""
from alembic import op

revision = "0012"
down_revision = "0011"

SCOPE = """tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text = nullif(current_setting('openturn.workspace_id',true),'')"""
MEMBER = """EXISTS (SELECT 1 FROM openturn_auth.memberships m
 JOIN openturn_auth.actors a ON a.actor_id=m.actor_id
 WHERE a.enabled AND a.actor_id::text=nullif(current_setting('openturn.actor_id',true),'')
 AND m.tenant_id::text=nullif(current_setting('openturn.tenant_id',true),'')
 AND m.workspace_id::text=nullif(current_setting('openturn.workspace_id',true),''))"""
COUNTERS = ("attempts", "sent", "delivered", "bounced", "failed", "expired", "undeliverable", "capped")

SQL = f"""
-- Provider calls allowed per workspace per UTC day once real delivery is switched on.
ALTER TABLE openturn.workspaces ADD COLUMN notification_daily_cap integer NOT NULL DEFAULT 500
  CHECK (notification_daily_cap BETWEEN 0 AND 100000);
-- Counts only: no ticket, address or message text. Kept after ticket data is deleted.
CREATE TABLE openturn.message_usage (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  day date NOT NULL,
  channel text NOT NULL CHECK (length(channel) BETWEEN 1 AND 40),
  {", ".join(f"{name} integer NOT NULL DEFAULT 0 CHECK ({name}>=0)" for name in COUNTERS)},
  PRIMARY KEY (tenant_id, workspace_id, day, channel),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
-- What a provider told us, verified by signature at the edge and applied later by the sending worker.
-- It names no business: the worker finds that from the provider's message ID.
CREATE TABLE openturn.delivery_reports (
  report_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider text NOT NULL CHECK (length(provider) BETWEEN 1 AND 40),
  provider_message_id text NOT NULL CHECK (length(provider_message_id) BETWEEN 1 AND 200),
  outcome text NOT NULL CHECK (outcome IN ('delivered','bounced')),
  received_at timestamptz(3) NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX delivery_reports_received ON openturn.delivery_reports (received_at);
REVOKE ALL ON openturn.message_usage, openturn.delivery_reports FROM PUBLIC;
ALTER TABLE openturn.message_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn.message_usage FORCE ROW LEVEL SECURITY;
ALTER TABLE openturn.delivery_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn.delivery_reports FORCE ROW LEVEL SECURITY;
-- Staff of a business may read its counts; only the worker writes them.
GRANT SELECT ON openturn.message_usage TO openturn_api;
CREATE POLICY api_scope ON openturn.message_usage FOR SELECT TO openturn_api USING (({SCOPE}) AND ({MEMBER}));
GRANT SELECT,INSERT,UPDATE ON openturn.message_usage TO openturn_notifier;
CREATE POLICY notifier_counts ON openturn.message_usage TO openturn_notifier USING (true) WITH CHECK (true);
-- The API may only add a report. It cannot read, change or remove one.
GRANT INSERT ON openturn.delivery_reports TO openturn_api;
CREATE POLICY api_record ON openturn.delivery_reports FOR INSERT TO openturn_api WITH CHECK (true);
GRANT SELECT,DELETE,UPDATE(report_id) ON openturn.delivery_reports TO openturn_notifier;
CREATE POLICY notifier_read ON openturn.delivery_reports FOR SELECT TO openturn_notifier USING (true);
CREATE POLICY notifier_remove ON openturn.delivery_reports FOR DELETE TO openturn_notifier USING (true);
CREATE POLICY notifier_lock ON openturn.delivery_reports FOR UPDATE TO openturn_notifier USING (true) WITH CHECK (false);
-- The worker needs each workspace's switch and cap, nothing else about it.
GRANT SELECT(tenant_id,workspace_id,notifications_enabled,notification_daily_cap) ON openturn.workspaces TO openturn_notifier;
CREATE POLICY notifier_switch ON openturn.workspaces FOR SELECT TO openturn_notifier USING (true);
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('REVOKE ALL ON openturn.message_usage,openturn.delivery_reports FROM %I',r);
    END IF;
  END LOOP;
END $$;
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    op.execute("""DROP POLICY notifier_switch ON openturn.workspaces;
                  REVOKE SELECT(tenant_id,workspace_id,notifications_enabled,notification_daily_cap)
                    ON openturn.workspaces FROM openturn_notifier;
                  DROP TABLE openturn.delivery_reports, openturn.message_usage;
                  ALTER TABLE openturn.workspaces DROP COLUMN notification_daily_cap""")
