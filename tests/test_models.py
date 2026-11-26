"""Tests for dsa.models: timestamp validation and field constraints."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from dsa.models import Alert, Detection, Event, Frame, Telemetry, timestamp_to_seconds

VALID_TELEMETRY = dict(
    timestamp="12:00:00",
    location="Garage",
    lat=37.4221,
    lon=-122.0845,
    altitude=12.0,
    battery=46.0,
)


def test_telemetry_accepts_valid_fields() -> None:
    telemetry = Telemetry(**VALID_TELEMETRY)
    assert telemetry.timestamp == "12:00:00"
    assert telemetry.location == "Garage"


@pytest.mark.parametrize(
    "bad_timestamp", ["25:00:00", "12:60:00", "12:00:60", "noon", "1:2:3", ""]
)
def test_telemetry_rejects_invalid_timestamp(bad_timestamp: str) -> None:
    with pytest.raises(ValidationError):
        Telemetry(**{**VALID_TELEMETRY, "timestamp": bad_timestamp})


@pytest.mark.parametrize("bad_battery", [-1.0, 100.1, 101])
def test_telemetry_rejects_battery_out_of_range(bad_battery: float) -> None:
    with pytest.raises(ValidationError):
        Telemetry(**{**VALID_TELEMETRY, "battery": bad_battery})


def test_telemetry_rejects_negative_altitude() -> None:
    with pytest.raises(ValidationError):
        Telemetry(**{**VALID_TELEMETRY, "altitude": -1.0})


def test_frame_requires_telemetry() -> None:
    with pytest.raises(ValidationError):
        Frame(frame_id=1, timestamp="12:00:00", description="no telemetry")  # type: ignore[call-arg]


def test_frame_accepts_valid_fields() -> None:
    frame = Frame(
        frame_id=1,
        timestamp="12:00:00",
        telemetry=Telemetry(**VALID_TELEMETRY),
        description="Blue Ford F150 pulls into the garage.",
    )
    assert frame.frame_id == 1
    assert frame.telemetry.location == "Garage"


def test_detection_defaults() -> None:
    detection = Detection(label="vehicle")
    assert detection.attributes == {}
    assert detection.zone is None


def test_detection_with_attributes() -> None:
    detection = Detection(
        label="vehicle",
        attributes={"color": "blue", "make": "Ford", "model": "F150"},
        zone="Garage",
    )
    assert detection.attributes["make"] == "Ford"


def test_event_optional_fields_default_none() -> None:
    event = Event(timestamp="00:01:00", frame_id=2, message="Person seen at main gate")
    assert event.entity_id is None
    assert event.context is None


@pytest.mark.parametrize("bad_severity", ["urgent", "HIGH", ""])
def test_alert_rejects_invalid_severity(bad_severity: str) -> None:
    with pytest.raises(ValidationError):
        Alert(
            severity=bad_severity,  # type: ignore[arg-type]
            rule="loitering_after_hours",
            message="Person loitering at main gate",
            timestamp="00:01:00",
            frame_id=2,
        )


@pytest.mark.parametrize("severity", ["info", "warning", "critical"])
def test_alert_accepts_valid_severities(severity: str) -> None:
    alert = Alert(
        severity=severity,  # type: ignore[arg-type]
        rule="loitering_after_hours",
        message="Person loitering at main gate",
        timestamp="00:01:00",
        frame_id=2,
    )
    assert alert.severity == severity


def test_alert_entity_id_defaults_to_none() -> None:
    alert = Alert(severity="warning", rule="low_battery", message="Drone battery warning", timestamp="18:30:00", frame_id=50)
    assert alert.entity_id is None


def test_alert_entity_id_can_be_set() -> None:
    alert = Alert(
        severity="info",
        rule="repeat_vehicle_entry",
        message="Blue Ford F150 entered Garage (visit 2 today)",
        timestamp="16:30:00",
        frame_id=46,
        entity_id=3,
    )
    assert alert.entity_id == 3


@pytest.mark.parametrize(
    ("timestamp", "expected_seconds"),
    [("00:00:00", 0), ("00:01:00", 60), ("01:00:00", 3600), ("23:59:59", 86399)],
)
def test_timestamp_to_seconds(timestamp: str, expected_seconds: int) -> None:
    assert timestamp_to_seconds(timestamp) == expected_seconds


def test_timestamp_to_seconds_rejects_invalid() -> None:
    with pytest.raises(ValueError):
        timestamp_to_seconds("not-a-timestamp")
