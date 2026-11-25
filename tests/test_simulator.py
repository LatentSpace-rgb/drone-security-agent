"""Tests for dsa.simulator: scenario loading, ordering, errors, and pacing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dsa.models import timestamp_to_seconds
from dsa.simulator import ScenarioError, Simulator

SCENARIOS_DIR = Path(__file__).resolve().parents[1] / "data" / "scenarios"
NIGHT_PATROL = SCENARIOS_DIR / "night_patrol.json"
NORMAL_DAY = SCENARIOS_DIR / "normal_day.json"

EXPECTED_NIGHT_PATROL_FRAME_COUNT = 62
EXPECTED_NORMAL_DAY_FRAME_COUNT = 26


def test_night_patrol_loads_expected_frame_count() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = list(sim.frames())
    assert len(frames) == EXPECTED_NIGHT_PATROL_FRAME_COUNT


def test_normal_day_loads_expected_frame_count() -> None:
    sim = Simulator(NORMAL_DAY)
    frames = list(sim.frames())
    assert len(frames) == EXPECTED_NORMAL_DAY_FRAME_COUNT


def test_frames_are_time_ordered() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = list(sim.frames())
    seconds = [timestamp_to_seconds(f.timestamp) for f in frames]
    assert seconds == sorted(seconds)


def test_frame_ids_assigned_after_sort_by_timestamp(tmp_path: Path) -> None:
    # Deliberately out-of-order in the file: later timestamp listed first.
    scenario = {
        "frames": [
            _frame("00:02:00"),
            _frame("00:00:00"),
            _frame("00:01:00"),
        ]
    }
    path = tmp_path / "out_of_order.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")

    sim = Simulator(path)
    frames = list(sim.frames())
    # frame_id order must follow the sorted timestamps, not file order.
    assert [f.timestamp for f in frames] == ["00:00:00", "00:01:00", "00:02:00"]
    assert [f.frame_id for f in frames] == [1, 2, 3]


def test_malformed_json_raises_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ScenarioError) as exc_info:
        Simulator(path)
    assert str(path) in str(exc_info.value)


def test_missing_required_field_raises_clear_error(tmp_path: Path) -> None:
    scenario = {"frames": [_frame("00:00:00")]}
    del scenario["frames"][0]["battery"]
    path = tmp_path / "missing_field.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")
    with pytest.raises(ScenarioError) as exc_info:
        Simulator(path)
    assert "frame_id=1" in str(exc_info.value)


def test_missing_frames_key_raises_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "no_frames.json"
    path.write_text(json.dumps({"scenario_name": "empty"}), encoding="utf-8")
    with pytest.raises(ScenarioError):
        Simulator(path)


def test_speed_zero_does_not_sleep() -> None:
    calls: list[float] = []
    sim = Simulator(NIGHT_PATROL, speed=0.0, sleep=calls.append)
    list(sim.frames())
    assert calls == []


def test_speed_paces_using_injected_sleep(tmp_path: Path) -> None:
    scenario = {
        "frames": [
            _frame("00:00:00"),
            _frame("00:00:10"),
            _frame("00:00:30"),
        ]
    }
    path = tmp_path / "paced.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")

    calls: list[float] = []
    sim = Simulator(path, speed=2.0, sleep=calls.append)
    list(sim.frames())
    # deltas are 10s and 20s; at speed=2 that's 5.0s and 10.0s of sleep,
    # with no sleep call before the first frame.
    assert calls == [5.0, 10.0]


def test_expected_ground_truth_is_accessible_but_not_on_frame() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = {f.frame_id: f for f in sim.frames()}
    loitering_frame = next(
        f for f in frames.values() if f.timestamp == "00:01:00"
    )
    assert not hasattr(loitering_frame, "expected")
    expected = sim.expected[loitering_frame.frame_id]
    assert expected[0]["label"] == "person"
    assert expected[0]["attributes"]["activity"] == "loitering"


def test_quiet_frame_has_no_expected_ground_truth() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = {f.frame_id: f for f in sim.frames()}
    quiet_frame = next(f for f in frames.values() if f.timestamp == "00:00:00")
    assert sim.expected[quiet_frame.frame_id] is None


@pytest.mark.parametrize(
    ("needle_timestamp", "needle_in_description"),
    [
        ("12:00:00", "F150"),
        ("12:45:00", "delivery van"),
        ("03:00:00", "restricted zone"),
        ("23:10:00", "Unfamiliar vehicle"),
    ],
)
def test_night_patrol_contains_expected_scenario_beats(
    needle_timestamp: str, needle_in_description: str
) -> None:
    sim = Simulator(NIGHT_PATROL)
    frame = next(f for f in sim.frames() if f.timestamp == needle_timestamp)
    assert needle_in_description.lower() in frame.description.lower()


def test_night_patrol_battery_reaches_low_point_near_22_00() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = list(sim.frames())
    min_frame = min(frames, key=lambda f: f.telemetry.battery)
    assert min_frame.timestamp == "22:00:00"
    assert min_frame.telemetry.battery <= 10.0


def test_night_patrol_battery_declines_gradually_overnight() -> None:
    sim = Simulator(NIGHT_PATROL)
    frames = list(sim.frames())
    up_to_low_point = [f for f in frames if f.timestamp <= "22:00:00"]
    batteries = [f.telemetry.battery for f in up_to_low_point]
    assert batteries == sorted(batteries, reverse=True)


def test_normal_day_quiet_frames_have_no_expected_ground_truth() -> None:
    sim = Simulator(NORMAL_DAY)
    frames = list(sim.frames())
    quiet_frames = [f for f in frames if "no activity" in f.description.lower()]
    assert len(quiet_frames) == EXPECTED_NORMAL_DAY_FRAME_COUNT - 3
    assert all(sim.expected[f.frame_id] is None for f in quiet_frames)


def test_normal_day_benign_detections_have_expected_ground_truth() -> None:
    sim = Simulator(NORMAL_DAY)
    frames = {f.timestamp: f for f in sim.frames()}

    delivery = frames["10:30:00"]
    assert sim.expected[delivery.frame_id][0]["zone"] == "Loading Dock"

    walking = frames["12:00:00"]
    assert sim.expected[walking.frame_id][0]["attributes"]["activity"] == "walking"

    garage_vehicle = frames["15:30:00"]
    assert sim.expected[garage_vehicle.frame_id][0]["zone"] == "Garage"


def test_normal_day_benign_detections_are_not_suspicious() -> None:
    sim = Simulator(NORMAL_DAY)
    frames = list(sim.frames())
    non_quiet = [f for f in frames if sim.expected[f.frame_id] is not None]
    assert len(non_quiet) == 3
    for frame in non_quiet:
        for detection in sim.expected[frame.frame_id]:
            attributes = detection.get("attributes", {})
            assert attributes.get("identity") != "unknown"
            assert attributes.get("activity") not in {"loitering", "trespassing", "idling"}


def _frame(timestamp: str) -> dict:
    return {
        "timestamp": timestamp,
        "location": "Front Yard",
        "lat": 37.4220,
        "lon": -122.0842,
        "altitude": 15.0,
        "battery": 90.0,
        "description": "Front yard quiet, no activity.",
    }
