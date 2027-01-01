"""What an agent may change with a key made for it: services, bays and hours.

Each change goes through the same command, with the same rules, as an administrator's own. Around it:

- The agent names the version of the settings it last read. If they have changed since, it must read again.
- An exact repeat is answered as done and does nothing more. The version moves on with every agent's change,
  so the same request can only ever mean the same change; no separate retry number is asked of the agent.
- The old and new values go on record with the key that made the change, in the same transaction.
"""
from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .business_calendar import configuration
from .commands import Identifier
from .domain import RuleError
from .postgres import settings
from .text import say

DAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
DayName = Literal['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
Time = Annotated[str, Field(strict=True, pattern=r'^(([01][0-9]|2[0-3]):[0-5][0-9]|24:00)$')]
Label = Annotated[str, Field(strict=True, min_length=1, max_length=50)]


# Arguments. A description is an entry in the catalogue, read when the tool is listed. Leaving a field out
# keeps what is there: its default is never used, only which fields were sent.
class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Change(Arguments):
    settingsVersion: str = Field(strict=True, min_length=1, max_length=64, description='agent.field.version')


class SaveService(Change):
    id: Identifier = Field(default=None, description='agent.field.service.save')
    name: Label = Field(default=None, description='agent.field.service.name')
    description: str = Field(default=None, strict=True, max_length=300, description='agent.field.service.about')
    minutes: int = Field(default=None, strict=True, ge=5, le=120, description='agent.field.service.minutes')
    offered: bool = Field(default=None, strict=True, description='agent.field.service.offered')


class RemoveService(Change):
    id: Identifier = Field(description='agent.field.service.id')


class SaveBay(Change):
    id: Identifier = Field(default=None, description='agent.field.bay.save')
    name: Label = Field(description='agent.field.bay.name')


class RemoveBay(Change):
    id: Identifier = Field(description='agent.field.bay.id')


class SetBayOpen(Change):
    id: Identifier = Field(description='agent.field.bay.id')
    open: bool = Field(strict=True, description='agent.field.bay.open')


class ChangedDate(Arguments):
    date: str = Field(strict=True, pattern=r'^\d{4}-\d{2}-\d{2}$', description='agent.field.date')
    closed: bool = Field(strict=True, description='agent.field.date.closed')
    opens: Time | None = Field(default=None, description='agent.field.date.opens')
    closes: Time | None = Field(default=None, description='agent.field.date.closes')
    reason: str = Field(default='', strict=True, max_length=120, description='agent.field.date.reason')


class SetHours(Change):
    openDays: list[DayName] = Field(default=None, max_length=7, description='agent.field.hours.days')
    opens: Time = Field(default=None, description='agent.field.hours.opens')
    closes: Time = Field(default=None, description='agent.field.hours.closes')
    changedDates: list[ChangedDate] = Field(default=None, max_length=128, description='agent.field.hours.dates')


def schema(arguments):
    """The arguments as JSON Schema, whole in one piece, with the descriptions in the install's language."""
    whole = arguments.model_json_schema()
    parts = whole.pop('$defs', {})

    def plain(node):
        if isinstance(node, list):
            return [plain(item) for item in node]
        if not isinstance(node, dict):
            return node
        if '$ref' in node:
            return plain(parts[node['$ref'].rsplit('/', 1)[1]])
        kept = {}
        for key, value in node.items():
            if key == 'properties':
                kept[key] = {name: plain(field) for name, field in value.items()}
            elif key == 'description':
                kept[key] = say(value)
            elif key not in {'title', 'default'}:
                kept[key] = plain(value)
        return kept
    return {'type': 'object', 'properties': {}, **plain(whole)}


# The settings as an agent reads them, and as the record keeps them.

def of_day(minutes):
    return f'{minutes//60:02d}:{minutes%60:02d}' if minutes is not None else None


def minutes_of(value):
    return int(value[:2])*60+int(value[3:]) if value is not None else None


def services(state):
    return [{'id': x['id'], 'name': x['name'], 'description': x['description'], 'minutes': x['duration'],
             'offered': x['enabled']} for x in state['services']]


def bays(state):
    return [{'id': x['id'], 'name': x['name'], 'open': x['staffed']} for x in state['lanes']]


def hours(state):
    saved = configuration(state)
    return {'openDays': [DAYS[day] for day in sorted(saved['weekdays'])],
            'opens': of_day(saved['opening']), 'closes': of_day(saved['closing']),
            'changedDates': [{'date': x['date'], 'closed': x['closed'], 'reason': x['reason'],
                              'opens': None if x['closed'] else of_day(x['opening']),
                              'closes': None if x['closed'] else of_day(x['closing'])} for x in saved['exceptions']]}


def version(store, connection, state):
    """Changes whenever a setting does, and never because a ticket moved. The count of changes is part of it, so
    settings that are changed and then changed back, by a person or an agent, do not get an old version again."""
    count = connection.execute(text("""SELECT settings_version FROM openturn.workspaces
        WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"""), store.scope).scalar_one()
    seen = [state['session'], count, settings(state)]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:24]


