"""Let a business show its own name and colour, and let its administrator change them."""
from alembic import op

revision = '0020'
down_revision = '0019'

# The web login still cannot read another business's row or write any. These functions run with the owner's
# rights and give out exactly two columns: to everyone when the install has one business (so the sign-in page
# can carry its name), to anyone holding a published customer link, and to nobody else. Only the third one
# writes, after proving for itself that the session belongs to an administrator who passed two steps.
SQL = """
ALTER TABLE openturn.tenants ADD COLUMN brand_color text CHECK (brand_color ~ '^#[0-9a-f]{6}$');

-- The functions run as the owner, and row security is forced on the owner too. Where the owner may not bypass
-- it, as on many hosted databases, they would see nothing: the name could not be changed and customer pages
-- would lose it. So the owner may read the tables the functions read, and update the one they write.
CREATE POLICY owner_brand_read ON openturn.tenants FOR SELECT TO CURRENT_USER USING (true);
CREATE POLICY owner_brand_write ON openturn.tenants FOR UPDATE TO CURRENT_USER USING (true) WITH CHECK (true);
CREATE POLICY owner_brand_read ON openturn_auth.publications FOR SELECT TO CURRENT_USER USING (true);
CREATE POLICY owner_brand_read ON openturn_auth.sessions FOR SELECT TO CURRENT_USER USING (true);
CREATE POLICY owner_brand_read ON openturn_auth.actors FOR SELECT TO CURRENT_USER USING (true);
CREATE POLICY owner_brand_read ON openturn_auth.memberships FOR SELECT TO CURRENT_USER USING (true);

CREATE FUNCTION openturn_auth.branding()
RETURNS TABLE (name text, color text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT t.name, t.brand_color FROM openturn.tenants t WHERE (SELECT count(*) FROM openturn.tenants) = 1
$$;

CREATE FUNCTION openturn_auth.entry_brand(entry text)
RETURNS TABLE (name text, color text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT t.name, t.brand_color FROM openturn_auth.publications p JOIN openturn.tenants t USING (tenant_id)
  WHERE p.entry_id = entry AND (p.guest_enabled OR p.board_enabled)
$$;

CREATE FUNCTION openturn_auth.brand_change(session text, new_name text, new_color text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  business uuid;
BEGIN
  SELECT s.tenant_id INTO business
  FROM openturn_auth.sessions s
  JOIN openturn_auth.actors a ON a.actor_id=s.actor_id
  JOIN openturn_auth.memberships m ON (m.actor_id,m.tenant_id,m.workspace_id)=(s.actor_id,s.tenant_id,s.workspace_id)
  WHERE s.digest=session AND s.expires_at>clock_timestamp() AND s.aal='aal2' AND jsonb_array_length(s.factors)>0
    AND a.enabled AND m.role='admin';
  IF NOT FOUND THEN RETURN 'denied'; END IF;
  IF new_name IS NULL OR new_name<>btrim(new_name) OR length(new_name) NOT BETWEEN 1 AND 100
     OR new_name ~ '[[:cntrl:]]' OR (new_color IS NOT NULL AND new_color !~ '^#[0-9a-f]{6}$') THEN
    RETURN 'invalid';
  END IF;
  UPDATE openturn.tenants t SET name=new_name, brand_color=new_color WHERE t.tenant_id=business;
  RETURN 'ok';
END $$;
"""
FUNCTIONS = ('branding()', 'entry_brand(text)', 'brand_change(text,text,text)')


def upgrade():
    op.execute(SQL)
    for function in FUNCTIONS:
        op.execute(f'REVOKE ALL ON FUNCTION openturn_auth.{function} FROM PUBLIC')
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
    for table in ('openturn_auth.memberships', 'openturn_auth.actors', 'openturn_auth.sessions',
                  'openturn_auth.publications', 'openturn.tenants'):
        op.execute(f'DROP POLICY owner_brand_read ON {table}')
    op.execute("""DROP POLICY owner_brand_write ON openturn.tenants;
                  ALTER TABLE openturn.tenants DROP COLUMN brand_color""")
