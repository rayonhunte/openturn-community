"""Let an administrator manage staff accounts through two narrow functions, with no new table access."""
from alembic import op

revision = '0017'
down_revision = '0016'

# These run with the object owner's rights, so each one first proves the caller is a signed-in administrator of a
# built-in account who passed two steps, and then touches only accounts of that administrator's own business.
# They accept the same rules as backend/accounts.py; results are words, not exceptions, so nothing is half done.
SQL = """
CREATE FUNCTION openturn_auth.team_admin(session text)
RETURNS TABLE (actor_id uuid, account_id uuid, tenant_id uuid, workspace_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT a.actor_id, a.subject, s.tenant_id, s.workspace_id
  FROM openturn_auth.sessions s
  JOIN openturn_auth.actors a ON a.actor_id=s.actor_id
  JOIN openturn_auth.memberships m ON (m.actor_id,m.tenant_id,m.workspace_id)=(s.actor_id,s.tenant_id,s.workspace_id)
  JOIN openturn_identity.accounts i ON i.account_id=a.subject
  WHERE s.digest=session AND s.expires_at>clock_timestamp() AND s.aal='aal2' AND jsonb_array_length(s.factors)>0
    AND a.issuer='urn:openturn:accounts' AND a.enabled AND i.enabled AND m.role='admin'
$$;

CREATE FUNCTION openturn_auth.team_list(session text)
RETURNS TABLE (member uuid, email text, role text, enabled boolean, password_set boolean, two_step boolean, self boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT i.account_id, i.email, m.role, i.enabled, i.password IS NOT NULL,
    EXISTS (SELECT FROM openturn_identity.factors f WHERE f.account_id=i.account_id AND f.verified),
    i.account_id=admin.account_id
  FROM openturn_auth.team_admin(session) admin
  JOIN openturn_auth.memberships m ON (m.tenant_id,m.workspace_id)=(admin.tenant_id,admin.workspace_id)
  JOIN openturn_auth.actors a ON a.actor_id=m.actor_id AND a.issuer='urn:openturn:accounts'
  JOIN openturn_identity.accounts i ON i.account_id=a.subject
  ORDER BY i.email
$$;

CREATE FUNCTION openturn_auth.team_change(session text, action text, target uuid, new_email text, new_role text,
                                          link text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  admin record;
  member_actor uuid;
  is_enabled boolean;
BEGIN
  -- One change at a time, so two administrators cannot remove each other.
  PERFORM pg_advisory_xact_lock(1330925618);
  SELECT * INTO admin FROM openturn_auth.team_admin(session);
  IF NOT FOUND THEN RETURN 'denied'; END IF;

  IF action='add' THEN
    IF new_role NOT IN ('staff','admin') OR new_email IS NULL OR length(link) IS DISTINCT FROM 64 THEN
      RETURN 'invalid';
    END IF;
    INSERT INTO openturn_identity.accounts(account_id,email) VALUES (target,new_email) ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN 'exists'; END IF;
    member_actor := gen_random_uuid();
    INSERT INTO openturn_auth.actors(actor_id,issuer,subject,enabled)
      VALUES (member_actor,'urn:openturn:accounts',target,true);
    INSERT INTO openturn_auth.memberships(actor_id,tenant_id,workspace_id,role)
      VALUES (member_actor,admin.tenant_id,admin.workspace_id,new_role);
    INSERT INTO openturn_identity.links(account_id,digest,expires_at)
      VALUES (target,link,clock_timestamp()+interval '24 hours');
    RETURN 'ok';
  END IF;

  -- An administrator cannot change their own access, so one working administrator always remains.
  IF target=admin.account_id THEN RETURN 'self'; END IF;
  SELECT a.actor_id INTO member_actor FROM openturn_auth.actors a
    JOIN openturn_auth.memberships m ON m.actor_id=a.actor_id
    WHERE a.issuer='urn:openturn:accounts' AND a.subject=target
      AND (m.tenant_id,m.workspace_id)=(admin.tenant_id,admin.workspace_id) FOR UPDATE OF a;
  IF NOT FOUND THEN RETURN 'missing'; END IF;
  SELECT i.enabled INTO is_enabled FROM openturn_identity.accounts i WHERE i.account_id=target FOR UPDATE;

  IF action='role' THEN
    IF new_role IS NULL OR new_role NOT IN ('staff','admin') THEN RETURN 'invalid'; END IF;
    UPDATE openturn_auth.memberships m SET role=new_role WHERE m.actor_id=member_actor
      AND (m.tenant_id,m.workspace_id)=(admin.tenant_id,admin.workspace_id);
  ELSIF action IN ('enable','disable') THEN
    UPDATE openturn_identity.accounts i SET enabled=(action='enable') WHERE i.account_id=target;
    UPDATE openturn_auth.actors a SET enabled=(action='enable') WHERE a.actor_id=member_actor;
    IF action='disable' THEN DELETE FROM openturn_identity.links l WHERE l.account_id=target; END IF;
  ELSIF action='reset-password' THEN
    IF length(link) IS DISTINCT FROM 64 THEN RETURN 'invalid'; END IF;
    IF NOT is_enabled THEN RETURN 'disabled'; END IF;
    UPDATE openturn_identity.accounts i SET password=NULL WHERE i.account_id=target;
    INSERT INTO openturn_identity.links AS l (account_id,digest,expires_at)
      VALUES (target,link,clock_timestamp()+interval '24 hours')
      ON CONFLICT (account_id) DO UPDATE SET digest=EXCLUDED.digest,expires_at=EXCLUDED.expires_at;
  ELSIF action='reset-two-step' THEN
    DELETE FROM openturn_identity.factors f WHERE f.account_id=target;
  ELSE
    RETURN 'invalid';
  END IF;
  DELETE FROM openturn_auth.sessions s WHERE s.actor_id=member_actor;
  DELETE FROM openturn_identity.sessions s WHERE s.account_id=target;
  RETURN 'ok';
END $$;
"""
FUNCTIONS = ('team_admin(text)', 'team_list(text)', 'team_change(text,text,uuid,text,text,text)')


def upgrade():
    op.execute(SQL)
    for function in FUNCTIONS:
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
    for function in FUNCTIONS[1:]:
        op.execute(f'GRANT EXECUTE ON FUNCTION openturn_auth.{function} TO openturn_api')
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA openturn_auth FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    for function in reversed(FUNCTIONS):
        op.execute(f'DROP FUNCTION openturn_auth.{function}')
