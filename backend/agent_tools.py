"""What an agent may ask for. No tool returns a customer's address or any other detail of one. The ones that
change something, and the ones about staff, are listed only for a key made with that permission; agent_changes.py
and agent_staff.py carry them out.

Codes such as ``waiting`` and field names stay English in every language: programs read them. Descriptions
are wording and come from the catalogue.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import text

from . import about, agent_staff
from .agent_changes import (
    Arguments,
    RemoveBay,
    RemoveService,
    SaveBay,
    SaveService,
    SetBayOpen,
    SetHours,
    apply,
    bays,
    hours,
    schema,
    services,
    version,
)
from .agent_staff import AddStaff, TurnOffStaff
from .business_calendar import booking_days, local_time, zone_name
from .domain import ACTIVE, MINUTE, clock, forecast, limits, local_midnight, workspace_availability
from .pg_config import REVISION
from .postgres import OF_CURRENT, instant
from .text import say

MOST = 200  # Tickets in one answer. A full queue can hold 500, which is more than an agent can use at once.
ORDER = {'serving': 0, 'called': 1, 'waiting': 2, 'booked': 3}
# Minutes after which a job that runs every minute (or every five, on a hosted service) is late.
LATE = 15
JOBS = {'business': 'business-cleanup', 'auth': 'sign-in-cleanup', 'messages': 'messages'}


@dataclass(frozen=True)
class View:
    """One reading of the business."""
    store: object
    agent: object
    state: dict
    real: int

    @property
    def connection(self):
        return self.agent.connection

    @property
    def now(self):
        return clock(self.state, self.real)

    def time(self, at):
        return local_time(self.state, at) if at is not None else None

    def names(self, group):
        return {row['id']: row['name'] for row in self.state[group]}


def queue_now(view):
    s, services, bays = view.state, view.names('services'), view.names('lanes')
    tickets = [t for t in s['tickets'] if t['status'] in ORDER]
    tickets.sort(key=lambda t: (ORDER[t['status']], t.get('scheduledAt') if t['status'] == 'booked' else
                                t.get('calledAt') if t['status'] in ACTIVE else t['createdAt'], t['number']))
    return {'opening': workspace_availability(s, view.real)['state'],
            'counts': {status: sum(t['status'] == status for t in tickets) for status in ORDER},
            'tickets': [{'ticket': t['number'], 'status': t['status'], 'service': services.get(t['serviceId']),
                         'kind': 'walk-in' if t['kind'] == 'walkin' else 'appointment', 'bay': bays.get(t.get('laneId')),
                         'arrivedAt': view.time(arrival(t)), 'bookedFor': view.time(t.get('scheduledAt'))}
                        for t in tickets[:MOST]],
            'notShown': max(0, len(tickets)-MOST)}


def arrival(t):
    """When the customer was there: at check-in for a booking, on joining for a walk-in."""
    return t.get('arrivedAt') or (t['createdAt'] if t['kind'] == 'walkin' else None)


def wait_times(view):
    services, estimates = view.names('services'), forecast(view.state, view.real)
    waiting = sorted((t for t in view.state['tickets'] if t['status'] == 'waiting'), key=lambda t: (t['createdAt'], t['number']))
    found = []
    for t in waiting:
        # Nothing to go on: a checked-in booking whose bay is paused.
        estimate = estimates.get(t['id'], {'minutes': None, 'uncertain': True, 'reason': 'paused'})
        found.append({'ticket': t['number'], 'service': services.get(t['serviceId']), 'minutes': estimate['minutes'],
                      'uncertain': estimate['uncertain'], 'reason': estimate.get('reason')})
    return {'waiting': found[:MOST], 'notShown': max(0, len(found)-MOST)}


def open_bays(view):
    at = {t['laneId']: t for t in view.state['tickets'] if t['status'] in ACTIVE and t.get('laneId')}
    return {'bays': [{'bay': lane['name'], 'state': 'open' if lane['staffed'] else 'paused',
                      'ticket': at[lane['id']]['number'] if lane['id'] in at else None,
                      'ticketStatus': at[lane['id']]['status'] if lane['id'] in at else None}
                     for lane in view.state['lanes']]}


def today_summary(view):
    s, since = view.state, local_midnight(view.state, view.now)
    done = dict(view.connection.execute(text(f"""SELECT type,count(*) FROM openturn.events
        WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id AND {OF_CURRENT}
        AND type IN ('completed','cancelled','no-show') AND at>=:since GROUP BY type"""),
                                        {**view.store.scope, 'since': instant(since)}).all())
    waits = [max(0, t['calledAt']-(arrival(t) or t['createdAt']))/MINUTE for t in s['tickets']
             if t.get('calledAt', -1) >= since]
    return {'date': view.time(since)[:10], 'served': done.get('completed', 0), 'cancelled': done.get('cancelled', 0),
            'missed': done.get('no-show', 0), 'called': len(waits),
            'averageWaitMinutes': round(sum(waits)/len(waits), 1) if waits else None}


def business_settings(view):
    s = view.state
    return {'settingsVersion': version(view.store, view.connection, s), 'services': services(s), 'bays': bays(s),
            **hours(s), 'bookingDaysAhead': booking_days(s),
            'limits': {'services': limits(s)['services'], 'bays': limits(s)['bays']}}


def app_health(view):
    last = dict(view.connection.execute(text('SELECT job,at FROM openturn_auth.agent_jobs()')).all())
    real = instant(view.real)

    def job(name):
        at = last.get(name)
        ago = max(0, int((real-at).total_seconds()//60)) if at else None
        return {'job': JOBS[name], 'state': 'never-ran' if at is None else 'late' if ago > LATE else 'working',
                'minutesSinceLastSuccess': ago}
    # The database answered to get here, and the app does not start against another revision.
    return {'database': 'working', 'databaseRevision': REVISION, 'version': about.VERSION,
            'jobs': [job(name) for name in JOBS]}


@dataclass(frozen=True)
class Tool:
    name: str
    title: str  # Entries in the catalogue.
    description: str
    run: Callable | None = None  # What a reading tool answers with.
    arguments: type = Arguments
    permission: str = 'read'
    replaces: bool = False  # It can overwrite or remove something, so an agent should ask first.
    changes: bool = True  # Only read where the permission is more than reading.

    def shown(self):
        return {'name': self.name, 'title': say(self.title), 'description': say(self.description),
                'inputSchema': schema(self.arguments),
                # Hints for the agent's own screens. The key's permission is what is enforced.
                'annotations': {'title': say(self.title), 'readOnlyHint': self.permission == 'read' or not self.changes,
                                'destructiveHint': self.replaces,
                                'idempotentHint': True, 'openWorldHint': False}}


TOOLS = {tool.name: tool for tool in (
    Tool('queue_now', 'agent.queue.title', 'agent.queue.about', queue_now),
    Tool('wait_times', 'agent.waits.title', 'agent.waits.about', wait_times),
    Tool('open_bays', 'agent.bays.title', 'agent.bays.about', open_bays),
    Tool('today_summary', 'agent.today.title', 'agent.today.about', today_summary),
    Tool('business_settings', 'agent.settings.title', 'agent.settings.about', business_settings),
    Tool('app_health', 'agent.health.title', 'agent.health.about', app_health),
    Tool('save_service', 'agent.service.save.title', 'agent.service.save.about', arguments=SaveService,
         permission='manage', replaces=True),
    Tool('remove_service', 'agent.service.remove.title', 'agent.service.remove.about', arguments=RemoveService,
         permission='manage', replaces=True),
    Tool('save_bay', 'agent.bay.save.title', 'agent.bay.save.about', arguments=SaveBay,
         permission='manage', replaces=True),
    Tool('remove_bay', 'agent.bay.remove.title', 'agent.bay.remove.about', arguments=RemoveBay,
         permission='manage', replaces=True),
    Tool('set_bay_open', 'agent.bay.open.title', 'agent.bay.open.about', arguments=SetBayOpen,
         permission='manage', replaces=True),
    Tool('set_hours', 'agent.hours.title', 'agent.hours.about', arguments=SetHours,
         permission='manage', replaces=True),
    Tool('list_staff', 'agent.staff.list.title', 'agent.staff.list.about', permission='staff', changes=False),
    Tool('add_staff', 'agent.staff.add.title', 'agent.staff.add.about', arguments=AddStaff, permission='staff'),
    Tool('turn_off_staff', 'agent.staff.off.title', 'agent.staff.off.about', arguments=TurnOffStaff,
         permission='staff', replaces=True),
)}


def allowed(agent):
    return [tool for tool in TOOLS.values() if tool.permission in agent.permissions]


def call(auth, agent, tool, sent):
    """``sent`` holds only what the agent sent, already checked against the tool's arguments."""
    if tool.permission == 'staff':
        return agent_staff.apply(auth, agent, tool.name, sent)
    if tool.permission != 'read':
        return apply(auth, agent, tool.name, sent)
    snapshot = auth.store.snapshot(history=False)
    view = View(auth.store, agent, snapshot.state, snapshot.real)
    return {'now': view.time(view.now), 'timeZone': zone_name(view.state), **tool.run(view)}
