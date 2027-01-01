"""What an agent may do about staff with a key made for it: list them, add one, turn one off.

Built-in accounts only, and never an administrator. The database functions (migration 0023) check the key, keep
to staff of its business and put each change on record. No password link is made: an administrator makes it on the
Team page, so the agent never holds one.
"""
from __future__ import annotations

from uuid import UUID

from pydantic import Field
from sqlalchemy import text

from .accounts import valid_email
from .agent_changes import Arguments
from .domain import RuleError, uid
from .text import say

REFUSALS = {
    'exists': ('team.exists', 409),
    'off': ('agent.staff.off', 409),
    'missing': ('agent.staff.missing', 404),
}


class AddStaff(Arguments):
    email: str = Field(strict=True, min_length=3, max_length=254, description='agent.field.staff.email')


class TurnOffStaff(Arguments):
    id: UUID = Field(description='agent.field.staff.id')


def target(name, arguments):
    """The account a request will touch, before anything about it is checked. None when there is none."""
    if name != 'turn_off_staff' or not isinstance(arguments, dict):
        return None
    try:
        return str(UUID(arguments['id']))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def listed(agent):
    people = agent.connection.execute(text('SELECT * FROM openturn_auth.agent_staff_list(:secret)'),
                                      {'secret': agent.digest}).mappings()
    return {'staff': [{'id': str(p['member']), 'email': p['email'], 'active': p['enabled'],
                       'passwordSet': p['password_set']} for p in people]}


def apply(auth, agent, name, sent):
    if name == 'list_staff':
        return listed(agent)
    auth.budgets.scoped('agent-change', auth.store.scope, agent.key)
    if name == 'add_staff':
        try:
            email = valid_email(sent['email'])
        except ValueError as error:
            raise RuleError(str(error), 422) from None
        outcome, member = agent.connection.execute(text('SELECT * FROM openturn_auth.agent_staff_add(:secret,:id,:email)'), {
            'secret': agent.digest, 'id': uid(), 'email': email}).one()
    else:
        member = sent['id']
        outcome = agent.connection.execute(text('SELECT openturn_auth.agent_staff_off(:secret,:id)'),
                                           {'secret': agent.digest, 'id': member}).scalar_one()
    if outcome not in {'ok', 'already'}:
        if outcome == 'denied':
            raise RuleError(say('agent.key'), 401)  # Ended while this ran.
        entry, status = REFUSALS.get(outcome, ('request.change.refused', 422))
        raise RuleError(say(entry), status)
    return {'done': True, 'changed': outcome == 'ok', 'id': str(member)}
