"""Private actors, memberships and opaque browser sessions; actor-bound receipts."""
from alembic import op

revision = "0004"
down_revision = "0003"

SQL = """
CREATE SCHEMA openturn_auth;
REVOKE ALL ON SCHEMA openturn_auth FROM PUBLIC;
CREATE TABLE openturn_auth.actors (
 actor_id uuid PRIMARY KEY,
 issuer text NOT NULL,
 subject uuid NOT NULL,
 enabled boolean NOT NULL DEFAULT true,
 UNIQUE (issuer, subject)
);
CREATE TABLE openturn_auth.memberships (
 actor_id uuid NOT NULL REFERENCES openturn_auth.actors,
 tenant_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 role text NOT NULL CHECK (role IN ('staff','admin')),
 PRIMARY KEY (actor_id, tenant_id, workspace_id),
 FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
CREATE TABLE openturn_auth.sessions (
 digest text PRIMARY KEY CHECK (length(digest)=64),
 actor_id uuid REFERENCES openturn_auth.actors,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 expires_at timestamptz NOT NULL,
 activity_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 csrf_digest text NOT NULL CHECK (length(csrf_digest)=64),
 tokens text,
 provider_session uuid,
 provider_until timestamptz,
 aal text NOT NULL DEFAULT 'aal1' CHECK (aal IN ('aal1','aal2')),
 factors jsonb NOT NULL DEFAULT '[]',
 CHECK ((actor_id IS NULL) = (tokens IS NULL)),
 CHECK (expires_at > created_at)
);
CREATE INDEX sessions_actor ON openturn_auth.sessions(actor_id);
CREATE INDEX sessions_expiry ON openturn_auth.sessions(expires_at);
CREATE TABLE openturn_auth.throttles (
 bucket text PRIMARY KEY,
 attempts integer NOT NULL CHECK (attempts>0),
 until_at timestamptz NOT NULL
);
ALTER TABLE openturn_auth.actors ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.throttles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA openturn_auth FROM PUBLIC;
ALTER TABLE openturn.command_receipts ADD COLUMN actor_id uuid REFERENCES openturn_auth.actors;
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    op.execute("ALTER TABLE openturn.command_receipts DROP COLUMN actor_id; DROP SCHEMA openturn_auth CASCADE")
