"""Part 10: end-to-end test for data/scenarios/dynamic.json -- dense,
interleaved persons and vehicles with rapid zone changes, stressing
Context Memory's identity matching under concurrency (not just one entity
at a time, like night_patrol.json/normal_day.json). Expected results below
were derived by hand from config/alert_rules.yaml and config/memory.yaml's
real thresholds *before* running the code (visit_gap_minutes=5.0,
leaving_activity=leaving, repeat_vehicle_entry.min_visits=2) -- per the
project's QA rule, a mismatch between these and the real pipeline output is
a bug or documented limitation, never silently adjusted to match actual
output.
"""
from __future__ import annotations

from pathlib import Path

from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
DYNAMIC = REPO_ROOT / "data" / "scenarios" / "dynamic.json"


def test_dynamic_scenario_exactly_one_repeat_vehicle_alert(tmp_path: Path) -> None:
    """Three vehicles (Gray Honda Civic, White van, Red Toyota Corolla) and
    three person sightings are interleaved across 12 frames in 15 minutes.
    Only the Civic returns (at 10:13:00, 10 minutes after it left at
    10:03:00 -- well past visit_gap_minutes=5.0, so a genuine second visit,
    not a continuation) -- the only alert-worthy condition in this scenario.
    """
    pipeline = Pipeline(DYNAMIC, tmp_path / "run.db", log_path=tmp_path / "events.log")
    stats = pipeline.run()

    assert stats.frames_processed == 12
    assert stats.alerts_raised == 1

    index = FrameIndex(tmp_path / "run.db")
    try:
        alerts = index.get_alerts()
        assert len(alerts) == 1
        assert alerts[0].rule == "repeat_vehicle_entry"
        assert alerts[0].severity == "info"
        assert alerts[0].message == "Gray Honda Civic entered Garage (visit 2 today)"
        assert alerts[0].timestamp == "10:13:00"
    finally:
        index.close()


def test_dynamic_scenario_entity_counts(tmp_path: Path) -> None:
    """Exactly 3 persistent vehicle identities (Civic, van, Corolla) and
    exactly 3 standalone person episodes (Main Gate @10:01, Loading Dock
    @10:03-10:06 merged into one episode, Main Gate @10:07 -- a NEW episode
    since the gap since the first Main Gate sighting (10:01->10:07 = 6 min)
    exceeds visit_gap_minutes=5.0, permanently closing the first one)."""
    pipeline = Pipeline(DYNAMIC, tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()
    tracker = pipeline.tracker

    vehicle_entities = [e for e in tracker._entities.values() if e.label == "vehicle"]
    person_entities = [e for e in tracker._entities.values() if e.label == "person"]
    assert len(vehicle_entities) == 3
    assert len(person_entities) == 3

    civic = next(e for e in vehicle_entities if e.model == "Civic")
    assert civic.visit_count == 2  # lifetime visits: 10:00-10:03, then 10:13-10:14
    assert civic.visits_today_count == 2

    van = next(e for e in vehicle_entities if e.color == "white")
    corolla = next(e for e in vehicle_entities if e.model == "Corolla")
    assert van.visit_count == 1
    assert corolla.visit_count == 1


def test_dynamic_scenario_detections_per_frame(tmp_path: Path) -> None:
    """Spot-check the two genuinely multi-entity frames (10:01:00 and
    10:03:00) each produce exactly 2 detections -- proving the dense,
    interleaved description text is actually split into separate entities,
    not merged into one or dropped."""
    pipeline = Pipeline(DYNAMIC, tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()

    index = FrameIndex(tmp_path / "run.db")
    try:
        frame_at_10_01 = index.query_by_time("10:01:00", "10:01:00")
        assert len(frame_at_10_01) == 1
        detections = index.get_detections(frame_at_10_01[0].frame_id)
        assert len(detections) == 2
        assert {d.label for d in detections} == {"person", "vehicle"}

        frame_at_10_03 = index.query_by_time("10:03:00", "10:03:00")
        assert len(frame_at_10_03) == 1
        detections = index.get_detections(frame_at_10_03[0].frame_id)
        assert len(detections) == 2
        assert {d.label for d in detections} == {"person", "vehicle"}
    finally:
        index.close()
