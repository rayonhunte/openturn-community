"""Wording for the desk: queue and booking rules, ticket updates, the privacy summary."""
DESK: dict[str, str] = {
    # Ticket updates: what a customer and the desk read after each step.
    "event.joined": "{ticket} joined for {service}.",
    "event.simulated": "Updates are simulated here.",
    "event.booked": "{ticket} reserved a {minutes}-minute appointment. Please check in on arrival.",
    "event.moved_from_queue": "{ticket} moved from the queue to a booked time. Please check in on arrival.",
    "event.moved": "{ticket} moved to a new time. Please check in on arrival.",
    "event.called": "{ticket}, please come to {bay}.",
    "event.cancelled": "{ticket} cancelled. Its capacity is available again.",
    "event.late": "{ticket} arrived over 10 minutes late and joins the walk-in queue; its reservation is released.",
    "event.arrived": "{ticket} checked in.",
    "event.no_show": "{ticket} missed its arrival window. Reservation released.",
    "event.started": "{ticket} is now in service.",
    "event.completed": "{ticket} is complete. Thanks for visiting.",

    # Why a bay can or cannot call a ticket now.
    "reason.paused": "This bay is paused. Resume it in configuration before calling.",
    "reason.occupied": "Complete or release the current ticket; overruns keep the bay occupied.",
    "reason.due": "Due, checked-in appointment first on its reserved bay.",
    "reason.walkin": "Oldest eligible walk-in that fits opening hours and reservations.",
    "reason.closed": "Closed for new walk-in service. Due, checked-in appointments retain priority.",
    "reason.no_fit": "Waiting work does not fit before closing or this bay's next reservation.",
    "reason.no_arrival": "No eligible arrival. Booked tickets must check in and reach their scheduled time.",

    # Tickets.
    "rule.tickets.full": "There are already 500 open tickets. Finish or cancel some first.",
    "rule.tickets.full_demo": "This workspace has reached its limit of 500 tickets. Reset the demo to continue.",
    "rule.ticket.missing": "Ticket not found.",
    "rule.ticket.changed": "This ticket changed. Refresh and try again.",
    "rule.ticket.not_movable": "Only a waiting or booked ticket can move to a booked time.",
    "rule.ticket.same_time": "This ticket is already booked for that time.",
    "rule.ticket.not_cancellable": "This ticket can no longer be cancelled.",
    "rule.ticket.not_called": "Call this ticket first.",
    "rule.ticket.not_started": "Start service before completing it.",
    "rule.slot.gone": "That slot is no longer available. Choose another slot.",
    "rule.date.format": "Use a calendar date in YYYY-MM-DD format.",
    "rule.checkin.not_booked": "Only booked appointments can check in.",
    "rule.checkin.early": "Check-in opens 15 minutes before the appointment.",
    "rule.noshow.early": "No-show release opens 10 minutes after a missed appointment.",
    "rule.call.paused": "No eligible ticket. This bay is paused. Resume it in configuration before calling.",
    "rule.call.occupied":
        "No eligible ticket. Complete or release the current ticket; overruns keep the bay occupied.",
    "rule.call.closed": "No eligible ticket. Closed for new walk-in service. Due, checked-in appointments retain priority.",
    "rule.call.no_fit": "No eligible ticket. Waiting work does not fit before closing or this bay's next reservation.",
    "rule.call.no_arrival":
        "No eligible ticket. No eligible arrival. Booked tickets must check in and reach their scheduled time.",

    # Services, bays, hours and limits.
    "rule.service.unavailable": "Choose an available service.",
    "rule.service.unknown": "Choose an existing service.",
    "rule.service.missing": "Service not found.",
    "rule.service.invalid": "Use a service name up to 50 characters and a short description.",
    "rule.service.too_long": "That duration does not fit inside the opening hours.",
    "rule.service.last": "Keep at least one service available.",
    "rule.service.has_tickets": "This service has tickets. Turn it off instead of removing it.",
    "rule.settings.invalid": "Use a service name, 5–120 minutes, and opening hours long enough for the service.",
    "rule.bay.paused": "This bay is paused.",
    "rule.bay.busy": "Complete the current ticket before calling another.",
    "rule.bay.invalid": "Invalid bay.",
    "rule.bay.in_use": "Finish active work and cancel or serve reservations before pausing this bay.",
    "rule.bay.name": "Use a bay name up to 50 characters.",
    "rule.bay.missing": "Bay not found.",
    "rule.bay.last": "Keep at least one bay.",
    "rule.bay.has_tickets": "This bay has tickets. Pause it instead of removing it.",
    "rule.hours.in_calendar": "Change opening times in the business calendar.",
    "rule.calendar.invalid": "Use valid business hours and date overrides.",
    "rule.calendar.closed_weekend": "Weekend closed",
    "rule.calendar.closed": "Closed",
    "rule.appointments.outside_calendar":
        "Existing appointments fall outside the updated business calendar. Serve or cancel them first.",
    "rule.appointments.outside_hours": "Existing appointments fall outside those hours. Serve or cancel them first.",
    "rule.appointments.outside_zone":
        "Existing appointments fall outside that time zone's hours. Serve or cancel them first.",
    "rule.zone.unknown": "Choose a time zone from the list.",
    "rule.zone.quarter": "UTC offsets are whole quarter hours.",
    "rule.limit.services": "You can have up to {limit} services.",
    "rule.limit.services_demo": "A demo org can have up to {limit} services.",
    "rule.limit.bays": "You can have up to {limit} bays.",
    "rule.limit.bays_demo": "A demo org can have up to {limit} bays.",
    "rule.limit.demo_fixed": "A demo keeps its limits of {services} services and {bays} bays.",
    "rule.limit.below_services": "You already have {count} services. Remove some before lowering the limit.",
    "rule.limit.below_bays": "You already have {count} bays. Remove some before lowering the limit.",

    # Requests the rules cannot read.
    "rule.field.missing": "Missing {field}.",
    "rule.field.integer": "{field} must be an integer from {low} to {high}.",
    "rule.command.unknown": "Unknown command.",
    "rule.request.invalid": "Invalid request fields.",
    "rule.hook.unverified": "Callback could not be verified.",
    "rule.history.page_size": "Page size must be between 1 and 100.",
    "rule.history.expired": "Workspace expired.",
    "rule.history.cursor": "History cursor unavailable. Reload the current workspace.",

    # The demo.
    "rule.demo.expired": "This demo workspace has expired. Reset it to start a new 48-hour session.",
    "rule.demo.structure_only": "Adding or removing services and bays is available only in demo sandboxes.",
    "rule.demo.zone_only": "Changing the time zone is available only in demo sandboxes.",
    "rule.demo.lifecycle": "Demo lifecycle controls are unavailable in secure mode.",

    # Storage and sandbox refusals.
    "store.retry.reused": "Retry key was reused for a different command.",
    "store.workspace.changed": "The workspace changed. Review the refreshed view and try again.",
    "store.workspace.reset": "This workspace was reset. Refresh before trying again.",
    "store.workspace.ended": "This workspace has ended. Whoever runs it can reset it.",
    "store.workspace.unimported": "Import an explicit fictional fixture for this workspace first.",
    "store.database.conflict": "Database capacity or state conflict. Refresh and choose an available ticket or slot.",
    "store.database.busy": "Database busy. Retry the same command with its original retry key.",
    "store.database.unavailable": "Database unavailable or busy. Retry the same command with its original retry key.",
    "store.demo.command_limit": "Demo command limit reached. Reset this local workspace to continue.",
    "store.demo.session_changed": "The demo session changed. Refresh before trying again.",
    "store.demo.expired": "Demo expired. Reset to continue.",
    "store.sandbox.missing": "Create a demo org to continue.",
    "store.sandbox.gone": "This demo org has expired or was deleted. Create a new one.",
    "store.sandbox.too_many": "Too many demo orgs created from this device. Try again later.",
    "store.sandbox.capacity": "The demo is at capacity right now. Try again later.",
    "store.sandbox.sample_only": "Sample tickets are only available for the sample org.",
    "store.maintenance.conflict": "Maintenance database state conflict; inspect before retrying.",
    "store.maintenance.unavailable": "Maintenance database unavailable; retry the bounded batch.",
    "store.maintenance.incomplete": "Maintenance could not be completed.",
    "store.maintenance.failure": "Maintenance internal failure.",
    "store.cleanup.failure_status": "Cleanup internal failure; inspect the operator status.",
    "store.cleanup.unsafe": "Cleanup configuration unavailable or unsafe.",
    "store.cleanup.failure": "Cleanup internal failure.",

    # Read by the customers of a real business, so it speaks about that business and never about the demo.
    "privacy.contact_named":
        "To ask about that, about your ticket, or about copies the business keeps, contact: {contact}",
    "privacy.contact_staff": "Ask its staff about that, about your ticket, or about copies the business keeps.",
    "privacy.summary": """How this business keeps ticket data

OpenTurn is the software this business uses to run its queue and appointments. The business decides how long
ticket data is kept. {contact}

Open tickets and upcoming appointments stay until they are finished or cancelled. Finished and cancelled tickets,
with their history, are deleted automatically after {days} days. If the booking page shows an end date, ticket
access ends then and everything is deleted, normally within five minutes. An outage can delay any deletion.

Your browser's access to your tickets ends after at most 48 hours. A recovery link ends at the time shown when
you create it. For a future appointment that can be up to 48 hours after its planned start. Staff can end
either one earlier.

If you add an email address, it is used only for updates about that ticket. It is deleted at once when you
stop updates, and otherwise about two days after the visit ends or is cancelled. If this business recognises returning customers, it also keeps a code that
cannot be turned back into your address, with a visit count, dates and services used, until you ask for its removal.

Staff accounts and the business's own settings stay until they are removed. Records of cleanup work are kept for
seven days. Counters that limit abuse use scrambled keys that expire within one hour.

Deleting data does not erase it from backups, from the database's internal files or from copies people saved.
The business decides how long backups are kept.
""",
}
