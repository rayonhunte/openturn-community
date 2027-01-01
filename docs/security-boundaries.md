# Security and capability boundaries

This describes the code in this repository, not a certification or authorization to use real customer data. Setup, [API contracts](api.md) and incident procedures use these same boundaries.

## Execution modes

| Mode | Implemented behavior | What it does not establish |
| --- | --- | --- |
| Default fictional demo | Loopback API, SQLite, simulated roles/sign-in, queue/booking rules, durable simulated inbox, real-time cutoff and logical cleanup | Real actor authorization, tenant RLS, real delivery or public safety |
| Secure local validation | PostgreSQL migrations/constraints, actual disposable Auth verification, server sessions, membership selection, restricted roles, forced RLS, guest grants and separate public projections | Hosted provider/proxy/IAM behavior, production capacity or a supported self-hosting release |
| `self-hosted` stack | One business on the owner's machine: built-in accounts, one trusted proxy, restricted per-process database logins, no internet access for the app or database while the bundled database is used, except the sending job once a mail server is set; exercised as a real stack by `tests/selfhost_smoke.py` | A managed service, high availability, or protection from whoever controls the machine |
| `hosted-private` preparation | Fail-closed secure configuration, exact HTTPS origin, verified database TLS, bounded pools and image lifecycle | Provisioned cloud resources, validated Supavisor/Cloud Run routes, public ingress or approved spending |

The business clock of fictional fixtures starts at 09:30 UTC. Explicit real-workspace initialization uses PostgreSQL UTC time and no seeded tickets/accounts. Opening hours are read as UTC until a business calendar is saved. A saved calendar, which every self-hosted business gets during setup, uses a named time zone and follows daylight saving time. Overnight hours are not implemented. Walk-ins can join while closed or all bays are paused, with warnings and uncertain availability. Forecasts are estimates, not promises.

## Authentication and roles

Supabase Auth is behind FastAPI; there is no browser Supabase session or browser Data API access. Confirmed email/password identities must have an explicit issuer/subject mapping and enabled workspace membership. Public provider signup must be disabled during hosted setup; an external provider account alone grants no OpenTurn role. User-editable metadata and JWT role hints never assign application permissions.

The adapter verifies asymmetric ES256/RS256 signatures against the configured issuer/JWKS, audience, subject/session identifiers, expiry, assurance and password authentication method. Arbitrary browser tokens, recovery/OTP-only login and token-selected signing URLs are not accepted. Provider endpoints/keys are trusted operator configuration, not request fields.

| Actor | Allowed surface |
| --- | --- |
| Unauthenticated caller | Minimal configuration/health/retention information; opt-in public catalog/board projections where published; pending sign-in flow |
| Account-free guest | Only its granted tickets through dedicated routes; join/book within caps; cancel/check in permitted states; scoped recovery/claim flow |
| Staff member | Internal selected-workspace state/slots/history and supported desk ticket transitions/claim/revocation operations |
| Administrator | Staff actions plus service/hour/resource configuration and separate customer-entry/board opt-in; verified TOTP required |
| Agent key | Reads one business through `/mcp`: open tickets by number, estimates, bays, today's totals, settings and app health. If made to manage, also changes services, bays and hours. If made for staff, also lists, adds and turns off staff accounts. No customer address, no ticket change, no administrator's account, no password link, no other route |
| Operator | Separately authorized memberships, account disabling/re-enabling, revocation, migrations and lifecycle tools using the appropriate non-web credential |

Staff with enrolled TOTP must also complete it. Password-only admins cannot use workspace operations before verification. Pending MFA/workspace selection lasts at most five minutes. Membership roles are specific to a workspace; the schema currently permits one workspace per tenant. Multi-membership users select a workspace, and each admitted transaction derives scope from that authorized session. Client tenant IDs, ticket numbers, query strings and display names do not grant access.

