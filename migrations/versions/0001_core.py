"""Normalized scoped workspace, configuration and tickets."""
from alembic import op

revision = "0001"
down_revision = None

SQL = """
CREATE TABLE openturn.tenants (
  tenant_id uuid PRIMARY KEY,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200)
);
CREATE TABLE openturn.workspaces (
  tenant_id uuid NOT NULL REFERENCES openturn.tenants,
  workspace_id uuid NOT NULL,
  generation_token uuid NOT NULL,
  version bigint NOT NULL CHECK (version >= 0),
  expires_at timestamptz(3) NOT NULL CHECK (isfinite(expires_at)),
  expired boolean NOT NULL,
  clock_at timestamptz(3) NOT NULL CHECK (isfinite(clock_at)),
  clock_base timestamptz(3) NOT NULL CHECK (isfinite(clock_base)),
  opening_hour_utc integer NOT NULL,
  closing_hour_utc integer NOT NULL,
  ticket_sequence bigint NOT NULL CHECK (ticket_sequence >= 0),
  PRIMARY KEY (tenant_id, workspace_id),
  UNIQUE (tenant_id),
  UNIQUE (tenant_id, workspace_id, generation_token),
  CHECK (0 <= opening_hour_utc AND opening_hour_utc < closing_hour_utc AND closing_hour_utc <= 24)
);
CREATE INDEX workspaces_expiry ON openturn.workspaces (expires_at) WHERE NOT expired;
CREATE TABLE openturn.services (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  service_id varchar(100) NOT NULL CHECK (length(service_id) > 0),
  name varchar(50) NOT NULL CHECK (length(btrim(name)) > 0),
  duration_minutes integer NOT NULL CHECK (duration_minutes BETWEEN 5 AND 120),
  description text NOT NULL,
  enabled boolean NOT NULL,
  display_order integer NOT NULL CHECK (display_order >= 0),
  PRIMARY KEY (tenant_id, workspace_id, service_id),
  UNIQUE (tenant_id, workspace_id, display_order),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces
);
CREATE TABLE openturn.resources (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  resource_id varchar(100) NOT NULL CHECK (length(resource_id) > 0),
  name text NOT NULL CHECK (length(name) > 0),
  staffed boolean NOT NULL,
  display_order integer NOT NULL CHECK (display_order >= 0),
  PRIMARY KEY (tenant_id, workspace_id, resource_id),
  UNIQUE (tenant_id, workspace_id, display_order),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces
);
CREATE TABLE openturn.tickets (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  number varchar(64) COLLATE "C" NOT NULL CHECK (number ~ '^OT-[0-9]+$'),
  service_id varchar(100) NOT NULL,
  kind text NOT NULL CHECK (kind IN ('walkin', 'appointment')),
  status text NOT NULL CHECK (status IN ('waiting','booked','called','serving','completed','cancelled')),
  created_at timestamptz(3) NOT NULL CHECK (isfinite(created_at)),
  duration_minutes integer NOT NULL CHECK (duration_minutes BETWEEN 5 AND 120),
  version bigint NOT NULL CHECK (version > 0),
  source text NOT NULL CHECK (source IN ('customer','desk')),
  lane_id varchar(100),
  arrived_at timestamptz(3),
  called_at timestamptz(3),
  started_at timestamptz(3),
  creation_order integer NOT NULL CHECK (creation_order >= 0),
  PRIMARY KEY (tenant_id, workspace_id, ticket_id),
  UNIQUE (tenant_id, workspace_id, number),
  UNIQUE (tenant_id, workspace_id, ticket_id, number),
  UNIQUE (tenant_id, workspace_id, creation_order),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces,
  FOREIGN KEY (tenant_id, workspace_id, service_id) REFERENCES openturn.services,
  FOREIGN KEY (tenant_id, workspace_id, lane_id) REFERENCES openturn.resources,
  CHECK (status <> 'booked' OR kind = 'appointment'),
  CHECK (status NOT IN ('booked','called','serving') OR lane_id IS NOT NULL),
  CHECK (status <> 'called' OR called_at IS NOT NULL),
  CHECK (status <> 'serving' OR started_at IS NOT NULL),
  CHECK ((arrived_at IS NULL OR isfinite(arrived_at)) AND
         (called_at IS NULL OR isfinite(called_at)) AND (started_at IS NULL OR isfinite(started_at)))
);
CREATE INDEX tickets_service ON openturn.tickets (tenant_id, workspace_id, service_id);
CREATE INDEX tickets_resource ON openturn.tickets (tenant_id, workspace_id, lane_id);
CREATE INDEX tickets_waiting ON openturn.tickets (tenant_id, workspace_id, created_at, number)
  WHERE kind = 'walkin' AND status = 'waiting';
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    # Destructive; the runbook requires an empty disposable target or verified recovery plan.
    op.execute("DROP TABLE openturn.tickets, openturn.resources, openturn.services, "
               "openturn.workspaces, openturn.tenants")
