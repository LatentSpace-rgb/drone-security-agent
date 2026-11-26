"""Part 10: robustness tests under data/scenarios/.

- robustness_edge_cases.json: a scenario that must LOAD AND RUN
  successfully despite out-of-order file entries, an exact duplicate
  frame, and an empty description.
- robustness_malformed_timestamp.json / robustness_missing_field.json:
  scenarios that must FAIL to load, with a clear ScenarioError.

Expected results below were derived by hand from Simulator's documented
sort-then-validate behavior and Context Memory's "still present" visit
logic *before* running the code -- a mismatch is a bug or documented
limitation, never silently adjusted to match actual output.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline
from dsa.simulator import ScenarioError, Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
EDGE_CASES = REPO_ROOT / "data" / "scenarios" / "robustness_edge_cases.json"
MALFORMED_TIMESTAMP = REPO_ROOT / "data" / "scenarios" / "robustness_malformed_timestamp.json"
MISSING_FIELD = REPO_ROOT / "data" / "scenarios" / "robustness_missing_field.json"


# -- robustness_edge_cases.json: loads and runs successfully ----------------


def test_edge_cases_frames_reordered_to_chronological(tmp_path: Path) -> None:
    """The file lists 09:02 before 09:00/09:00/09:01/09:03 -- Simulator
    must re-sort regardless of file order, exactly as it already does for
    night_patrol.json/normal_day.json."""
    sim = Simulator(EDGE_CASES)
    frames = list(sim.frames())
    assert [f.timestamp for f in frames] == ["09:00:00", "09:00:00", "09:01:00", "09:02:00", "09:03:00"]
    assert [f.frame_id for f in frames] == [1, 2, 3, 4, 5]


def test_edge_cases_empty_description_produces_zero_detections_no_crash(tmp_path: Path) -> None:
    pipeline = Pipeline(EDGE_CASES, tmp_path / "run.db", log_path=tmp_path / "events.log")
    stats = pipeline.run()
    assert stats.frames_processed == 5  # ran to completion, no crash on the empty description

    index = FrameIndex(tmp_path / "run.db")
    try:
        empty_frame = index.get_frame(3)  # 09:01:00, the empty-description frame after re-sort
        assert empty_frame is not None
        assert empty_frame.description == ""
        assert index.get_detections(3) == []
    finally:
        index.close()


def test_edge_cases_duplicate_frame_absorbed_into_same_visit_not_double_counted(tmp_path: Path) -> None:
    """The exact-duplicate Civic frame (09:00:00, appearing twice) must
    extend the SAME visit, not start a second one -- Context Memory's
    "still present" rule (last_activity='parked' != leaving_activity)
    means ANY immediate re-sighting of the same entity/activity merges,
    regardless of it being a literal duplicate."""
    pipeline = Pipeline(EDGE_CASES, tmp_path / "run.db", log_path=tmp_path / "events.log")
    stats = pipeline.run()
    assert stats.alerts_raised == 0  # only 1 visit ever -- repeat_vehicle_entry needs 2

    tracker = pipeline.tracker
    vehicle_entities = [e for e in tracker._entities.values() if e.label == "vehicle"]
    assert len(vehicle_entities) == 1
    civic = vehicle_entities[0]
    assert civic.visit_count == 1
    assert civic.visits_today_count == 1
    assert civic.first_seen == "09:00:00"
    assert civic.last_seen == "09:00:00"

    # exactly 2 events: new_entity + new_visit from the FIRST occurrence;
    # the duplicate's processing must emit no additional event
    index = FrameIndex(tmp_path / "run.db")
    try:
        assert len(index.get_events()) == 2
    finally:
        index.close()


# -- malformed/missing-field scenarios: must fail to load, clearly ---------


def test_malformed_timestamp_scenario_raises_clear_scenario_error() -> None:
    with pytest.raises(ScenarioError) as exc_info:
        Simulator(MALFORMED_TIMESTAMP)
    message = str(exc_info.value)
    assert str(MALFORMED_TIMESTAMP) in message
    assert "timestamp" in message.lower()


def test_missing_field_scenario_raises_clear_scenario_error_naming_frame() -> None:
    with pytest.raises(ScenarioError) as exc_info:
        Simulator(MISSING_FIELD)
    message = str(exc_info.value)
    assert str(MISSING_FIELD) in message
    assert "frame_id=1" in message


# -- the real gap: a non-Simulator FrameSource bypassing the sort ----------


class _UnsortedFrameSource:
    """A tiny FrameSource (satisfies dsa.pipeline.FrameSource) that yields
    frames in the exact order given -- NOT sorted by timestamp, unlike
    Simulator. Used to prove the day-wrap-corruption gap documented in
    docs/ARCHITECTURE.md's Scalability Notes: Pipeline/Context Memory have
    no monotonicity check on FrameSource output, so a source other than
    Simulator can silently corrupt state."""

    def __init__(self, frames: list) -> None:
        self._frames = frames

    def frames(self):
        yield from self._frames


@pytest.mark.xfail(
    strict=True,
    reason=(
        "known gap (documented in docs/ARCHITECTURE.md's Scalability Notes, "
        "Part 10): Pipeline/EntityTracker has no monotonicity check on "
        "FrameSource output. A non-Simulator FrameSource delivering frames "
        "out of order triggers EntityTracker._on_new_day(), spuriously "
        "resetting visits_today_count. This asserts the DESIRED (correct) "
        "behavior -- an unexpected pass here means the gap was fixed and "
        "this xfail should be removed."
    ),
)
def test_desired_out_of_order_frames_do_not_corrupt_visits_today_count(tmp_path: Path) -> None:
    from dsa.models import Frame, Telemetry

    def _frame(frame_id: int, timestamp: str) -> Frame:
        telemetry = Telemetry(
            timestamp=timestamp, location="Main Gate", lat=37.4219, lon=-122.0840, altitude=14.0, battery=90.0
        )
        return Frame(
            frame_id=frame_id,
            timestamp=timestamp,
            telemetry=telemetry,
            description="Gray Honda Civic parks near the main gate.",
        )

    # frame 2's timestamp (09:00) is EARLIER than frame 1's (10:00) --
    # delivered in this order directly, bypassing Simulator's sort.
    source = _UnsortedFrameSource([_frame(1, "10:00:00"), _frame(2, "09:00:00")])
    pipeline = Pipeline(frame_source=source, db_path=tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()

    tracker = pipeline.tracker
    entity_id = next(iter(tracker._entities))
    # desired: still the same entity, still 1 visit (the second sighting is
    # the same ongoing "parked" presence, not a new day) -- today's actual
    # (buggy) result is 0, because _on_new_day() reset it when time went
    # backward on frame 2's delivery.
    assert tracker.get_entity(entity_id).visits_today_count == 1