An [agent key](accounts.md#keys-for-ai-agents) is 256 random bits, shown once and stored as a digest. It acts for the administrator who made it: each request locks and rechecks that account, its role and the key before reading or changing anything, so turning the person off or cancelling the key stops the next request. The permission is stored with the key and enforced by the server; what a tool says about itself is only a hint to the agent. Names, descriptions and reasons typed by the business reach the agent as text, so treat them as you would any text an agent reads; a key that only reads leaves such text nothing to change. A change goes through the same command and rules as an administrator's own, must name the settings version the agent read, and is recorded with its old and new values in the same transaction. Requests are counted per key, apart from staff. A key for staff works through database functions that check it again, return and change only staff of its own business, and make no link, so an agent that is misled can add an account nobody can enter, or shut out a colleague until an administrator turns them on again.

An [app that signs in](accounts.md#apps-that-sign-in) ends up as such a key, which nobody ever sees. This is off until an administrator allows it. Only a two-step administrator, on OpenTurn's own page and with its request tag, can approve one, and the page cannot be framed. The answer goes only to an address in the app's signed description, and the page shows that address's host, because the app's name is its own claim. An app on the same device cannot be told from another one there, and the page says so. The app holds random tokens stored as digests: an hour of access, and a refresh token replaced at each use, whose later reuse stops the app. The server fetches nothing the app names, so the web app still needs no way to the internet.

## Browser sessions and HTTP admission

Opaque 256-bit browser session secrets are HttpOnly cookies; only digests are stored. Provider tokens are encrypted with stable server-managed keys. HTTPS uses `__Host-` Secure, SameSite=Lax, Path=/ cookies with no Domain. HTTP loopback uses distinct development cookie names. Provider tokens, recovery/claim secrets and TOTP setup secrets are not persisted in localStorage or ordinary workspace responses. Explicit setup can display a TOTP secret temporarily; treat it as a credential.

Staff sessions have an eight-hour maximum and 30-minute inactivity limit. Successful commands/explicit interaction extend activity, never the absolute deadline. Polling and provider refresh do not extend activity. Provider revalidation is due by the earlier of token expiry and ten minutes since successful validation; do not claim immediate provider-only revocation. Deadlines are rechecked after waits and refresh. SQL idle timeout is a separate 30-second operational budget, not the session policy.

Secure cookie mutations require the exact configured Origin, JSON and a session-bound CSRF header. Demo mutations require JSON and the local-demo command header; when an Origin is supplied, it must match the local server. That header is not authentication. Host, header/body/query limits, bounded parsing, no-store/referrer/CSP headers and redacted errors apply. These controls do not replace HTTPS, ingress connection limits or trust in local processes. An exposed demo listener is not made safe by its Host header check.

All launch paths disable implicit forwarded-header trust. Local profiles require loopback hosts. Private hosted configuration accepts only its exact configured origin and requires platform IAM plus application permissions. Its conservative peer bucket is shared across private testers; forwarded headers do not establish client identity. Public proxy trust, bypass prevention and any extra gateway/WAF cost still require owner approval and actual hosted verification.

## Database and tenant trust

PostgreSQL stores normalized scoped data. Reservation exclusions, occupancy uniqueness, workspace locks, versions and actor/generation-bound receipts jointly enforce the supported write protocol. Every supported writer coordinates through the workspace transaction lock; arbitrary privileged SQL outside that protocol is outside the cross-table guarantee.

Provision the web LOGIN with only the checked `openturn_api` application group. Startup rejects superuser/BYPASSRLS, reachable role-administration/application-object ownership/cleanup authority, application-schema CREATE/TRUNCATE grants, missing forced RLS and revision mismatch. This is not a complete privilege audit of unrelated database schemas or operator-installed functions. API, business cleanup, auth cleanup and object-owner/migration credentials are separate. An application-object owner is not a normal web credential.

Business policies use transaction-local authorized scope. Missing/malformed/foreign context is denied and pool commit/rollback cannot retain another request's scope. Identity/private tables use their own backend policies. **The backend is trusted and has broad private authority:** it can set scope and handle identities. RLS is defense in depth, not protection against a compromised backend, privileged owner, superuser, BYPASSRLS role or a malicious migration administrator. There is no claim that an arbitrary API-database session is limited to one end user's rights.

With [built-in accounts](accounts.md), password hashes and authenticator secrets live in a third schema, `openturn_identity`, reachable only through a second login. Neither login can read the other's tables. For the Team screen the web login may call two database functions, which list and change one business's accounts for a signed-in two-step administrator and never return a password or authenticator secret. The web login already manages sign-in sessions, so whoever held it could act as an administrator. Both are held by the same web process, so this limits a database-level flaw, not a fully compromised server.

Agent keys and the record of changes to them are out of the web login's direct reach in the same way: it may call functions that list, make and cancel keys for a signed-in two-step administrator, and that accept a key by its digest or record a change made with it. The same limit applies: whoever held that login could act as an administrator.

Keep `openturn`, `openturn_auth` and `openturn_identity` private from browser Data API exposure. No service-role/secret provider key belongs in the frontend. Current migrations revoke permissive PUBLIC and known provider-role grants; hosted settings and actual privileges still need review. Independent restricted-role tests, rather than owner-only unit mocks, prove the stated database boundaries.

## Guests and publication

Guests have account-free HttpOnly browser credentials, not inferred identities. Recovery links are ticket-specific bearer capabilities. Ordinary links last at most 48 hours; active future appointment links can last through 48 hours after the scheduled start. Demo links are additionally bounded by the demo cutoff. Browser sessions still last at most 48 hours. Anyone holding a copied valid recovery link can exercise its ticket rights until expiry/revocation. Desk tickets remain staff-controlled until a 15-minute single-use claim is deliberately issued. A ticket number is never an account-recovery credential. Staff assistance is needed when no valid browser or link remains.

Customer entry and the anonymous board are separate opt-ins, disabled by default. The board exposes called/serving ticket numbers/status, neutral bay labels and waiting count, not staff names, service details, booking history or private state. Reset invalidates old entry URLs and private guest rights; republication requires deliberate opt-in and new URLs. Changing publication/claim state does not enable live messaging.

Guest limits are three active self-created tickets per browser/workspace, including at most two future bookings. A browser identity can be evaded; shared peer/account/tenant budgets add protection but are not proof of personhood or DDoS protection. Shared PostgreSQL counters and bounded allocation fail closed for growth when exhausted/unavailable. Reserved lifecycle receipt space provides headroom, not an unlimited cancellation guarantee. Both command channels have 5,000 general plus 2,500 lifecycle receipts per workspace. Pseudonymized peer/account keys expire within an hour; the healthy cleanup target follows.

## Privacy and retention

Customers are never asked for a name or phone number. Once a business turns email on, a customer may choose to add an email address to a ticket, after a consent notice; it is deleted two days after the visit ends or is cancelled, or earlier if the customer removes it. Staff Auth identities contain email/provider metadata, and workspace configuration can contain staff labels; those are not deleted by ticket expiry. Avoid unnecessary personal data in configuration or diagnostics.

Only fictional demo workspaces expire automatically, 48 hours after their explicit start/reset. Demo example bookings may be scheduled beyond that cutoff but are removed with the demo. The HunteInvest-hosted pilot, hosted service and self-hosted real-clock workspaces have no automatic expiry; their retention/removal policy is operated separately. PostgreSQL time is authoritative in secure mode. At a demo cutoff, ticket/runtime history, receipts, guest rights/links and publication are logically removed with a five-minute healthy cleanup target. Admission before expiry may finish afterward; delivered/cached/copied bytes cannot be recalled. Separate jobs are necessary even when the API is stopped/scaled to zero. Workspace configuration and staff identities/memberships remain until explicit removal. Minimal cleanup diagnostics last seven days. See retention.

SQL deletion does not securely erase pages, WAL, replicas or backups. Provider logs, backup windows, browser copies and future storage objects have separate retention. The demo only simulates messages; a self-hosted install sends real email once its owner sets a mail server and turns email on. Storage/export integrations are absent. Restore must remain offline until current-time cleanup and restored credential/publication invalidation are complete; staff revocation alone does not remove guest capabilities.

## Evidence and remaining gates

The automated checks cover the backend, the browser pages and the actual container images, plus static/security guards. Tests include real restricted roles, concurrency, uncertain commits, cross-tenant access, session/guest fences, expiry, cleanup, capacity and lifecycle failure. These results are not hosted evidence or a universal security guarantee.

Actual screen-reader/representative-user validation, real hosting/IAM/proxy/pooler behavior, and cost, backup and operating ownership remain release gates for hosting. Real WhatsApp messaging and durable reporting/export remain later work. Running it yourself, with backup and restore: [self-hosting](self-hosting.md).
