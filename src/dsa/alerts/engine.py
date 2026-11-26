"""Alert Engine: evaluates declarative rules from config/alert_rules.yaml
against a Frame and its Detections (or Context Memory events) to produce
Alerts.

`evaluate()` covers the four stateless/short-window rules (night
loitering, restricted-zone trespass, unknown vehicle after hours,
low-battery with hysteresis), holding its own short-window state across
successive calls within one run (an in-progress loitering streak per
zone, battery arm/disarm per tier, per-rule cooldown timestamps) with no
dependency on Context Memory. `evaluate_entity_events()` covers Rule 5
(same vehicle entering N+ times), fed by Context Memory's `new_visit`
events (src/dsa/memory/context.py) instead, since that rule needs
cross-session entity identity this engine otherwise has no notion of. See
docs/ARCHITECTURE.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from dsa.models import Alert, Detection, Event, Frame, Severity, timestamp_to_seconds, validate_timestamp

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[3] / "config" / "alert_rules.yaml"

_SECONDS_PER_DAY = 24 * 60 * 60


class AlertConfigError(Exception):
    """Raised when config/alert_rules.yaml is missing, malformed, or missing a required key."""


def _elapsed_seconds(then_s: int, now_s: int) -> int:
    """Seconds elapsed from `then_s` to `now_s`, treating `now_s < then_s`
    as having wrapped into a new simulated day rather than going negative.
    """
    delta = now_s - then_s
    if delta < 0:
        delta += _SECONDS_PER_DAY
    return delta


@dataclass
class _Window:
    """A (possibly midnight-wrapping) time-of-day window, inclusive both ends."""

    start_s: int
    end_s: int

    def contains(self, timestamp: str) -> bool:
        t = timestamp_to_seconds(timestamp)
        if self.start_s <= self.end_s:
            return self.start_s <= t <= self.end_s
        return t >= self.start_s or t <= self.end_s


@dataclass
class _BatteryTier:
    name: str
    threshold_pct: float
    recover_above_pct: float
    severity: Severity


@dataclass
class _RulesConfig:
    loitering_label: str
    loitering_activity: str
    loitering_min_consecutive: int
    loitering_max_gap_s: int
    loitering_night_window: _Window
    loitering_cooldown_s: int
    loitering_severity: Severity

    restricted_label: str
    restricted_trigger_activity: str
    restricted_cooldown_s: int
    restricted_severity: Severity

    vehicle_label: str
    vehicle_identity_unknown_value: str
    vehicle_after_hours_window: _Window
    vehicle_cooldown_s: int
    vehicle_severity: Severity

    battery_tiers: list[_BatteryTier]

    repeat_vehicle_min_visits: int
    repeat_vehicle_severity: Severity


def _parse_window(raw: dict[str, Any]) -> _Window:
    start = raw["start"]
    end = raw["end"]
    validate_timestamp(start)
    validate_timestamp(end)
    return _Window(start_s=timestamp_to_seconds(start), end_s=timestamp_to_seconds(end))


def _load_rules_config(path: Path) -> _RulesConfig:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AlertConfigError(f"{path}: cannot read file ({exc})") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise AlertConfigError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise AlertConfigError(f"{path}: top-level YAML must be a mapping")

    try:
        loitering = raw["loitering"]
        restricted = raw["restricted_zone"]
        vehicle = raw["unknown_vehicle"]
        battery = raw["low_battery"]
        repeat_vehicle = raw["repeat_vehicle_entry"]

        raw_tiers = battery["tiers"]
        if not isinstance(raw_tiers, list) or not raw_tiers:
            raise AlertConfigError(f"{path}: low_battery.tiers must be a non-empty list")
        battery_tiers = [
            _BatteryTier(
                name=str(tier["name"]),
                threshold_pct=float(tier["threshold_pct"]),
                recover_above_pct=float(tier["recover_above_pct"]),
                severity=tier["severity"],
            )
            for tier in raw_tiers
        ]

        return _RulesConfig(
            loitering_label=loitering["label"],
            loitering_activity=loitering["activity"],
            loitering_min_consecutive=int(loitering["min_consecutive_frames"]),
            loitering_max_gap_s=int(loitering["max_gap_seconds"]),
            loitering_night_window=_parse_window(loitering["night_window"]),
            loitering_cooldown_s=int(loitering["cooldown_seconds"]),
            loitering_severity=loitering["severity"],
            restricted_label=restricted["label"],
            restricted_trigger_activity=restricted["trigger_activity"],
            restricted_cooldown_s=int(restricted["cooldown_seconds"]),
            restricted_severity=restricted["severity"],
            vehicle_label=vehicle["label"],
            vehicle_identity_unknown_value=vehicle["identity_unknown_value"],
            vehicle_after_hours_window=_parse_window(vehicle["after_hours_window"]),
            vehicle_cooldown_s=int(vehicle["cooldown_seconds"]),
            vehicle_severity=vehicle["severity"],
            battery_tiers=battery_tiers,
            repeat_vehicle_min_visits=int(repeat_vehicle["min_visits"]),
            repeat_vehicle_severity=repeat_vehicle["severity"],
        )
    except KeyError as exc:
        raise AlertConfigError(f"{path}: missing required key {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise AlertConfigError(f"{path}: invalid value ({exc})") from exc


@dataclass
class _LoiteringState:
    """Short-window, in-memory tracking for one zone's loitering streak."""

    streak: int = 0
    start_ts: str | None = None
    last_ts: str | None = None
    alerted: bool = False


