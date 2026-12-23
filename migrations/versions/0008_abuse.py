"""Bounded abuse accounting, receipt reserve and immutable guest creation attribution."""

from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade():
    op.execute("""
    ALTER TABLE openturn.command_receipts ADD COLUMN pool text NOT NULL DEFAULT 'general'
      CHECK(pool IN ('general','lifecycle'));
    ALTER TABLE openturn_auth.guest_receipts ADD COLUMN pool text NOT NULL DEFAULT 'general'
      CHECK(pool IN ('general','lifecycle'));
    CREATE INDEX throttles_expiry ON openturn_auth.throttles(until_at,bucket);
    CREATE INDEX staff_receipt_pool ON openturn.command_receipts(tenant_id,workspace_id,pool);
    CREATE INDEX guest_receipt_pool ON openturn_auth.guest_receipts(tenant_id,workspace_id,pool);
    CREATE TABLE openturn_auth.guest_creations(
      tenant_id uuid NOT NULL,workspace_id uuid NOT NULL,ticket_id uuid NOT NULL,guest_id uuid NOT NULL,
      PRIMARY KEY(tenant_id,workspace_id,ticket_id),
      FOREIGN KEY(tenant_id,workspace_id,ticket_id) REFERENCES openturn.tickets ON DELETE CASCADE);
    INSERT INTO openturn_auth.guest_creations(tenant_id,workspace_id,ticket_id,guest_id)
      SELECT DISTINCT tenant_id,workspace_id,ticket_id,guest_id FROM openturn_auth.guest_receipts
      WHERE fingerprint::jsonb->>'type' IN ('join','book');
    CREATE INDEX guest_creation_identity ON openturn_auth.guest_creations(tenant_id,workspace_id,guest_id);
    ALTER TABLE openturn_auth.guest_creations ENABLE ROW LEVEL SECURITY;
    ALTER TABLE openturn_auth.guest_creations FORCE ROW LEVEL SECURITY;
    REVOKE ALL ON openturn_auth.guest_creations FROM PUBLIC;
    GRANT SELECT,INSERT ON openturn_auth.guest_creations TO openturn_api;
    CREATE POLICY api_creation ON openturn_auth.guest_creations TO openturn_api USING(true) WITH CHECK(true);
    CREATE FUNCTION openturn_auth.guard_allocation() RETURNS trigger LANGUAGE plpgsql
      SECURITY INVOKER SET search_path=pg_catalog AS $$
    DECLARE total bigint; ceiling integer; lock_key bigint;
    BEGIN
      IF TG_TABLE_NAME='throttles' THEN
        -- Acquire before all counter row locks in application code too.
        lock_key=73471001; ceiling=20000;
      ELSIF TG_TABLE_NAME='guest_sessions' THEN lock_key=73471002; ceiling=20000;
      ELSE lock_key=73471003; ceiling=10000;
      END IF;
      PERFORM pg_advisory_xact_lock(lock_key);
      IF TG_TABLE_NAME='throttles' THEN
        -- INSERT ON CONFLICT fires BEFORE INSERT even for an existing key.
        IF EXISTS(SELECT FROM openturn_auth.throttles WHERE bucket=NEW.bucket) THEN RETURN NEW; END IF;
        DELETE FROM openturn_auth.throttles WHERE bucket IN(
          SELECT bucket FROM openturn_auth.throttles WHERE until_at<=clock_timestamp()
          ORDER BY until_at FOR UPDATE SKIP LOCKED LIMIT 100);
        SELECT count(*) INTO total FROM openturn_auth.throttles;
      ELSIF TG_TABLE_NAME='guest_sessions' THEN
        SELECT count(*) INTO total FROM openturn_auth.guest_sessions;
      ELSE
        SELECT count(*) INTO total FROM openturn_auth.sessions;
      END IF;
      IF total>=ceiling THEN
        RAISE EXCEPTION USING ERRCODE='53000',MESSAGE='Identity or budget capacity unavailable';
      END IF;
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION openturn_auth.guard_allocation() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION openturn_auth.guard_allocation() TO openturn_api;
    CREATE TRIGGER bounded_allocation BEFORE INSERT ON openturn_auth.throttles
      FOR EACH ROW EXECUTE FUNCTION openturn_auth.guard_allocation();
    CREATE TRIGGER bounded_allocation BEFORE INSERT ON openturn_auth.guest_sessions
      FOR EACH ROW EXECUTE FUNCTION openturn_auth.guard_allocation();
    CREATE TRIGGER bounded_allocation BEFORE INSERT ON openturn_auth.sessions
      FOR EACH ROW EXECUTE FUNCTION openturn_auth.guard_allocation();
    DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS(SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON openturn_auth.guest_creations FROM %I',r);
        END IF;
      END LOOP;
    END $$;
    """)


def downgrade():
    op.execute("""
    DROP TRIGGER bounded_allocation ON openturn_auth.sessions;
    DROP TRIGGER bounded_allocation ON openturn_auth.guest_sessions;
    DROP TRIGGER bounded_allocation ON openturn_auth.throttles;
    DROP FUNCTION openturn_auth.guard_allocation();
    DROP TABLE openturn_auth.guest_creations;
    DROP INDEX openturn_auth.throttles_expiry;
    ALTER TABLE openturn_auth.guest_receipts DROP COLUMN pool;
    ALTER TABLE openturn.command_receipts DROP COLUMN pool;
    """)
