"""Let a business choose how many services and bays it may have, within a fixed ceiling."""
from alembic import op

revision = '0019'
down_revision = '0018'


def upgrade():
    # Empty means the starting limits of 8 services and 6 bays. The ceiling matches backend/domain.py.
    op.execute("""ALTER TABLE openturn.workspaces
        ADD COLUMN max_services smallint CHECK (max_services BETWEEN 1 AND 50),
        ADD COLUMN max_resources smallint CHECK (max_resources BETWEEN 1 AND 30),
        ADD CONSTRAINT workspace_limits_together CHECK ((max_services IS NULL) = (max_resources IS NULL))""")


def downgrade():
    # An owner that row security would filter must fail here, not count zero rows and drop the limits.
    op.execute('SET LOCAL row_security=off')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM openturn.workspaces w WHERE
        (SELECT count(*) FROM openturn.services s WHERE s.tenant_id=w.tenant_id AND s.workspace_id=w.workspace_id)>8 OR
        (SELECT count(*) FROM openturn.resources r WHERE r.tenant_id=w.tenant_id AND r.workspace_id=w.workspace_id)>6)
        THEN RAISE EXCEPTION 'A workspace has more services or bays than the earlier version allows.'; END IF; END $$""")
    op.execute("""ALTER TABLE openturn.workspaces DROP CONSTRAINT workspace_limits_together,
        DROP COLUMN max_services, DROP COLUMN max_resources""")
