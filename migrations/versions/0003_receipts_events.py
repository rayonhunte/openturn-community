"""Generation-scoped command receipts and ordered durable simulated events."""
from alembic import op

revision = "0003"
down_revision = "0002"

SQL = """
CREATE TABLE openturn.command_receipts (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  generation_token uuid NOT NULL,
  idempotency_key varchar(100) NOT NULL CHECK (length(idempotency_key)>0),
  fingerprint text NOT NULL,
  result jsonb NOT NULL CHECK (jsonb_typeof(result)='object'),
  recorded_at timestamptz(3) NOT NULL CHECK (isfinite(recorded_at)),
  PRIMARY KEY (tenant_id, workspace_id, generation_token, idempotency_key),
  FOREIGN KEY (tenant_id, workspace_id, generation_token)
    REFERENCES openturn.workspaces (tenant_id, workspace_id, generation_token)
);
CREATE TABLE openturn.events (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  event_id uuid NOT NULL,
  event_order integer NOT NULL CHECK (event_order>=0),
  at timestamptz(3) NOT NULL CHECK (isfinite(at)),
  ticket_id uuid NOT NULL,
  ticket_number varchar(64) NOT NULL,
  type text NOT NULL CHECK (length(type)>0),
  message text NOT NULL,
  delivery text NOT NULL CHECK (delivery='simulated'),
  PRIMARY KEY (tenant_id, workspace_id, event_id),
  UNIQUE (tenant_id, workspace_id, event_order),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces,
  FOREIGN KEY (tenant_id, workspace_id, ticket_id, ticket_number)
    REFERENCES openturn.tickets (tenant_id, workspace_id, ticket_id, number)
);
CREATE INDEX events_ticket ON openturn.events (tenant_id, workspace_id, ticket_id, ticket_number);
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    op.execute("DROP TABLE openturn.events, openturn.command_receipts")
