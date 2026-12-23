"""Record when service completes so service time can be measured; history is not backfilled."""
from alembic import op

revision = '0010'
down_revision = '0009'


def upgrade():
    op.execute("""ALTER TABLE openturn.tickets ADD COLUMN completed_at timestamptz(3),
        ADD CONSTRAINT tickets_completed_at_finite CHECK (completed_at IS NULL OR isfinite(completed_at)),
        ADD CONSTRAINT tickets_completed_at_only_when_completed CHECK (completed_at IS NULL OR status = 'completed')""")


def downgrade():
    op.execute("ALTER TABLE openturn.tickets DROP COLUMN completed_at")
