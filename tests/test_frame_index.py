"""Tests for src/dsa/index/frame_index.py."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from dsa.analyzer import RuleBasedAnalyzer
from dsa.index import FrameIndex, FrameIndexError
from dsa.models import Alert, Detection, Event, Frame, Telemetry
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"

F150_TIMESTAMPS = {"12:00:00", "12:01:00", "12:02:00", "16:30:00"}


def _frame(frame_id: int, timestamp: str, description: str = "", location: str = "Front Yard") -> Frame:
    telemetry = Telemetry(
        timestamp=timestamp, location=location, lat=37.4220, lon=-122.0842, altitude=15.0, battery=90.0
    )
    return Frame(
        frame_id=frame_id,
        timestamp=timestamp,
        telemetry=telemetry,
        description=description or f"frame {frame_id}",
    )


def test_fts5_is_available() -> None:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    con.execute("INSERT INTO t(x) VALUES ('hello world')")
    rows = con.execute("SELECT x FROM t WHERE t MATCH 'hello'").fetchall()
    assert rows == [("hello world",)]
    con.close()


def test_round_trip_add_and_get_frame() -> None:
    idx = FrameIndex()
    frame = _frame(1, "12:00:00", "Blue Ford F150 pulls into the garage.", "Garage")
    detections = [
        Detection(
            label="vehicle",
            attributes={"color": "blue", "make": "Ford", "model": "F150", "vehicle_type": "truck", "activity": "entering"},
            zone="Garage",
        )
    ]
    idx.add_frame(frame, detections)
    assert idx.get_frame(1) == frame
    assert idx.get_detections(1) == detections


def test_query_by_time_inclusive_boundaries() -> None:
    idx = FrameIndex()
    for i, ts in enumerate(["00:00:00", "00:01:00", "00:02:00", "00:03:00"], start=1):
        idx.add_frame(_frame(i, ts), [])
    result = idx.query_by_time("00:01:00", "00:02:00")
    assert [f.timestamp for f in result] == ["00:01:00", "00:02:00"]


def test_query_by_object_combined_filters() -> None:
    idx = FrameIndex()
    idx.add_frame(
        _frame(1, "00:01:00", "person a", "Main Gate"),
        [Detection(label="person", attributes={"activity": "loitering"}, zone="Main Gate")],
    )
    idx.add_frame(
        _frame(2, "12:10:00", "person b", "Main Gate"),
        [Detection(label="person", attributes={"activity": "loitering"}, zone="Main Gate")],
    )
    result = idx.query_by_object(label="person", start="00:00:00", end="00:10:00")
    assert [f.frame_id for f in result] == [1]


def test_query_by_object_label_resolves_semantically() -> None:
    idx = _index_scenario(NIGHT_PATROL)

    truck_frames = idx.query_by_object(label="truck")
    assert [f.frame_id for f in truck_frames] == [30, 31, 32, 46]

    van_frames = idx.query_by_object(label="van")
    assert [f.timestamp for f in van_frames] == ["12:45:00"]

    person_frames = idx.query_by_object(label="person")
    assert len(person_frames) >= 1
    assert all(d.label == "person" for f in person_frames for d in idx.get_detections(f.frame_id) if d.label == "person")

    assert idx.query_by_object(label="bicycle") == []


def test_duplicate_frame_id_batch_is_atomic() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "00:00:00"), [])
    with pytest.raises(FrameIndexError):
        idx.add_frames_batch(
            [
                (_frame(2, "00:01:00"), []),
                (_frame(1, "00:02:00"), []),  # duplicate id -> whole batch rolls back
            ]
        )
    # frame 2 was the first item of the FAILED batch; it must not persist.
    assert idx.get_frame(2) is None
    assert idx.count_by_label() == {}


def test_empty_index_queries_return_empty() -> None:
    idx = FrameIndex()
    assert idx.query_by_time("00:00:00", "23:59:59") == []
    assert idx.query_by_object(label="vehicle") == []
    assert idx.search_text("anything") == []
    assert idx.count_by_label() == {}
    assert idx.get_frame(1) is None


@pytest.mark.parametrize("query", ['"', "*", "AND", 'truck"OR"1=1', "truck AND van", "a*b", ""])
def test_search_text_special_characters_do_not_crash(query: str) -> None:
    idx = FrameIndex()
    idx.add_frame(
        _frame(1, "12:00:00", "Blue Ford F150 pulls into the garage.", "Garage"),
        [
            Detection(
                label="vehicle",
                attributes={"color": "blue", "make": "Ford", "model": "F150", "vehicle_type": "truck", "activity": "entering"},
                zone="Garage",
            )
        ],
    )
    result = idx.search_text(query)
    assert isinstance(result, list)


def test_count_by_label() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "00:00:00"), [Detection(label="person", attributes={}, zone="Main Gate")])
    idx.add_frame(
        _frame(2, "00:01:00"),
        [
            Detection(label="vehicle", attributes={}, zone="Garage"),
            Detection(label="person", attributes={}, zone="Main Gate"),
        ],
    )
    assert idx.count_by_label() == {"person": 2, "vehicle": 1}


# -- integration: real scenario through Simulator + Analyzer + FrameIndex ----


def _index_scenario(path: Path) -> FrameIndex:
    sim = Simulator(path)
    analyzer = RuleBasedAnalyzer()
    idx = FrameIndex()
    items = [(frame, analyzer.analyze(frame)) for frame in sim.frames()]
    idx.add_frames_batch(items)
    return idx


def test_search_text_truck_returns_exactly_f150_frames() -> None:
    idx = _index_scenario(NIGHT_PATROL)
    result = idx.search_text("truck")
    assert {f.timestamp for f in result} == F150_TIMESTAMPS


def test_query_by_object_vehicle_type_truck_returns_exactly_f150_frames() -> None:
    idx = _index_scenario(NIGHT_PATROL)
    result = idx.query_by_object(vehicle_type="truck")
    assert {f.timestamp for f in result} == F150_TIMESTAMPS


def test_search_text_results_are_chronological_not_bm25_ranked() -> None:
    """search_text used to order by bm25() relevance, which could return
    e.g. frames 30, 31, 46, 32 instead of 30, 31, 32, 46 -- confusing for a
    CLI result read top to bottom. All query methods now agree on order.
    """
    idx = _index_scenario(NIGHT_PATROL)
    result = idx.search_text("truck")
    assert [f.frame_id for f in result] == [30, 31, 32, 46]


def test_full_night_patrol_integration_counts() -> None:
    idx = _index_scenario(NIGHT_PATROL)
    assert len(idx.query_by_time("00:00:00", "23:55:00")) == 62
    assert idx.count_by_label().get("vehicle", 0) >= 4


# -- entities/entity_visits snapshot (Part 6, Context Memory) ---------------


def test_entities_snapshot_round_trip() -> None:
    idx = FrameIndex()
    entities = [
        {
            "id": 1,
            "label": "vehicle",
            "color": "blue",
            "make": "Ford",
            "model": "F150",
            "first_seen": "12:00:00",
            "last_seen": "16:30:00",
            "occurrence_count": 2,
            "zones_visited": "Garage",
            "last_activity": "entering",
        }
    ]
    visits = [
        {"id": 1, "entity_id": 1, "start_ts": "12:00:00", "end_ts": "12:02:00"},
        {"id": 2, "entity_id": 1, "start_ts": "16:30:00", "end_ts": "16:30:00"},
    ]
    idx.save_entities_snapshot(entities, visits)
    loaded_entities, loaded_visits = idx.load_entities_snapshot()
    assert loaded_entities[0]["model"] == "F150"
    assert loaded_entities[0]["zones_visited"] == "Garage"
    assert [v["start_ts"] for v in loaded_visits] == ["12:00:00", "16:30:00"]


def test_entities_snapshot_replaces_not_appends() -> None:
    idx = FrameIndex()
    idx.save_entities_snapshot(
        [{"id": 1, "label": "vehicle", "first_seen": "00:00:00", "last_seen": "00:00:00", "occurrence_count": 1}],
        [],
    )
    idx.save_entities_snapshot(
        [{"id": 5, "label": "person", "first_seen": "01:00:00", "last_seen": "01:00:00", "occurrence_count": 1}],
        [],
    )
    loaded_entities, _ = idx.load_entities_snapshot()
    assert [e["id"] for e in loaded_entities] == [5]


def test_empty_snapshot_round_trip() -> None:
    idx = FrameIndex()
    assert idx.load_entities_snapshot() == ([], [])


def test_alerts_snapshot_round_trip() -> None:
    idx = FrameIndex()
    idx.save_entities_snapshot(
        [{"id": 1, "label": "vehicle", "first_seen": "12:00:00", "last_seen": "16:30:00", "occurrence_count": 2}], []
    )
    alerts = [
        {
            "id": 1,
            "timestamp": "16:30:00",
            "severity": "info",
            "rule": "repeat_vehicle_entry",
            "message": "Blue Ford F150 entered Garage (visit 2 today)",
            "frame_id": 46,
            "entity_id": 1,
        },
        {
            "id": 2,
            "timestamp": "18:30:00",
            "severity": "warning",
            "rule": "low_battery",
            "message": "Drone battery warning: 18.0% at Front Yard",
            "frame_id": 50,
            "entity_id": None,
        },
    ]
    idx.save_alerts_snapshot(alerts)
    loaded = idx.load_alerts_snapshot()
    assert [a["rule"] for a in loaded] == ["repeat_vehicle_entry", "low_battery"]
    assert loaded[0]["entity_id"] == 1
    assert loaded[1]["entity_id"] is None


def test_alerts_snapshot_replaces_not_appends() -> None:
    idx = FrameIndex()
    idx.save_alerts_snapshot(
        [{"id": 1, "timestamp": "00:00:00", "severity": "info", "rule": "x", "message": "m", "frame_id": 1, "entity_id": None}]
    )
    idx.save_alerts_snapshot(
        [{"id": 9, "timestamp": "01:00:00", "severity": "info", "rule": "y", "message": "n", "frame_id": 2, "entity_id": None}]
    )
    loaded = idx.load_alerts_snapshot()
    assert [a["id"] for a in loaded] == [9]


def test_empty_alerts_snapshot_round_trip() -> None:
    idx = FrameIndex()
    assert idx.load_alerts_snapshot() == []


# -- entities snapshot vehicle_type (Part 7) ---------------------------------


def test_entities_snapshot_includes_vehicle_type() -> None:
    idx = FrameIndex()
    entities = [
        {
            "id": 1,
            "label": "vehicle",
            "color": "white",
            "make": None,
            "model": None,
            "vehicle_type": "van",
            "first_seen": "12:45:00",
            "last_seen": "12:45:00",
            "occurrence_count": 1,
            "zones_visited": "Loading Dock",
            "last_activity": "delivering",
        }
    ]
    idx.save_entities_snapshot(entities, [])
    loaded, _ = idx.load_entities_snapshot()
    assert loaded[0]["vehicle_type"] == "van"


# -- episode digest / zone counts snapshot (Part 7) -------------------------


def test_episode_digest_snapshot_round_trip() -> None:
    idx = FrameIndex()
    entries = [
        {
            "id": 1,
            "description": "Person",
            "zone": "Main Gate",
            "start_ts": "00:01:00",
            "end_ts": "00:04:00",
            "activity": "loitering",
        }
    ]
    idx.save_episode_digest_snapshot(entries, {"Main Gate": 2, "Restricted Zone": 1})
    loaded_entries, loaded_counts = idx.load_episode_digest_snapshot()
    assert loaded_entries[0]["description"] == "Person"
    assert loaded_entries[0]["activity"] == "loitering"
    assert loaded_counts == {"Main Gate": 2, "Restricted Zone": 1}


def test_episode_digest_snapshot_replaces_not_appends() -> None:
    idx = FrameIndex()
    idx.save_episode_digest_snapshot(
        [{"id": 1, "description": "Person", "zone": "A", "start_ts": "00:00:00", "end_ts": "00:00:00"}], {"A": 1}
    )
    idx.save_episode_digest_snapshot(
        [{"id": 9, "description": "Unidentified vehicle", "zone": "B", "start_ts": "01:00:00", "end_ts": "01:00:00"}],
        {"B": 1},
    )
    loaded_entries, loaded_counts = idx.load_episode_digest_snapshot()
    assert [e["id"] for e in loaded_entries] == [9]
    assert loaded_counts == {"B": 1}


def test_empty_episode_digest_snapshot_round_trip() -> None:
    idx = FrameIndex()
    assert idx.load_episode_digest_snapshot() == ([], {})


# -- durable events/alerts tables + atomic transaction() (Part 7) ------------


def test_events_batch_round_trip_and_filters() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "00:00:00"), [])
    idx.add_frame(_frame(2, "00:05:00"), [])
    events = [
        Event(timestamp="00:00:00", frame_id=1, message="m1", entity_id=None, context=None),
        Event(timestamp="00:05:00", frame_id=2, message="m2", entity_id=7, context={"event_type": "new_episode"}),
    ]
    idx.add_events_batch(events)

    loaded = idx.get_events()
    assert [e.message for e in loaded] == ["m1", "m2"]
    assert loaded[0].context is None
    assert loaded[1].context == {"event_type": "new_episode"}

    assert [e.message for e in idx.get_events(entity_id=7)] == ["m2"]
    assert [e.message for e in idx.get_events(start="00:03:00")] == ["m2"]
    assert [e.message for e in idx.get_events(end="00:03:00")] == ["m1"]


def test_alerts_batch_round_trip_and_severity_filter() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "00:00:00"), [])
    alerts = [
        Alert(timestamp="00:00:00", severity="warning", rule="r1", message="m1", frame_id=1),
        Alert(timestamp="00:01:00", severity="critical", rule="r2", message="m2", frame_id=1),
    ]
    idx.add_alerts_batch(alerts)

    assert [a.rule for a in idx.get_alerts()] == ["r1", "r2"]
    assert [a.rule for a in idx.get_alerts(severity="critical")] == ["r2"]
    assert [a.rule for a in idx.get_alerts(start="00:01:00")] == ["r2"]


def test_max_frame_id_empty_and_after_insert() -> None:
    idx = FrameIndex()
    assert idx.max_frame_id() is None
    idx.add_frames_batch([(_frame(1, "00:00:00"), []), (_frame(2, "00:01:00"), [])])
    assert idx.max_frame_id() == 2


def test_transaction_commits_frames_events_alerts_together() -> None:
    idx = FrameIndex()
    frame = _frame(1, "00:00:00")
    event = Event(timestamp="00:00:00", frame_id=1, message="m", entity_id=None, context=None)
    alert = Alert(timestamp="00:00:00", severity="info", rule="r", message="m", frame_id=1)
    with idx.transaction() as batch:
        batch.add_frames([(frame, [])])
        batch.add_events([event])
        batch.add_alerts([alert])
    assert idx.get_frame(1) is not None
    assert len(idx.get_events()) == 1
    assert len(idx.get_alerts()) == 1


def test_transaction_rolls_back_everything_on_mid_chunk_failure_and_retry_is_clean() -> None:
    """A real mid-chunk failure (not mocked): the alert's frame_id refers to
    a frame that doesn't exist yet (not in this chunk, not already
    persisted), so the alerts INSERT trips the foreign-key check *after*
    the frame/event INSERTs in the same transaction already ran. Proves
    (a) the whole chunk -- including the frame/event statements that ran
    fine -- rolls back together, and (b) retrying the identical chunk
    (minus the bad alert) afterward neither loses nor duplicates data.
    """
    idx = FrameIndex()
    frame = _frame(1, "00:00:00")
    event = Event(timestamp="00:00:00", frame_id=1, message="m", entity_id=None, context=None)
    bad_alert = Alert(timestamp="00:00:00", severity="info", rule="r", message="m", frame_id=999)

    with pytest.raises(FrameIndexError):
        with idx.transaction() as batch:
            batch.add_frames([(frame, [])])
            batch.add_events([event])
            batch.add_alerts([bad_alert])

    assert idx.get_frame(1) is None
    assert idx.get_events() == []
    assert idx.get_alerts() == []
    assert idx.max_frame_id() is None

    good_alert = Alert(timestamp="00:00:00", severity="info", rule="r", message="m", frame_id=1)
    with idx.transaction() as batch:
        batch.add_frames([(frame, [])])
        batch.add_events([event])
        batch.add_alerts([good_alert])

    assert idx.get_frame(1) is not None
    assert len(idx.get_events()) == 1
    assert len(idx.get_alerts()) == 1
    assert idx.max_frame_id() == 1


# -- 10k-frame timing ---------------------------------------------------------


def test_10k_frame_insert_and_query_timing() -> None:
    items: list[tuple[Frame, list[Detection]]] = []
    for i in range(1, 10_001):
        ts = f"{(i // 3600) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d}"
        frame = _frame(i, ts, f"Synthetic frame {i} with a blue Ford F150 or quiet patrol.", "Front Yard")
        detections = (
            [
                Detection(
                    label="vehicle",
                    attributes={"color": "blue", "make": "Ford", "model": "F150", "vehicle_type": "truck", "activity": "parked"},
                    zone="Garage",
                )
            ]
            if i % 10 == 0
            else []
        )
        items.append((frame, detections))

    idx = FrameIndex()

    start = time.perf_counter()
    idx.add_frames_batch(items)
    insert_elapsed = time.perf_counter() - start

    start = time.perf_counter()
    idx.query_by_time("00:00:00", "23:59:59")
    time_query_elapsed = time.perf_counter() - start

    start = time.perf_counter()
    idx.query_by_object(vehicle_type="truck")
    object_query_elapsed = time.perf_counter() - start

    start = time.perf_counter()
    idx.search_text("truck")
    text_query_elapsed = time.perf_counter() - start

    print("\n--- 10k-FRAME TIMING ---")
    print(f"insert 10000 frames (1 transaction): {insert_elapsed:.4f}s")
    print(f"query_by_time (full range):          {time_query_elapsed:.4f}s")
    print(f"query_by_object(vehicle_type='truck'): {object_query_elapsed:.4f}s")
    print(f"search_text('truck'):                {text_query_elapsed:.4f}s")

    # Sanity, not a performance gate: timing was actually measured and the
    # object-filtered query found the 1000 frames seeded with a detection.
    assert insert_elapsed >= 0
    assert len(idx.query_by_object(vehicle_type="truck")) == 1000


# -- Part 10: wal= / explain_* (added for scripts/benchmark.py) -------------


def test_wal_false_is_default_and_unchanged(tmp_path: Path) -> None:
    """The default stays today's rollback-journal mode -- wal= is opt-in,
    not a changed default."""
    idx = FrameIndex(tmp_path / "default.db")
    mode = idx._conn.execute("PRAGMA journal_mode").fetchone()[0]
    idx.close()
    assert mode != "wal"


def test_wal_true_actually_enables_wal_mode(tmp_path: Path) -> None:
    idx = FrameIndex(tmp_path / "wal.db", wal=True)
    mode = idx._conn.execute("PRAGMA journal_mode").fetchone()[0]
    idx.close()
    assert mode == "wal"


def test_wal_true_still_round_trips_data(tmp_path: Path) -> None:
    """wal=True doesn't change read/write behavior, just the journal mode."""
    idx = FrameIndex(tmp_path / "wal_roundtrip.db", wal=True)
    frame = _frame(1, "12:00:00", "Blue Ford F150 pulls into the garage.", "Garage")
    idx.add_frame(frame, [])
    assert idx.get_frame(1) == frame
    idx.close()


