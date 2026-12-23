"""Persist explicitly initialized real-clock workspace policy; fixtures remain fictional."""
from alembic import op

revision = '0009'
down_revision = '0008'


def upgrade():
    op.execute("ALTER TABLE openturn.workspaces ADD COLUMN clock_policy text NOT NULL DEFAULT 'fictional' "
               "CHECK(clock_policy IN ('fictional','real'))")


def downgrade():
    # Never let forced RLS hide rows from a non-bypassing object owner during a destructive check.
    op.execute("""SET LOCAL row_security=off;
        DO $$ BEGIN
        IF EXISTS(SELECT FROM openturn.workspaces WHERE clock_policy='real') THEN
          RAISE EXCEPTION 'Real-clock workspaces must be removed explicitly before downgrade';
        END IF;
        END $$;
        ALTER TABLE openturn.workspaces DROP COLUMN clock_policy;""")
