"""Know when a ticket finished, so a lasting workspace can set aside and later delete old ones."""
from alembic import op

revision = '0018'
down_revision = '0017'


def upgrade():
    op.execute('ALTER TABLE openturn.tickets ADD COLUMN finished_at timestamptz(3)')
    # The owner is subject to forced RLS, and the deferred consistency checks would block later DDL here.
    # Both are lifted only inside this transaction's table locks; runtime roles keep their row security.
    for table in ('tickets', 'events'):
        op.execute(f'ALTER TABLE openturn.{table} NO FORCE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE openturn.tickets DISABLE TRIGGER ticket_consistency')
    op.execute("""UPDATE openturn.tickets t SET finished_at=coalesce(t.completed_at,
        (SELECT max(e.at) FROM openturn.events e WHERE e.tenant_id=t.tenant_id AND e.workspace_id=t.workspace_id
         AND e.ticket_id=t.ticket_id), t.created_at) WHERE t.status IN ('completed','cancelled')""")
    op.execute('ALTER TABLE openturn.tickets ENABLE TRIGGER ticket_consistency')
    for table in ('tickets', 'events'):
        op.execute(f'ALTER TABLE openturn.{table} FORCE ROW LEVEL SECURITY')
    op.execute("""
    CREATE FUNCTION openturn.stamp_finished_ticket() RETURNS trigger LANGUAGE plpgsql
      SECURITY INVOKER SET search_path=pg_catalog AS $$
    BEGIN
      IF NEW.status NOT IN ('completed','cancelled') THEN NEW.finished_at=NULL;
      ELSIF TG_OP='INSERT' THEN NEW.finished_at=coalesce(NEW.finished_at,clock_timestamp());
      ELSIF OLD.status NOT IN ('completed','cancelled') THEN NEW.finished_at=clock_timestamp();
      END IF;
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION openturn.stamp_finished_ticket() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION openturn.stamp_finished_ticket() TO openturn_api,openturn_maintenance;
    CREATE TRIGGER stamp_finished_ticket BEFORE INSERT OR UPDATE ON openturn.tickets
      FOR EACH ROW EXECUTE FUNCTION openturn.stamp_finished_ticket();
    ALTER TABLE openturn.tickets ADD CONSTRAINT ticket_finished
      CHECK ((finished_at IS NOT NULL) = (status IN ('completed','cancelled')));
    CREATE INDEX tickets_finished ON openturn.tickets (tenant_id,workspace_id,finished_at);
    CREATE INDEX command_receipts_age ON openturn.command_receipts (tenant_id,workspace_id,recorded_at);
    """)


def downgrade():
    op.execute("""DROP INDEX openturn.command_receipts_age;
    DROP TRIGGER stamp_finished_ticket ON openturn.tickets;
    DROP FUNCTION openturn.stamp_finished_ticket();
    ALTER TABLE openturn.tickets DROP COLUMN finished_at""")
