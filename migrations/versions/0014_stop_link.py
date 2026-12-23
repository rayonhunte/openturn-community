"""Let the API delete one ticket's contact when its signed stop link is used (phase 2, slice 3)."""
from alembic import op

revision = "0014"
down_revision = "0013"

SCOPE = """tenant_id::text = nullif(current_setting('openturn.tenant_id',true),'')
 AND workspace_id::text = nullif(current_setting('openturn.workspace_id',true),'')"""
# The route sets this only after verifying the link's signature. It names exactly one ticket.
TICKET = "ticket_id::text = nullif(current_setting('openturn.stop_ticket',true),'')"


def upgrade():
    # A DELETE that filters on columns must also pass a SELECT policy, so both are needed.
    op.execute(f"CREATE POLICY stop_read ON openturn.ticket_contacts FOR SELECT TO openturn_api "
               f"USING (({SCOPE}) AND {TICKET})")
    op.execute(f"CREATE POLICY stop_delete ON openturn.ticket_contacts FOR DELETE TO openturn_api "
               f"USING (({SCOPE}) AND {TICKET})")


def downgrade():
    op.execute("DROP POLICY stop_delete ON openturn.ticket_contacts")
    op.execute("DROP POLICY stop_read ON openturn.ticket_contacts")
