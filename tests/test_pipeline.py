"""End-to-end tests for src/dsa/pipeline.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from dsa.index.frame_index import FrameIndex, FrameIndexError
from dsa.memory.context import EntityTracker
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"
NORMAL_DAY = REPO_ROOT / "data" / "scenarios" / "normal_day.json"

# Hand-computed from data/scenarios/night_patrol.json against config/
# alert_rules.yaml + config/memory.yaml's defaults -- see the Part 7
# AI_USAGE.md entry for the frame-by-frame derivation.
EXPECTED_NIGHT_PATROL_LOG = [
    "Person loitering at Main Gate, 00:01:00.",
    "ALERT [WARNING] Person loitering at Main Gate since 00:01:00 (raised 00:02:00)",
    "Person walking at Main Gate, 02:00:00.",
    "Person trespassing at Restricted Zone, 03:00:00.",
    "ALERT [CRITICAL] Person in restricted zone: Restricted Zone (raised 03:00:00)",
    "Blue Ford F150 spotted at Garage (entering), 12:00:00.",
    "Person loitering at Main Gate, 12:10:00.",
    "White van spotted at Loading Dock (delivering), 12:45:00.",
    "Blue Ford F150 spotted at Garage (entering), 16:30:00.",
    "ALERT [INFO] Blue Ford F150 entered Garage (visit 2 today) (raised 16:30:00)",
    "ALERT [WARNING] Drone battery warning: 18.0% at Front Yard (raised 18:30:00)",
    "ALERT [CRITICAL] Drone battery critical: 8.0% at East Perimeter (raised 22:00:00)",
    "Unidentified vehicle spotted at Main Gate (idling), 23:10:00.",
    "ALERT [WARNING] Unidentified vehicle detected at Main Gate after hours (raised 23:10:00)",
]


def test_night_patrol_end_to_end_log_and_alerts(tmp_path: Path) -> None:
    log_path = tmp_path / "events.log"
    db_path = tmp_path / "run.db"
    pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=log_path)
    stats = pipeline.run()

    assert stats.frames_processed == 62
    assert stats.alerts_raised == 6

    assert log_path.read_text(encoding="utf-8").splitlines() == EXPECTED_NIGHT_PATROL_LOG

    index = FrameIndex(db_path)
    try:
        alerts = index.get_alerts()
        assert len(alerts) == 6
        assert [a.rule for a in alerts] == [
            "person_loitering_at_night",
            "person_in_restricted_zone",
            "repeat_vehicle_entry",
            "low_battery",
            "low_battery",
            "unknown_vehicle_after_hours",
        ]
        assert index.max_frame_id() == 62
        # 10 raw Context Memory events: the 8 EXPECTED_NIGHT_PATROL_LOG
        # "spotted" lines, plus the 2 "new_entity" events (F150's and the
        # white van's first-ever visit) that the log writer deliberately
        # skips -- see _format_spotted_lines -- but which still persist to
        # the durable events table.
        assert len(index.get_events()) == 10
    finally:
        index.close()


def test_fresh_run_truncates_log_not_appends(tmp_path: Path) -> None:
    """A fresh (non-resume) run must recreate the log, not keep appending
    to it -- otherwise re-running the same scenario (e.g. via `dsa run
    --overwrite`) accumulates every previous run's lines forever."""
    log_path = tmp_path / "events.log"
    Pipeline(NIGHT_PATROL, tmp_path / "run1.db", log_path=log_path).run()
    Pipeline(NIGHT_PATROL, tmp_path / "run2.db", log_path=log_path).run()
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert lines == EXPECTED_NIGHT_PATROL_LOG  # exactly one run's worth, not two


def test_normal_day_produces_zero_alerts(tmp_path: Path) -> None:
    log_path = tmp_path / "events.log"
    pipeline = Pipeline(NORMAL_DAY, tmp_path / "run.db", log_path=log_path)
    stats = pipeline.run()
    assert stats.alerts_raised == 0
    assert "ALERT" not in log_path.read_text(encoding="utf-8")


def test_frames_are_processed_incrementally(tmp_path: Path) -> None:
    """Streaming, not load-everything-first: with batch_size=1, the
    database only ever has as many frames as have actually been pulled
    from the generator."""
    db_path = tmp_path / "run.db"
    pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=tmp_path / "events.log", batch_size=1, snapshot_every=1000)
    gen = pipeline.frames()
    next(gen)
    next(gen)

    index = FrameIndex(db_path)
    try:
        assert index.max_frame_id() == 2
    finally:
        index.close()
    gen.close()


def test_batch_and_snapshot_intervals_flush_at_configured_boundaries(tmp_path: Path) -> None:
    db_path = tmp_path / "run.db"
    pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=tmp_path / "events.log", batch_size=10, snapshot_every=10_000)
    gen = pipeline.frames()
    for _ in range(9):
        next(gen)

    index = FrameIndex(db_path)
    try:
        assert index.max_frame_id() is None  # chunk of 10 not yet flushed
    finally:
        index.close()

    next(gen)  # 10th frame triggers the flush

    index = FrameIndex(db_path)
    try:
        assert index.max_frame_id() == 10
    finally:
        index.close()
    gen.close()


