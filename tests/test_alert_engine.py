"""Tests for src/dsa/alerts/engine.py.

Uses real scenarios (via Simulator + RuleBasedAnalyzer) for the end-to-end
rule checks, and hand-built synthetic Frame/Detection sequences for the
boundary/dedup/gap/hysteresis/day-wrap cases the real scenarios don't
exercise.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dsa.alerts import AlertConfigError, AlertEngine
from dsa.analyzer import RuleBasedAnalyzer
from dsa.models import Alert, Detection, Event, Frame, Telemetry
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"
NORMAL_DAY = REPO_ROOT / "data" / "scenarios" / "normal_day.json"
DEFAULT_RULES_PATH = REPO_ROOT / "config" / "alert_rules.yaml"


def _frame(frame_id: int, timestamp: str, location: str = "Zone", battery: float = 90.0) -> Frame:
    telemetry = Telemetry(
        timestamp=timestamp, location=location, lat=37.4220, lon=-122.0842, altitude=15.0, battery=battery
    )
    return Frame(frame_id=frame_id, timestamp=timestamp, telemetry=telemetry, description="")


def _loiter(zone: str) -> Detection:
    return Detection(label="person", attributes={"activity": "loitering"}, zone=zone)


# -- real-scenario end-to-end checks -----------------------------------------


@pytest.fixture(scope="module")
def night_patrol_alerts() -> list[Alert]:
    analyzer = RuleBasedAnalyzer()
    engine = AlertEngine()
    alerts: list[Alert] = []
    for frame in Simulator(NIGHT_PATROL).frames():
        alerts.extend(engine.evaluate(frame, analyzer.analyze(frame)))
    return alerts


@pytest.fixture(scope="module")
def normal_day_alerts() -> list[Alert]:
    analyzer = RuleBasedAnalyzer()
    engine = AlertEngine()
    alerts: list[Alert] = []
    for frame in Simulator(NORMAL_DAY).frames():
        alerts.extend(engine.evaluate(frame, analyzer.analyze(frame)))
    return alerts


def test_midnight_loitering_fires_once_with_start_time(night_patrol_alerts: list[Alert]) -> None:
    loiter = [a for a in night_patrol_alerts if a.rule == "person_loitering_at_night"]
    assert len(loiter) == 1
    assert loiter[0].timestamp == "00:02:00"
    assert loiter[0].severity == "warning"
    assert loiter[0].message == "Person loitering at Main Gate since 00:01:00"


def test_daytime_loiterer_produces_no_additional_alert(night_patrol_alerts: list[Alert]) -> None:
    loiter = [a for a in night_patrol_alerts if a.rule == "person_loitering_at_night"]
    assert len(loiter) == 1  # only the midnight one; 12:10-12:13 is gated out by the night window


def test_walker_produces_no_alert(night_patrol_alerts: list[Alert]) -> None:
    assert not any(a.timestamp == "02:00:00" for a in night_patrol_alerts)


def test_restricted_zone_is_critical(night_patrol_alerts: list[Alert]) -> None:
    rz = [a for a in night_patrol_alerts if a.rule == "person_in_restricted_zone"]
    assert len(rz) == 1
    assert rz[0].timestamp == "03:00:00"
    assert rz[0].severity == "critical"
    assert rz[0].message == "Person in restricted zone: Restricted Zone"


def test_unknown_vehicle_after_hours(night_patrol_alerts: list[Alert]) -> None:
    uv = [a for a in night_patrol_alerts if a.rule == "unknown_vehicle_after_hours"]
    assert len(uv) == 1
    assert uv[0].timestamp == "23:10:00"
    assert uv[0].severity == "warning"


def test_battery_fires_both_tiers_exactly_once(night_patrol_alerts: list[Alert]) -> None:
    battery = [a for a in night_patrol_alerts if a.rule == "low_battery"]
    assert len(battery) == 2
    assert battery[0].timestamp == "18:30:00"
    assert battery[0].severity == "warning"
    assert battery[1].timestamp == "22:00:00"
    assert battery[1].severity == "critical"


def test_night_patrol_total_alert_count(night_patrol_alerts: list[Alert]) -> None:
    # loitering(1) + restricted(1) + unknown vehicle(1) + battery(2)
    assert len(night_patrol_alerts) == 5


def test_normal_day_zero_alerts(normal_day_alerts: list[Alert]) -> None:
    assert normal_day_alerts == []


# -- boundary cases -----------------------------------------------------------


def test_battery_exactly_20_does_not_fire() -> None:
    engine = AlertEngine()
    alerts = engine.evaluate(_frame(1, "12:00:00", battery=20.0), [])
    assert alerts == []


def test_battery_exactly_10_fires_warning_only() -> None:
    engine = AlertEngine()
    alerts = engine.evaluate(_frame(1, "12:00:00", battery=10.0), [])
    assert len(alerts) == 1
    assert alerts[0].severity == "warning"


def test_night_window_start_boundary_22_00_00_counts_as_night() -> None:
    engine = AlertEngine()
    f1 = _frame(1, "21:59:00", "StartZone")
    f2 = _frame(2, "22:00:00", "StartZone")
    alerts = engine.evaluate(f1, [_loiter("StartZone")])
    assert alerts == []
    alerts = engine.evaluate(f2, [_loiter("StartZone")])
    assert len(alerts) == 1
    assert alerts[0].timestamp == "22:00:00"


def test_night_window_end_boundary_05_00_00_counts_as_night() -> None:
    engine = AlertEngine()
    f1 = _frame(1, "04:59:00", "EndZone")
    f2 = _frame(2, "05:00:00", "EndZone")
    engine.evaluate(f1, [_loiter("EndZone")])
    alerts = engine.evaluate(f2, [_loiter("EndZone")])
    assert len(alerts) == 1
    assert alerts[0].timestamp == "05:00:00"


# -- hysteresis, dedup, gap, "elsewhere", day-wrap ---------------------------


def test_battery_hysteresis_rearm_independent_tiers() -> None:
    engine = AlertEngine()
    a1 = engine.evaluate(_frame(1, "12:00:00", battery=15.0), [])  # warning fires
    a2 = engine.evaluate(_frame(2, "12:01:00", battery=30.0), [])  # recovers both tiers
    a3 = engine.evaluate(_frame(3, "12:02:00", battery=5.0), [])  # both tiers fire
    assert [a.severity for a in a1] == ["warning"]
    assert a2 == []
    assert sorted(a.severity for a in a3) == ["critical", "warning"]


def test_loitering_dedup_one_alert_per_episode() -> None:
    engine = AlertEngine()
    alerts: list[Alert] = []
    for i, minute in enumerate(range(0, 10), start=1):
        ts = f"22:{minute:02d}:00"
        alerts.extend(engine.evaluate(_frame(i, ts, "DedupZone"), [_loiter("DedupZone")]))
    assert len(alerts) == 1


def test_restricted_zone_dedup() -> None:
    engine = AlertEngine()
    trespass = Detection(label="person", attributes={"activity": "trespassing"}, zone="RZ")
    a1 = engine.evaluate(_frame(1, "03:00:00", "RZ"), [trespass])
    a2 = engine.evaluate(_frame(2, "03:01:00", "RZ"), [trespass])
    assert len(a1) == 1
    assert a2 == []


def test_unknown_vehicle_outside_after_hours_no_alert() -> None:
    engine = AlertEngine()
    vehicle = Detection(label="vehicle", attributes={"identity": "unknown"}, zone="Main Gate")
    alerts = engine.evaluate(_frame(1, "12:00:00", "Main Gate"), [vehicle])
    assert alerts == []


def test_restricted_zone_requires_trespassing_tag_not_zone_string() -> None:
    engine = AlertEngine()
    walker = Detection(label="person", attributes={"activity": "walking"}, zone="Restricted Zone")
    alerts = engine.evaluate(_frame(1, "12:00:00", "Restricted Zone"), [walker])
    assert alerts == []


def test_loitering_gap_reset() -> None:
    engine = AlertEngine()
    a1 = engine.evaluate(_frame(1, "22:00:00", "GapZone"), [_loiter("GapZone")])
    a2 = engine.evaluate(_frame(2, "22:06:00", "GapZone"), [_loiter("GapZone")])  # 360s gap > 300s max
    a3 = engine.evaluate(_frame(3, "22:07:00", "GapZone"), [_loiter("GapZone")])  # 60s gap, fresh streak
    assert a1 == []
    assert a2 == []  # streak reset by the gap, back to 1 -- not yet 2
    assert len(a3) == 1
    assert a3[0].message == "Person loitering at GapZone since 22:06:00"


def test_loitering_not_reset_when_drone_is_elsewhere() -> None:
    engine = AlertEngine()
    a1 = engine.evaluate(_frame(1, "22:00:00", "ElseA"), [_loiter("ElseA")])
    # drone moves to a different zone; it never looked at ElseA this frame, so
    # ElseA's streak must not be cleared just because it wasn't observed
    a2 = engine.evaluate(_frame(2, "22:01:00", "ElseB"), [])
    a3 = engine.evaluate(_frame(3, "22:02:00", "ElseA"), [_loiter("ElseA")])
    assert a1 == []
    assert a2 == []
    assert len(a3) == 1
    assert a3[0].message == "Person loitering at ElseA since 22:00:00"


def test_loitering_resets_when_drone_observes_zone_quiet() -> None:
    engine = AlertEngine()
    a1 = engine.evaluate(_frame(1, "22:00:00", "ObsZone"), [_loiter("ObsZone")])
    # drone stays at ObsZone and sees no loitering -> this DOES reset the streak
    a2 = engine.evaluate(_frame(2, "22:01:00", "ObsZone"), [])
    a3 = engine.evaluate(_frame(3, "22:02:00", "ObsZone"), [_loiter("ObsZone")])
    assert a1 == []
    assert a2 == []
    assert a3 == []  # streak restarted at 1, not yet at threshold 2


def test_cooldown_handles_day_wrap_without_negative_delta() -> None:
    engine = AlertEngine()
    trespass = Detection(label="person", attributes={"activity": "trespassing"}, zone="RZ")
    a1 = engine.evaluate(_frame(1, "23:59:00", "RZ"), [trespass])
    a2 = engine.evaluate(_frame(2, "00:02:00", "RZ"), [trespass])  # 180s elapsed across midnight
    a3 = engine.evaluate(_frame(3, "00:05:00", "RZ"), [trespass])  # 360s elapsed across midnight
    assert len(a1) == 1
    assert a2 == []  # within the 300s cooldown
    assert len(a3) == 1  # cooldown has elapsed


# -- rule 5: repeat vehicle entry (Part 6, fed by Context Memory events) ----


def _new_visit_event(visit_count: int) -> Event:
    return Event(
        timestamp="10:00:00",
        frame_id=7,
        message=f"Blue Ford F150 entered Garage (visit {visit_count} today)",
        entity_id=1,
        context={"event_type": "new_visit", "label": "vehicle", "entity_id": "1", "visit_count": str(visit_count)},
    )


def test_evaluate_entity_events_below_threshold_no_alert() -> None:
    engine = AlertEngine()
    assert engine.evaluate_entity_events([_new_visit_event(1)]) == []


def test_evaluate_entity_events_at_threshold_fires_info_alert() -> None:
    engine = AlertEngine()
    alerts = engine.evaluate_entity_events([_new_visit_event(2)])
    assert len(alerts) == 1
    assert alerts[0].severity == "info"
    assert alerts[0].rule == "repeat_vehicle_entry"
    assert alerts[0].message == "Blue Ford F150 entered Garage (visit 2 today)"
    assert alerts[0].frame_id == 7
    assert alerts[0].timestamp == "10:00:00"
    assert alerts[0].entity_id == 1  # carried through from the triggering Event


def test_evaluate_entity_events_ignores_non_new_visit_and_non_vehicle_events() -> None:
    engine = AlertEngine()
    new_entity = Event(
        timestamp="10:00:00",
        frame_id=1,
        message="New entity observed: Blue Ford F150 at Garage",
        entity_id=1,
        context={"event_type": "new_entity", "label": "vehicle", "entity_id": "1", "visit_count": "1"},
    )
    person_visit = Event(
        timestamp="10:00:00",
        frame_id=1,
        message="irrelevant",
        entity_id=2,
        context={"event_type": "new_visit", "label": "person", "entity_id": "2", "visit_count": "5"},
    )
    assert engine.evaluate_entity_events([new_entity, person_visit]) == []


# -- config: reload, malformed, default path ---------------------------------


def test_reload_config_resets_state_and_applies_new_threshold(tmp_path: Path) -> None:
    rules = yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules), encoding="utf-8")

    engine = AlertEngine(rules_path=rules_path)
    a1 = engine.evaluate(_frame(1, "22:00:00", "ReloadZone"), [_loiter("ReloadZone")])
    assert a1 == []  # default min_consecutive_frames=2, streak only 1 so far

    rules["loitering"]["min_consecutive_frames"] = 1
    rules_path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    engine.reload_config()

    a2 = engine.evaluate(_frame(2, "22:01:00", "ReloadZone"), [_loiter("ReloadZone")])
    assert len(a2) == 1
    # proves state (and not just the threshold) was reset: the streak restarted
    # at this frame rather than continuing the pre-reload streak
    assert a2[0].message == "Person loitering at ReloadZone since 22:01:00"


def test_default_config_path_loads() -> None:
    engine = AlertEngine()
    assert engine.evaluate(_frame(1, "12:00:00"), []) == []


def test_malformed_config_missing_key_raises(tmp_path: Path) -> None:
    rules = yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    del rules["low_battery"]
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    with pytest.raises(AlertConfigError, match="missing required key"):
        AlertEngine(rules_path=rules_path)


def test_malformed_config_invalid_yaml_raises(tmp_path: Path) -> None:
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text("loitering: [unclosed\n  nested: {bad\n", encoding="utf-8")
    with pytest.raises(AlertConfigError, match="invalid YAML"):
        AlertEngine(rules_path=rules_path)


def test_malformed_config_not_a_mapping_raises(tmp_path: Path) -> None:
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(AlertConfigError, match="must be a mapping"):
        AlertEngine(rules_path=rules_path)


def test_malformed_config_missing_repeat_vehicle_entry_raises(tmp_path: Path) -> None:
    rules = yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    del rules["repeat_vehicle_entry"]
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    with pytest.raises(AlertConfigError, match="missing required key"):
        AlertEngine(rules_path=rules_path)


def test_malformed_config_empty_battery_tiers_raises(tmp_path: Path) -> None:
    rules = yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    rules["low_battery"]["tiers"] = []
    rules_path = tmp_path / "alert_rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    with pytest.raises(AlertConfigError, match="non-empty list"):
        AlertEngine(rules_path=rules_path)


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(AlertConfigError, match="cannot read file"):
        AlertEngine(rules_path=tmp_path / "does_not_exist.yaml")
