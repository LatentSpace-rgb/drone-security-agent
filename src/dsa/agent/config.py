"""Config loaders for the agent layer (Part 8): config/agent.yaml (model/
bounding settings) and config/agent_intents.yaml (offline routing
keywords/time phrases). Same read-text/yaml.safe_load/*ConfigError
pattern as every other config loader in this project (see
dsa.memory.context._load_memory_config, dsa.alerts.engine._load_rules_config).

Also re-reads two single values that already live in other parts'
config files, rather than duplicating them here: config/alert_rules.yaml's
night_window (what "night" means, for "last night"/"at night" phrases)
and config/memory.yaml's leaving_activity (what counts as "left", for
`get_entity_history`'s "when did it leave?" answers).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from dsa.alerts.engine import DEFAULT_RULES_PATH
from dsa.analyzer.rule_analyzer import DEFAULT_VOCAB_PATH
from dsa.memory.context import DEFAULT_MEMORY_CONFIG_PATH

DEFAULT_AGENT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "agent.yaml"
DEFAULT_AGENT_INTENTS_PATH = Path(__file__).resolve().parents[3] / "config" / "agent_intents.yaml"


class AgentConfigError(Exception):
    """Raised when an agent config file is missing, malformed, or missing a required key."""


@dataclass
class AgentConfig:
    """Settings for config/agent.yaml."""

    model: str
    temperature: float
    max_tokens: int
    max_tool_results: int
    max_history_turns: int


@dataclass
class IntentsConfig:
    """Settings for config/agent_intents.yaml."""

    intents: dict[str, list[str]]
    pronouns: list[str]
    suspicious_activities: list[str]
    time_phrases: dict[str, dict[str, Any]]


@dataclass
class VocabTerms:
    """The subset of config/vocab.yaml the offline router scans a question
    for -- independent of dsa.analyzer.rule_analyzer's own (private)
    vocab loader, the same way this module already re-reads single values
    from alert_rules.yaml/memory.yaml rather than importing their private
    loaders."""

    person_keywords: list[str]
    vehicle_keywords: list[str]
    makes_models: list[str]  # flattened make + model values
    zone_names: list[str]
    person_activities: dict[str, list[str]]
    vehicle_activities: dict[str, list[str]]


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AgentConfigError(f"{path}: cannot read file ({exc})") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise AgentConfigError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise AgentConfigError(f"{path}: top-level YAML must be a mapping")
    return raw


def load_agent_config(path: Path | None = None) -> AgentConfig:
    """Load config/agent.yaml."""
    path = path or DEFAULT_AGENT_CONFIG_PATH
    raw = _read_yaml_mapping(path)
    try:
        return AgentConfig(
            model=str(raw["model"]),
            temperature=float(raw["temperature"]),
            max_tokens=int(raw["max_tokens"]),
            max_tool_results=int(raw["max_tool_results"]),
            max_history_turns=int(raw["max_history_turns"]),
        )
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise AgentConfigError(f"{path}: invalid value ({exc})") from exc


def load_intents_config(path: Path | None = None) -> IntentsConfig:
    """Load config/agent_intents.yaml."""
    path = path or DEFAULT_AGENT_INTENTS_PATH
    raw = _read_yaml_mapping(path)
    try:
        intents = {str(k): [str(p) for p in v] for k, v in raw["intents"].items()}
        pronouns = [str(p) for p in raw["pronouns"]]
        suspicious_activities = [str(a) for a in raw["suspicious_activities"]]
        time_phrases = {str(k): dict(v) for k, v in raw["time_phrases"].items()}
        return IntentsConfig(
            intents=intents,
            pronouns=pronouns,
            suspicious_activities=suspicious_activities,
            time_phrases=time_phrases,
        )
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise AgentConfigError(f"{path}: invalid value ({exc})") from exc


def load_night_window(path: Path | None = None) -> tuple[str, str]:
    """(start, end) of config/alert_rules.yaml's loitering.night_window --
    the project's one definition of "night," reused here rather than
    duplicated."""
    path = path or DEFAULT_RULES_PATH
    raw = _read_yaml_mapping(path)
    try:
        window = raw["loitering"]["night_window"]
        return str(window["start"]), str(window["end"])
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc


def load_leaving_activity(path: Path | None = None) -> str:
    """config/memory.yaml's leaving_activity value (what counts as "left")."""
    path = path or DEFAULT_MEMORY_CONFIG_PATH
    raw = _read_yaml_mapping(path)
    try:
        return str(raw["leaving_activity"])
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc


def load_alert_categories(path: Path | None = None) -> dict[str, str]:
    """config/alert_rules.yaml's rule_categories mapping (Part 8): each
    rule's `rule` string (as it appears in Alert.rule) -> "security" or
    "system" -- lets the agent separate security alerts from drone-
    health alerts (battery) in a "suspicious activity" answer."""
    path = path or DEFAULT_RULES_PATH
    raw = _read_yaml_mapping(path)
    try:
        return {str(k): str(v) for k, v in raw["rule_categories"].items()}
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc


def load_vocab_terms(path: Path | None = None) -> VocabTerms:
    """The zone/vehicle/person/activity vocabulary the offline router
    scans a question for, from config/vocab.yaml."""
    path = path or DEFAULT_VOCAB_PATH
    raw = _read_yaml_mapping(path)
    try:
        makes_models: list[str] = []
        for pair in raw["makes_models"]:
            makes_models.append(str(pair["make"]))
            makes_models.append(str(pair["model"]))
        return VocabTerms(
            person_keywords=[str(w) for w in raw["person_keywords"]],
            vehicle_keywords=[str(w) for w in raw["vehicle_keywords"]],
            makes_models=makes_models,
            zone_names=[str(z) for z in raw["zone_names"]],
            person_activities={str(k): [str(s) for s in v] for k, v in raw["person_activities"].items()},
            vehicle_activities={str(k): [str(s) for s in v] for k, v in raw["vehicle_activities"].items()},
        )
    except KeyError as exc:
        raise AgentConfigError(f"{path}: missing required key {exc}") from exc
