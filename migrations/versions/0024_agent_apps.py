"""Let an app, such as one on a phone, get its own key when an administrator signs in and approves it."""
from alembic import op

revision = '0024'
down_revision = '0023'

# An app that was approved is a key like any other: the same table, list, limits, record and cancelling. What
# differs is that nobody ever sees the key itself. The app holds short access tokens for it, and a token that gets
# the next ones. Every token and code is random and only its digest is kept. As with keys, the web login reaches
# none of this except through functions that check the session, the code or the token for themselves.
SQL = """
CREATE TABLE openturn_auth.agent_apps (  -- A row: this business lets apps ask. No row, as at first: it does not.
  tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
  since timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,workspace_id),
  FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
CREATE TABLE openturn_auth.agent_codes (  -- An approval on its way back to the app, good once and for two minutes.
  digest text PRIMARY KEY CHECK (length(digest)=64),
  tenant_id uuid NOT NULL, workspace_id uuid NOT NULL,
  actor_id uuid NOT NULL REFERENCES openturn_auth.actors,
  name text NOT NULL, client text NOT NULL CHECK (length(client)=64),
  return_to text NOT NULL CHECK (length(return_to)<=2000), challenge text NOT NULL CHECK (length(challenge)=43),
  permissions text[] NOT NULL, key_ends timestamptz NOT NULL,
  expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '2 minutes',
  key_id uuid REFERENCES openturn_auth.agent_keys ON DELETE CASCADE,  -- Set once used.
  FOREIGN KEY (tenant_id,workspace_id) REFERENCES openturn.workspaces ON DELETE CASCADE
);
CREATE TABLE openturn_auth.agent_tokens (
  digest text PRIMARY KEY CHECK (length(digest)=64),
  key_id uuid NOT NULL REFERENCES openturn_auth.agent_keys ON DELETE CASCADE,
  client text NOT NULL CHECK (length(client)=64),
  refresh boolean NOT NULL,
  expires_at timestamptz NOT NULL,
  used_at timestamptz  -- When a refresh token was exchanged for the next.
);
CREATE INDEX agent_tokens_key ON openturn_auth.agent_tokens(key_id);
REVOKE ALL ON openturn_auth.agent_apps,openturn_auth.agent_codes,openturn_auth.agent_tokens FROM PUBLIC;
ALTER TABLE openturn_auth.agent_apps ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_apps FORCE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_codes FORCE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE openturn_auth.agent_tokens FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_agents ON openturn_auth.agent_apps TO CURRENT_USER USING (true) WITH CHECK (true);
CREATE POLICY owner_agents ON openturn_auth.agent_codes TO CURRENT_USER USING (true) WITH CHECK (true);
CREATE POLICY owner_agents ON openturn_auth.agent_tokens TO CURRENT_USER USING (true) WITH CHECK (true);

-- Whether any business here lets apps ask, which decides if the addresses they use answer at all.
CREATE FUNCTION openturn_auth.agent_apps_open()
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT EXISTS (SELECT FROM openturn_auth.agent_apps)
$$;

CREATE FUNCTION openturn_auth.agent_apps_shown(session text)
RETURNS TABLE (allowed boolean, key_ids uuid[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT EXISTS (SELECT FROM openturn_auth.agent_apps a
                 WHERE (a.tenant_id,a.workspace_id)=(admin.tenant_id,admin.workspace_id)),
    ARRAY(SELECT DISTINCT k.key_id FROM openturn_auth.agent_keys k JOIN openturn_auth.agent_tokens t USING (key_id)
          WHERE (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id))
  FROM openturn_auth.agent_admin(session) admin
$$;

-- Turning this off also cancels every app's key: whoever turns it off expects apps to stop.
CREATE FUNCTION openturn_auth.agent_apps_set(session text, allow boolean)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
BEGIN
  SELECT * INTO admin FROM openturn_auth.agent_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  IF allow IS NULL THEN RETURN 'invalid'; END IF;
  PERFORM pg_advisory_xact_lock(1330925619);  -- As when a key is made, so no approval slips in between.
  IF allow THEN
    INSERT INTO openturn_auth.agent_apps(tenant_id,workspace_id) VALUES (admin.tenant_id,admin.workspace_id)
      ON CONFLICT DO NOTHING;
  ELSE
    DELETE FROM openturn_auth.agent_apps a WHERE (a.tenant_id,a.workspace_id)=(admin.tenant_id,admin.workspace_id);
  END IF;
  IF NOT FOUND THEN RETURN 'ok'; END IF;  -- It already was.
  IF NOT allow THEN
    DELETE FROM openturn_auth.agent_codes c
      WHERE (c.tenant_id,c.workspace_id)=(admin.tenant_id,admin.workspace_id) AND c.key_id IS NULL;
    WITH gone AS (
      UPDATE openturn_auth.agent_keys k SET cancelled_at=clock_timestamp()
        WHERE (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id) AND k.cancelled_at IS NULL
          AND EXISTS (SELECT FROM openturn_auth.agent_tokens t WHERE t.key_id=k.key_id)
        RETURNING k.key_id,k.name,k.permissions,k.expires_at)
    INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,before)
      SELECT admin.tenant_id,admin.workspace_id,g.key_id,g.name,admin.actor_id,'key-cancelled',
        jsonb_build_object('permissions',g.permissions,'expiresAt',floor(extract(epoch FROM g.expires_at)*1000))
      FROM gone g;
  END IF;
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action)
    VALUES (admin.tenant_id,admin.workspace_id,gen_random_uuid(),'',admin.actor_id,
      CASE WHEN allow THEN 'apps-on' ELSE 'apps-off' END);
  RETURN 'ok';
END $$;

CREATE FUNCTION openturn_auth.agent_app_approve(session text, code text, app_name text, app_client text,
  return_address text, code_challenge text, ends timestamptz, allowed text[])
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
BEGIN
  SELECT * INTO admin FROM openturn_auth.agent_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  IF app_name IS NULL OR app_name<>btrim(app_name) OR length(app_name) NOT BETWEEN 1 AND 60
     OR app_name ~ '[[:cntrl:]]' OR length(code) IS DISTINCT FROM 64 OR length(app_client) IS DISTINCT FROM 64
     OR return_address IS NULL OR length(return_address)>2000 OR length(code_challenge) IS DISTINCT FROM 43
     OR ends IS NULL OR ends<=clock_timestamp() OR ends>clock_timestamp()+interval '366 days'
     OR allowed IS NULL OR NOT allowed IN (ARRAY['read'],ARRAY['read','manage'],ARRAY['read','staff'],
                                           ARRAY['read','manage','staff'])
     OR ('staff'=ANY(allowed) AND NOT EXISTS (SELECT FROM openturn_auth.team_admin(session))) THEN
    RETURN 'invalid';
  END IF;
  PERFORM pg_advisory_xact_lock(1330925619);
  IF NOT EXISTS (SELECT FROM openturn_auth.agent_apps a
                 WHERE (a.tenant_id,a.workspace_id)=(admin.tenant_id,admin.workspace_id)) THEN
    RETURN 'off';
  END IF;
  DELETE FROM openturn_auth.agent_codes c WHERE c.expires_at<clock_timestamp()-interval '1 day';
  -- An approval on its way counts as the key it is about to become.
  IF (SELECT count(*) FROM openturn_auth.agent_keys k
      WHERE (k.tenant_id,k.workspace_id)=(admin.tenant_id,admin.workspace_id)
        AND k.cancelled_at IS NULL AND k.expires_at>clock_timestamp())
     +(SELECT count(*) FROM openturn_auth.agent_codes c
      WHERE (c.tenant_id,c.workspace_id)=(admin.tenant_id,admin.workspace_id)
        AND c.key_id IS NULL AND c.expires_at>clock_timestamp())>=20 THEN
    RETURN 'full';
  END IF;
  INSERT INTO openturn_auth.agent_codes(digest,tenant_id,workspace_id,actor_id,name,client,return_to,challenge,
                                        permissions,key_ends)
    VALUES (code,admin.tenant_id,admin.workspace_id,admin.actor_id,app_name,app_client,return_address,code_challenge,
            allowed,ends);
  RETURN 'ok';
END $$;

-- New tokens for a key: an hour of access, never past the key's own end, and a refresh token that lasts as long.
CREATE FUNCTION openturn_auth.agent_tokens_give(k openturn_auth.agent_keys, app_client text, access text, renewal text)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  until timestamptz := least(k.expires_at,clock_timestamp()+interval '1 hour');
BEGIN
  INSERT INTO openturn_auth.agent_tokens(digest,key_id,client,refresh,expires_at)
    VALUES (access,k.key_id,app_client,false,until), (renewal,k.key_id,app_client,true,k.expires_at);
  RETURN greatest(1,floor(extract(epoch FROM until-clock_timestamp())))::integer;
END $$;

-- An old code or token used again means someone may have copied it, so the app's key stops. The record names no
-- account: nobody did this, and naming one would wait for it while holding the key, against the order of locks.
CREATE FUNCTION openturn_auth.agent_app_stop(target uuid)
RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH gone AS (
    UPDATE openturn_auth.agent_keys k SET cancelled_at=clock_timestamp()
      WHERE k.key_id=target AND k.cancelled_at IS NULL
      RETURNING k.*)
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,before)
    SELECT g.tenant_id,g.workspace_id,g.key_id,g.name,NULL,'app-stopped',
      jsonb_build_object('permissions',g.permissions,'expiresAt',floor(extract(epoch FROM g.expires_at)*1000))
    FROM gone g
$$;

CREATE FUNCTION openturn_auth.agent_code_use(code text, app_client text, return_address text, code_challenge text,
  new_key uuid, new_digest text, access text, renewal text)
RETURNS TABLE (seconds integer, permissions text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
  c openturn_auth.agent_codes;
  k openturn_auth.agent_keys;
BEGIN
  -- The account before anything else, as everywhere: adding the key and its record needs it.
  PERFORM FROM openturn_auth.actors a WHERE a.actor_id=(SELECT u.actor_id FROM openturn_auth.agent_codes u WHERE u.digest=code)
    FOR KEY SHARE;
  SELECT * INTO c FROM openturn_auth.agent_codes WHERE digest=code FOR UPDATE;
  IF NOT FOUND OR (c.client,c.return_to,c.challenge) IS DISTINCT FROM (app_client,return_address,code_challenge) THEN
    RETURN;
  END IF;
  IF c.key_id IS NOT NULL THEN
    PERFORM openturn_auth.agent_app_stop(c.key_id);
    RETURN;
  END IF;
  IF c.expires_at<=clock_timestamp() OR c.key_ends<=clock_timestamp() THEN RETURN; END IF;
  INSERT INTO openturn_auth.agent_keys(key_id,tenant_id,workspace_id,actor_id,name,digest,expires_at,permissions)
    VALUES (new_key,c.tenant_id,c.workspace_id,c.actor_id,c.name,new_digest,c.key_ends,c.permissions) RETURNING * INTO k;
  IF NOT openturn_auth.agent_working(k) THEN  -- Whoever approved it is no longer an administrator.
    DELETE FROM openturn_auth.agent_keys d WHERE d.key_id=new_key;
    RETURN;
  END IF;
  UPDATE openturn_auth.agent_codes u SET key_id=new_key WHERE u.digest=code;
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,after)
    VALUES (k.tenant_id,k.workspace_id,k.key_id,k.name,k.actor_id,'app-connected',
      jsonb_build_object('permissions',k.permissions,'expiresAt',floor(extract(epoch FROM k.expires_at)*1000)));
  RETURN QUERY SELECT openturn_auth.agent_tokens_give(k,app_client,access,renewal), k.permissions;
END $$;

CREATE FUNCTION openturn_auth.agent_token_renew(old text, app_client text, access text, renewal text)
RETURNS TABLE (seconds integer, permissions text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
  k openturn_auth.agent_keys;
  held openturn_auth.agent_tokens;
BEGIN
  -- The key first, as in every request that uses it; then the token, read again now that nothing else can use it.
  SELECT a.* INTO k FROM openturn_auth.agent_keys a
    WHERE a.key_id=(SELECT t.key_id FROM openturn_auth.agent_tokens t WHERE t.digest=old AND t.refresh AND t.client=app_client)
    FOR UPDATE;
  IF NOT FOUND OR NOT openturn_auth.agent_working(k) THEN RETURN; END IF;
  SELECT * INTO held FROM openturn_auth.agent_tokens WHERE digest=old FOR UPDATE;
  IF NOT FOUND THEN RETURN; END IF;
  -- An app may ask twice at once, or not hear the first answer. A minute allows for that.
  IF held.used_at<clock_timestamp()-interval '1 minute' THEN
    PERFORM openturn_auth.agent_app_stop(k.key_id);
    RETURN;
  END IF;
  UPDATE openturn_auth.agent_tokens t SET used_at=coalesce(t.used_at,clock_timestamp()) WHERE t.digest=old;
  -- Used refresh tokens stay for 30 days, so one that turns up late is still recognised.
  DELETE FROM openturn_auth.agent_tokens t WHERE t.key_id=k.key_id
    AND (NOT t.refresh AND t.expires_at<=clock_timestamp() OR t.used_at<clock_timestamp()-interval '30 days');
  RETURN QUERY SELECT openturn_auth.agent_tokens_give(k,app_client,access,renewal), k.permissions;
END $$;

-- The key an access token stands for, by the digest every other function knows it by.
CREATE FUNCTION openturn_auth.agent_token_key(access text)
RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT k.digest FROM openturn_auth.agent_tokens t JOIN openturn_auth.agent_keys k USING (key_id)
  WHERE t.digest=access AND NOT t.refresh AND t.expires_at>clock_timestamp()
$$;
"""
PRIVATE = ('agent_tokens_give(openturn_auth.agent_keys,text,text,text)', 'agent_app_stop(uuid)')
FUNCTIONS = ('agent_apps_open()', 'agent_apps_shown(text)', 'agent_apps_set(text,boolean)',
             'agent_app_approve(text,text,text,text,text,text,timestamptz,text[])',
             'agent_code_use(text,text,text,text,uuid,text,text,text)', 'agent_token_renew(text,text,text,text)',
             'agent_token_key(text)')
TABLES = 'openturn_auth.agent_apps,openturn_auth.agent_codes,openturn_auth.agent_tokens'


def upgrade():
    op.execute(SQL)
    for function in (*PRIVATE, *FUNCTIONS):
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
    for function in FUNCTIONS:
        op.execute(f'GRANT EXECUTE ON FUNCTION openturn_auth.{function} TO openturn_api')
    op.execute(f"""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn_auth FROM %I',r);
          EXECUTE format('REVOKE ALL ON {TABLES} FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    # The version before knows nothing of apps, and would show their keys as ones somebody holds.
    op.execute("""UPDATE openturn_auth.agent_keys k SET cancelled_at=clock_timestamp() WHERE k.cancelled_at IS NULL
        AND EXISTS (SELECT FROM openturn_auth.agent_tokens t WHERE t.key_id=k.key_id)""")
    for function in (*reversed(FUNCTIONS), *reversed(PRIVATE)):
        op.execute(f'DROP FUNCTION openturn_auth.{function}')
    op.execute(f'DROP TABLE {TABLES}')