class AlertEngine:
    """Stateful, declarative rule engine: (Frame, Detections) -> Alerts.

    Rules/thresholds/windows are loaded from config/alert_rules.yaml --
    nothing is hardcoded. The engine tracks short-window state only
    (per-zone loitering streaks, per-tier battery hysteresis, per-rule
    cooldown timestamps); it has no persisted entity memory.
    """

    def __init__(self, rules_path: Path | None = None) -> None:
        self._rules_path = rules_path or DEFAULT_RULES_PATH
        self._cfg = _load_rules_config(self._rules_path)
        self._reset_state()

    def _reset_state(self) -> None:
        self._loitering: dict[str, _LoiteringState] = {}
        self._battery_armed: dict[str, bool] = {tier.name: True for tier in self._cfg.battery_tiers}
        self._last_alert_ts: dict[tuple[str, str], int] = {}

    def reload_config(self, rules_path: Path | None = None) -> None:
        """Reload rule config from disk (optionally from a new path).

        Resets all short-window state, since it was accumulated under the
        configuration that just changed (e.g. a different
        min_consecutive_frames makes an in-progress streak count moot).
        """
        if rules_path is not None:
            self._rules_path = rules_path
        self._cfg = _load_rules_config(self._rules_path)
        self._reset_state()

    def evaluate(self, frame: Frame, detections: list[Detection]) -> list[Alert]:
        """Evaluate all rules for one frame, returning whichever Alerts fired."""
        alerts: list[Alert] = []
        alerts.extend(self._eval_loitering(frame, detections))
        alerts.extend(self._eval_restricted_zone(frame, detections))
        alerts.extend(self._eval_unknown_vehicle(frame, detections))
        alerts.extend(self._eval_low_battery(frame))
        return alerts

    # -- cooldown bookkeeping, shared by the three detection-based rules --

    def _cooldown_ok(self, rule: str, key: str, now_s: int, cooldown_s: int) -> bool:
        last = self._last_alert_ts.get((rule, key))
        if last is None:
            return True
        return _elapsed_seconds(last, now_s) >= cooldown_s

    def _mark_alert(self, rule: str, key: str, now_s: int) -> None:
        self._last_alert_ts[(rule, key)] = now_s

    # -- rule 1: person loitering at night --------------------------------

    def _eval_loitering(self, frame: Frame, detections: list[Detection]) -> list[Alert]:
        cfg = self._cfg
        now_s = timestamp_to_seconds(frame.timestamp)
        observed_zone = frame.telemetry.location
        in_window = cfg.loitering_night_window.contains(frame.timestamp)

        loitering_zones: set[str] = {
            d.zone
            for d in detections
            if d.label == cfg.loitering_label
            and d.attributes.get("activity") == cfg.loitering_activity
            and d.zone
        }

        # a streak goes stale (resets) if too much simulated time passed
        # since that zone's last loitering observation
        for state in self._loitering.values():
            if state.streak > 0 and state.last_ts is not None:
                gap = _elapsed_seconds(timestamp_to_seconds(state.last_ts), now_s)
                if gap > cfg.loitering_max_gap_s:
                    state.streak = 0
                    state.start_ts = None
                    state.last_ts = None
                    state.alerted = False

        # a streak resets if the drone is looking right at that zone this
        # frame and sees no loitering there -- NOT merely because the
        # drone is elsewhere (the person may still be there, unobserved)
        observed_state = self._loitering.get(observed_zone)
        if observed_state is not None and observed_state.streak > 0 and observed_zone not in loitering_zones:
            observed_state.streak = 0
            observed_state.start_ts = None
            observed_state.last_ts = None
            observed_state.alerted = False

        alerts: list[Alert] = []
        for zone in loitering_zones:
            state = self._loitering.setdefault(zone, _LoiteringState())
            if state.streak == 0:
                state.start_ts = frame.timestamp
            state.streak += 1
            state.last_ts = frame.timestamp
            if (
                in_window
                and state.streak >= cfg.loitering_min_consecutive
                and not state.alerted
                and self._cooldown_ok("loitering", zone, now_s, cfg.loitering_cooldown_s)
            ):
                alerts.append(
                    Alert(
                        timestamp=frame.timestamp,
                        severity=cfg.loitering_severity,
                        rule="person_loitering_at_night",
                        message=f"Person loitering at {zone} since {state.start_ts}",
                        frame_id=frame.frame_id,
                    )
                )
                state.alerted = True
                self._mark_alert("loitering", zone, now_s)
        return alerts

    # -- rule 2: person in a restricted zone ------------------------------

    def _eval_restricted_zone(self, frame: Frame, detections: list[Detection]) -> list[Alert]:
        cfg = self._cfg
        now_s = timestamp_to_seconds(frame.timestamp)
        alerts: list[Alert] = []
        for d in detections:
            if (
                d.label == cfg.restricted_label
                and d.attributes.get("activity") == cfg.restricted_trigger_activity
                and d.zone
                and self._cooldown_ok("restricted_zone", d.zone, now_s, cfg.restricted_cooldown_s)
            ):
                alerts.append(
                    Alert(
                        timestamp=frame.timestamp,
                        severity=cfg.restricted_severity,
                        rule="person_in_restricted_zone",
                        message=f"Person in restricted zone: {d.zone}",
                        frame_id=frame.frame_id,
                    )
                )
                self._mark_alert("restricted_zone", d.zone, now_s)
        return alerts

    # -- rule 3: unknown vehicle after hours -------------------------------

    def _eval_unknown_vehicle(self, frame: Frame, detections: list[Detection]) -> list[Alert]:
        cfg = self._cfg
        if not cfg.vehicle_after_hours_window.contains(frame.timestamp):
            return []
        now_s = timestamp_to_seconds(frame.timestamp)
        alerts: list[Alert] = []
        for d in detections:
            if (
                d.label == cfg.vehicle_label
                and d.attributes.get("identity") == cfg.vehicle_identity_unknown_value
                and d.zone
                and self._cooldown_ok("unknown_vehicle", d.zone, now_s, cfg.vehicle_cooldown_s)
            ):
                alerts.append(
                    Alert(
                        timestamp=frame.timestamp,
                        severity=cfg.vehicle_severity,
                        rule="unknown_vehicle_after_hours",
                        message=f"Unidentified vehicle detected at {d.zone} after hours",
                        frame_id=frame.frame_id,
                    )
                )
                self._mark_alert("unknown_vehicle", d.zone, now_s)
        return alerts

    # -- rule 4: low battery, per-tier hysteresis --------------------------

    def _eval_low_battery(self, frame: Frame) -> list[Alert]:
        cfg = self._cfg
        battery = frame.telemetry.battery
        zone = frame.telemetry.location
        alerts: list[Alert] = []
        for tier in cfg.battery_tiers:
            armed = self._battery_armed.get(tier.name, True)
            if battery < tier.threshold_pct:
                if armed:
                    self._battery_armed[tier.name] = False
                    alerts.append(
                        Alert(
                            timestamp=frame.timestamp,
                            severity=tier.severity,
                            rule="low_battery",
                            message=f"Drone battery {tier.name}: {battery:.1f}% at {zone}",
                            frame_id=frame.frame_id,
                        )
                    )
            elif battery > tier.recover_above_pct:
                self._battery_armed[tier.name] = True
        return alerts

    # -- rule 5: same vehicle entering N+ times (Part 6) -------------------

    def evaluate_entity_events(self, events: list[Event]) -> list[Alert]:
        """Evaluate Rule 5 against Context Memory's `new_visit` events
        (src/dsa/memory/context.py), fed separately from `evaluate()`
        since this rule needs cross-session entity identity, not raw
        (frame, detections). No cooldown is needed here: each `new_visit`
        event already represents one distinct, real recurrence rather than
        a repeated signal for the same ongoing condition.
        """
        cfg = self._cfg
        alerts: list[Alert] = []
        for event in events:
            context = event.context or {}
            if context.get("event_type") != "new_visit" or context.get("label") != "vehicle":
                continue
            visit_count = int(context.get("visit_count", "0"))
            if visit_count >= cfg.repeat_vehicle_min_visits:
                alerts.append(
                    Alert(
                        timestamp=event.timestamp,
                        severity=cfg.repeat_vehicle_severity,
                        rule="repeat_vehicle_entry",
                        message=event.message,
                        frame_id=event.frame_id,
                        entity_id=event.entity_id,
                    )
                )
        return alerts
