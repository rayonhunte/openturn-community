"""Business calendars; real hosted/self-hosted workspaces have no demo expiry."""
from alembic import op

revision = '0015'
down_revision = '0014'


def upgrade():
    op.execute('ALTER TABLE openturn.workspaces ALTER COLUMN expires_at DROP NOT NULL')
    # The owner is subject to forced RLS. Temporarily remove owner forcing under
    # this transaction's DDL lock, leaving RLS enabled for runtime roles throughout.
    op.execute('ALTER TABLE openturn.workspaces NO FORCE ROW LEVEL SECURITY')
    op.execute("UPDATE openturn.workspaces SET expires_at=NULL WHERE clock_policy='real'")
    op.execute('ALTER TABLE openturn.workspaces FORCE ROW LEVEL SECURITY')
    op.execute("ALTER TABLE openturn.workspaces ADD CONSTRAINT workspace_expiry_mode "
               "CHECK (expires_at IS NOT NULL OR clock_policy='real')")
    op.execute("ALTER TABLE openturn.workspaces ADD COLUMN business_calendar jsonb "
               "CHECK (business_calendar IS NULL OR (jsonb_typeof(business_calendar)='object' "
               "AND octet_length(business_calendar::text)<=65536))")
    # Existing table RLS and the generic guest configuration guard cover this column.


def downgrade():
    op.execute('SET LOCAL row_security=off')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT FROM openturn.workspaces WHERE business_calendar IS NOT NULL OR expires_at IS NULL) "
               "THEN RAISE EXCEPTION 'Explicitly remove calendar and persistent workspaces before downgrading'; END IF; END $$")
    op.execute('ALTER TABLE openturn.workspaces DROP COLUMN business_calendar')
    op.execute('ALTER TABLE openturn.workspaces DROP CONSTRAINT workspace_expiry_mode')
    op.execute('ALTER TABLE openturn.workspaces ALTER COLUMN expires_at SET NOT NULL')