# Each tool's request as the app's own command.

def save_service(state, sent):
    held = next((x for x in state['services'] if x['id'] == sent.get('id')), None)
    if 'id' in sent and held is None:
        raise RuleError(say('rule.service.missing'), 404)
    if held is None and not {'name', 'minutes'} <= set(sent):
        raise RuleError(say('agent.service.new'), 400)
    held = held or {'description': '', 'enabled': True}
    return {'type': 'service_upsert', **({'serviceId': sent['id']} if 'id' in sent else {}),
            'name': sent.get('name', held.get('name')), 'duration': sent.get('minutes', held.get('duration')),
            'description': sent.get('description', held['description']), 'enabled': sent.get('offered', held['enabled'])}


def save_bay(state, sent):
    return {'type': 'lane_upsert', **({'laneId': sent['id']} if 'id' in sent else {}), 'name': sent['name']}


def set_hours(state, sent):
    calendar = dict(configuration(state))
    if 'openDays' in sent:
        calendar['weekdays'] = sorted(DAYS.index(day) for day in sent['openDays'])
    if 'opens' in sent:
        calendar['opening'] = minutes_of(sent['opens'])
    if 'closes' in sent:
        calendar['closing'] = minutes_of(sent['closes'])
    if 'changedDates' in sent:
        calendar['exceptions'] = [{'date': x['date'], 'closed': x['closed'], 'reason': x.get('reason', '').strip(),
                                   'opening': None if x['closed'] else minutes_of(x.get('opens')),
                                   'closing': None if x['closed'] else minutes_of(x.get('closes'))}
                                  for x in sorted(sent['changedDates'], key=lambda x: x['date'])]
    return {'type': 'calendar', 'calendar': calendar}


COMMANDS = {
    'save_service': save_service,
    'remove_service': lambda _state, sent: {'type': 'service_remove', 'serviceId': sent['id']},
    'save_bay': save_bay,
    'remove_bay': lambda _state, sent: {'type': 'lane_remove', 'laneId': sent['id']},
    'set_bay_open': lambda _state, sent: {'type': 'lane', 'laneId': sent['id'], 'staffed': sent['open']},
    'set_hours': set_hours,
}


def difference(name, target, before, after):
    """What to record: the kind of change, and only the values that differ. None when nothing did."""
    if name == 'set_hours':
        old, new, kind = hours(before), hours(after), 'hours'
    else:
        view, kind = (services, 'service') if name.endswith('service') else (bays, 'bay')
        old, new = (next((x for x in view(state) if x['id'] == target), None) for state in (before, after))
    if old == new:
        return None
    if old is None or new is None:
        return f"{kind}-{'removed' if new is None else 'added'}", old, new
    differs = [field for field in new if old[field] != new[field]]
    kept = {'name': new['name']} if 'name' in new and 'name' not in differs else {}  # Which one it was.
    return (f'{kind}-changed', {**kept, **{field: old[field] for field in differs}},
            {**kept, **{field: new[field] for field in differs}})


def identified(sent, result):
    target = sent.get('id') or result.get('serviceId') or result.get('laneId')
    return {'id': target} if target else {}


def apply(auth, agent, name, sent):
    """Make one change. The workspace stays locked from reading the settings to recording the change."""
    store, c = auth.store, agent.connection
    before = store.snapshot(history=False).state
    asked = json.dumps([agent.key, name, sent], sort_keys=True)
    key = 'agent:'+hashlib.sha256(asked.encode()).hexdigest()
    done = c.execute(text("""SELECT result FROM openturn.command_receipts WHERE tenant_id=:tenant_id
        AND workspace_id=:workspace_id AND generation_token=:session AND idempotency_key=:key"""),
                     {**store.scope, 'session': before['session'], 'key': key}).scalar_one_or_none()
    if done is not None:
        # No version with it: others may have changed the settings since, and the agent has not read that.
        return {'done': True, 'repeated': True, **identified(sent, done)}
    if sent['settingsVersion'] != version(store, c, before):
        raise RuleError(say('agent.stale'), 409)
    auth.budgets.scoped('agent-change', store.scope, agent.key)
    command = COMMANDS[name](before, sent)
    with c.begin_nested():  # A refusal is an answer to the agent, so nothing of it may stay behind.
        result = store.command(command, key, before['version'], before['session'])
        after = store.snapshot(history=False).state
        noted = difference(name, identified(sent, result).get('id'), before, after)
        if noted and not c.execute(text('SELECT openturn_auth.agent_change_note(:secret,:action,:before,:after)'), {
                'secret': agent.digest, 'action': noted[0], 'before': Jsonb(noted[1]) if noted[1] is not None else None,
                'after': Jsonb(noted[2]) if noted[2] is not None else None}).scalar_one():
            raise RuleError(say('agent.key'), 401)  # Ended while this ran.
    return {'done': True, 'repeated': False, 'changed': noted is not None, **identified(sent, result),
            'settingsVersion': version(store, c, after)}
