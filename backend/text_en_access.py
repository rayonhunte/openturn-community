"""Wording for getting in: sign-in, accounts, customer access, emails, consent notices and the server's own pages."""
ACCESS: dict[str, str] = {
    # Requests refused before they reach a rule.
    'request.malformed': 'Malformed request.',
    'request.headers.large': 'Request headers too large.',
    'request.target.large': 'Request target too large.',
    'request.body.large': 'Command body too large.',
    'request.body.timeout': 'Request body timed out.',
    'request.encoding': 'Request encoding unsupported.',
    'request.json': 'JSON request required.',
    'request.form': 'Form request required.',
    'request.method': 'Method not allowed.',
    'request.query.invalid': 'Invalid query fields.',
    'request.origin': 'Same-origin request required.',
    'request.host.configured': 'Configured host required.',
    'request.host.loopback_validation': 'Loopback validation host required.',
    'request.host.loopback_demo': 'Loopback demo host required.',
    'request.port.configured': 'Configured port required.',
    'request.proxy.required': 'Requests must come through the configured proxy.',
    'request.proxy.address': 'Proxy client address required.',
    'request.demo.header': 'Local demo command header required.',
    'request.not_found': 'Not found.',
    'request.failed': 'Request could not be completed.',
    'request.verification': 'Request verification failed. Reload and try again.',
    'request.not_permitted': 'Operation not permitted.',
    'request.change.refused': 'The change was not accepted.',

    # Sign-in and sessions.
    'signin.required': 'Sign in required.',
    'signin.reload': 'Reload the sign-in page and try again.',
    'signin.busy': 'Sign-in is busy. Try again.',
    'signin.failed': 'Authentication failed. Sign in again.',
    'signin.failed.operator': 'Authentication failed. Sign in again or contact your operator.',
    'signin.unavailable': 'Authentication temporarily unavailable. Try again.',
    'signin.database.unavailable': 'Authentication database unavailable. Try again.',
    'signin.database.conflict': 'Database state conflict. Refresh before trying again.',
    'signin.session.unavailable': 'Session unavailable. Sign in again.',
    'signin.session.expired': 'Session expired. Sign in again.',
    'signin.session.changed': 'Session changed. Sign in again.',
    'signin.session.verification_due': 'Session verification due. Retry after refreshing your session.',
    'signin.workspace.none': 'This account has no workspace access. Contact your operator.',
    'signin.workspace.permission': 'Workspace permission required.',
    'signin.workspace.timeout': 'Workspace selection timed out. Sign in again.',
    'signin.workspace.select': 'Select an authorized workspace first.',
    'signin.mfa.timeout': 'MFA sign-in timed out. Sign in again.',
    'signin.authenticator.required': 'Authenticator verification required.',
    'signin.authenticator.enrolled': 'An authenticator is already enrolled. Contact your operator for recovery.',
    'signin.authenticator.rejected': 'Authenticator code rejected. Try again or sign out to restart.',
    'signin.authenticator.failed': 'Authenticator verification failed.',
    'signin.authenticator.unavailable': 'Authenticator unavailable. Contact your operator.',
    'signin.demo.required': 'Demo sign-in required.',
    'signin.demo.password.wrong': 'That password is not right.',

    # Built-in accounts and passwords.
    'account.link.unusable': 'This link has expired or was already used. Ask your administrator for a new one.',
    'account.password.short': 'Use a password of at least {minimum} characters.',
    'account.password.email': 'Your password cannot be your email address.',

    # Customer access to tickets.
    'guest.unavailable': 'Ticket or entry unavailable.',
    'guest.session.unavailable': 'Guest session unavailable. Open your saved ticket link or start again.',
    'guest.session.expired': 'Guest session expired.',
    'guest.workspace.changed': 'Workspace changed. Refresh before continuing.',
    'guest.ticket.limit': 'Guest ticket limit reached. Cancel a ticket or ask staff for group assistance.',
    'guest.offer.expired': 'Slot offer expired or unavailable. Choose another slot.',
    'guest.updates.finished': 'This ticket is finished, so no more updates are sent.',
    'guest.updates.unavailable': 'Email updates are not available here.',
    'guest.notice.changed': 'The notice changed. Reload and read it again.',
    'request.email.invalid': 'Enter a valid email address.',
    'guest.bay': 'Bay {number}',  # The number has two digits: Bay 03.

    # The Team screen.
    'team.exists': 'That email address already has an account.',
    'team.missing': 'That person is no longer in your team. Refresh and try again.',
    'team.self': 'You cannot change your own access. Ask another administrator.',
    'team.disabled': 'Turn this account on before resetting its password.',

    # A business's own name and colour.
    'brand.name': 'Enter the name your customers know.',
    'brand.color.format': 'Choose the colour with the picker, or use a code like #1c5847.',
    'brand.color.light': 'That colour is too light for white text to be read on it. Choose a darker one.',

    # Rate and capacity limits.
    'limit.capacity': 'Request capacity unavailable. Contact staff; existing tickets remain valid.',
    'limit.rate': 'Too many requests. Wait before trying again, or contact staff.',
    'limit.workspace.requests': 'Workspace request capacity reached. Contact staff; existing retries remain valid.',
    'limit.workspace.guests': 'Workspace guest access capacity reached. Contact staff.',
    'limit.signin.attempts': 'Too many authentication attempts. Try again later.',
    'limit.demo.attempts': 'Too many attempts. Wait a few minutes and try again.',
    'limit.waitlist.signups': 'Too many sign-ups from here. Try again later.',
    'limit.waitlist.closed': 'The waitlist is full.',
    'limit.waitlist.full': 'The waitlist is full right now. Email help@hunteinvest.com instead.',

    # Consent notices, each stored by its version with the consent, and what staff see for a message.
    'notice.session': (
        'Optional. We use this address only to send updates about this ticket. It is deleted with the '
        "ticket's data, at most 48 hours after the workspace opened. You can stop updates at any time."),
    'notice.session.returning': (
        'Optional. We use this address only to send updates about this ticket. It is deleted with the '
        "ticket's data, at most 48 hours after the workspace opened. You can stop updates at any time. "
        'We keep a scrambled code that cannot be turned back into your '
        'address, so this business can recognise a returning customer.'),
    'notice.calendar': (
        'Optional. We use this address only to send updates about this ticket. It is deleted about '
        'two days after the visit ends or is cancelled. '
        'You can stop updates and delete this address at any time.'),
    'notice.calendar.returning': (
        'Optional. We use this address only to send updates about this ticket. It is deleted about '
        'two days after the visit ends or is cancelled. '
        'You can stop updates and delete this address at any time. '
        'We keep a scrambled code that cannot be turned back into your '
        'address, so this business can recognise a returning customer.'),
    'notice.delivery.none': 'no message yet',
    'notice.delivery.queued': 'queued',
    'notice.delivery.sent': 'sent',
    'notice.delivery.delivered': 'delivered',
    'notice.delivery.failed': 'not delivered',
    'notice.delivery.capped': 'not sent: daily limit',

    # Ticket emails.
    'email.sender': '{business} via OpenTurn',
    'email.subject.joined': '{name}: you are in the queue',
    'email.subject.booked': '{name}: your booking',
    'email.subject.called': '{name}: it is your turn',
    'email.subject.update': '{name}: update on your ticket',
    'email.footer.about': 'This message is only about your ticket. Replies to it are not read.',
    'email.footer.stop': 'Stop these emails: {link}',
    'email.footer.sender': 'Sent by OpenTurn for {name}.',

    # The page an email's stop link opens.
    'stop.title': 'OpenTurn email updates',
    'stop.ask.heading': 'Stop email updates',
    'stop.ask.text': ('Choose the button to stop email updates about this ticket. '
                      'Your address is deleted. Your ticket is not affected.'),
    'stop.ask.button': 'Stop email updates',
    'stop.done.heading': 'Email updates stopped',
    'stop.done.text': ('No more emails will be sent about this ticket, and the address '
                       'has been deleted. If updates had already been stopped, nothing changed. '
                       'You can close this page.'),

    # First-time setup of a self-hosted install.
    'setup.invalid': 'Some details are missing or not valid. Check the form.',
    'setup.code.wrong': 'This setup code is not right. Open the newest link from the installer.',
    'setup.exists': 'This install already has a business.',
}
