# Built-in accounts

Setting `OPENTURN_AUTH_PROVIDER=local` replaces Supabase with accounts kept in OpenTurn's own PostgreSQL database. No outside service is contacted. Unset, or `supabase`, behaves as before. Sessions, roles, workspace selection, rate limits and the administrator two-step rule are the same code for both.

Built-in accounts work in [self-hosted installs](self-hosting.md), which set all of this up, and with the guarded loopback database. The `hosted-private` profile refuses them.

| Variable | Contract |
| --- | --- |
| `OPENTURN_AUTH_PROVIDER` | `supabase` by default; `local` for built-in accounts |
| `OPENTURN_IDENTITY_POSTGRES_URL` | A second database login granted only `openturn_identity`. Startup refuses a login that can do anything else |
| `OPENTURN_IDENTITY_KEYS` | Comma-separated Fernet keys, newest first, protecting authenticator secrets. **Back these up with the database**: without them every authenticator must be reset |

`OPENTURN_AUTH_URL`, `OPENTURN_AUTH_ISSUER` and `OPENTURN_AUTH_PUBLISHABLE_KEY` are not used. Create the login once, after migrating:

```sql
CREATE ROLE openturn_accounts LOGIN PASSWORD 'GENERATED_PASSWORD';
GRANT openturn_identity TO openturn_accounts;
```

Manage accounts with the database owner's URL in `OPENTURN_POSTGRES_URL`, plus `OPENTURN_TENANT_ID`, `OPENTURN_WORKSPACE_ID` and `OPENTURN_AUTH_ORIGIN`:

```bash
.venv-ci/bin/python -m backend.accounts add EMAIL --role admin
.venv-ci/bin/python -m backend.accounts role EMAIL --role staff
.venv-ci/bin/python -m backend.accounts reset-password EMAIL
.venv-ci/bin/python -m backend.accounts reset-two-step EMAIL
.venv-ci/bin/python -m backend.accounts disable EMAIL
.venv-ci/bin/python -m backend.accounts enable EMAIL
.venv-ci/bin/python -m backend.accounts list
.venv-ci/bin/python -m backend.accounts sign-out-all
```

- `add` and `reset-password` print a set-password link that works once and expires after 24 hours. Whoever holds it can set that password, so give it to the person privately. Running `reset-password` again replaces it.
- `reset-password` stops the old password immediately. Every command except `add` and `list` also ends the person's open sessions.
- After `reset-two-step`, the password alone is enough to enroll a new authenticator. Confirm who is asking first, and reset the password too if it may be known to someone else.
- `backend.auth_cli` is for Supabase accounts and refuses to run in this mode.

## Team screen

Signed-in administrators manage the same accounts from the **Team** tab: add someone, change their role, turn them off or on, issue a new password link, or remove a lost authenticator. Each change signs that person out. Nobody can change their own access there, so a working administrator always remains. If the only administrator is locked out, use the commands above.

The tab appears only with built-in accounts, and its API needs an administrator session that passed two steps. Changes are written to the app log as account and actor IDs, never addresses.

How it is protected:

- Passwords are stored as salted scrypt hashes (N=32768, r=8, p=3). At most two are checked at once, so sign-in attempts cannot exhaust memory.
- Unknown, disabled and not-yet-activated accounts give the same answer, after the same work, as a wrong password.
- The web app's main database login cannot read the `openturn_identity` schema. For the Team screen it may call two database functions, which check the administrator's session themselves and reach only that business's accounts. This limits mistakes and injection, not a full takeover of the web app: that login already manages sign-in sessions, so an attacker holding it could act as an administrator. The accounts login cannot read business data, create or enable accounts, or issue links.
- Authenticator codes follow RFC 6238 with one step of clock tolerance, and each code is accepted once.
- The session token given to `Auth` does not rotate, so a request that rolls back cannot strand a signed-in person. It ends with sign-out, a reset, disabling, or after eight hours.
