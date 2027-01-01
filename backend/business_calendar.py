"""Business-local opening windows and sourced Guyana holiday annotations.

Holidays are flags, not automatic closures. Weekly rules and explicit date overrides
alone determine opening. Future religious dates remain tentative where the Ministry says so.
"""
from datetime import UTC, date, datetime, timedelta, timezone
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

from .text import say

MINUTE = 60_000
SOURCES = {
    2026: 'https://moha.gov.gy/category/public-holidays/',
    2027: 'https://moha.gov.gy/public-holidays-2027/',
}
# The Ministry publishes movable holidays annually; unlisted years are explicitly
# incomplete instead of extrapolating religious dates or observed substitute days.
FIXED = {'01-01': "New Year's Day", '02-23': 'Republic Day', '05-01': 'Labour Day',
         '05-05': 'Arrival Day', '05-26': 'Independence Day', '08-01': 'Emancipation Day',
         '12-25': 'Christmas Day', '12-26': 'Boxing Day'}
MOVABLE = {
    2027: {'03-22': ('Phagwah', False), '03-26': ('Good Friday', False),
           '03-29': ('Easter Monday', False), '05-16': ('Eid-ul-Adha', True),
           '07-05': ('CARICOM Day', False), '08-15': ('Youman Nabi', True),
           '10-28': ('Deepavali', False)},
}


def holiday(day: date) -> dict | None:
    key = day.strftime('%m-%d')
    if key in FIXED:
        return {'name': FIXED[key], 'tentative': False}
    found = MOVABLE.get(day.year, {}).get(key)
    return {'name': found[0], 'tentative': found[1]} if found else None


@cache
def _known_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def known_zone(name: object) -> bool:
    """An IANA zone name this server's time zone database knows, such as America/Toronto."""
    return isinstance(name, str) and name in _known_zones()


def configuration(state: dict) -> dict:
    return state.get('calendar') or {'bookingDays': 30, 'timeZone': 'UTC', 'weekdays': [0, 1, 2, 3, 4],
                                    'opening': state['open'] * 60, 'closing': state['close'] * 60,
                                    'exceptions': []}


def booking_days(state: dict) -> int:
    return configuration(state).get('bookingDays', 30)


def _zone(state: dict):
    # A demo org's own zone (a named zone, or an older org's fixed offset) is its single time
    # zone, also for a saved business calendar; workspaces without one (operators never have
    # one) use the calendar's IANA zone.
    if state.get('timeZone'):
        return ZoneInfo(state['timeZone'])
    if state.get('tzOffset'):
        return timezone(timedelta(minutes=state['tzOffset']))
    return ZoneInfo(state['calendar']['timeZone']) if state.get('calendar') else UTC


def zone_name(state: dict) -> str:
    """The zone business dates and hours follow: an IANA name, or an older demo org's 'UTC±HH:MM'."""
    if state.get('timeZone'):
        return state['timeZone']
    offset = state.get('tzOffset')
    if offset:
        return f"UTC{'+' if offset > 0 else '-'}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}"
    return state['calendar']['timeZone'] if state.get('calendar') else 'UTC'


def local_time(state: dict, at: int) -> str:
    """``at`` as the business's own date and time with its distance from UTC, to the minute."""
    return datetime.fromtimestamp(at / 1000, _zone(state)).isoformat(timespec='minutes')


def local_midnight(state: dict, at: int) -> int:
    """Epoch ms of the business-local midnight that starts the day containing ``at``."""
    day = business_date(state, at)
    return int(datetime(day.year, day.month, day.day, tzinfo=_zone(state)).timestamp() * 1000)


def first_open_window(state: dict, at: int) -> tuple[int, int] | None:
    """Opening interval of the first open business day on or after the business day of ``at``."""
    day = business_date(state, at)
    for step in range(367):
        interval = window(state, day + timedelta(days=step))
        if interval:
            return interval
    return None


def business_date(state: dict, at: int) -> date:
    return datetime.fromtimestamp(at / 1000, _zone(state)).date()


def closed_reason(day: date) -> str:
    return say('rule.calendar.closed_weekend' if day.weekday() >= 5 else 'rule.calendar.closed')


def day_rule(state: dict, day: date) -> dict:
    config = configuration(state)
    override = next((item for item in config['exceptions'] if item['date'] == day.isoformat()), None)
    closed = override['closed'] if override else day.weekday() not in config['weekdays']
    return {'date': day.isoformat(), 'closed': closed,
            'opening': override['opening'] if override and not closed else config['opening'],
            'closing': override['closing'] if override and not closed else config['closing'],
            'reason': override['reason'] if override else closed_reason(day) if closed else '',
            'holiday': holiday(day)}


def window(state: dict, day: date) -> tuple[int, int] | None:
    rule = day_rule(state, day)
    if rule['closed']:
        return None
    zone = _zone(state)
    midnight = datetime(day.year, day.month, day.day, tzinfo=zone)
    return tuple(int((midnight + timedelta(minutes=rule[field])).timestamp() * 1000)
                 for field in ('opening', 'closing'))


def fits(state: dict, start: int, end: int) -> bool:
    interval = window(state, business_date(state, start))
    return interval is not None and interval[0] <= start < end <= interval[1]


def next_opening(state: dict, at: int, duration: int) -> int:
    day = business_date(state, at)
    config = configuration(state)
    if not config['weekdays'] and not any(not item['closed'] for item in config['exceptions']):
        return at + 367 * 24 * 60 * MINUTE
    # A complete year covers a long run of explicit closures without fabricating an opening.
    for step in range(367):
        interval = window(state, day + timedelta(days=step))
        if interval:
            start = max(at, interval[0])
            if start + duration * MINUTE <= interval[1]:
                return start
    return at + 367 * 24 * 60 * MINUTE


def month_view(state: dict, year: int, month: int, real: int) -> dict:
    first = date(year, month, 1)
    following = date(year + (month == 12), month % 12 + 1, 1)
    now = state['clockAt'] + real - state['clockBase']
    # Demo appointments can be previewed after the demo's deletion time. Hosted
    # workspaces have no expiry; both modes share the selected booking horizon.
    cutoff = now + booking_days(state) * 24 * 60 * MINUTE
    days = []
    for index in range((following - first).days):
        day = first + timedelta(days=index)
        rule = day_rule(state, day)
        interval = window(state, day)
        rule['withinBookingWindow'] = bool(interval and interval[1] > now and interval[0] < cutoff)
        days.append(rule)
    return {'timeZone': zone_name(state), 'year': year, 'month': month, 'days': days,
            'holidayCountry': 'GY', 'holidaySource': SOURCES.get(year),
            'holidaysComplete': year in MOVABLE, 'expiresAt': state['expiresAt'], 'now': now,
            'bookingDays': booking_days(state)}


def date_interval(state: dict, value: str) -> tuple[int, int]:
    """Strict, single business-local day query; never trust a browser's UTC offset."""
    day = date.fromisoformat(value)
    if day.isoformat() != value or not 2000 <= day.year <= 2100:
        raise ValueError('Use a calendar date in YYYY-MM-DD format.')
    zone = _zone(state)
    first = datetime(day.year, day.month, day.day, tzinfo=zone)
    return int(first.timestamp() * 1000), int((first + timedelta(days=1)).timestamp() * 1000)