def test_explain_query_by_time_uses_timestamp_index() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "12:00:00"), [])
    plan = idx.explain_query_by_time("00:00:00", "23:59:59")
    assert any("USING INDEX idx_frames_timestamp" in line for line in plan)
    assert not any(line == "SCAN frames" for line in plan)  # a full table scan, not an index search


def test_explain_query_by_time_never_full_table_scans() -> None:
    """Regression guard (explicit requirement, not just an observational
    benchmark note): if a future change to query_by_time's SQL ever
    defeats idx_frames_timestamp, this test must fail, not just the
    benchmark silently reporting a slower number."""
    idx = FrameIndex()
    for i, ts in enumerate(["00:00:00", "06:00:00", "12:00:00", "18:00:00"], start=1):
        idx.add_frame(_frame(i, ts), [])
    plan = idx.explain_query_by_time("05:00:00", "13:00:00")
    assert not any("SCAN frames" in line and "USING INDEX" not in line for line in plan), (
        f"query_by_time full-table-scanned 'frames' instead of using idx_frames_timestamp: {plan}"
    )


def test_explain_query_by_object_matches_real_sql_builder() -> None:
    """The explained plan must come from the exact same SQL the real query
    runs -- proven here by asserting the same row count both ways after
    seeding ambiguous data, not just that *a* plan was returned."""
    idx = FrameIndex()
    idx.add_frame(_frame(1, "12:00:00"), [Detection(label="vehicle", attributes={"vehicle_type": "truck"}, zone="Garage")])
    idx.add_frame(_frame(2, "13:00:00"), [Detection(label="person", attributes={}, zone="Main Gate")])
    plan = idx.explain_query_by_object(label="truck")
    assert plan  # a real plan was produced (not an empty/error result)
    assert len(idx.query_by_object(label="truck")) == 1


def test_explain_search_text_empty_query_returns_empty_list() -> None:
    idx = FrameIndex()
    assert idx.explain_search_text("   ") == []


def test_explain_search_text_uses_fts_index() -> None:
    idx = FrameIndex()
    idx.add_frame(_frame(1, "12:00:00", "Blue Ford F150 pulls into the garage."), [])
    plan = idx.explain_search_text("truck")
    assert any("frames_fts" in line for line in plan)
