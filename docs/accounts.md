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
- `sign-out-all` also cancels every [agent key](#keys-for-ai-agents). A restore runs it, so a key cancelled after the backup cannot come back.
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

## Keys for AI agents

An administrator can let an AI agent read the business: ask "how long is the wait?" or "how was today?" and have it look. A key can also be made to change services, bays and hours, or staff accounts. The agent connects to OpenTurn over the Model Context Protocol (MCP), with a key from the **Agents** tab. This works with built-in and Supabase accounts, and is off until someone makes a key. An app that cannot hold a key, such as an assistant on your phone, [signs in instead](#apps-that-sign-in).

1. Open **Agents**, name the key after the agent that will use it, choose its last day (90 days from now unless you change it, a year at most) and leave **What it can do** on **Only read** unless the agent should change things. Select **Make key**. What a key can do is fixed when it is made: to change it, make a new key and cancel the old one.
2. Copy the key. It is shown once.
3. In the agent, add an MCP server over HTTP with the address shown on the page, `https://your-address/mcp`, and the header `Authorization: Bearer` followed by the key. The agent has to reach that address and trust its certificate.

| The agent can ask for | It gets |
| --- | --- |
| Queue now | Open tickets: number, status, service, bay and times |
| Wait times | The estimate for each waiting ticket, and whether it is uncertain |
| Open bays | Which bays are open or paused, and the ticket at each |
| Today's summary | Served, cancelled and missed since midnight, and the average wait |
| Business settings | Services, bays, hours, changed dates, limits, and the version of the settings that a change must name |
| App health | Database, version, and whether the background jobs are on time |

With **Read, and change services, bays and hours**, it can also:

| The agent can | Notes |
| --- | --- |
| Add, change or remove a service | Name, length, description, and whether customers can choose it |
| Add, rename or remove a bay, and open or pause it | |
| Set the hours | Usual days and times, and dates that are closed or have other hours. Not the time zone |

With **Read, and add and turn off staff**, it can also do the following. This choice appears only with built-in accounts, and one key can have both.

| The agent can | Notes |
| --- | --- |
| List staff accounts | Email address, whether the account is on, and whether a password was chosen. Administrators are not listed |
| Add a staff account | The person cannot sign in yet. You make their link: on **Team**, select **New password link** beside them and send it. The agent never gets it |
| Turn off a staff account | They are signed out at once. Only a person can turn the account on again |

An agent never sees, adds or changes an administrator. Turning off someone who is already off, or adding someone already on staff, changes nothing.

For every change:

- The app's own rules apply. It refuses hours that would strand a booked appointment, and removing a service or bay that a stored ticket uses.
- A change to services, bays or hours must name the version of the settings the agent last read. If a person or another agent changed them since, nothing happens and the agent has to read again. A busy queue does not count as a change.
- Sending the same request again does not apply it twice.
- Each change is listed at the foot of the **Agents** page for a year (the page shows the latest 100): which key, when, and the old and new values.
- A business's agents can make 60 changes an hour.
- Changes apply at once and customers see them. Many agents ask you before they change something, but that is up to the agent.

What it cannot do:

- Call, serve or cancel a ticket, touch an administrator's account, turn an account back on, make a password link, or change the limits, name or colour.
- See a customer's email address, even in part. Customers are ticket numbers.
- Say who is working: OpenTurn does not record that. Nor report on days before today.

When a key stops:

- At once when any administrator selects **Cancel key**, or `sign-out-all` is run. The cancelled key leaves the list; the record at the foot of the page keeps who made and cancelled it for a year.
- When its last day passes, or the administrator who made it is turned off, removed or made staff. It works again if that person becomes an administrator again, so cancel it if it should not.
- **Not** when that administrator's password or authenticator is reset. If their account may have been in someone else's hands, cancel their keys too.
- **Not** when an account is turned off only in Supabase. Disable it with `backend.auth_cli` as well, or cancel the key.

Whoever holds a key can do all it allows until it stops, and the service behind the agent receives what the agent reads. Give each agent its own key.

### Apps that sign in

Assistant apps on a phone usually have no place for a key. They open OpenTurn in the browser, where you sign in and approve them.

What you need first: an address the internet can reach over https on the standard port, 443, with a certificate phones trust. Many of these apps connect from their maker's servers rather than from the phone, so an install that only your own network can reach will not work, and neither will the installer's own certificate. The app must also support this kind of sign-in (OAuth) and be able to introduce itself (dynamic client registration).

1. On **Agents**, under **Apps that sign in**, select **Let apps connect**. This is off at first.
2. In the app, add a custom connector or MCP server with the address shown on the page, `https://your-address/mcp`. Leave any client ID or secret empty.
3. The app opens OpenTurn. Sign in as an administrator, with your authenticator code.
4. Check where the answer goes. The page shows the site it will be sent to; the app's own name is only what it says about itself. Go on only if you started this yourself and trust that site.
5. Choose what the app may do and its last day, as for a key, and select **Connect this app**.

From then on the app is in the list of keys, with the same limits, record and rules. It stops when you select **Cancel key** beside it, when its last day passes, or when the administrator who approved it is turned off. **Stop all apps** stops every one of them and lets no new ones connect; keys you made yourself keep working.

If an app stops by itself, the record says why. When something it had already used once is used again, OpenTurn cannot tell the app from someone who copied it, so it stops the app. Connect it again.
