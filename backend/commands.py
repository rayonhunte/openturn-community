"""Exact HTTP command shapes; retain omitted fields for historical receipt fingerprints."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from .business_calendar import known_zone

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")]
Version = Annotated[int, Field(strict=True, ge=0, le=9_007_199_254_740_991)]


def _quarter_hour(value: int) -> int:
    if value % 15:
        raise ValueError("UTC offsets are whole quarter hours.")
    return value


# A demo org's fixed offset from UTC in minutes, as browsers report it (UTC-12:00 to UTC+14:00).
# Older demo orgs keep one; new orgs use a named zone so daylight saving changes are followed.
TzOffset = Annotated[int, Field(strict=True, ge=-720, le=840), AfterValidator(_quarter_hour)]


def _named_zone(value: str) -> str:
    if not known_zone(value):
        raise ValueError("Choose a time zone from the list.")
    return value


# An IANA time zone name such as America/Toronto; its UTC offset follows daylight saving time.
ZoneName = Annotated[str, Field(strict=True, min_length=1, max_length=64), AfterValidator(_named_zone)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Join(Strict):
    type: Literal["join"]
    serviceId: Identifier
    source: Literal["desk", "customer"] = "customer"


class Book(Strict):
    type: Literal["book"]
    # Existing desk clients/receipts include this field; omission must stay omitted.
    source: Literal["desk", "customer"] = "customer"
    serviceId: Identifier
    laneId: Identifier
    at: int = Field(strict=True, ge=0, le=253402300799999)


class Call(Strict):
    type: Literal["call"]
    laneId: Identifier


class Transition(Strict):
    type: Literal["cancel", "checkin", "start", "complete", "noshow"]
    ticketId: Identifier
    ticketVersion: Version

    @field_validator("ticketId")
    @classmethod
    def valid_ticket(cls, value):
        UUID(value)
        return value


class Reschedule(Strict):
    """Move a waiting walk-in or a booked appointment to a booked time, keeping its ticket number."""
    type: Literal["reschedule"]
    ticketId: Identifier
    ticketVersion: Version
    laneId: Identifier
    at: int = Field(strict=True, ge=0, le=253402300799999)

    @field_validator("ticketId")
    @classmethod
    def valid_ticket(cls, value):
        UUID(value)
        return value


class Lane(Strict):
    type: Literal["lane"]
    laneId: Identifier
    staffed: bool = Field(strict=True)


class Settings(Strict):
    type: Literal["settings"]
    serviceId: Identifier
    name: str = Field(strict=True, min_length=1, max_length=50)
    duration: int = Field(strict=True, ge=5, le=120)
    open: int = Field(strict=True, ge=0, le=23)
    close: int = Field(strict=True, ge=1, le=24)


class Advance(Strict):
    type: Literal["advance"]
    minutes: int = Field(strict=True, ge=1, le=120)


class CalendarException(Strict):
    date: str = Field(strict=True, pattern=r'^\d{4}-\d{2}-\d{2}$')
    closed: bool = Field(strict=True)
    opening: int | None = Field(default=None, strict=True, ge=0, le=1439)
    closing: int | None = Field(default=None, strict=True, ge=1, le=1440)
    reason: str = Field(default='', strict=True, max_length=120)

    @model_validator(mode='after')
    def valid_day(self):
        date.fromisoformat(self.date)
        if not self.closed and (self.opening is None or self.closing is None or self.opening >= self.closing):
            raise ValueError('An open date needs opening and closing times on the same day.')
        return self


class BusinessCalendar(Strict):
    bookingDays: Literal[30] = 30
    timeZone: ZoneName = 'America/Guyana'
    weekdays: list[Annotated[int, Field(strict=True, ge=0, le=6)]] = Field(default_factory=lambda: [0, 1, 2, 3, 4], max_length=7)
    opening: int = Field(strict=True, ge=0, le=1439)
    closing: int = Field(strict=True, ge=1, le=1440)
    exceptions: list[CalendarException] = Field(default_factory=list, max_length=128)

    @model_validator(mode='after')
    def valid_calendar(self):
        if (self.opening >= self.closing or len(set(self.weekdays)) != len(self.weekdays)
                or len({item.date for item in self.exceptions}) != len(self.exceptions)):
            raise ValueError('Use same-day hours, unique weekdays and one override per date.')
        return self


class Limits(Strict):
    type: Literal["limits"]
    services: int = Field(strict=True)
    bays: int = Field(strict=True)


class CalendarSettings(Strict):
    type: Literal['calendar']
    calendar: BusinessCalendar


class ServiceUpsert(Strict):
    type: Literal["service_upsert"]
    serviceId: Identifier | None = None
    name: str = Field(strict=True, min_length=1, max_length=50)
    description: str = Field(default="", strict=True, max_length=300)
    duration: int = Field(strict=True, ge=5, le=120)
    enabled: bool = Field(default=True, strict=True)


class ServiceRemove(Strict):
    type: Literal["service_remove"]
    serviceId: Identifier


class LaneUpsert(Strict):
    type: Literal["lane_upsert"]
    laneId: Identifier | None = None
    name: str = Field(strict=True, min_length=1, max_length=50)


class LaneRemove(Strict):
    type: Literal["lane_remove"]
    laneId: Identifier


class TimeZone(Strict):
    """A demo org's business time zone: a named zone, or (older clients) a fixed UTC offset."""
    type: Literal["time_zone"]
    tzOffset: TzOffset | None = None
    timeZone: ZoneName | None = None

    @model_validator(mode="after")
    def one_zone(self):
        if (self.tzOffset is None) == (self.timeZone is None):
            raise ValueError("Send either timeZone or tzOffset.")
        return self


class CommandBody(Strict):
    command: Annotated[Join | Book | Call | Transition | Reschedule | Lane | Settings | Advance |
                       ServiceUpsert | ServiceRemove | LaneUpsert | LaneRemove | TimeZone | CalendarSettings | Limits, Field(discriminator="type")]
    version: Version
    session: Identifier

    @field_validator("session")
    @classmethod
    def valid_session(cls, value):
        UUID(value)
        return value
