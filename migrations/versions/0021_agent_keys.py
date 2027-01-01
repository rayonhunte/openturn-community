"""Let an administrator give an outside agent a key that can read the business, and cancel it."""
from alembic import op

revision = '0021'
down_revision = '0020'

# As with staff accounts, the web login cannot read or write a key or the record of changes. It may only call
# these functions, which run with the owner's rights. The ones that take a session prove for themselves that it
# belongs to an administrator who passed two steps; the ones that take a key's digest answer only for a key that
# still works: not cancelled, not ended, and made by someone who is still an administrator of that business.
SQL = """
CREATE TABLE openturn_auth.agent_keys (
  key_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
  actor_id uuid NOT NULL REFERENCES openturn_auth.actors,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 60 AND name=btrim(name) AND name !~ '[[:cntrl:]]'),
  digest text NOT NULL UNIQUE CHECK (length(digest)=64),
  -- Later versions add keys that can change things. A key never gains what it was not made with.
  permissions text[] NOT NULL DEFAULT '{read}' CHECK ('read'=ANY(permissions)
    AND permissions <@ ARRAY['read','manage','staff']),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL,
  last_used_at timestamptz,
  cancelled_at timestamptz,
  FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE,
  CHECK (expires_at>created_at AND expires_at<=created_at+interval '367 days')
);
CREATE INDEX agent_keys_workspace ON openturn_auth.agent_keys(tenant_id,workspace_id);
CREATE TABLE openturn_auth.agent_changes (
  change_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
  at timestamptz NOT NULL DEFAULT clock_timestamp(),
  key_id uuid NOT NULL, key_name text NOT NULL,  -- Kept as written: the record outlives the key.
  actor_id uuid REFERENCES openturn_auth.actors,  -- Nobody signed in: the server's operator.
  action text NOT NULL CHECK (action ~ '^[a-z][a-z-]{1,39}$'),
  before jsonb, after jsonb,
  FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
CREATE INDEX agent_changes_workspace ON openturn_auth.agent_changes(tenant_id,workspace_id,change_id);
-- The cleanup jobs already record their runs. Sending did not: one row, overwritten by each run that finishes.
CREATE TABLE openturn.job_successes (
  job text PRIMARY KEY CHECK (job='messages'),
  at timestamptz NOT NULL
);
REVOKE ALL ON openturn_auth.agent_keys,openturn_auth.agent_changes,openturn.job_successes FROM PUBLIC;
ALTER TABLE openturn_auth.agent_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_changes FORCE ROW LEVEL SECURITY;
ALTER TABLE openturn.job_successes ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn.job_successes FORCE ROW LEVEL SECURITY;
-- Row security is forced on the owner too, and an owner that may not bypass it would see nothing.
CREATE POLICY owner_agents ON openturn_auth.agent_keys TO CURRENT_USER USING (true) WITH CHECK (true);
CREATE POLICY owner_agents ON openturn_auth.agent_changes TO CURRENT_USER USING (true) WITH CHECK (true);
CREATE POLICY owner_agents ON openturn.job_successes FOR SELECT TO CURRENT_USER USING (true);
CREATE POLICY owner_agents ON openturn.cleanup_runs FOR SELECT TO CURRENT_USER USING (true);
GRANT SELECT,INSERT,UPDATE ON openturn.job_successes TO openturn_notifier;
CREATE POLICY notifier_success ON openturn.job_successes TO openturn_notifier USING (true) WITH CHECK (true);

CREATE FUNCTION openturn_auth.agent_admin(session text)
RETURNS TABLE (actor_id uuid, tenant_id uuid, workspace_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT s.actor_id, s.tenant_id, s.workspace_id
  FROM openturn_auth.sessions s
  JOIN openturn_auth.actors a ON a.actor_id=s.actor_id
  JOIN openturn_auth.memberships m ON (m.actor_id,m.tenant_id,m.workspace_id)=(s.actor_id,s.tenant_id,s.workspace_id)
  WHERE s.digest=session AND s.expires_at>clock_timestamp() AND s.aal='aal2' AND jsonb_array_length(s.factors)>0
    AND a.enabled AND m.role='admin'
$$;

CREATE FUNCTION openturn_auth.agent_working(k openturn_auth.agent_keys)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT k.cancelled_at IS NULL AND k.expires_at>clock_timestamp() AND EXISTS (
    SELECT FROM openturn_auth.actors a
    JOIN openturn_auth.memberships m ON m.actor_id=a.actor_id
    WHERE a.actor_id=k.actor_id AND a.enabled AND m.role='admin'
      AND (m.tenant_id,m.workspace_id)=(k.tenant_id,k.workspace_id))
$$;

CREATE FUNCTION openturn_auth.agent_keys_shown(session text)
RETURNS TABLE (key_id uuid, name text, permissions text[], created_at timestamptz, expires_at timestamptz,
               last_used_at timestamptz, mine boolean, state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT k.key_id, k.name, k.permissions, k.created_at, k.expires_at, k.last_used_at, k.actor_id=admin.actor_id,
    CASE WHEN k.expires_at<=clock_timestamp() THEN 'ended'
         WHEN openturn_auth.agent_working(k) THEN 'working' ELSE 'stopped' END
  FROM openturn_auth.agent_admin(session) admin
  JOIN openturn_auth.agent_keys k ON (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id)
  WHERE k.cancelled_at IS NULL AND k.expires_at>clock_timestamp()-interval '30 days'
  ORDER BY k.created_at DESC, k.key_id
$$;

CREATE FUNCTION openturn_auth.agent_changes_shown(session text)
RETURNS TABLE (at timestamptz, key_name text, action text, before jsonb, after jsonb, who text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.at, r.key_name, r.action, r.before, r.after,
    CASE WHEN r.actor_id IS NULL THEN 'operator' WHEN r.actor_id=admin.actor_id THEN 'me' ELSE 'other' END
  FROM openturn_auth.agent_admin(session) admin
  JOIN openturn_auth.agent_changes r ON (r.tenant_id,r.workspace_id)=(admin.tenant_id,admin.workspace_id)
  ORDER BY r.change_id DESC LIMIT 100
$$;

CREATE FUNCTION openturn_auth.agent_key_create(session text, new_key uuid, new_name text, new_digest text,
                                               ends timestamptz)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
BEGIN
  SELECT * INTO admin FROM openturn_auth.agent_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  IF new_name IS NULL OR new_name<>btrim(new_name) OR length(new_name) NOT BETWEEN 1 AND 60
     OR new_name ~ '[[:cntrl:]]' OR length(new_digest) IS DISTINCT FROM 64
     OR ends IS NULL OR ends<=clock_timestamp() OR ends>clock_timestamp()+interval '366 days' THEN
    RETURN 'invalid';
  END IF;
  PERFORM pg_advisory_xact_lock(1330925619);  -- Counting and adding are one step.
  DELETE FROM openturn_auth.agent_keys k
    WHERE coalesce(k.cancelled_at,k.expires_at)<clock_timestamp()-interval '1 year';
  DELETE FROM openturn_auth.agent_changes r WHERE r.at<clock_timestamp()-interval '1 year';
  IF (SELECT count(*) FROM openturn_auth.agent_keys k
      WHERE (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id)
        AND k.cancelled_at IS NULL AND k.expires_at>clock_timestamp())>=20 THEN
    RETURN 'full';
  END IF;
  INSERT INTO openturn_auth.agent_keys(key_id,tenant_id,workspace_id,actor_id,name,digest,expires_at)
    VALUES (new_key,admin.tenant_id,admin.workspace_id,admin.actor_id,new_name,new_digest,ends);
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,after)
    VALUES (admin.tenant_id,admin.workspace_id,new_key,new_name,admin.actor_id,'key-created',
      jsonb_build_object('permissions',ARRAY['read'],'expiresAt',floor(extract(epoch FROM ends)*1000)));
  RETURN 'ok';
END $$;

CREATE FUNCTION openturn_auth.agent_key_cancel(session text, target uuid)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
  found_key record;
BEGIN
  SELECT * INTO admin FROM openturn_auth.agent_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  UPDATE openturn_auth.agent_keys k SET cancelled_at=clock_timestamp()
    WHERE k.key_id=target AND k.cancelled_at IS NULL
      AND (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id)
    RETURNING k.name, k.permissions, k.expires_at INTO found_key;
  IF NOT FOUND THEN RETURN 'missing'; END IF;
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,before)
    VALUES (admin.tenant_id,admin.workspace_id,target,found_key.name,admin.actor_id,'key-cancelled',
      jsonb_build_object('permissions',found_key.permissions,
                         'expiresAt',floor(extract(epoch FROM found_key.expires_at)*1000)));
  RETURN 'ok';
END $$;

-- Whose key this is, without waiting for anything: the caller locks the account and its role before the key.
CREATE FUNCTION openturn_auth.agent_key_owner(secret text)
RETURNS TABLE (actor_id uuid, tenant_id uuid, workspace_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT k.actor_id, k.tenant_id, k.workspace_id FROM openturn_auth.agent_keys k
  WHERE k.digest=secret AND openturn_auth.agent_working(k)
$$;

-- Holds the key until the request ends, so a cancellation waits for a request in progress and stops the next.
CREATE FUNCTION openturn_auth.agent_key_use(secret text)
RETURNS TABLE (key_id uuid, permissions text[], expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
  k openturn_auth.agent_keys;
BEGIN
  SELECT * INTO k FROM openturn_auth.agent_keys WHERE digest=secret FOR UPDATE;
  IF NOT FOUND OR NOT openturn_auth.agent_working(k) THEN RETURN; END IF;
  IF k.last_used_at IS NULL OR k.last_used_at<clock_timestamp()-interval '1 minute' THEN
    UPDATE openturn_auth.agent_keys a SET last_used_at=clock_timestamp() WHERE a.key_id=k.key_id;
  END IF;
  RETURN QUERY SELECT k.key_id, k.permissions, k.expires_at;
END $$;

CREATE FUNCTION openturn_auth.agent_keys_exist()
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT EXISTS (SELECT FROM openturn_auth.agent_keys k WHERE openturn_auth.agent_working(k))
$$;

-- When each background job last finished. Times only: these runs serve the whole install.
CREATE FUNCTION openturn_auth.agent_jobs()
RETURNS TABLE (job text, at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.job, max(r.finished_at) FROM openturn.cleanup_runs r WHERE r.status='succeeded' GROUP BY r.job
  UNION ALL SELECT s.job, s.at FROM openturn.job_successes s
$$;
"""
PRIVATE = ('agent_admin(text)', 'agent_working(openturn_auth.agent_keys)')
FUNCTIONS = ('agent_keys_shown(text)', 'agent_changes_shown(text)',
             'agent_key_create(text,uuid,text,text,timestamptz)', 'agent_key_cancel(text,uuid)',
             'agent_key_owner(text)', 'agent_key_use(text)', 'agent_keys_exist()', 'agent_jobs()')


def upgrade():
    op.execute(SQL)
    for function in (*PRIVATE, *FUNCTIONS):
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
    for function in FUNCTIONS:
        op.execute(f'GRANT EXECUTE ON FUNCTION openturn_auth.{function} TO openturn_api')
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn_auth FROM %I',r);
          EXECUTE format('REVOKE ALL ON openturn_auth.agent_keys,openturn_auth.agent_changes,
            openturn.job_successes FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    for function in (*reversed(FUNCTIONS), *reversed(PRIVATE)):
        op.execute(f'DROP FUNCTION openturn_auth.{function}')
    op.execute("""DROP POLICY owner_agents ON openturn.cleanup_runs;
                  DROP TABLE openturn.job_successes;
                  DROP TABLE openturn_auth.agent_changes;
                  DROP TABLE openturn_auth.agent_keys""")
