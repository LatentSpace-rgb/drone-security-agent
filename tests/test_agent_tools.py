"""Tests for src/dsa/agent/tools.py -- each tool directly against a
FrameIndex built by running the real Pipeline on night_patrol.json once.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dsa.agent import tools
from dsa.agent.config import (
    AgentConfigError,
    DEFAULT_AGENT_CONFIG_PATH,
    DEFAULT_AGENT_INTENTS_PATH,
    load_agent_config,
    load_alert_categories,
    load_intents_config,
)
from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"


@pytest.fixture(scope="module")
def index(tmp_path_factory: pytest.TempPathFactory) -> FrameIndex:
    tmp = tmp_path_factory.mktemp("agent_tools_db")
    db_path = tmp / "run.db"
    Pipeline(NIGHT_PATROL, db_path, log_path=tmp / "events.log").run()
    idx = FrameIndex(db_path)
    yield idx
    idx.close()


# -- query_events --------------------------------------------------------


def test_query_events_label_truck_exact_frames(index: FrameIndex) -> None:
    result = tools.query_events(index, label="truck")
    assert [r["frame_id"] for r in result["results"]] == [30, 31, 32, 46]
    assert result["count"] == 4
    assert result["truncated"] is False
    assert all(r["entity_id"] == result["results"][0]["entity_id"] for r in result["results"])


def test_query_events_truncation(index: FrameIndex) -> None:
    result = tools.query_events(index, label="person", max_results=2)
    assert result["count"] > 2
    assert result["truncated"] is True
    assert len(result["results"]) == 2


def test_query_events_unknown_label_returns_empty(index: FrameIndex) -> None:
    result = tools.query_events(index, label="helicopter")
    assert result == {"count": 0, "truncated": False, "results": []}


def test_query_events_day_wrapping_window_excludes_daytime(index: FrameIndex) -> None:
    result = tools.query_events(index, start="22:00:00", end="05:00:00", activity=["loitering", "trespassing", "idling"])
    timestamps = {r["timestamp"] for r in result["results"]}
    assert "12:10:00" not in timestamps
    assert "00:01:00" in timestamps
    assert "03:00:00" in timestamps


def test_query_events_vehicle_rows_resolve_distinct_entities(index: FrameIndex) -> None:
    result = tools.query_events(index, label="vehicle")
    entity_ids = {r["entity_id"] for r in result["results"] if r["entity_id"] is not None}
    assert len(entity_ids) == 2  # F150 and the white van (the unidentified vehicle has no identity)
    assert any(r["entity_id"] is None for r in result["results"])  # the 23:10 unidentified vehicle


def test_query_events_person_rows_have_no_entity_id(index: FrameIndex) -> None:
    result = tools.query_events(index, label="person")
    assert result["results"]
    assert all(r["entity_id"] is None for r in result["results"])


# -- count_by_label / get_alerts -----------------------------------------


def test_count_by_label(index: FrameIndex) -> None:
    result = tools.count_by_label(index)
    assert result["counts"]["vehicle"] >= 4
    assert result["counts"]["person"] >= 1


def test_get_alerts_severity_filter(index: FrameIndex) -> None:
    result = tools.get_alerts(index, severity="critical")
    assert result["count"] == 2
    assert all(a["severity"] == "critical" for a in result["results"])


def test_get_alerts_wrapping_window(index: FrameIndex) -> None:
    result = tools.get_alerts(index, start="22:00:00", end="05:00:00")
    timestamps = {a["timestamp"] for a in result["results"]}
    assert "00:02:00" in timestamps  # loitering alert
    assert "03:00:00" in timestamps  # restricted-zone alert
    assert "18:30:00" not in timestamps  # battery warning is outside this window


# -- get_entity_history ---------------------------------------------------


def test_get_entity_history_by_id_f150_leaving(index: FrameIndex) -> None:
    f150_id = tools.query_events(index, label="truck")["results"][0]["entity_id"]
    result = tools.get_entity_history(index, f150_id)
    assert result["found"] is True
    assert result["description"] == "Blue Ford F150"
    assert result["standalone"] is False
    leaving = next(s for s in result["sightings"] if s["activity"] == "leaving")
    assert leaving == {"frame_id": 32, "timestamp": "12:02:00", "zone": "Garage", "activity": "leaving"}


def test_get_entity_history_by_description(index: FrameIndex) -> None:
    result = tools.get_entity_history(index, "blue ford f150")
    assert result["found"] is True
    assert result["description"] == "Blue Ford F150"


def test_get_entity_history_standalone_has_no_sightings(index: FrameIndex) -> None:
    result = tools.get_entity_history(index, "unidentified vehicle")
    assert result["found"] is True
    assert result["standalone"] is True
    assert result["sightings"] == []
    assert result["last_activity"] == "idling"


def test_get_entity_history_not_found(index: FrameIndex) -> None:
    assert tools.get_entity_history(index, 99999) == {"found": False}
    assert tools.get_entity_history(index, "helicopter") == {"found": False}


# -- summarize_day ---------------------------------------------------------


def test_summarize_day_structure(index: FrameIndex) -> None:
    result = tools.summarize_day(index)
    assert {v["description"] for v in result["vehicles"]} == {"Blue Ford F150", "White van"}
    digest_descriptions = {d["description"] for d in result["episode_digest"]}
    assert "Person" in digest_descriptions
    assert result["zone_counts"]["Main Gate"] >= 1
    assert len(result["alerts"]) == 6
    assert result["detection_counts"]["vehicle"] >= 4


# -- config -----------------------------------------------------------------


def test_default_agent_config_loads() -> None:
    cfg = load_agent_config()
    assert cfg.max_tool_results > 0
    assert cfg.max_history_turns > 0


def test_default_intents_config_loads() -> None:
    cfg = load_intents_config()
    assert "summary" in cfg.intents
    assert "it" in cfg.pronouns


def test_default_alert_categories_load() -> None:
    categories = load_alert_categories()
    assert categories["low_battery"] == "system"
    assert categories["person_loitering_at_night"] == "security"
    assert categories["person_in_restricted_zone"] == "security"
    assert categories["unknown_vehicle_after_hours"] == "security"
    assert categories["repeat_vehicle_entry"] == "security"


def test_malformed_alert_categories_missing_key_raises(tmp_path: Path) -> None:
    from dsa.alerts.engine import DEFAULT_RULES_PATH

    raw = yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    del raw["rule_categories"]
    cfg_path = tmp_path / "alert_rules.yaml"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(AgentConfigError, match="missing required key"):
        load_alert_categories(cfg_path)


def test_malformed_agent_config_missing_key_raises(tmp_path: Path) -> None:
    raw = yaml.safe_load(DEFAULT_AGENT_CONFIG_PATH.read_text(encoding="utf-8"))
    del raw["model"]
    cfg_path = tmp_path / "agent.yaml"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(AgentConfigError, match="missing required key"):
        load_agent_config(cfg_path)


def test_malformed_intents_config_missing_key_raises(tmp_path: Path) -> None:
    raw = yaml.safe_load(DEFAULT_AGENT_INTENTS_PATH.read_text(encoding="utf-8"))
    del raw["pronouns"]
    cfg_path = tmp_path / "agent_intents.yaml"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(AgentConfigError, match="missing required key"):
        load_intents_config(cfg_path)


def test_missing_config_file_raises() -> None:
    with pytest.raises(AgentConfigError, match="cannot read file"):
        load_agent_config(Path("does_not_exist.yaml"))
