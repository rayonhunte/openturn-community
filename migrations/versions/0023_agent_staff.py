"""Let an administrator make a key that can also list, add and turn off staff accounts, never administrators."""
from alembic import op

revision = '0023'
down_revision = '0022'

# Making a key, as revision 0022 wrote it. {check} is what this revision widens.
CREATE = """
CREATE FUNCTION openturn_auth.agent_key_create(session text, new_key uuid, new_name text, new_digest text,
                                               ends timestamptz, allowed text[])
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
    VALUES (new_key,admin.tenant_id,admin.workspace_id,admin.actor_id,new_name,new_digest,ends,allowed);
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,after)
    VALUES (admin.tenant_id,admin.workspace_id,new_key,new_name,admin.actor_id,'key-created',
      jsonb_build_object('permissions',allowed,'expiresAt',floor(extract(epoch FROM ends)*1000)));
  RETURN 'ok';
END $$;
"""
BEFORE = CREATE.format(check="""
     OR allowed IS NULL OR NOT allowed IN (ARRAY['read'],ARRAY['read','manage'])""")
AFTER = CREATE.format(check="""
     OR allowed IS NULL OR NOT allowed IN (ARRAY['read'],ARRAY['read','manage'],ARRAY['read','staff'],
                                           ARRAY['read','manage','staff'])
     -- Only built-in accounts can be managed here, so only their administrators may give this out.
     OR ('staff'=ANY(allowed) AND NOT EXISTS (SELECT FROM openturn_auth.team_admin(session)))""")

