"""Pydantic data models shared across the drone security agent pipeline.

Field layout mirrors the SQLite schema documented in docs/ARCHITECTURE.md;
this module is the typed, in-memory counterpart of those tables.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

_TIMESTAMP_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$")

Severity = Literal["info", "warning", "critical"]


def validate_timestamp(value: str) -> str:
    """Validate an HH:MM:SS timestamp string, raising ValueError if malformed."""
    if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
        raise ValueError(f"timestamp must be HH:MM:SS, got {value!r}")
    return value


def timestamp_to_seconds(value: str) -> int:
    """Convert an HH:MM:SS timestamp to seconds since midnight."""
    validate_timestamp(value)
    hours, minutes, seconds = (int(part) for part in value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


class _HasTimestamp(BaseModel):
    """Mixin for models carrying an HH:MM:SS `timestamp` field."""

    timestamp: str

    @field_validator("timestamp")
    @classmethod
    def _check_timestamp(cls, value: str) -> str:
        return validate_timestamp(value)


class Telemetry(_HasTimestamp):
    """Drone telemetry reading for a single simulated tick."""

    location: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    altitude: float = Field(ge=0)
    battery: float = Field(ge=0, le=100)


class Frame(_HasTimestamp):
    """One simulated frame: a timestamp, its telemetry, and a text description."""

    frame_id: int
    telemetry: Telemetry
    description: str


class Detection(BaseModel):
    """A single detected object/person within a frame, produced by an Analyzer."""

    label: str
    attributes: dict[str, str] = Field(default_factory=dict)
    zone: str | None = None


class Event(_HasTimestamp):
    """An append-only log entry: something the pipeline noticed, alert or not."""

    frame_id: int
    message: str
    entity_id: int | None = None
    context: dict[str, str] | None = None


class Alert(_HasTimestamp):
    """A rule-triggered alert tied back to the frame that caused it."""

    severity: Severity
    rule: str
    message: str
    frame_id: int
    entity_id: int | None = None  # set for object-driven rules (e.g. repeat_vehicle_entry); None for telemetry-only rules