def test_many_snapshot_cycles_with_entity_referencing_alert_do_not_crash(tmp_path: Path) -> None:
    """Part 10 regression: scripts/benchmark.py's large-N run surfaced a
    real bug -- EntityTracker.snapshot_to writes entities and
    recent_alerts as two SEPARATE transactions (save_entities_snapshot,
    then save_alerts_snapshot); on the run's *second* snapshot cycle,
    save_entities_snapshot's DELETE FROM entities used to fail with a
    FOREIGN KEY constraint violation against a recent_alerts row still
    referencing a vehicle entity_id from the FIRST cycle (repeat_vehicle_
    entry sets entity_id). night_patrol.json/normal_day.json never
    triggered this with the default snapshot_every=100 (both finish in
    one snapshot). Forcing snapshot_every=5 here guarantees many cycles
    AFTER the F150's repeat-vehicle alert (which sets entity_id) at
    16:30:00, exercising exactly the previously-broken path end to end."""
    db_path = tmp_path / "run.db"
    pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=tmp_path / "events.log", batch_size=5, snapshot_every=5)
    stats = pipeline.run()  # must not raise FrameIndexError/sqlite3.IntegrityError

    assert stats.frames_processed == 62
    assert stats.alerts_raised == 6

    index = FrameIndex(db_path)
    try:
        alerts = index.get_alerts()
        repeat_alert = next(a for a in alerts if a.rule == "repeat_vehicle_entry")
        assert repeat_alert.entity_id is not None
        # the snapshot survives: recent_alerts round-trips through every
        # later snapshot cycle without being silently dropped
        snapshot_alerts = index.load_alerts_snapshot()
        assert any(a["rule"] == "repeat_vehicle_entry" for a in snapshot_alerts)
    finally:
        index.close()


def test_pipeline_resume_matches_unbroken_run(tmp_path: Path) -> None:
    """Resume from a clean boundary (frame 37, 12:30:00 -- clear of any
    in-progress loitering streak/cooldown/battery hysteresis): the final
    Context Memory state and persisted alerts must match an unbroken run.
    """
    full_db = tmp_path / "full.db"
    Pipeline(NIGHT_PATROL, full_db, log_path=tmp_path / "full.log").run()
    full_index = FrameIndex(full_db)
    full_alerts = full_index.get_alerts()
    full_tracker = EntityTracker.restore_from(full_index)
    full_index.close()

    resumed_db = tmp_path / "resumed.db"
    first = Pipeline(
        NIGHT_PATROL, resumed_db, log_path=tmp_path / "resumed_part1.log", batch_size=37, snapshot_every=37
    )
    gen = first.frames()
    for _ in range(37):
        next(gen)
    gen.close()

    second = Pipeline(
        NIGHT_PATROL, resumed_db, log_path=tmp_path / "resumed_part2.log", resume=True, resume_after_frame_id=37
    )
    second.run()

    resumed_index = FrameIndex(resumed_db)
    try:
        assert resumed_index.max_frame_id() == 62
        resumed_alerts = resumed_index.get_alerts()
        assert [a.rule for a in resumed_alerts] == [a.rule for a in full_alerts]
        assert [a.timestamp for a in resumed_alerts] == [a.timestamp for a in full_alerts]

        resumed_tracker = EntityTracker.restore_from(resumed_index)
        assert resumed_tracker.entity_count() == full_tracker.entity_count()
        f150_full = next(e for e in full_tracker.all_entities() if e.make == "Ford")
        f150_resumed = next(e for e in resumed_tracker.all_entities() if e.make == "Ford")
        assert f150_resumed.visit_count == f150_full.visit_count == 2
    finally:
        resumed_index.close()


def test_resume_after_mid_chunk_failure_no_loss_or_duplication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real (non-mocked-away) chunk flush failure: FrameIndex.transaction
    is made to raise once, simulating e.g. a transient disk/lock error on
    the second chunk's flush. Proves that chunk never committed (no
    partial/duplicate rows), and that resuming via the auto-detected
    `max_frame_id()` watermark reprocesses exactly the missing frames --
    no gaps, no duplicates in the final `frames` table.
    """
    db_path = tmp_path / "run.db"
    call_count = {"n": 0}
    original_transaction = FrameIndex.transaction

    def flaky_transaction(self: FrameIndex):  # type: ignore[no-untyped-def]
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise FrameIndexError("simulated transient failure")
        return original_transaction(self)

    monkeypatch.setattr(FrameIndex, "transaction", flaky_transaction)

    pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=tmp_path / "events1.log", batch_size=5, snapshot_every=5)
    gen = pipeline.frames()
    with pytest.raises(FrameIndexError):
        for _ in range(10):  # chunk 1 (frames 1-5) succeeds; chunk 2's flush at frame 10 is forced to fail
            next(gen)
    gen.close()

    index = FrameIndex(db_path)
    try:
        assert index.max_frame_id() == 5  # chunk 2 never committed
    finally:
        index.close()

    resume_pipeline = Pipeline(NIGHT_PATROL, db_path, log_path=tmp_path / "events2.log", resume=True)
    resume_pipeline.run()

    index = FrameIndex(db_path)
    try:
        frame_ids = [row["id"] for row in index._conn.execute("SELECT id FROM frames ORDER BY id").fetchall()]
        assert frame_ids == list(range(1, 63))  # no gaps, no duplicates
        assert len(index.get_alerts()) == 6  # same total as the unbroken run
    finally:
        index.close()
