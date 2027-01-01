# API and command reference

This is the current HTTP contract for the same-origin UI, not a public third-party integration commitment. Dates/times are UTC epoch milliseconds unless stated otherwise. Use setup with owned fictional targets; never exercise mutating examples against an installation being preserved. The strict models in [commands.py](../backend/commands.py) and the route modules remain authoritative.

## Common admission and outcomes

Demo mutations require JSON and `x-openturn-demo: local`; an Origin, when supplied, must match the local server. Secure mutations require the exact configured `Origin`, the appropriate HttpOnly browser cookie, JSON and `x-openturn-csrf` obtained through the corresponding bootstrap/session flow. Staff/guest command routes also require `idempotency-key` (1–100 characters). Local headers are not authorization for a hosted service. No endpoint accepts a browser-supplied provider bearer token as a substitute for these sessions. Only [`/mcp`](#agent-keys-and-mcp) takes an OpenTurn agent key, and nothing else does.

The boundary limits request bodies/aggregate headers to 16 KiB, individual headers to 4 KiB, header count to 64, request targets to 2,048 bytes and body collection to five seconds. It rejects ambiguous singleton headers, duplicate JSON keys, unsupported encodings and unexpected command/query fields. Host/Origin/context checks can reject before route validation. Do not assume a reverse proxy uses identical wire-level limits.

| Outcome | Client/operator action |
| --- | --- |
| 400/413/414/415/422/431 | Repair malformed/unsupported input; do not repeat it unchanged indefinitely |
| 401 | Reconcile session and sign in again; clear protected UI |
| 403 | Check workspace membership, MFA, exact Origin/CSRF or feature permission; do not switch identities to replay an old command |
| 404 | Ticket/link/entry may be unavailable, revoked, foreign or expired; not proof that an earlier uncertain command did not commit |
| 409 | Refresh state/versions or resolve key/payload conflict; reconcile any pending uncertain operation first |
| 410 | Workspace/session generation expired or unavailable for the requested lifecycle |
| 429 | Honor `Retry-After`; retain an uncertain command's original key/body/context |
| 5xx, timeout, lost reply | Outcome can be unknown. Retry the same operation/key only in its original admitted identity/scope/generation; escalate if that context no longer exists |

429/503 include bounded `Retry-After` where supplied by the application. A definitive-rejection header must not be generalized into proof about an earlier lost attempt. Never print cookies, capability secrets or full request/response bodies in a shared incident report.

## Workspace and process routes

| Method/path | Mode/access | Meaning |
| --- | --- | --- |
| `GET /health` | Minimal process information | Liveness; no workspace access/expiry or provider call |
| `GET /ready` | Minimal readiness | Read-only DB/revision/security check with a four-second response deadline; 503 on failure |
| `GET /api/config` | Minimal configuration | Returns `authMode`, and in secure mode `brand`: `{ name, color }` when the install has one business, otherwise `null`. It is remembered for a few seconds, so it can trail a change briefly, and it is `null` while the database cannot answer; no credential material |
| `GET /retention-policy` | Public policy text | Logical-deletion and delay/backup limitations |
| `POST /guest/{entry}/tickets/{ticket}/contact` | Guest session and CSRF token; the ticket must be the caller's | Body `{ "destination", "noticeVersion" }`. Adds or replaces the ticket's email and queues its latest update as a confirmation. Returns `{ "contact": "r•••@example.test" }`. 409 when delivery is off for the workspace, the ticket is finished or the notice version is not the current one; 422 for an invalid address; 429 after five an hour |
| `POST /guest/{entry}/tickets/{ticket}/contact/withdraw` | Same | Deletes the address and its messages. Returns `{ "contact": null }`; repeating it is harmless |
| `GET /api/notifications` | Staff session with a selected workspace | `{ enabled, dailyCap, usedToday, cappedToday, tickets: [{ ticketId, number, destination, delivery, returning }] }`. `destination` is masked; `delivery` is one of queued, sent, delivered, not delivered, not sent: daily limit, no message yet; `returning` is null or `{ visits, firstVisit, lastVisit, services }`. Never an address, fingerprint or provider error |
| `GET /api/team` | Built-in accounts only; an administrator session with two-step sign-in | `{ team: [{ id, email, role, enabled, passwordSet, twoStep, self }] }` |
| `POST /api/team` | Same, plus the CSRF token | Body `{ "action": "add", "email", "role" }`, `{ "action": "role", "member", "role" }`, or `{ "action", "member" }` with `enable`, `disable`, `reset-password` or `reset-two-step`. Returns `{ "ok": true }`, plus a one-time `link` for `add` and `reset-password`. 409 for your own account, an address already in use, or a password reset on an account that is off |
| `POST /api/brand` | An administrator session with two-step sign-in, plus the CSRF token | Body `{ "name", "color" }`: a name of 1 to 100 characters and a colour like `#1c5847`, or no colour for the default. A colour too light for white text is refused with 422. Returns `{ "ok": true, "brand": { name, color } }`. `/auth/session`, the customer catalog, tickets and board carry the same `brand` |
| `GET /stop/{token}` | Secure mode with `OPENTURN_STOP_KEY` set; the signed token from an email | A script-free page with one button. The same page for any token; it changes nothing |
| `POST /stop/{token}` | Same. No session or CSRF token: a request with no `Origin`, or one from this site | Deletes the email contact of the one ticket the token names, and its messages. Always answers 200 with the same confirmation page. At most 512 bytes of form data; 30 requests per peer in five minutes |
| `POST /hooks/{provider}` | Secure mode; a configured provider's signature | Records signed delivery reports for the sending worker. No session, Origin or CSRF token; a request that carries an Origin is refused. 404 unless that provider is configured (none is by default; `resend` is configured by setting `RESEND_WEBHOOK_SECRET`, and then expects Resend's `svix-id`, `svix-timestamp` and `svix-signature` headers within five minutes of the server's clock), 401 if the signature fails, and the same `{ "ok": true }` whether or not the message is known |
| `GET /api/state` | Demo, or admitted staff/admin | Snapshot, versions/generation, forecasts and dispatch guidance; can enforce expiry. Secure snapshots omit receipts and return no event history payload. In sandbox mode it also returns the org `name`, `template`, `timeZone` (named zone, or `null` for older orgs) and `tzOffset` |
| `GET /api/slots?service=SERVICE_ID[&ignore=TICKET_ID]` | Demo, or admitted staff/admin | At most 40 offers; charge scoped slot/read budgets. `ignore` (a ticket UUID) lists starts that waiting or booked ticket could `reschedule` to: its own duration, its own booking not blocking, and its current start omitted |
| `GET /api/events?cursor=CURSOR&limit=50` | Secure admitted staff/admin only | Scope/generation-fenced history cursor; maximum 100 rows, no expired history |
| `POST /api/command` | Demo, or admitted staff/admin by command | Versioned/idempotent business operation below |
| `POST /api/sandboxes` | Sandbox demo only | `{ "template": "sample", "seed": false }` (optionally with `"timeZone"` or `"tzOffset"`) or `{ "config": {name, open, close, timeZone, services, resources, calendar?} }` creates the caller's own fictional org, replacing any org its cookie already holds, and sets the `openturn_sandbox` HttpOnly owner cookie. `timeZone` is the org's named IANA zone (for example `America/Toronto`), which follows daylight saving time; older clients may instead send `tzOffset`, a fixed offset from UTC in minutes (−720 to 840, a multiple of 15, default 0), but not both. The org's `open`/`close` hours and business days follow its zone. The optional `calendar` (the business calendar shape) sets its opening days, for example Monday–Saturday; and the demo clock uses real time while the org is open with at least an hour left. Limits: name up to 60 characters, up to 8 services and 6 bays, durations that fit inside the hours. 429 at capacity or after too many creations from one peer |
| `GET /api/sandbox` | All modes | `{ "role": "owner", "name", "template", "timeZone", "tzOffset", "expiresAt" }` for the caller's org (`template` is `"sample"` or `null`), `{ "role": "none" }` when the caller has no org yet, or `{ "role": "unavailable" }` outside the sandbox demo. The UI checks it before `/api/state` so a first visit does not log 404s |
| `POST /api/reset` | Demo only | `{ "seed": true }` starts another fictional generation and replaces runtime data. In sandbox mode it keeps the org's configuration and 48-hour deadline; `seed` is only allowed for the sample org, so custom orgs must send `{ "seed": false }`. Secure mode denies it |
| `POST /api/expire` | Demo only | Empty JSON object; forces fictional expiry. In sandbox mode it deletes the caller's org and clears its cookie. Secure mode denies it |
| `GET /` | Frontend | Serves the packaged UI |
| `GET /assets/main.js`, `GET /assets/main.css` | Frontend | Fixed asset allowlist |

In the default SQLite demo, every workspace route resolves the caller's own sandbox from the `openturn_sandbox` cookie; with no valid org it returns 404 with `"needsSandbox": true`. Sandboxes are deleted 48 hours after creation. Snapshots there also include the org `name`.

For closed-preview hosting, the demo also accepts the single origin in `OPENTURN_DEMO_ORIGIN`, but only from a same-machine tunnel: the client address then comes from `CF-Connecting-IP`, the request is treated as HTTPS, and every change must send that exact `Origin`. Any other non-loopback Host stays 403. With `OPENTURN_DEMO_PASSWORD` set, every route except `/health`, `/ready` and reading the static `/welcome` page needs the gate cookie from `GET`/`POST /demo-login` (a plain form post; pages redirect there, other requests get 401). On that hosted origin a bare `GET /` redirects to `/welcome`, whose "Try the demo" links enter the demo at `/?view=overview`. See the demo hosting guide. Secure mode ignores these settings and refuses to start if they are set.

Demo-only `/api/docs`, `/openapi.json` and `/redoc` are disabled in secure mode. Generated OpenAPI does not express all middleware/role/generation guarantees; this reference and actual permission tests are required too.

Secure staff responses carry public verification tags `X-OpenTurn-Session`, `X-OpenTurn-Session-Remaining`, `X-OpenTurn-Role`, `X-OpenTurn-Tenant` and `X-OpenTurn-Workspace`. These are fences for stale responses, not bearer credentials or permission grants. The UI discards held responses after identity, role, workspace or generation changes.

## Staff/demo commands

`POST /api/command` has this JSON shape; placeholders represent values from the current authorized snapshot:

```json
{
  "version": 0,
  "session": "WORKSPACE_GENERATION_UUID",
  "command": {"type": "join", "serviceId": "SERVICE_ID", "source": "desk"}
}
```

The version must be the current nonnegative integer; `session` is a UUID generation, not the login cookie. Use a fresh key for a new operation, keep the exact body/key for an uncertain retry, and do not add tenant/actor fields. Identical retries return the saved result only after current authorization and generation checks; changed payloads with a reused key are rejected. Some commands return a `ticketId`; successful commands also advance workspace version. Ticket transitions require the current ticket version.

| `command.type` | Fields besides `type` | Secure permission |
| --- | --- | --- |
| `join` | `serviceId`; optional `source` = `desk`/`customer` | Staff/admin |
| `book` | `serviceId`, `laneId`, `at`; optional `source` | Staff/admin; planned capacity/slot constraints still apply |
| `call` | `laneId` | Staff/admin; server selects the eligible ticket |
| `cancel`, `checkin`, `start`, `complete`, `noshow` | `ticketId` UUID, `ticketVersion` | Staff/admin; state/time rules apply |
| `lane` | `laneId`, strict boolean `staffed` | Admin with required MFA |
| `settings` | `serviceId`, `name`, `duration`, `open`, `close` | Admin with required MFA; service update plus workspace hours |
| `advance` | `minutes` (1–120) | Fictional demo only; denied in secure mode |
| `service_upsert` | `name`, `duration`; optional `serviceId` (omit to add), `description`, `enabled` | Admin with required MFA, and demo sandboxes. Keeps at least one service available; up to the workspace limit (8 unless changed with `limits`) |
| `service_remove` | `serviceId` | Admin with required MFA, and demo sandboxes. Refused for the last available service or one that any stored ticket names (turn it off instead) |
| `lane_upsert` | `name`; optional `laneId` (omit to add) | Admin with required MFA, and demo sandboxes; up to the workspace limit (6 unless changed with `limits`) |
| `lane_remove` | `laneId` | Admin with required MFA, and demo sandboxes. Refused for the last bay or one that any stored ticket names (pause it instead) |
| `limits` | `services` (1–50), `bays` (1–30) | Admin with required MFA, in a workspace with no end date; a demo is refused (403). Sets how many services and bays the workspace may have; neither may go below the number it has now. `GET /api/state` returns the limits in force as `limits` |
| `reschedule` | `ticketId`, `ticketVersion`, `laneId`, `at` | Demo only (secure staff and guest APIs reject it). Moves a waiting walk-in or a booked appointment to a booked slot, keeping its ticket id and number; the slot rules match `book`, using the ticket's own duration, and a booked ticket's current reservation does not block its new time. Refused (409) for other statuses, a stale version, the same time or an unavailable slot; the ticket must check in again |
| `time_zone` | `timeZone` (a named IANA zone), or `tzOffset` (−720 to 840, a multiple of 15) from older clients; exactly one | Demo sandboxes only. Changes the org's business time zone; a named zone replaces any fixed offset. `open`/`close` and the business calendar keep their local clock times, so they move in UTC. Refused (409) if a pending appointment would fall outside the shifted hours. Setting offset 0 stores the named zone `UTC` (not a `tzOffset`), so a saved business calendar's own zone cannot take over |

The `source` field records desk/customer provenance; it does not turn a staff route into anonymous customer access. Service durations are 5–120 minutes; hours are within one day, in the saved business calendar's time zone, or UTC when none is saved. Demo sandboxes use the org's `timeZone` (or an older org's `tzOffset`). `complete` records the ticket's `completedAt` (workspace clock, epoch milliseconds); tickets completed before revision 0010 have no `completedAt`. Strict models reject extra fields/coercions. Queue recovery procedures explain permitted transitions and overruns.

## Staff sign-in/session routes

| Method/path | Body/purpose |
| --- | --- |
| `GET /auth/csrf` | Create/reuse a bounded pending sign-in cookie and return its CSRF verification value |
| `POST /auth/login` | `email`, `password`; verified provider identity plus explicit membership required |
| `POST /auth/password` | Built-in accounts only: one-time link `token` and new `password` (12 to 1024 characters); needs no session |
| `GET /auth/session` | Current role, workspace selection/MFA requirements, public verification and server-derived deadlines |
| `POST /auth/workspace` | `tenant_id`, `workspace_id` UUIDs chosen from authorized memberships; rotates session and enforces scoped MFA |
| `POST /auth/activity` | Empty JSON; explicit interaction updates activity, polling does not |
| `POST /auth/logout`, `POST /auth/logout-all` | Empty JSON; end local access, attempt corresponding provider sign-out |
| `POST /auth/mfa/enroll` | Empty JSON; explicit TOTP enrollment, secret displayed only for setup |
| `POST /auth/mfa/verify` | `factor` UUID, six-digit string `code`; rotate only after valid timely verification |

These routes are registered only in secure mode. Bootstrap precedes login; `/auth/session` supplies the rotated verification value after sign-in. Logout can return `providerSignOutPending`: local access has ended but provider follow-up remains. Membership provisioning, password/factor recovery and key rotation are operator procedures, not HTTP signup APIs.

## Agent keys and MCP

| Method/path | Body/purpose |
| --- | --- |
| `GET /api/agents` | Two-step administrator: this business's keys, the latest 100 changes to them, and the address for agents. Never a key itself |
| `POST /api/agents` | `action:"create"` with `name` (1 to 60 characters), optional `expiresAt` in milliseconds (90 days by default, 366 at most) and `permission`, `"read"` (the default), `"manage"`, `"staff"` or `"all"` (both; the last two need built-in accounts): answers with `secret`, once. `action:"cancel"` with `key` |
| `POST /api/agents` with `action:"apps"` | `allow`, true or false: whether apps may ask to connect by signing in. False also cancels every app's key |
| `POST /mcp` | An agent's requests, with `Authorization: Bearer` and the key. Cookies count for nothing |

`/mcp` speaks the Model Context Protocol over HTTP, revision 2026-07-28, and the `initialize` opening of 2025-11-25 and 2025-06-18. Each POST holds one message and gets one JSON answer; there are no sessions or streams, so `GET` and `DELETE` get 405. The tools are `queue_now`, `wait_times`, `open_bays`, `today_summary`, `business_settings` and `app_health`. None takes arguments, and [accounts](accounts.md#keys-for-ai-agents) says what each returns.

A key made with `manage` also lists `save_service`, `remove_service`, `save_bay`, `remove_bay`, `set_bay_open` and `set_hours`; `tools/list` describes their arguments. Each needs the `settingsVersion` from `business_settings` or from the agent's last change. Success answers with `done`, `repeated`, the `id` of the service or bay and, unless it is a repeat, `changed` and the new `settingsVersion`. An exact repeat within 48 hours is answered with `repeated: true` and changes nothing. A refusal, such as an old version, a wrong argument or a rule of the app, is a tool result with `isError: true` and a sentence that says why.

A key made with `staff` lists `list_staff`, `add_staff` (`email`) and `turn_off_staff` (`id`). They need no settings version. A change answers with `done`, `changed` and the account's `id`; repeating one answers `changed: false`. No answer holds a password link.

| Outcome | Meaning |
| --- | --- |
| 404 without a JSON-RPC body | No key works on this install and no business lets apps connect, so the address is switched off |
| 401 | The key is missing, wrong, cancelled or ended, or its maker is no longer an administrator |
| 403 | The request came from a page on another site |
| 429 | More than 60 requests a minute with this key, 60 changes an hour in this business, or a wider limit; honor `Retry-After` |

A request without an `Origin` is accepted here, because agents are not browsers; one with a different `Origin` is refused.

### Apps that sign in

An app can get its own key through OAuth 2.1 with PKCE, as the Model Context Protocol describes. All of this answers 404 until an administrator [lets apps connect](accounts.md#apps-that-sign-in).

| Method/path | Body/purpose |
| --- | --- |
| `GET /.well-known/oauth-protected-resource/mcp`, also without `/mcp` | The resource, `https://your-address/mcp`, and its authorization server, `https://your-address`. A 401 from `/mcp` names this address |
| `GET /.well-known/oauth-authorization-server` | The addresses below and what they support |
| `POST /connect/register` | JSON with `redirect_uris` (1 to 10) and an optional `client_name`. Answers 201 with `client_id`. Nothing is stored: the ID is this description, signed |
| `GET /connect` | The approval page, with `client_id`, `redirect_uri`, `response_type=code`, `code_challenge`, `code_challenge_method=S256`, and optional `state` and `resource` |
| `POST /connect/token` | A form with `client_id` and either `grant_type=authorization_code`, `code`, `redirect_uri` and `code_verifier`, or `grant_type=refresh_token` and `refresh_token` |
| `POST /api/connect` | The page's own: `action` `"look"`, `"approve"` or `"refuse"`, and `asked`, the app's request. Two-step administrator only |

- An answer goes only to an address the app registered: `https`, or `http` on the device itself (`localhost`, `127.0.0.1`, `[::1]`), where the port may differ. Apps that use an address scheme of their own are refused.
- The answer carries `iss`. A code works once, within two minutes.
- Access lasts an hour, a refresh token until the app's last day. Each use of a refresh token gives a new one, and the old one still works for a minute. A code used twice, or a refresh token used after that minute, stops the app.
- The administrator decides what the app may do, whatever `scope` it asks for. The token answer's `scope` says what was given: `read`, `manage`, `staff`.
- Apps are public clients: there is no client secret, and Client ID Metadata Documents are not supported. These addresses do not accept requests from pages on other sites.

## Guests, publication and bearer links

| Method/path | Body/access |
| --- | --- |
| `GET /guest/csrf` | Bounded account-free guest cookie/CSRF bootstrap |
| `GET /guest/session` | Current guest deadlines/verification |
| `POST /guest/logout` | Empty JSON and guest CSRF |
| `POST /guest/claim` | `secret`; guest cookie/CSRF, valid claim or recovery capability |
| `GET /public/{entry}/catalog` | Published service catalog/generation/availability |
| `GET /public/{entry}/slots?service=SERVICE_ID` | Published bounded signed offers |
| `GET /public/{entry}/board` | Separately enabled minimal anonymous projection |
| `GET /guest/{entry}/tickets` | Only that guest's granted tickets in this published workspace |
| `POST /guest/{entry}/command` | Guest cookie/CSRF, `idempotency-key`, generation and strict command below |
| `POST /guest/{entry}/tickets/{ticket}/recovery` | Current guest grant/CSRF; issue ticket-specific recovery capability |
| `GET /api/access` | Admitted staff/admin publication status |
| `POST /api/access` | Admin/MFA; strict booleans `guestEnabled`, `boardEnabled` |
| `POST /api/tickets/{ticket}/guest-link` | Staff/admin/CSRF; explicit single-use desk claim |
| `POST /api/tickets/{ticket}/revoke-guest` | Staff/admin/CSRF; revoke ticket guest grants/links |

Guest command envelope: `generation` UUID and `command`. Join uses `{"type":"join","serviceId":"SERVICE_ID"}`; booking uses `{"type":"book","offer":"SIGNED_OFFER"}`; cancel/check-in use `type`, `ticketId` and `ticketVersion`. It does not accept a staff-style arbitrary lane/time booking or a request-supplied tenant/guest identity. Offers/cursors are fenced to purpose/scope/generation and remain subject to current capacity/authorization.

Entry IDs route a publication; they do not authorize private ticket access. Recovery links are reusable bearer rights until their deadline/revocation, and desk claims are single-use for 15 minutes. The UI keeps bearer material in the fragment/in-memory claim flow and submits it in JSON, not a query string. Do not log or forward copied links, setup secrets or cookies. Losing browser rights without a valid capability requires staff assistance; a ticket number alone cannot restore rights.
