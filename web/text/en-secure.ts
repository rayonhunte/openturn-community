// The English wording of the staff sign-in page and signed-in workspace (web/auth.tsx).
// Same rules as en.ts: {parts} to fill in, .one/.other for plural forms.
export const secure={
 // Starting up
 'secure.config.invalid':'Invalid application configuration.',
 'secure.opening':'Opening OpenTurn…',

 // Session and request messages
 'secure.signin.unavailable.retry':'Sign-in temporarily unavailable. Try again.',
 'secure.access.removed':'Workspace access was removed. Contact your operator.',
 'secure.session.unavailable':'Session temporarily unavailable. Retry before continuing.',
 'secure.session.expired':'Session expired. Sign in again.',
 'secure.session.changed.continue':'Session changed. Review the workspace before continuing.',
 'secure.request.failed':'Request could not be completed.',
 'secure.workspace.unavailable':'Workspace temporarily unavailable. Try again.',
 'secure.session.changed.retry':'Session changed. Review the workspace before trying again.',
 'secure.session.changed':'Session changed.',
 'secure.request.uncertain':'The request outcome is uncertain. Retry the original request.',
 'secure.request.capacity':'Capacity unavailable. Contact staff.',
 'secure.request.service':'Service unavailable. Retry the original request.',
 'secure.request.command':'Command failed.',
 'secure.request.done':'Request completed. The workspace is up to date.',
 'secure.signin.unavailable':'Sign-in temporarily unavailable.',

 // Page frame
 'secure.checking':'Checking your session…',
 'secure.header':'Secure workspace',
 'secure.session.retry':'Retry session',
 'secure.pending.note':'Resolve the previous request before issuing another command.',
 'secure.pending.retry':'Retry last request',

 // Signing in
 'secure.signin.title':'Staff sign in',
 'secure.signin.note':'Use your invited staff or administrator account.',
 'secure.signin.email':'Email',
 'secure.signin.password':'Password',
 'secure.signin.submit':'Sign in',
 'secure.signin.restart':'Restart sign-in',
 'secure.signin.help':'Need an invitation, password reset or authenticator recovery? Contact your workspace operator. Customer access requires a workspace entry or ticket link.',

 // The session
 'secure.session.choose':'Signed in. Choose your workspace below.',
 'secure.session.as.before':'Signed in as ',
 'secure.signout':'Sign out',
 'secure.signout.all':'Sign out all devices',
 'secure.session.ends':'Maximum session ends {time} UTC. Inactivity locks this workspace after 30 minutes; background updates do not extend it.',
 'secure.session.warning.signin':'Complete sign-in before this window expires; activity cannot extend it.',
 'secure.session.warning.idle':'Your session will expire soon. Interact with the workspace to remain signed in.',

 // Choosing a workspace
 'secure.workspace.choose':'Choose a workspace',
 'secure.workspace.current':'Current workspace',
 'secure.workspace.select':'Select a workspace you have access to.',
 'secure.workspace.required':'Choose a workspace to continue. No workspace data is available until your membership is verified.',

 // Authenticator check
 'secure.mfa.title':'Verify your authenticator',
 'secure.mfa.note':'Administrator access and accounts with an enrolled authenticator require a verification code.',
 'secure.mfa.setup':'Set up authenticator',
 'secure.mfa.code.label':'Authenticator code',
 'secure.mfa.verify':'Verify code',

 // Sections of the workspace
 'secure.tabs.desk':'Staff desk',
 'secure.tabs.settings':'Configuration',
 'secure.tabs.team':'Team',
 'secure.tabs.agents':'Agents',
 'secure.tabs.messages':'Customer messages',
 'secure.tabs.security':'Account security',

 // Account security
 'secure.security.title':'Authenticator',
 'secure.security.enrolled':'An authenticator is enrolled. Contact your operator for factor recovery.',

 // Staff desk
 'secure.desk.title':'Staff desk',
 'secure.desk.expired':'Workspace expired; contact your operator.',
 'secure.desk.note':'Appointments and walk-ins share the same resources.',
 'secure.desk.issue':'Issue {service} ticket',
 'secure.desk.start':'Start service',
 'secure.desk.complete':'Complete service',
 'secure.desk.call':'Call next eligible',
 'secure.desk.tickets.title':'Waiting and booked tickets',
 'secure.desk.checkin':'Check in',
 'secure.desk.noshow':'Release no-show',
 'secure.desk.cancel':'Cancel ticket',
 'secure.desk.guidance.booked':'{number}: {arrival} Staff no-show release opens {time}.',
 'secure.desk.guidance.active':'{number}: Ticket is {status}. Cancellation releases its held capacity.',

 // Configuration: bays
 'secure.brand.saved':'Name and colour saved.',
 'secure.bays.title':'Resource capacity',
 'secure.bays.note':'Add, rename, pause or remove bays. Up to {max}.',
 'secure.bays.name.label':'Bay name',
 'secure.bays.name.aria':'Name of {name}',
 'secure.bays.rename':'Rename',
 'secure.bays.pause.aria':'Pause {name}',
 'secure.bays.resume.aria':'Resume {name}',
 'secure.bays.pause':'Pause',
 'secure.bays.resume':'Resume',
 'secure.bays.remove.aria':'Remove {name}',
 'secure.bays.remove':'Remove',
 'secure.bays.kept':'A bay that has tickets can be paused but not removed.',

 // Configuration: limits
 'secure.limits.title':'Limits',
 'secure.limits.note':'How many services and bays this business may have. Each cannot go below the number you have now.',
 'secure.limits.services':'Most services',
 'secure.limits.bays':'Most bays',
 'secure.limits.save':'Save limits',
 'secure.limits.ceiling':'Up to {services} services and {bays} bays.',
 'secure.loading':'Loading workspace…',

 // Authenticator setup key
 'secure.key.blocked':'Copying is blocked here. Select the key and copy it.',
 'secure.key.copied':'Key copied.',
 'secure.key.scan':'Scan this code with your authenticator app:',
 'secure.key.qr':'QR code for your authenticator app',
 'secure.key.byhand':'Or add this setup key by hand:',
 'secure.key.add':'Add this setup key to your authenticator app:',
 'secure.key.copy':'Copy key',

 // Choosing a password from a one-time link
 'secure.password.mismatch':'The two passwords do not match.',
 'secure.password.failed':'Password could not be saved. Try again.',
 'secure.password.saved':'Password saved. Sign in with your email and new password.',
 'secure.password.unreachable':'OpenTurn could not be reached. Check the connection and try again.',
 'secure.password.title':'Choose your password',
 'secure.password.note':'Use at least 12 characters. A few unrelated words work well. This link works once.',
 'secure.password.new':'New password',
 'secure.password.repeat':'Repeat new password',
 'secure.password.save':'Save password',
 'secure.password.signin':'Go to sign in',

 // Booking at the desk
 'secure.booking.failed':'Could not load appointment slots.',
 'secure.booking.title':'Book at the desk',
 'secure.booking.note':'Appointments reserve planned capacity; active work can delay the actual service start.',
 'secure.booking.none':'No appointment fits the opening hours and available capacity.',
 'secure.booking.service':'Booking service',

 // Configuration: name and colour
 'secure.brand.title':'Name and colour',
 'secure.brand.note':'Your pages show this name and colour in place of OpenTurn\'s. The OpenTurn notice at the foot of every page stays.',
 'secure.brand.name':'Business name',
 'secure.brand.colour':'Colour',
 'secure.brand.preview':'Your name',
 'secure.brand.unreadable':'That colour is too light for white text to be read on it. Choose a darker one.',
 'secure.brand.save':'Save name and colour',
 'secure.brand.default':'Use the default colour',

 // Configuration: services and hours
 'secure.services.title':'Services and hours',
 'secure.services.calendar':'Regular opening times are managed in Business calendar above.',
 'secure.services.utc':'Hours use UTC and must start and finish on the same day.',
 'secure.services.note':'Existing tickets keep their duration. Changes that strand bookings are rejected; serve or cancel those bookings first.',
 'secure.services.name':'Service name',
 'secure.services.duration':'Duration',
 'secure.services.open':'Opening hour UTC',
 'secure.services.close':'Closing hour UTC',
 'secure.services.save':'Save service',
} as const;
