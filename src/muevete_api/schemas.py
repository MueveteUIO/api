from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

ReportKind = Literal[
    "paso_bus",
    "lleno",
    "no_pasa",
    "demora",
    "desvio",
    "trafico",
    "accidente",
    "via_cerrada",
    "inseguridad",
    "otro",
]
Bucket = Literal[
    "lab.madrugada", "lab.pico-am", "lab.manana", "lab.mediodia", "lab.tarde", "lab.pico-pm",
    "lab.noche", "sab.madrugada", "sab.pico-am", "sab.manana", "sab.mediodia", "sab.tarde",
    "sab.pico-pm", "sab.noche", "dom.madrugada", "dom.pico-am", "dom.manana", "dom.mediodia",
    "dom.tarde", "dom.pico-pm", "dom.noche",
]  # fmt: skip
Identifier = Annotated[str, Field(pattern=r"^[a-z0-9_]{2,60}$")]
Latitude = Annotated[float, Field(ge=-1, le=0.6)]
Longitude = Annotated[float, Field(ge=-79.2, le=-77.8)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReportIn(Body):
    kind: ReportKind
    lat: Latitude
    lng: Longitude
    line_id: Identifier | None = None
    stop_id: Identifier | None = None
    waited_min: Annotated[int, Field(ge=1, le=240)] | None = None

    @model_validator(mode="after")
    def no_pasa_is_complete(self) -> Self:
        if self.kind == "no_pasa" and (self.line_id is None or self.waited_min is None):
            raise ValueError("no_pasa needs line_id and waited_min")
        return self


class ReportCreated(BaseModel):
    id: UUID


class Report(BaseModel):
    id: UUID
    kind: ReportKind
    line_id: str | None
    stop_id: str | None
    lat: float
    lng: float
    reported_at: datetime
    expires_at: datetime


class LineStatus(BaseModel):
    line_id: str
    status: Literal["pasando", "sin_noticias", "posible_corte", "fuera_de_horario"]
    # Chance that the line is stopped; null when nobody has waited in vain.
    probability: float | None
    last_seen: datetime | None
    witnesses: int


class RideIn(Body):
    """One finished ride. No coordinates and no hour, only the time of day."""

    line_id: Identifier
    bucket: Bucket
    planned_s: Annotated[int, Field(ge=60, le=14400)]
    observed_s: Annotated[int, Field(ge=15, le=57600)]
    planned_wait_s: Annotated[int, Field(ge=30, le=7200)] | None = None
    waited_s: Annotated[int, Field(ge=0, le=43200)] | None = None

    @model_validator(mode="after")
    def is_plausible(self) -> Self:
        if not self.planned_s // 4 <= self.observed_s <= self.planned_s * 4:
            raise ValueError("observed_s is not this ride")
        if (self.planned_wait_s is None) != (self.waited_s is None):
            raise ValueError("planned_wait_s and waited_s go together")
        if self.waited_s is not None and self.waited_s > (self.planned_wait_s or 0) * 6:
            raise ValueError("waited_s is not this wait")
        return self


class LineTime(BaseModel):
    line_id: str
    bucket: str
    rides: int
    # Observed over planned: 1.2 is 20 % slower than the timetable.
    ride_factor: float
    wait_factor: float | None


class Alert(BaseModel):
    id: UUID
    title: str
    body: str
    starts_at: datetime | None
    ends_at: datetime | None
    line_ids: list[str]
    modes: list[str]
    source_url: str


class Problem(BaseModel):
    detail: str
