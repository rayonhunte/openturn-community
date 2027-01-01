"""Create the business and its first administrator from a file, in place of the setup page.

    ./openturn create-business FILE [--json]

Runs this with the file on standard input. It uses the setup page's own step, so there is a business with an
administrator or neither. Nobody's password passes through here: the administrator chooses it with the one-time
link this prints. The field names are those an agent's key uses for the same settings (agent_changes.py).
"""
from __future__ import annotations

import json
import os
import sys
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import accounts
from .agent_changes import ChangedDate, DayName, Time, minutes_of, set_hours
from .auth import checked_url
from .commands import BusinessCalendar, ZoneName
from .domain import SANDBOX_MAX_LANES, SANDBOX_MAX_SERVICES, Exists
from .postgres import PostgresStore
from .runtime import engine_factory, self_hosted
from .setup_page import create_business, has_business

LARGEST = 100_000
TIME = 'Give a 24-hour time, such as 09:30.'
EXISTS = ('This install already has a business. If its administrator needs a new link, run: '
          './openturn staff reset-password EMAIL')
Label = Annotated[str, Field(strict=True, min_length=1, max_length=50)]


class Part(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Service(Part):
    name: Label
    minutes: int = Field(strict=True, ge=5, le=120)
    description: str = Field(default='', strict=True, max_length=300)
    offered: bool = Field(default=True, strict=True)


class Bay(Part):
    name: Label
    open: bool = Field(default=True, strict=True)


class Business(Part):
    name: str = Field(strict=True, min_length=1, max_length=100)
    administrator: str = Field(strict=True, min_length=3, max_length=254)
    timeZone: ZoneName
    openDays: list[DayName] = Field(max_length=7)
    opens: Time
    closes: Time
    changedDates: list[ChangedDate] = Field(default=[], max_length=128)
    # What a business may have to begin with. An administrator can raise the limits, then add more.
    services: list[Service] = Field(min_length=1, max_length=SANDBOX_MAX_SERVICES)
    bays: list[Bay] = Field(min_length=1, max_length=SANDBOX_MAX_LANES)

    @field_validator('administrator')
    @classmethod
    def real_address(cls, value):
        return accounts.valid_email(value)

    @model_validator(mode='after')
    def makes_sense(self):
        length = minutes_of(self.closes)-minutes_of(self.opens)
        if length <= 0:
            raise ValueError('closes must be later than opens, on the same day.')
        if any(service.minutes > length for service in self.services):
            raise ValueError('Every service has to fit inside the opening hours.')
        if not any(service.offered for service in self.services):
            raise ValueError('At least one service must be offered.')
        self.calendar()
        return self

    def calendar(self):
        begin = {'calendar': {'timeZone': self.timeZone}}
        found = set_hours(begin, self.model_dump(include={'openDays', 'opens', 'closes', 'changedDates'}))['calendar']
        try:
            return BusinessCalendar.model_validate(found).model_dump()
        except ValidationError:
            raise ValueError('Name each open day once and each changed date once, with real dates. A changed date '
                             'that is not closed needs opens and closes, on the same day.') from None

    def configuration(self):
        """The same business as the setup page would send it."""
        calendar = self.calendar()
        return {'name': self.name, 'calendar': calendar,
                'open': calendar['opening']//60, 'close': -(-calendar['closing']//60),
                'services': [{'id': f'svc-{n}', 'name': x.name, 'description': x.description, 'duration': x.minutes,
                              'enabled': x.offered} for n, x in enumerate(self.services, 1)],
                'resources': [{'id': f'bay-{n}', 'name': x.name, 'staffed': x.open} for n, x in enumerate(self.bays, 1)]}


class NotCreated(Exception):
    def __init__(self, error, problems=()):
        super().__init__(error)
        self.problems = list(problems)


def read(source):
    if len(source) > LARGEST:
        raise NotCreated('The file is too large.')
    try:
        given = json.loads(source)
    except json.JSONDecodeError as error:
        raise NotCreated(f'The file is not valid JSON: {error.msg}, line {error.lineno}.') from None
    except (ValueError, RecursionError):  # Not text at all, or nested beyond reading.
        raise NotCreated('The file is not valid JSON.') from None
    try:
        return Business.model_validate(given)
    except ValidationError as error:
        # Where and what, never the value: this may end up in a log.
        raise NotCreated('Nothing was created. Correct the file and run the command again.', [
            {'field': '.'.join(str(part) for part in item['loc']), 'problem': TIME if item['type'] == 'string_pattern_mismatch' and item['loc'][-1] in {'opens', 'closes'}
             else item['msg'].removeprefix('Value error, ')}
            for item in error.errors(include_url=False, include_context=False, include_input=False)]) from None


def create(store, origin, business):
    if has_business(store):
        raise NotCreated(EXISTS)
    try:
        link = create_business(store, business.configuration(), business.administrator)
    except Exists as error:
        raise NotCreated(str(error) if isinstance(error, accounts.Refused) else EXISTS) from None
    # After '#', so the secret never reaches a server or proxy log.
    return {'ok': True, 'business': business.name, 'administrator': business.administrator,
            'link': f"{origin}/#password={link['token']}", 'expiresAt': link['expiresAt']}


def readable(result):
    if result['ok']:
        return (f"Created {result['business']}. {result['administrator']} is its administrator.\n\n"
                f"They should open this link now. It sets their password, works once, and ends {result['expiresAt']}:\n\n"
                f"{result['link']}\n\nAfter that they sign in and set up an authenticator app.")
    return '\n'.join(['Error: '+result['error'], *(f"  {item['field'] or 'The file'}: {item['problem']}"
                                                  for item in result.get('problems', []))])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    store = None
    try:
        if argv not in ([], ['--json']):
            raise NotCreated('Use: ./openturn create-business FILE [--json]')
        if not self_hosted():
            raise NotCreated('This command is only for OPENTURN_RUNTIME=self-hosted.')
        business = read(sys.stdin.buffer.read(LARGEST+1))
        origin = checked_url('origin', os.environ.get('OPENTURN_AUTH_ORIGIN', ''))
        store = PostgresStore(os.environ['OPENTURN_OPERATOR_POSTGRES_URL'], os.environ['OPENTURN_TENANT_ID'],
                              os.environ['OPENTURN_WORKSPACE_ID'], engine_factory=engine_factory())
        result = create(store, origin, business)
    except NotCreated as error:
        result = {'ok': False, 'error': str(error), **({'problems': error.problems} if error.problems else {})}
    except Exception as error:  # Never the message: it can hold a URL with a password.
        result = {'ok': False, 'error': f'Nothing was created ({type(error).__name__}). Run: ./openturn doctor'}
    finally:
        if store:
            store.close()
    if '--json' in argv:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(readable(result), file=sys.stdout if result['ok'] else sys.stderr)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