# As with every agent function, the key proves itself by its digest, and here also that it was made for staff.
# Administrators are never returned and never changed. No function here makes, returns or takes a password link.
SQL = """
CREATE FUNCTION openturn_auth.agent_staff_key(secret text)
RETURNS SETOF openturn_auth.agent_keys
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT k.* FROM openturn_auth.agent_keys k
  WHERE k.digest=secret AND 'staff'=ANY(k.permissions) AND openturn_auth.agent_working(k)
$$;

CREATE FUNCTION openturn_auth.agent_staff_list(secret text)
RETURNS TABLE (member uuid, email text, enabled boolean, password_set boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT i.account_id, i.email, i.enabled, i.password IS NOT NULL
  FROM openturn_auth.agent_staff_key(secret) k
  JOIN openturn_auth.memberships m ON (m.tenant_id,m.workspace_id)=(k.tenant_id,k.workspace_id) AND m.role='staff'
  JOIN openturn_auth.actors a ON a.actor_id=m.actor_id AND a.issuer='urn:openturn:accounts'
  JOIN openturn_identity.accounts i ON i.account_id=a.subject
  ORDER BY i.email
$$;

-- Whose sign-in a change will touch, so the caller can lock it and the key's maker in one order. Nobody when the
-- key may not, so a request that will be refused never makes anyone wait.
CREATE FUNCTION openturn_auth.agent_staff_actor(secret text, target uuid)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT a.actor_id FROM openturn_auth.agent_staff_key(secret) k
  JOIN openturn_auth.memberships m ON (m.tenant_id,m.workspace_id)=(k.tenant_id,k.workspace_id) AND m.role='staff'
  JOIN openturn_auth.actors a ON a.actor_id=m.actor_id AND a.issuer='urn:openturn:accounts' AND a.subject=target
$$;

-- The new account has no password and no link: an administrator makes the link on the Team page.
CREATE FUNCTION openturn_auth.agent_staff_add(secret text, target uuid, new_email text)
RETURNS TABLE (outcome text, member uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
  k openturn_auth.agent_keys;
  held record;
  added uuid := gen_random_uuid();
BEGIN
  SELECT * INTO k FROM openturn_auth.agent_staff_key(secret);
  IF NOT FOUND THEN RETURN QUERY SELECT 'denied', NULL::uuid; RETURN; END IF;
  IF new_email IS NULL OR target IS NULL THEN RETURN QUERY SELECT 'invalid', NULL::uuid; RETURN; END IF;
  INSERT INTO openturn_identity.accounts(account_id,email) VALUES (target,new_email) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN
    SELECT i.account_id, i.enabled INTO held FROM openturn_identity.accounts i
      JOIN openturn_auth.actors a ON a.issuer='urn:openturn:accounts' AND a.subject=i.account_id
      JOIN openturn_auth.memberships m ON m.actor_id=a.actor_id AND m.role='staff'
      WHERE i.email=new_email AND (m.tenant_id,m.workspace_id)=(k.tenant_id,k.workspace_id);
    -- Someone else's account, or an administrator's, is only ever "in use".
    IF NOT FOUND THEN RETURN QUERY SELECT 'exists', NULL::uuid; RETURN; END IF;
    RETURN QUERY SELECT CASE WHEN held.enabled THEN 'already' ELSE 'off' END, held.account_id;
    RETURN;
  END IF;
  INSERT INTO openturn_auth.actors(actor_id,issuer,subject,enabled) VALUES (added,'urn:openturn:accounts',target,true);
  INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
    VALUES (added,k.tenant_id,k.workspace_id,'staff');
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,after)
    VALUES (k.tenant_id,k.workspace_id,k.key_id,k.name,k.actor_id,'staff-added',
      jsonb_build_object('name',new_email,'active',true));
  RETURN QUERY SELECT 'ok', target;
END $$;

CREATE FUNCTION openturn_auth.agent_staff_off(secret text, target uuid)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  k openturn_auth.agent_keys;
  member_actor uuid;
  member record;
BEGIN
  SELECT * INTO k FROM openturn_auth.agent_staff_key(secret);
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  SELECT a.actor_id INTO member_actor FROM openturn_auth.actors a
    WHERE a.issuer='urn:openturn:accounts' AND a.subject=target FOR UPDATE;
  -- Read after the lock: they may have been made an administrator while this waited.
  IF NOT EXISTS (SELECT FROM openturn_auth.memberships m WHERE m.actor_id=member_actor AND m.role='staff'
                 AND (m.tenant_id,m.workspace_id)=(k.tenant_id,k.workspace_id)) THEN
    RETURN 'missing';
  END IF;
  SELECT i.email, i.enabled INTO member FROM openturn_identity.accounts i WHERE i.account_id=target FOR UPDATE;
  IF NOT member.enabled THEN RETURN 'already'; END IF;
  UPDATE openturn_identity.accounts i SET enabled=false WHERE i.account_id=target;
  UPDATE openturn_auth.actors a SET enabled=false WHERE a.actor_id=member_actor;
  DELETE FROM openturn_identity.links l WHERE l.account_id=target;
  DELETE FROM openturn_auth.sessions s WHERE s.actor_id=member_actor;
  DELETE FROM openturn_identity.sessions s WHERE s.account_id=target;
  INSERT INTO openturn_auth.agent_changes(tenant_id,workspace_id,key_id,key_name,actor_id,action,before,after)
    VALUES (k.tenant_id,k.workspace_id,k.key_id,k.name,k.actor_id,'staff-off',
      jsonb_build_object('name',member.email,'active',true),jsonb_build_object('name',member.email,'active',false));
  RETURN 'ok';
END $$;
"""
CREATES = 'agent_key_create(text,uuid,text,text,timestamptz,text[])'
PRIVATE = ('agent_staff_key(text)',)
ADDED = ('agent_staff_list(text)', 'agent_staff_actor(text,uuid)', 'agent_staff_add(text,uuid,text)',
         'agent_staff_off(text,uuid)')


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
    op.execute(f'DROP FUNCTION openturn_auth.{CREATES}')
    op.execute(AFTER)
    op.execute(SQL)
    for function in PRIVATE:
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
    allow(CREATES, *ADDED)


def downgrade():
    for function in (*ADDED, *PRIVATE, CREATES):
        op.execute(f'DROP FUNCTION openturn_auth.{function}')
    op.execute(BEFORE)
    allow(CREATES)
    # The version before cannot use this permission. A key must not get it back unasked later.
    op.execute("UPDATE openturn_auth.agent_keys SET permissions=array_remove(permissions,'staff')")
