"""Let an administrator make a key that can also change services, bays and hours, and record what it changes."""
from alembic import op

revision = '0022'
down_revision = '0021'

# Making a key, as revision 0021 wrote it. {argument} and {permissions} are what this revision adds.
CREATE = """
CREATE FUNCTION openturn_auth.agent_key_create(session text, new_key uuid, new_name text, new_digest text,
                                               ends timestamptz{argument})
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
BEGIN
  SELECT * INTO admin FROM openturn_auth.agent_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  IF new_name IS NULL OR new_name<>btrim(new_name) OR length(new_name) NOT BETWEEN 1 AND 60
     OR new_name ~ '[[:cntrl:]]' OR length(new_digest) IS DISTINCT FROM 64
     OR ends IS NULL OR ends<=clock_timestamp() OR ends>clock_timestamp()+interval '366 days'{check} THEN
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
  INSERT INTO openturn_auth.agent_keys(key_id,tenant_id,workspace_id,actor_id,name,digest,expires_at,permissions)
    VALUES (new_key,admin.tenant_id,admin.workspace_id,admin.actor_id,new_name,new_digest,ends,{permissions});
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,after)
    VALUES (admin.tenant_id,admin.workspace_id,new_key,new_name,admin.actor_id,'key-created',
      jsonb_build_object('permissions',{permissions},'expiresAt',floor(extract(epoch FROM ends)*1000)));
  RETURN 'ok';
END $$;
"""
BEFORE = CREATE.format(argument='', check='', permissions="ARRAY['read']")
AFTER = CREATE.format(argument=', allowed text[]', permissions='allowed', check="""
     OR allowed IS NULL OR NOT allowed IN (ARRAY['read'],ARRAY['read','manage'])""")

SQL = """
-- Puts one change on the business's record. The key proves itself, and that it was made to change things.
CREATE FUNCTION openturn_auth.agent_change_note(secret text, what text, old jsonb, new jsonb)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,before,after)
    SELECT k.tenant_id,k.workspace_id,k.key_id,k.name,k.actor_id,what,old,new FROM openturn_auth.agent_keys k
    WHERE k.digest=secret AND 'manage'=ANY(k.permissions) AND openturn_auth.agent_working(k)
      AND what IN ('service-added','service-changed','service-removed','bay-added','bay-changed','bay-removed',
                   'hours-changed');
  RETURN FOUND;
END $$;
"""
OLD = 'agent_key_create(text,uuid,text,text,timestamptz)'
NEW = 'agent_key_create(text,uuid,text,text,timestamptz,text[])'
ADDED = ('agent_change_note(text,text,jsonb,jsonb)',)


def allow(*functions):
    for function in functions:
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
        op.execute(f'GRANT EXECUTE ON FUNCTION openturn_auth.{function} TO openturn_api')
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn_auth FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def upgrade():
    # Counts changes to services, bays and hours, whoever makes them, and nothing else. It only grows.
    op.execute('ALTER TABLE openturn.workspaces ADD COLUMN settings_version bigint NOT NULL DEFAULT 0 '
               'CHECK (settings_version>=0)')
    op.execute(f'DROP FUNCTION openturn_auth.{OLD}')
    op.execute(AFTER)
    op.execute(SQL)
    allow(NEW, *ADDED)


def downgrade():
    for function in (*ADDED, NEW):
        op.execute(f'DROP FUNCTION openturn_auth.{function}')
    op.execute(BEFORE)
    allow(OLD)
    op.execute('ALTER TABLE openturn.workspaces DROP COLUMN settings_version')
    # The version before cannot use the permission to change things. A key must not get it back unasked later.
    op.execute("UPDATE openturn_auth.agent_keys SET permissions='{read}'")
