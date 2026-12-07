"""Versioned, allowlisted synthetic telemetry. No raw AMI or commands."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Count = Annotated[int, Field(strict=True, ge=0, le=100000)]
Label = Annotated[str, Field(min_length=1, max_length=100)]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Timestamp = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Extension(Model):
    id: Label
    name: Label
    availability: Literal["available", "unavailable", "unknown"]
    occupancy: Literal["idle", "ringing", "busy", "held", "unknown"]
    occupancy_flags: list[Literal["busy", "ringing", "held"]] = Field(
        default_factory=list, max_length=3)


class Trunk(Model):
    id: Label
    name: Label
    technology: Literal["PJSIP", "IAX2"]
    availability: Literal["available", "unavailable", "unknown"]
    registration: Literal["registered", "rejected", "not_required", "unknown"]
    disabled: bool = Field(strict=True)


class Queue(Model):
    id: Label
    name: Label
    callers: Count
    members: Count
    available: Count

    @model_validator(mode="after")
    def available_members(self):
        if self.available > self.members:
            raise ValueError("Available members exceed total members")
        return self


class AmiData(Model):
    extensions: list[Extension] = Field(max_length=2000)
    trunks: list[Trunk] = Field(max_length=200)
    queues: list[Queue] = Field(max_length=200)
    channels: Count

    @model_validator(mode="after")
    def unique_ids(self):
        for objects in (self.extensions, self.trunks, self.queues):
            if len({item.id for item in objects}) != len(objects):
                raise ValueError("Duplicate object ID")
        return self


class OsData(Model):
    cpu_percent: Percent
    memory_percent: Percent
    disk_percent: Percent


class Telemetry(Model):
    schema_version: Literal["1"]
    pbx_id: Literal["demo-pbx"]
    session_id: UUID
    session_started_at: Timestamp
    sequence: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
    kind: Literal["snapshot", "heartbeat"]
    source: Literal["ami", "os"] | None = None
    observed_at: Timestamp | None = None
    complete: bool | None = Field(default=None, strict=True)
    data: AmiData | OsData | None = None

    @model_validator(mode="after")
    def payload_matches_kind(self):
        fields = (self.source, self.observed_at, self.complete, self.data)
        if self.kind == "heartbeat":
            if any(value is not None for value in fields):
                raise ValueError("Heartbeat cannot refresh source data")
        else:
            expected = AmiData if self.source == "ami" else OsData
            if any(value is None for value in fields) or not isinstance(self.data, expected):
                raise ValueError("Snapshot source and payload must match")
        return self
