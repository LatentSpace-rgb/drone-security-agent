"""Part 10: end-to-end test for data/scenarios/emergency.json -- critical
battery and a restricted-zone intrusion occurring together in the same
short window. "Low visibility" (heavy fog) is descriptive text only, per
direct confirmation with the user -- not a new alert rule, so it produces
no detections/alerts of its own and must not interfere with the two real
rules below firing independently. Expected alerts were derived by hand from
config/alert_rules.yaml *before* running the code: restricted_zone's
critical severity + cooldown_seconds=300, and low_battery's two independent
hysteresis tiers (warning <20.0%, critical <10.0%) -- a mismatch is a bug
or documented limitation, never silently adjusted to match actual output.
"""
from __future__ import annotations

from pathlib import Path

from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
EMERGENCY = REPO_ROOT / "data" / "scenarios" / "emergency.json"


def test_emergency_scenario_exact_alerts(tmp_path: Path) -> None:
    pipeline = Pipeline(EMERGENCY, tmp_path / "run.db", log_path=tmp_path / "events.log")
    stats = pipeline.run()

    assert stats.frames_processed == 6
    assert stats.alerts_raised == 3

    index = FrameIndex(tmp_path / "run.db")
    try:
        alerts = index.get_alerts()
        assert [a.rule for a in alerts] == ["person_in_restricted_zone", "low_battery", "low_battery"]
        assert [a.severity for a in alerts] == ["critical", "warning", "critical"]
        assert [a.timestamp for a in alerts] == ["21:05:00", "21:05:00", "21:06:00"]

        assert alerts[0].message == "Person in restricted zone: Restricted Zone"
        assert alerts[1].message == "Drone battery warning: 19.5% at Restricted Zone"
        assert alerts[2].message == "Drone battery critical: 9.0% at Restricted Zone"
    finally:
        index.close()


def test_emergency_scenario_restricted_zone_and_battery_fire_independently_same_frame(tmp_path: Path) -> None:
    """The restricted-zone critical alert and the low-battery warning both
    fire from the SAME frame (21:05:00) -- proving one rule's cooldown/
    hysteresis state doesn't suppress or interfere with the other."""
    pipeline = Pipeline(EMERGENCY, tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()

    index = FrameIndex(tmp_path / "run.db")
    try:
        alerts = index.get_alerts()
        at_21_05 = [a for a in alerts if a.timestamp == "21:05:00"]
        assert len(at_21_05) == 2
        assert {a.rule for a in at_21_05} == {"person_in_restricted_zone", "low_battery"}
    finally:
        index.close()


def test_emergency_scenario_fog_text_does_not_create_spurious_detections(tmp_path: Path) -> None:
    """The quiet frames with fog/visibility descriptive text (21:00, 21:10,
    21:15, 21:20) must produce zero detections -- "fog"/"visibility" aren't
    in config/vocab.yaml at all, so they must not be misparsed as a person
    or vehicle keyword."""
    pipeline = Pipeline(EMERGENCY, tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()

    index = FrameIndex(tmp_path / "run.db")
    try:
        for ts in ("21:00:00", "21:10:00", "21:15:00", "21:20:00"):
            frames = index.query_by_time(ts, ts)
            assert len(frames) == 1
            assert index.get_detections(frames[0].frame_id) == []
    finally:
        index.close()


def test_emergency_scenario_no_repeat_vehicle_alert(tmp_path: Path) -> None:
    """No vehicles appear anywhere in this scenario, so repeat_vehicle_entry
    can never fire -- confirms the 3 alerts above are the complete set."""
    pipeline = Pipeline(EMERGENCY, tmp_path / "run.db", log_path=tmp_path / "events.log")
    pipeline.run()

    index = FrameIndex(tmp_path / "run.db")
    try:
        assert "repeat_vehicle_entry" not in {a.rule for a in index.get_alerts()}
    finally:
        index.close()
