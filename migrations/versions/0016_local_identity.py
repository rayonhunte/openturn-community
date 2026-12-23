"""Built-in staff accounts for self-hosting, readable only by their own restricted role."""
from alembic import op

revision = '0016'
down_revision = '0015'

TABLES = ('accounts', 'sessions', 'factors', 'links')

# The NOLOGIN group confers only the grants below; an operator creates the LOGIN user. It cannot create,
# enable, rename or remove an account, or issue a link: those stay with the operator's owner connection.
SQL = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_identity') THEN
    CREATE ROLE openturn_identity NOLOGIN;
  END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname='openturn_identity'
      AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin))
     OR EXISTS (SELECT FROM pg_auth_members WHERE member=
       (SELECT oid FROM pg_roles WHERE rolname='openturn_identity')) THEN
    RAISE EXCEPTION 'Unsafe preexisting OpenTurn privilege group';
  END IF;
END $$;
CREATE SCHEMA openturn_identity;
CREATE TABLE openturn_identity.accounts (
  account_id uuid PRIMARY KEY,
  email text NOT NULL UNIQUE CHECK (length(email) BETWEEN 3 AND 254 AND email=lower(email)),
  password text CHECK (length(password) BETWEEN 1 AND 300),
  enabled boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE openturn_identity.sessions (
  session_id uuid PRIMARY KEY,
  account_id uuid NOT NULL REFERENCES openturn_identity.accounts ON DELETE CASCADE,
  digest text NOT NULL UNIQUE CHECK (length(digest)=64),
  aal text NOT NULL DEFAULT 'aal1' CHECK (aal IN ('aal1','aal2')),
  expires_at timestamptz NOT NULL
);
CREATE INDEX identity_sessions_account ON openturn_identity.sessions(account_id);
CREATE INDEX identity_sessions_expiry ON openturn_identity.sessions(expires_at);
-- One authenticator per account. last_step is the newest accepted code, so no code works twice.
CREATE TABLE openturn_identity.factors (
  account_id uuid PRIMARY KEY REFERENCES openturn_identity.accounts ON DELETE CASCADE,
  factor_id uuid NOT NULL UNIQUE,
  secret text NOT NULL CHECK (length(secret) BETWEEN 1 AND 1000),
  verified boolean NOT NULL DEFAULT false,
  last_step bigint NOT NULL DEFAULT 0
);
-- One outstanding set-password link per account; a newer one replaces it.
CREATE TABLE openturn_identity.links (
  account_id uuid PRIMARY KEY REFERENCES openturn_identity.accounts ON DELETE CASCADE,
  digest text NOT NULL UNIQUE CHECK (length(digest)=64),
  expires_at timestamptz NOT NULL
);
REVOKE ALL ON SCHEMA openturn_identity FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA openturn_identity FROM PUBLIC;
GRANT USAGE ON SCHEMA openturn_identity TO openturn_identity;
GRANT SELECT ON ALL TABLES IN SCHEMA openturn_identity TO openturn_identity;
GRANT UPDATE(password) ON openturn_identity.accounts TO openturn_identity;
GRANT INSERT,DELETE ON openturn_identity.sessions,openturn_identity.factors TO openturn_identity;
GRANT UPDATE(aal) ON openturn_identity.sessions TO openturn_identity;
GRANT UPDATE(verified,last_step) ON openturn_identity.factors TO openturn_identity;
GRANT DELETE ON openturn_identity.links TO openturn_identity;
"""


def upgrade():
    op.execute(SQL)
    for table in TABLES:
        op.execute(f'ALTER TABLE openturn_identity.{table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE openturn_identity.{table} FORCE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY identity_only ON openturn_identity.{table} TO openturn_identity '
                   'USING (true) WITH CHECK (true)')
    op.execute("""DO $$ DECLARE r text; BEGIN
      FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=r) THEN
          EXECUTE format('REVOKE ALL ON SCHEMA openturn_identity FROM %I',r);
          EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA openturn_identity FROM %I',r);
        END IF;
      END LOOP;
    END $$""")


def downgrade():
    op.execute('SET LOCAL row_security=off')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT FROM openturn_identity.accounts) "
               "THEN RAISE EXCEPTION 'Explicitly remove built-in accounts before downgrading'; END IF; END $$")
    op.execute('SET LOCAL row_security=on')
    op.execute('DROP SCHEMA openturn_identity CASCADE')
    # The empty NOLOGIN group stays: it can hold grants in other databases on the same server.
