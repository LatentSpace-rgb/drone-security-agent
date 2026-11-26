"""Context Memory: links Detections across frames into tracked entities.

Two kinds of entity, deliberately tracked differently (see
docs/ARCHITECTURE.md for the full justification):

- **Identifiable vehicles** (label "vehicle" with at least one of
  color/make/model stated) get a persistent identity key, so the same
  vehicle is recognized across arbitrarily long gaps -- a gap just starts
  a new *visit* on the same entity (unless the entity's last known
  activity wasn't "leaving", in which case it's presumed still present and
  a later sighting extends the current visit regardless of the gap).
- **Persons, and vehicles with no identifying attribute at all**, get no
  persistent identity -- there's no signal to tell two such sightings
  apart, so merging them would risk a false "recurring visitor" claim.
  They are tracked as short-lived, zone-scoped "episodes": one entity per
  continuous presence, never reopened once a gap closes it.

Bounded memory: a rolling window of recent Events/Alerts (size capped by
config, never growing with frame count) plus an eviction policy on
standalone entities (inactive-time + hard cap), so a long run cannot grow
this store without bound.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from dsa.index.frame_index import FrameIndex
from dsa.models import Alert, Detection, Event, Frame, timestamp_to_seconds

DEFAULT_MEMORY_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "memory.yaml"

_SECONDS_PER_DAY = 24 * 60 * 60
_SECONDS_PER_HOUR = 3600
_SECONDS_PER_MINUTE = 60


class MemoryConfigError(Exception):
    """Raised when config/memory.yaml is missing, malformed, or missing a required key."""


def _elapsed_seconds(then_s: int, now_s: int) -> int:
    """Day-wrap-safe elapsed time; mirrors dsa.alerts.engine._elapsed_seconds."""
    delta = now_s - then_s
    if delta < 0:
        delta += _SECONDS_PER_DAY
    return delta


@dataclass
class _MemoryConfig:
    visit_gap_s: int
    leaving_activity: str
    recent_events_window: int
    recent_alerts_window: int
    max_inactive_s: int
    max_standalone_entities: int


def _load_memory_config(path: Path) -> _MemoryConfig:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise MemoryConfigError(f"{path}: cannot read file ({exc})") from exc
    try:
        raw: Any = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise MemoryConfigError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise MemoryConfigError(f"{path}: top-level YAML must be a mapping")

    try:
        eviction = raw["eviction"]
        return _MemoryConfig(
            visit_gap_s=int(float(raw["visit_gap_minutes"]) * _SECONDS_PER_MINUTE),
            leaving_activity=raw["leaving_activity"],
            recent_events_window=int(raw["recent_events_window"]),
            recent_alerts_window=int(raw["recent_alerts_window"]),
            max_inactive_s=int(float(eviction["max_inactive_hours"]) * _SECONDS_PER_HOUR),
            max_standalone_entities=int(eviction["max_standalone_entities"]),
        )
    except KeyError as exc:
        raise MemoryConfigError(f"{path}: missing required key {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise MemoryConfigError(f"{path}: invalid value ({exc})") from exc


@dataclass
class Visit:
    """One continuous visit span for a tracked entity."""

    start_ts: str
    end_ts: str


@dataclass
class TrackedEntity:
    """A tracked vehicle identity, or a short-lived person/unidentified-vehicle episode."""

    entity_id: int
    label: str
    color: str | None = None
    make: str | None = None
    model: str | None = None
    first_seen: str = ""
    last_seen: str = ""
    last_activity: str | None = None
    zones_visited: set[str] = field(default_factory=set)
    visits: list[Visit] = field(default_factory=list)
    visits_today_count: int = 0
    standalone: bool = False  # True for person episodes / unidentifiable vehicles

    @property
    def visit_count(self) -> int:
        """Lifetime visit count (not reset by a simulated day wrap)."""
        return len(self.visits)

    def description(self) -> str:
        """Human-readable label, e.g. "Blue Ford F150" or "Person"."""
        parts = [p for p in (self.color.capitalize() if self.color else None, self.make, self.model) if p]
        return " ".join(parts) if parts else self.label.capitalize()


def _make_event(frame: Frame, entity: TrackedEntity, event_type: str, visit_count: int) -> Event:
    if event_type == "new_visit" and entity.label == "vehicle":
        message = f"{entity.description()} entered {frame.telemetry.location} (visit {visit_count} today)"
    elif event_type == "new_entity":
        message = f"New entity observed: {entity.description()} at {frame.telemetry.location}"
    else:
        message = f"{entity.description()} observed at {frame.telemetry.location}"
    return Event(
        timestamp=frame.timestamp,
        frame_id=frame.frame_id,
        message=message,
        entity_id=entity.entity_id,
        context={
            "event_type": event_type,
            "label": entity.label,
            "entity_id": str(entity.entity_id),
            "visit_count": str(visit_count),
        },
    )


class EntityTracker:
    """Links Detections across frames into entities; bounded in-RAM state
    with periodic SQLite snapshot/restore (see docs/ARCHITECTURE.md).
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = config_path or DEFAULT_MEMORY_CONFIG_PATH
        self._cfg = _load_memory_config(self._config_path)
        self._entities: dict[int, TrackedEntity] = {}
        self._vehicle_index: dict[tuple[str, str | None, str | None, str | None], int] = {}
        self._open_standalone: dict[tuple[str, str], int] = {}
        self._next_entity_id = 1
        self._recent_events: deque[Event] = deque(maxlen=self._cfg.recent_events_window)
        self._recent_alerts: deque[Alert] = deque(maxlen=self._cfg.recent_alerts_window)
        self._last_frame_ts_s: int | None = None

    # -- update -------------------------------------------------------------

    def update(self, frame: Frame, detections: list[Detection]) -> list[Event]:
        """Fold one frame's detections into entity/visit state, returning
        whatever memory Events were generated (new_entity, new_visit)."""
        now_s = timestamp_to_seconds(frame.timestamp)
        if self._last_frame_ts_s is not None and now_s < self._last_frame_ts_s:
            self._on_new_day()
        self._last_frame_ts_s = now_s

        events: list[Event] = []
        for detection in detections:
            events.extend(self._update_one(frame, detection, now_s))
        for event in events:
            self._recent_events.append(event)
        self._evict_standalone(now_s)
        return events

    def record_alerts(self, alerts: list[Alert]) -> None:
        """Feed recently-raised Alerts into the bounded recent-alerts
        window used by `summary_text()` (Part 8's agent reads this)."""
        for alert in alerts:
            self._recent_alerts.append(alert)

    def _on_new_day(self) -> None:
        """Simulated time went backwards -> a new day started. visit_count
        (lifetime) is untouched; only the per-day `visits_today` counter
        resets, per the documented limitation in docs/ARCHITECTURE.md.
        """
        for entity in self._entities.values():
            entity.visits_today_count = 0

    def _update_one(self, frame: Frame, detection: Detection, now_s: int) -> list[Event]:
        if detection.zone is None:
            return []
        identifiable = detection.label == "vehicle" and (
            detection.attributes.get("color") or detection.attributes.get("make") or detection.attributes.get("model")
        )
        if identifiable:
            return self._update_persistent(frame, detection, now_s)
        return self._update_standalone(frame, detection, now_s)

    # -- identifiable vehicles: persistent identity, stateful visits ------

    def _update_persistent(self, frame: Frame, detection: Detection, now_s: int) -> list[Event]:
        cfg = self._cfg
        key = (detection.label, detection.attributes.get("color"), detection.attributes.get("make"), detection.attributes.get("model"))
        activity = detection.attributes.get("activity")
        entity_id = self._vehicle_index.get(key)
        events: list[Event] = []

        if entity_id is None:
            entity = self._new_entity(detection, frame.timestamp, standalone=False)
            self._vehicle_index[key] = entity.entity_id
            self._start_visit(entity, frame, detection.zone)
            events.append(_make_event(frame, entity, "new_entity", entity.visits_today_count))
            events.append(_make_event(frame, entity, "new_visit", entity.visits_today_count))
        else:
            entity = self._entities[entity_id]
            # still "inside" if its last known activity wasn't "leaving" --
            # then a later sighting extends the current visit regardless of
            # the gap (e.g. parked, re-observed 30 minutes later: one visit)
            still_present = entity.last_activity is not None and entity.last_activity != cfg.leaving_activity
            if not still_present:
                gap = _elapsed_seconds(timestamp_to_seconds(entity.last_seen), now_s)
                still_present = gap <= cfg.visit_gap_s
            entity.zones_visited.add(detection.zone)
            if still_present:
                entity.visits[-1].end_ts = frame.timestamp
                entity.last_seen = frame.timestamp
            else:
                self._start_visit(entity, frame, detection.zone)
                events.append(_make_event(frame, entity, "new_visit", entity.visits_today_count))

        entity.last_activity = activity
        return events

    def _start_visit(self, entity: TrackedEntity, frame: Frame, zone: str) -> None:
        entity.visits.append(Visit(start_ts=frame.timestamp, end_ts=frame.timestamp))
        entity.visits_today_count += 1
        entity.zones_visited.add(zone)
        entity.last_seen = frame.timestamp

    # -- persons / unidentifiable vehicles: zone-scoped episodes ----------

    def _update_standalone(self, frame: Frame, detection: Detection, now_s: int) -> list[Event]:
        assert detection.zone is not None
        key = (detection.label, detection.zone)
        entity_id = self._open_standalone.get(key)
        if entity_id is not None:
            entity = self._entities[entity_id]
            gap = _elapsed_seconds(timestamp_to_seconds(entity.last_seen), now_s)
            if gap <= self._cfg.visit_gap_s:
                entity.last_seen = frame.timestamp
                entity.visits[-1].end_ts = frame.timestamp
                entity.last_activity = detection.attributes.get("activity")
                return []
            # gap exceeded -> this episode is permanently closed; a new
            # sighting of this (label, zone) never reopens it
            del self._open_standalone[key]

        entity = self._new_entity(detection, frame.timestamp, standalone=True)
        entity.visits.append(Visit(start_ts=frame.timestamp, end_ts=frame.timestamp))
        entity.visits_today_count = 1
        entity.zones_visited.add(detection.zone)
        entity.last_activity = detection.attributes.get("activity")
        self._open_standalone[key] = entity.entity_id
        return [_make_event(frame, entity, "new_entity", 1)]

    def _new_entity(self, detection: Detection, ts: str, standalone: bool) -> TrackedEntity:
        entity = TrackedEntity(
            entity_id=self._next_entity_id,
            label=detection.label,
            color=detection.attributes.get("color"),
            make=detection.attributes.get("make"),
            model=detection.attributes.get("model"),
            first_seen=ts,
            last_seen=ts,
            standalone=standalone,
        )
        self._entities[entity.entity_id] = entity
        self._next_entity_id += 1
        return entity

    # -- bounded memory: eviction of standalone entities -------------------

    def _evict_standalone(self, now_s: int) -> None:
        cfg = self._cfg
        stale_ids = [
            eid
            for eid, entity in self._entities.items()
            if entity.standalone and _elapsed_seconds(timestamp_to_seconds(entity.last_seen), now_s) > cfg.max_inactive_s
        ]
        for eid in stale_ids:
            self._remove_standalone(eid)

        standalone_ids = [eid for eid, entity in self._entities.items() if entity.standalone]
        if len(standalone_ids) > cfg.max_standalone_entities:
            standalone_ids.sort(key=lambda eid: timestamp_to_seconds(self._entities[eid].last_seen))
            excess = len(standalone_ids) - cfg.max_standalone_entities
            for eid in standalone_ids[:excess]:
                self._remove_standalone(eid)

    def _remove_standalone(self, entity_id: int) -> None:
        if self._entities.pop(entity_id, None) is None:
            return
        for key, eid in list(self._open_standalone.items()):
            if eid == entity_id:
                del self._open_standalone[key]

    # -- read API -------------------------------------------------------------

    def get_entity(self, entity_id: int) -> TrackedEntity | None:
        return self._entities.get(entity_id)

    def all_entities(self) -> list[TrackedEntity]:
        """All entities currently held in memory, ordered by entity_id."""
        return [self._entities[eid] for eid in sorted(self._entities)]

    def visits_today(self, entity_id: int) -> int:
        """Visits so far in the current simulated day (resets on day wrap;
        0 for an unknown/evicted entity_id)."""
        entity = self._entities.get(entity_id)
        return entity.visits_today_count if entity is not None else 0

    def entity_count(self) -> int:
        """Total entities currently held in memory (proves boundedness)."""
        return len(self._entities)

    def recent_events(self) -> list[Event]:
        return list(self._recent_events)

    def summary_text(self) -> str:
        """Compact running summary: tracked vehicles, recent person/
        unidentified-vehicle episodes, and recent alerts. Intended for the
        Part 8 agent to read directly rather than re-scanning raw events.
        """
        lines = ["Context Memory summary:"]

        vehicles = [e for e in self._entities.values() if not e.standalone]
        if vehicles:
            lines.append("Tracked vehicles:")
            for entity in sorted(vehicles, key=lambda e: e.entity_id):
                zones = ", ".join(sorted(entity.zones_visited)) or "-"
                lines.append(
                    f"  - {entity.description()} (id {entity.entity_id}): "
                    f"{entity.visit_count} visit(s), zones=[{zones}], "
                    f"first_seen={entity.first_seen}, last_seen={entity.last_seen}"
                )
        else:
            lines.append("Tracked vehicles: none")

        episodes = sorted((e for e in self._entities.values() if e.standalone), key=lambda e: e.last_seen)[-10:]
        if episodes:
            lines.append(f"Recent person/unidentified-vehicle episodes ({len(episodes)} shown):")
            for entity in episodes:
                zones = ", ".join(sorted(entity.zones_visited)) or "-"
                lines.append(f"  - {entity.label} in {zones} from {entity.first_seen} to {entity.last_seen}")
        else:
            lines.append("Recent person/unidentified-vehicle episodes: none")

        if self._recent_alerts:
            lines.append("Recent alerts:")
            for alert in list(self._recent_alerts)[-10:]:
                lines.append(f"  - [{alert.severity.upper()}] {alert.message} ({alert.timestamp})")
        else:
            lines.append("Recent alerts: none")

        return "\n".join(lines)

    # -- persistence: periodic snapshot to FrameIndex ----------------------

    def snapshot_to(self, index: FrameIndex) -> None:
        """Write the full current state to `index`'s entities/entity_visits
        tables, plus the bounded recent-alerts buffer to `recent_alerts`
        (full-replace, not incremental, for all three)."""
        entity_rows: list[dict[str, object]] = []
        visit_rows: list[dict[str, object]] = []
        next_visit_id = 1
        for entity in self._entities.values():
            entity_rows.append(
                {
                    "id": entity.entity_id,
                    "label": entity.label,
                    "color": entity.color,
                    "make": entity.make,
                    "model": entity.model,
                    "first_seen": entity.first_seen,
                    "last_seen": entity.last_seen,
                    "occurrence_count": entity.visit_count,
                    "zones_visited": ",".join(sorted(entity.zones_visited)),
                    "last_activity": entity.last_activity,
                }
            )
            for visit in entity.visits:
                visit_rows.append(
                    {
                        "id": next_visit_id,
                        "entity_id": entity.entity_id,
                        "start_ts": visit.start_ts,
                        "end_ts": visit.end_ts,
                    }
                )
                next_visit_id += 1
        index.save_entities_snapshot(entity_rows, visit_rows)

        alert_rows = [
            {
                "id": i,
                "timestamp": alert.timestamp,
                "severity": alert.severity,
                "rule": alert.rule,
                "message": alert.message,
                "frame_id": alert.frame_id,
                "entity_id": alert.entity_id,
            }
            for i, alert in enumerate(self._recent_alerts, start=1)
        ]
        index.save_alerts_snapshot(alert_rows)

    @classmethod
    def restore_from(cls, index: FrameIndex, config_path: Path | None = None) -> EntityTracker:
        """Rebuild a tracker from `index`'s entities/entity_visits/
        recent_alerts snapshot.

        Vehicle identities are fully resumable (their visit-continuation
        state -- last_seen/last_activity -- is restored exactly). Standalone
        (person/unidentified-vehicle) episodes are restored as closed,
        read-only history: their data (zones, first/last seen) is exact,
        but a later sighting of the same (label, zone) always starts a
        brand-new episode rather than resuming the restored one, since the
        snapshot has no "was this still open" flag. The recent-alerts
        buffer round-trips exactly (including `entity_id`), in original
        order. See docs/ARCHITECTURE.md.
        """
        tracker = cls(config_path)
        entity_rows, visit_rows = index.load_entities_snapshot()

        visits_by_entity: dict[int, list[Visit]] = {}
        for row in visit_rows:
            entity_id = int(row["entity_id"])
            visits_by_entity.setdefault(entity_id, []).append(
                Visit(start_ts=str(row["start_ts"]), end_ts=str(row["end_ts"]) if row["end_ts"] is not None else str(row["start_ts"]))
            )

        max_id = 0
        for row in entity_rows:
            entity_id = int(row["id"])
            max_id = max(max_id, entity_id)
            zones_raw = row.get("zones_visited")
            zones = set(str(zones_raw).split(",")) if zones_raw else set()
            visits = visits_by_entity.get(entity_id, [])
            color, make, model = row.get("color"), row.get("make"), row.get("model")
            entity = TrackedEntity(
                entity_id=entity_id,
                label=str(row["label"]),
                color=color,
                make=make,
                model=model,
                first_seen=str(row["first_seen"]),
                last_seen=str(row["last_seen"]),
                last_activity=row.get("last_activity"),
                zones_visited=zones,
                visits=visits,
                visits_today_count=len(visits),
                standalone=not (color or make or model),
            )
            tracker._entities[entity_id] = entity
            if not entity.standalone:
                key = (entity.label, entity.color, entity.make, entity.model)
                tracker._vehicle_index[key] = entity_id

        tracker._next_entity_id = max_id + 1

        for row in index.load_alerts_snapshot():
            tracker._recent_alerts.append(
                Alert(
                    timestamp=str(row["timestamp"]),
                    severity=row["severity"],
                    rule=str(row["rule"]),
                    message=str(row["message"]),
                    frame_id=int(row["frame_id"]),
                    entity_id=row.get("entity_id"),
                )
            )

        return tracker
