"""Validated workspace configuration shared by operator initialization and demo sandboxes."""
from pydantic import Field, model_validator

from .commands import BusinessCalendar, Identifier, Strict, TzOffset, ZoneName
from .domain import SANDBOX_MAX_LANES, SANDBOX_MAX_SERVICES


class Service(Strict):
    id: Identifier
    name: str = Field(strict=True, min_length=1, max_length=50)
    description: str = Field(strict=True, max_length=300)
    duration: int = Field(strict=True, ge=5, le=120)
    enabled: bool = Field(strict=True)


class Resource(Strict):
    id: Identifier
    name: str = Field(strict=True, min_length=1, max_length=50)
    staffed: bool = Field(strict=True)


class WorkspaceConfig(Strict):
    name: str = Field(strict=True, min_length=1, max_length=100)
    open: int = Field(strict=True, ge=0, le=23)
    close: int = Field(strict=True, ge=1, le=24)
    services: list[Service] = Field(min_length=1, max_length=50)
    resources: list[Resource] = Field(min_length=1, max_length=20)
    calendar: BusinessCalendar | None = None

    @model_validator(mode='after')
    def valid_configuration(self):
        if self.close <= self.open or any(len({r.id for r in rows}) != len(rows)
                                        for rows in (self.services, self.resources)):
            raise ValueError('Same-day opening hours and unique service/resource IDs are required.')
        return self


class SandboxConfig(WorkspaceConfig):
    """A visitor's fictional demo org; tighter bounds than an operator workspace."""
    name: str = Field(strict=True, min_length=1, max_length=60)
    services: list[Service] = Field(min_length=1, max_length=SANDBOX_MAX_SERVICES)
    resources: list[Resource] = Field(min_length=1, max_length=SANDBOX_MAX_LANES)
    tzOffset: TzOffset = 0
    timeZone: ZoneName | None = None  # a named zone replaces the fixed offset

    @model_validator(mode='after')
    def services_fit_hours(self):
        if not self.name.strip() or any(s.duration > (self.close - self.open) * 60 for s in self.services):
            raise ValueError('Use a name and services that fit inside the opening hours.')
        if not any(s.enabled for s in self.services):
            raise ValueError('At least one service must be available.')
        if self.timeZone is not None and self.tzOffset:
            raise ValueError('Use either a named time zone or a UTC offset.')
        return self


# Mirrors domain.initial(); the sample org is the original fictional bike shop.
SAMPLE_CONFIG = {
    "name": "Harbor Cycle", "open": 8, "close": 18,
    "services": [
        {"id": "tune", "name": "Cycle tune-up", "duration": 20, "description": "A smoother ride, from brakes to gears.", "enabled": True},
        {"id": "check", "name": "Safety check", "duration": 10, "description": "A quick, expert once-over for your bike.", "enabled": True},
        {"id": "fit", "name": "Bike fitting", "duration": 30, "description": "Get comfortable. Find your perfect fit.", "enabled": True}],
    "resources": [{"id": "bay-1", "name": "Bay 01 · Morgan", "staffed": True},
                  {"id": "bay-2", "name": "Bay 02 · Alex", "staffed": True}],
}
