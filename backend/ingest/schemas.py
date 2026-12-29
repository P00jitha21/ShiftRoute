from pydantic import BaseModel, Field, field_validator, model_validator

from backend.settings import settings


class EmployeeRow(BaseModel):
    employee_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    phone: str = Field(pattern=r"^\+?\d{10,13}$")
    address: str = Field(min_length=1)
    gender: str = Field(pattern=r"^[FMO]$")
    grade: str
    team: str
    primary_skill: str = Field(min_length=1)
    other_skills: str = ""
    eligible_shifts: list[str] = Field(min_length=1)
    night_consent: bool
    transport_opt_in: bool
    declaration_signed: bool
    transport_status: str = Field(pattern=r"^(ACTIVE|SUSPENDED)$")
    served_area: bool
    area: str = Field(min_length=1)
    home_lat: float
    home_lng: float
    pickup_lat: float
    pickup_lng: float

    @field_validator("eligible_shifts", mode="before")
    @classmethod
    def split_shifts(cls, value):
        if isinstance(value, str):
            return [s.strip().upper() for s in value.split(";") if s.strip()]
        return value

    @field_validator("eligible_shifts")
    @classmethod
    def known_shifts(cls, value):
        unknown = set(value) - set(settings()["shifts"])
        if unknown:
            raise ValueError(f"unknown shifts: {sorted(unknown)}")
        return value

    @model_validator(mode="after")
    def inside_bounds(self):
        b = settings()["bounds"]
        for lat, lng in ((self.home_lat, self.home_lng), (self.pickup_lat, self.pickup_lng)):
            if not (b["lat_min"] <= lat <= b["lat_max"] and b["lng_min"] <= lng <= b["lng_max"]):
                raise ValueError("coordinates outside the service region")
        return self