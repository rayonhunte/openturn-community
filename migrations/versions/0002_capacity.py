"""Reservation intervals, occupancy and final-state consistency."""
from alembic import op

revision = "0002"
down_revision = "0001"

SQL = """
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE openturn.reservations (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  reservation_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  resource_id varchar(100),
  planned_interval tstzrange NOT NULL,
  reserved_duration_minutes integer NOT NULL CHECK (reserved_duration_minutes BETWEEN 10 AND 120),
  holds_capacity boolean NOT NULL,
  PRIMARY KEY (tenant_id, workspace_id, reservation_id),
  UNIQUE (tenant_id, workspace_id, ticket_id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces,
  FOREIGN KEY (tenant_id, workspace_id, ticket_id) REFERENCES openturn.tickets,
  FOREIGN KEY (tenant_id, workspace_id, resource_id) REFERENCES openturn.resources,
  CHECK (NOT holds_capacity OR resource_id IS NOT NULL),
  CHECK (NOT isempty(planned_interval) AND NOT lower_inf(planned_interval)
    AND NOT upper_inf(planned_interval) AND isfinite(lower(planned_interval))
    AND isfinite(upper(planned_interval)) AND lower_inc(planned_interval)
    AND NOT upper_inc(planned_interval) AND lower(planned_interval) < upper(planned_interval)
    AND upper(planned_interval) - lower(planned_interval) = reserved_duration_minutes * interval '1 minute'
    AND date_trunc('milliseconds', lower(planned_interval)) = lower(planned_interval)
    AND date_trunc('milliseconds', upper(planned_interval)) = upper(planned_interval)),
  CONSTRAINT reservations_no_overlap EXCLUDE USING gist (
    tenant_id WITH =, workspace_id WITH =, resource_id WITH =, planned_interval WITH &&
  ) WHERE (holds_capacity)
);
CREATE INDEX reservations_resource ON openturn.reservations (tenant_id, workspace_id, resource_id);
CREATE TABLE openturn.active_sessions (
  tenant_id uuid NOT NULL,
  workspace_id uuid NOT NULL,
  active_session_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  resource_id varchar(100) NOT NULL,
  released_at timestamptz(3),
  release_reason text CHECK (release_reason IN ('completed','cancelled')),
  PRIMARY KEY (tenant_id, workspace_id, active_session_id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES openturn.workspaces,
  FOREIGN KEY (tenant_id, workspace_id, ticket_id) REFERENCES openturn.tickets,
  FOREIGN KEY (tenant_id, workspace_id, resource_id) REFERENCES openturn.resources,
  CHECK ((released_at IS NULL) = (release_reason IS NULL)),
  CHECK (released_at IS NULL OR isfinite(released_at))
);
CREATE UNIQUE INDEX active_sessions_one_open_per_resource
  ON openturn.active_sessions (tenant_id, workspace_id, resource_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX active_sessions_one_open_per_ticket
  ON openturn.active_sessions (tenant_id, workspace_id, ticket_id) WHERE released_at IS NULL;
CREATE INDEX sessions_ticket ON openturn.active_sessions (tenant_id, workspace_id, ticket_id);
CREATE INDEX sessions_resource ON openturn.active_sessions (tenant_id, workspace_id, resource_id);

CREATE FUNCTION openturn.check_ticket(p_tenant uuid, p_workspace uuid, p_ticket uuid)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, openturn AS $$
DECLARE t openturn.tickets%ROWTYPE; r openturn.reservations%ROWTYPE; n integer; a integer;
BEGIN
  SELECT * INTO t FROM openturn.tickets
    WHERE tenant_id=p_tenant AND workspace_id=p_workspace AND ticket_id=p_ticket;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT * INTO r FROM openturn.reservations
    WHERE tenant_id=p_tenant AND workspace_id=p_workspace AND ticket_id=p_ticket;
  IF FOUND THEN
    IF r.reserved_duration_minutes <> greatest(t.duration_minutes,10)
       OR (r.resource_id IS NULL AND (r.holds_capacity OR t.kind <> 'walkin')) THEN
      RAISE EXCEPTION 'Invalid reservation snapshot' USING ERRCODE='23514';
    END IF;
  ELSIF t.kind = 'appointment' THEN
    RAISE EXCEPTION 'Appointment requires a reservation' USING ERRCODE='23514';
  END IF;
  SELECT count(*) INTO n FROM openturn.reservations
    WHERE tenant_id=p_tenant AND workspace_id=p_workspace AND ticket_id=p_ticket AND holds_capacity;
  SELECT count(*) INTO a FROM openturn.active_sessions
    WHERE tenant_id=p_tenant AND workspace_id=p_workspace AND ticket_id=p_ticket AND released_at IS NULL;
  IF t.kind='appointment' AND t.status IN ('booked','waiting') THEN
    IF n<>1 OR a<>0 OR r.resource_id IS DISTINCT FROM t.lane_id THEN
      RAISE EXCEPTION 'Pending appointment requires its reservation' USING ERRCODE='23514';
    END IF;
  ELSIF t.status IN ('called','serving') THEN
    IF n<>0 OR a<>1 OR NOT EXISTS (
      SELECT 1 FROM openturn.active_sessions WHERE tenant_id=p_tenant AND workspace_id=p_workspace
        AND ticket_id=p_ticket AND released_at IS NULL AND resource_id=t.lane_id
    ) THEN
      RAISE EXCEPTION 'Active ticket requires matching occupancy' USING ERRCODE='23514';
    END IF;
  ELSIF n<>0 OR a<>0 THEN
    RAISE EXCEPTION 'Inactive ticket cannot hold capacity' USING ERRCODE='23514';
  END IF;
END $$;

CREATE FUNCTION openturn.validate_ticket_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, openturn AS $$
BEGIN
  IF TG_OP <> 'INSERT' THEN
    PERFORM openturn.check_ticket(OLD.tenant_id, OLD.workspace_id, OLD.ticket_id);
  END IF;
  IF TG_OP <> 'DELETE' THEN
    PERFORM openturn.check_ticket(NEW.tenant_id, NEW.workspace_id, NEW.ticket_id);
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER ticket_consistency AFTER INSERT OR UPDATE OR DELETE ON openturn.tickets
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION openturn.validate_ticket_change();
CREATE CONSTRAINT TRIGGER reservation_consistency AFTER INSERT OR UPDATE OR DELETE ON openturn.reservations
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION openturn.validate_ticket_change();
CREATE CONSTRAINT TRIGGER occupancy_consistency AFTER INSERT OR UPDATE OR DELETE ON openturn.active_sessions
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION openturn.validate_ticket_change();
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    op.execute("DROP TRIGGER ticket_consistency ON openturn.tickets")
    op.execute("DROP TABLE openturn.active_sessions, openturn.reservations")
    op.execute("DROP FUNCTION openturn.validate_ticket_change()")
    op.execute("DROP FUNCTION openturn.check_ticket(uuid,uuid,uuid)")
    # btree_gist may be shared; deliberately leave it installed.
