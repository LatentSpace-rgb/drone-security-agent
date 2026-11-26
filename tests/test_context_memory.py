"""Tests for src/dsa/memory/context.py (EntityTracker).

Uses real scenarios (via Simulator + RuleBasedAnalyzer) for the end-to-end
identity/visit checks, and hand-built synthetic Frame/Detection sequences
for the boundary/state-awareness/eviction/day-wrap/restore cases the real
scenarios don't exercise.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from dsa.alerts import AlertEngine
from dsa.analyzer import RuleBasedAnalyzer
from dsa.index import FrameIndex
from dsa.memory import EntityTracker, MemoryConfigError, TrackedEntity
from dsa.models import Alert, Detection, Event, Frame, Telemetry
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"
NORMAL_DAY = REPO_ROOT / "data" / "scenarios" / "normal_day.json"
DEFAULT_MEMORY_PATH = REPO_ROOT / "config" / "memory.yaml"


def _frame(frame_id: int, timestamp: str, location: str = "Zone") -> Frame:
    telemetry = Telemetry(
        timestamp=timestamp, location=location, lat=37.4220, lon=-122.0842, altitude=15.0, battery=90.0
    )
    return Frame(frame_id=frame_id, timestamp=timestamp, telemetry=telemetry, description="")


def _vehicle(zone: str, activity: str, color: str | None = None, make: str | None = None, model: str | None = None) -> Detection:
    attrs = {"activity": activity}
    if color:
        attrs["color"] = color
    if make:
        attrs["make"] = make
    if model:
        attrs["model"] = model
    return Detection(label="vehicle", attributes=attrs, zone=zone)


def _person(zone: str, activity: str = "loitering") -> Detection:
    return Detection(label="person", attributes={"activity": activity}, zone=zone)


def _run_scenario(path: Path) -> tuple[EntityTracker, list[Event]]:
    tracker = EntityTracker()
    analyzer = RuleBasedAnalyzer()
    all_events: list[Event] = []
    for frame in Simulator(path).frames():
        all_events.extend(tracker.update(frame, analyzer.analyze(frame)))
    return tracker, all_events


@pytest.fixture(scope="module")
def night_patrol_run() -> tuple[EntityTracker, list[Event]]:
    return _run_scenario(NIGHT_PATROL)


@pytest.fixture(scope="module")
def normal_day_run() -> tuple[EntityTracker, list[Event]]:
    return _run_scenario(NORMAL_DAY)


# -- real-scenario identity/visit checks --------------------------------------


def test_f150_has_two_visits_in_garage(night_patrol_run: tuple[EntityTracker, list[Event]]) -> None:
    tracker, events = night_patrol_run
    created = next(e for e in events if e.message.startswith("New entity observed: Blue Ford F150"))
    entity = tracker.get_entity(created.entity_id)
    assert entity is not None
    assert entity.visit_count == 2  # 12:00-12:02 one visit, 16:30 the second
    assert entity.zones_visited == {"Garage"}
    assert entity.standalone is False


def test_white_van_one_visit(night_patrol_run: tuple[EntityTracker, list[Event]]) -> None:
    tracker, events = night_patrol_run
    # color="white" alone makes it identifiable -> persistent (new_entity),
    # and vehicle_type="van" (from "van" in the text) fills description()'s
    # fallback since there's no make/model: "White van", not bare "White".
    created = next(e for e in events if e.message.startswith("New entity observed: White van at Loading Dock"))
    entity = tracker.get_entity(created.entity_id)
    assert entity is not None
    assert entity.visit_count == 1
    assert entity.vehicle_type == "van"


def test_gray_sedan_one_visit(normal_day_run: tuple[EntityTracker, list[Event]]) -> None:
    tracker, events = normal_day_run
    created = next(e for e in events if e.message.startswith("New entity observed: Gray car at Garage"))
    entity = tracker.get_entity(created.entity_id)
    assert entity is not None
    assert entity.visit_count == 1
    assert entity.vehicle_type == "car"


def test_unknown_vehicle_is_its_own_standalone_entity(night_patrol_run: tuple[EntityTracker, list[Event]]) -> None:
    tracker, events = night_patrol_run
    # no color/make/model/vehicle_type at all -> standalone episode
    # ("new_episode", not "new_entity" -- Part 7), description() falls all
    # the way back to "Unidentified vehicle".
    created = next(e for e in events if e.message.startswith("New episode observed: Unidentified vehicle at Main Gate"))
    entity = tracker.get_entity(created.entity_id)
    assert entity is not None
    assert entity.standalone is True
    assert entity.visit_count == 1
    assert created.context["event_type"] == "new_episode"


def test_normal_day_produces_no_repeat_vehicle_alert(normal_day_run: tuple[EntityTracker, list[Event]]) -> None:
    _, events = normal_day_run
    engine = AlertEngine()
    alerts = engine.evaluate_entity_events(events)
    assert alerts == []


def test_f150_second_visit_fires_repeat_vehicle_alert(night_patrol_run: tuple[EntityTracker, list[Event]]) -> None:
    tracker, events = night_patrol_run
    engine = AlertEngine()
    alerts = engine.evaluate_entity_events(events)
    assert len(alerts) == 1
    assert alerts[0].severity == "info"
    assert alerts[0].rule == "repeat_vehicle_entry"
    assert alerts[0].timestamp == "16:30:00"
    assert alerts[0].message == "Blue Ford F150 entered Garage (visit 2 today)"
    f150_created = next(e for e in events if e.message.startswith("New entity observed: Blue Ford F150"))
    assert alerts[0].entity_id == f150_created.entity_id == tracker.get_entity(f150_created.entity_id).entity_id


# -- state-aware visits --------------------------------------------------------


def test_parked_twice_30_minutes_apart_is_one_visit() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "12:00:00", "Garage"), [_vehicle("Garage", "parked", color="red")])
    tracker.update(_frame(2, "12:30:00", "Garage"), [_vehicle("Garage", "parked", color="red")])
    created_id = next(iter(tracker._entities))  # only one entity exists
    assert tracker.get_entity(created_id).visit_count == 1


def test_leaving_then_gap_exactly_G_is_not_a_new_visit() -> None:
    tracker = EntityTracker()  # default visit_gap_minutes=5.0 -> 300s
    tracker.update(_frame(1, "12:00:00", "Garage"), [_vehicle("Garage", "leaving", color="red")])
    tracker.update(_frame(2, "12:05:00", "Garage"), [_vehicle("Garage", "entering", color="red")])
    entity_id = next(iter(tracker._entities))
    assert tracker.get_entity(entity_id).visit_count == 1


def test_leaving_then_gap_G_plus_1_is_a_new_visit() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "12:00:00", "Garage"), [_vehicle("Garage", "leaving", color="red")])
    tracker.update(_frame(2, "12:05:01", "Garage"), [_vehicle("Garage", "entering", color="red")])
    entity_id = next(iter(tracker._entities))
    assert tracker.get_entity(entity_id).visit_count == 2


# -- standalone episodes: gap boundary + no merge across a gap ---------------


def test_standalone_gap_exactly_G_extends_same_episode() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "22:00:00", "Main Gate"), [_person("Main Gate")])
    before_ids = set(tracker._entities)
    tracker.update(_frame(2, "22:05:00", "Main Gate"), [_person("Main Gate")])
    assert set(tracker._entities) == before_ids  # no new entity created


def test_standalone_gap_G_plus_1_creates_a_new_entity_not_merged() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "22:00:00", "Main Gate"), [_person("Main Gate")])
    before_ids = set(tracker._entities)
    tracker.update(_frame(2, "22:05:01", "Main Gate"), [_person("Main Gate")])
    assert len(tracker._entities) == len(before_ids) + 1  # a brand-new, separate entity


def test_unknown_vehicle_not_merged_across_a_gap() -> None:
    tracker = EntityTracker()
    unknown1 = Detection(label="vehicle", attributes={"identity": "unknown", "activity": "idling"}, zone="Main Gate")
    tracker.update(_frame(1, "23:10:00", "Main Gate"), [unknown1])
    tracker.update(_frame(2, "23:30:00", "Main Gate"), [unknown1])  # 1200s gap >> 300s
    assert len(tracker._entities) == 2
    for entity in tracker._entities.values():
        assert entity.visit_count == 1


# -- description() fallback (Part 7) ------------------------------------------


def test_description_make_model_takes_priority() -> None:
    e = TrackedEntity(entity_id=1, label="vehicle", color="blue", make="Ford", model="F150", vehicle_type="truck")
    assert e.description() == "Blue Ford F150"


def test_description_vehicle_type_fallback_when_no_make_model() -> None:
    e = TrackedEntity(entity_id=1, label="vehicle", color="white", vehicle_type="van")
    assert e.description() == "White van"


def test_description_unidentified_vehicle_when_no_attributes_at_all() -> None:
    e = TrackedEntity(entity_id=1, label="vehicle")
    assert e.description() == "Unidentified vehicle"


def test_description_person_ignores_vehicle_fields() -> None:
    e = TrackedEntity(entity_id=1, label="person")
    assert e.description() == "Person"


# -- episode digest + per-zone counts survive eviction (Part 7) --------------


def test_episode_digest_and_zone_counts_survive_eviction() -> None:
    tracker = EntityTracker()  # default max_inactive_hours=2.0 -> 7200s
    tracker.update(_frame(1, "00:01:00", "Main Gate"), [_person("Main Gate", "loitering")])
    assert tracker._episode_zone_counts == {"Main Gate": 1}
    assert len(tracker._episode_digest) == 0  # still live, not evicted yet

    # 03:00:00 is > 2h past 00:01:00 -> the Main Gate episode gets evicted
    # (and digested) as a side effect of this update() call
    tracker.update(_frame(2, "03:00:00", "Restricted Zone"), [_person("Restricted Zone", "trespassing")])
    assert tracker._episode_zone_counts == {"Main Gate": 1, "Restricted Zone": 1}
    assert len(tracker._episode_digest) == 1
    entry = tracker._episode_digest[0]
    assert entry.description == "Person"
    assert entry.zone == "Main Gate"
    assert entry.start_ts == entry.end_ts == "00:01:00"
    assert entry.activity == "loitering"

    text = tracker.summary_text()
    assert "Person loitering in Main Gate from 00:01:00 to 00:01:00" in text
    assert "Main Gate: 1" in text and "Restricted Zone: 1" in text


def test_summary_text_includes_all_five_night_patrol_episodes(
    night_patrol_run: tuple[EntityTracker, list[Event]],
) -> None:
    """Requirement (b): a question like "any suspicious activity at night?"
    must be answerable from summary_text() alone -- including episodes long
    evicted from live memory by the end of a ~24h run (see the episode
    digest above)."""
    tracker, _ = night_patrol_run
    text = tracker.summary_text()
    assert "00:01:00" in text and "00:04:00" in text  # midnight Main Gate loiterer
    assert "02:00:00" in text  # Main Gate walker
    assert "03:00:00" in text  # Restricted Zone trespasser
    assert "12:10:00" in text and "12:13:00" in text  # daytime Main Gate loiterer
    assert "23:10:00" in text  # unfamiliar vehicle idling
    assert "Unidentified vehicle" in text


# -- bounded memory: day-wrap, eviction ---------------------------------------


def test_day_wrap_resets_visits_today_not_lifetime_visit_count() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "23:50:00", "Garage"), [_vehicle("Garage", "entering", color="red")])
    tracker.update(_frame(2, "23:55:00", "Garage"), [_vehicle("Garage", "leaving", color="red")])
    entity_id = next(iter(tracker._entities))
    assert tracker.visits_today(entity_id) == 1

    # time goes backwards -> new day; reset happens even on a frame with no
    # detections for this entity, proving it's driven by the clock, not the sighting
    tracker.update(_frame(3, "00:05:00", "Front Yard"), [])
    assert tracker.visits_today(entity_id) == 0
    assert tracker.get_entity(entity_id).visit_count == 1  # lifetime untouched

    tracker.update(_frame(4, "00:10:00", "Garage"), [_vehicle("Garage", "entering", color="red")])
    assert tracker.visits_today(entity_id) == 1
    assert tracker.get_entity(entity_id).visit_count == 2  # lifetime kept growing


def test_10k_standalone_entities_stay_bounded() -> None:
    tracker = EntityTracker()  # default max_standalone_entities=500
    start = time.perf_counter()
    for i in range(10_000):
        ts = f"{(i // 3600) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d}"
        unknown = Detection(label="vehicle", attributes={"identity": "unknown", "activity": "idling"}, zone=f"Zone{i}")
        tracker.update(_frame(i + 1, ts, f"Zone{i}"), [unknown])
    elapsed = time.perf_counter() - start

    print("\n--- 10k STANDALONE-ENTITY TIMING ---")
    print(f"10,000 updates, each a brand-new standalone entity: {elapsed:.4f}s")
    print(f"final entity_count(): {tracker.entity_count()}")

    assert tracker.entity_count() == 500  # hard cap, not inactivity -- all created within ~2.8h


# -- snapshot / restore --------------------------------------------------------


def test_snapshot_restore_round_trip_resumes_vehicle_and_preserves_episode_data() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "12:00:00", "Garage"), [_vehicle("Garage", "entering", color="blue", make="Ford", model="F150")])
    tracker.update(_frame(2, "12:01:00", "Garage"), [_vehicle("Garage", "parked", color="blue", make="Ford", model="F150")])
    tracker.update(_frame(3, "12:02:00", "Garage"), [_vehicle("Garage", "leaving", color="blue", make="Ford", model="F150")])
    tracker.update(_frame(4, "16:30:00", "Garage"), [_vehicle("Garage", "entering", color="blue", make="Ford", model="F150")])
    tracker.update(_frame(5, "22:00:00", "Main Gate"), [_person("Main Gate")])
    vehicle_id = next(eid for eid, e in tracker._entities.items() if not e.standalone)
    episode_id = next(eid for eid, e in tracker._entities.items() if e.standalone)
    tracker.record_alerts(
        [Alert(timestamp="16:30:00", severity="info", rule="repeat_vehicle_entry", message="visit 2 today", frame_id=4, entity_id=vehicle_id)]
    )

    index = FrameIndex()
    tracker.snapshot_to(index)
    restored = EntityTracker.restore_from(index)

    original = tracker.get_entity(vehicle_id)
    restored_vehicle = restored.get_entity(vehicle_id)
    assert restored_vehicle is not None
    assert restored_vehicle.visit_count == original.visit_count == 2
    assert restored_vehicle.zones_visited == original.zones_visited == {"Garage"}
    assert restored_vehicle.last_seen == original.last_seen
    assert restored_vehicle.last_activity == original.last_activity

    restored_episode = restored.get_entity(episode_id)
    assert restored_episode is not None
    assert restored_episode.first_seen == "22:00:00"
    assert restored_episode.zones_visited == {"Main Gate"}

    restored_alerts = restored._recent_alerts
    assert len(restored_alerts) == 1
    assert restored_alerts[0].rule == "repeat_vehicle_entry"
    assert restored_alerts[0].entity_id == vehicle_id

    # the restored vehicle resumes correctly: last_activity="parked"->not
    # "leaving" on the real F150 data is "entering" after frame 3, so a
    # later "parked" sighting (any gap) extends the SAME (3rd) visit
    restored.update(_frame(5, "23:00:00", "Garage"), [_vehicle("Garage", "parked", color="blue", make="Ford", model="F150")])
    assert restored.get_entity(vehicle_id).visit_count == 2  # extended, not a new visit

    # documented limitation: a restored standalone episode cannot be
    # resumed -- a later sighting of the same (label, zone) starts a new entity
    new_events = restored.update(_frame(6, "23:05:00", "Main Gate"), [_person("Main Gate")])
    assert len(new_events) == 1 and new_events[0].context["event_type"] == "new_episode"
    assert new_events[0].entity_id != episode_id


def test_episode_digest_and_zone_counts_survive_snapshot_restore() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "00:01:00", "Main Gate"), [_person("Main Gate", "loitering")])
    tracker.update(_frame(2, "03:00:00", "Restricted Zone"), [_person("Restricted Zone", "trespassing")])
    assert len(tracker._episode_digest) == 1  # Main Gate episode evicted by the 03:00 update

    index = FrameIndex()
    tracker.snapshot_to(index)
    restored = EntityTracker.restore_from(index)

    assert len(restored._episode_digest) == 1
    assert restored._episode_digest[0].description == "Person"
    assert restored._episode_digest[0].zone == "Main Gate"
    assert restored._episode_digest[0].activity == "loitering"
    assert restored._episode_zone_counts == {"Main Gate": 1, "Restricted Zone": 1}
    # dsa summary's whole point: the evicted episode is still mentioned,
    # including what it was doing
    assert "Person loitering in Main Gate from 00:01:00 to 00:01:00" in restored.summary_text()


def test_summary_text_includes_vehicles_episodes_and_alerts() -> None:
    tracker = EntityTracker()
    tracker.update(_frame(1, "12:00:00", "Garage"), [_vehicle("Garage", "entering", color="blue", make="Ford", model="F150")])
    tracker.update(_frame(2, "22:00:00", "Main Gate"), [_person("Main Gate")])
    tracker.record_alerts([Alert(timestamp="22:00:00", severity="critical", rule="x", message="Test alert", frame_id=2)])
    text = tracker.summary_text()
    assert "Blue Ford F150" in text
    assert "Main Gate" in text
    assert "Test alert" in text


# -- config: malformed, default path -------------------------------------------


def test_default_config_path_loads() -> None:
    tracker = EntityTracker()
    assert tracker.update(_frame(1, "12:00:00"), []) == []


def test_malformed_config_missing_key_raises(tmp_path: Path) -> None:
    cfg = yaml.safe_load(DEFAULT_MEMORY_PATH.read_text(encoding="utf-8"))
    del cfg["eviction"]
    cfg_path = tmp_path / "memory.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(MemoryConfigError, match="missing required key"):
        EntityTracker(config_path=cfg_path)


def test_malformed_config_invalid_yaml_raises(tmp_path: Path) -> None:
    cfg_path = tmp_path / "memory.yaml"
    cfg_path.write_text("visit_gap_minutes: [unclosed\n  nested: {bad\n", encoding="utf-8")
    with pytest.raises(MemoryConfigError, match="invalid YAML"):
        EntityTracker(config_path=cfg_path)


def test_malformed_config_not_a_mapping_raises(tmp_path: Path) -> None:
    cfg_path = tmp_path / "memory.yaml"
    cfg_path.write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(MemoryConfigError, match="must be a mapping"):
        EntityTracker(config_path=cfg_path)


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(MemoryConfigError, match="cannot read file"):
        EntityTracker(config_path=tmp_path / "does_not_exist.yaml")
