"""Pipeline: formalizes the Simulator -> Analyzer -> EntityTracker ->
AlertEngine -> FrameIndex wiring that scripts/demo_*.py previously did by
hand, as a single streaming, persisting object (Part 7).

Processes one frame at a time (generator-based -- `Simulator.frames()` is
never materialized into a list), batches frames/events/alerts into the
database in configurable chunks for throughput, snapshots Context Memory
periodically, and writes a human-readable event log alongside. See
docs/ARCHITECTURE.md's Pipeline section for the full design rationale
(which Events become "spotted" log lines, the atomic-chunk-flush/resume
design, etc).
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from dsa.alerts.engine import AlertEngine
from dsa.analyzer.base import Analyzer
from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer
from dsa.index.frame_index import FrameIndex
from dsa.memory.context import EntityTracker
from dsa.models import Alert, Detection, Event, Frame
from dsa.simulator import Simulator


class FrameSource(Protocol):
    """Anything Pipeline can stream frames from -- `Simulator` (scenario
    JSON) and `dsa.video_source.VideoFrameSource` (Part 9, real video)
    both satisfy this with no adapter needed, which is exactly the point:
    everything downstream of "a Frame came out of an iterator" (Analyzer,
    Context Memory, AlertEngine, FrameIndex, the agent) is unchanged
    regardless of which frame source fed it.
    """

    def frames(self) -> Iterator[Frame]: ...


class PipelineError(Exception):
    """Raised on invalid Pipeline usage (e.g. resuming a database that doesn't exist)."""


@dataclass
class PipelineTickResult:
    """Everything produced for one simulated frame."""

    frame: Frame
    detections: list[Detection]
    events: list[Event]
    alerts: list[Alert]


@dataclass
class PipelineStats:
    """Summary counters for a completed (or so-far) run."""

    frames_processed: int = 0
    events_recorded: int = 0
    alerts_raised: int = 0
    alerts_by_severity: dict[str, int] = field(default_factory=dict)


def _format_spotted_lines(frame: Frame, events: list[Event], tracker: EntityTracker) -> list[str]:
    """One human-readable line per meaningful Context Memory Event -- never
    once per frame, since a continuing visit/episode emits no Event at all
    (see EntityTracker.update). A brand-new vehicle identity's first-ever
    visit emits both "new_entity" and "new_visit" for the same entity in
    the same tick; only one line is written for it, via the surviving
    "new_visit" event -- the paired "new_entity" event is skipped here,
    not double-logged (both still persist to the durable `events` table
    regardless -- see docs/ARCHITECTURE.md's Pipeline section for exactly
    how many of each that produces for night_patrol.json).

    Wording is consistent per label, not per event type: every vehicle
    line (first visit, a later return visit, or a standalone/unidentified
    vehicle episode alike) reads "<description> spotted at <zone>
    (<activity>), <time>." -- vehicles have no finer-grained verb, just
    "spotted" plus whatever activity was observed. Every person line uses
    the observed activity itself as the verb (e.g. "Person loitering at
    Main Gate, 00:01:00."), since a person has no identity-reveal moment
    to call out separately from what they're doing.
    """
    lines: list[str] = []
    for event in events:
        ctx = event.context or {}
        event_type = ctx.get("event_type", "")
        if event_type == "new_entity":
            continue
        entity = tracker.get_entity(event.entity_id) if event.entity_id is not None else None
        if entity is None:
            continue
        activity = ctx.get("activity") or ""
        zone = frame.telemetry.location
        description = entity.description()
        if entity.label == "vehicle":
            suffix = f" ({activity})" if activity else ""
            lines.append(f"{description} spotted at {zone}{suffix}, {frame.timestamp}.")
        else:
            verb = activity or "spotted"
            lines.append(f"{description} {verb} at {zone}, {frame.timestamp}.")
    return lines


def _format_alert_line(alert: Alert) -> str:
    return f"ALERT [{alert.severity.upper()}] {alert.message} (raised {alert.timestamp})"


class Pipeline:
    """Streams one scenario through the full pipeline exactly once,
    persisting everything to `db_path` and appending human-readable lines
    to `log_path`. Construct one Pipeline per run; call `.frames()` (or
    `.run()`) exactly once -- it owns one FrameIndex connection and one log
    file handle for the whole run, both released when the generator is
    fully drained (or explicitly `.close()`d if abandoned partway, e.g. in
    a streaming test).
    """

    def __init__(
        self,
        scenario_path: str | Path | None = None,
        db_path: str | Path = ":memory:",
        analyzer: Analyzer | None = None,
        speed: float = 0.0,
        sleep: Callable[[float], None] | None = None,
        batch_size: int = 50,
        snapshot_every: int = 100,
        log_path: str | Path | None = None,
        alert_rules_path: Path | None = None,
        memory_config_path: Path | None = None,
        resume: bool = False,
        resume_after_frame_id: int | None = None,
        frame_source: FrameSource | None = None,
    ) -> None:
        if frame_source is None and scenario_path is None:
            raise PipelineError("Pipeline needs either scenario_path or frame_source")
        if frame_source is not None and scenario_path is not None:
            raise PipelineError("Pipeline needs either scenario_path or frame_source, not both")
        if resume and str(db_path) != ":memory:" and not Path(db_path).exists():
            raise PipelineError(f"cannot resume: database does not exist: {db_path}")

        self._batch_size = batch_size
        self._snapshot_every = snapshot_every
        self._analyzer = analyzer or RuleBasedAnalyzer()
        self._frame_source: FrameSource = (
            frame_source if frame_source is not None else Simulator(Path(scenario_path), speed=speed, sleep=sleep)
        )
        self._index = FrameIndex(db_path)
        self._engine = AlertEngine(alert_rules_path)

        if resume:
            self._tracker = EntityTracker.restore_from(self._index, memory_config_path)
            self._resume_after = (
                resume_after_frame_id if resume_after_frame_id is not None else self._index.max_frame_id()
            )
        else:
            self._tracker = EntityTracker(memory_config_path)
            self._resume_after = None

        resolved_log_path = Path(log_path) if log_path is not None else Path("logs") / "events.log"
        resolved_log_path.parent.mkdir(parents=True, exist_ok=True)
        # A fresh run truncates/recreates the log (so re-running the same
        # scenario doesn't keep appending prior runs' lines forever);
        # resuming appends, since it's continuing the same run's log.
        self._log_file = resolved_log_path.open("a" if resume else "w", encoding="utf-8")
        self._closed = False

    @property
    def index(self) -> FrameIndex:
        return self._index

    @property
    def tracker(self) -> EntityTracker:
        return self._tracker

    def close(self) -> None:
        """Release the log file and database connection. Safe to call more
        than once; called automatically once `.frames()` is fully drained.
        """
        if self._closed:
            return
        self._log_file.close()
        self._index.close()
        self._closed = True

    def _write_log_line(self, line: str) -> None:
        self._log_file.write(line + "\n")
        self._log_file.flush()

    def _flush(
        self,
        frame_buf: list[tuple[Frame, list[Detection]]],
        event_buf: list[Event],
        alert_buf: list[Alert],
    ) -> None:
        if not frame_buf and not event_buf and not alert_buf:
            return
        with self._index.transaction() as batch:
            if frame_buf:
                batch.add_frames(frame_buf)
            if event_buf:
                batch.add_events(event_buf)
            if alert_buf:
                batch.add_alerts(alert_buf)

    def frames(self) -> Iterator[PipelineTickResult]:
        """Process one frame at a time, yielding a PipelineTickResult per
        frame as it's produced. Flushes frames/events/alerts to FrameIndex
        atomically (see `FrameIndex.transaction()`) every `batch_size`
        frames, snapshots Context Memory every `snapshot_every` frames,
        and does a final flush + snapshot once the simulator is exhausted.
        """
        frame_buf: list[tuple[Frame, list[Detection]]] = []
        event_buf: list[Event] = []
        alert_buf: list[Alert] = []
        since_snapshot = 0

        try:
            for frame in self._frame_source.frames():
                if self._resume_after is not None and frame.frame_id <= self._resume_after:
                    continue

                detections = self._analyzer.analyze(frame)
                events = self._tracker.update(frame, detections)
                alerts = self._engine.evaluate(frame, detections) + self._engine.evaluate_entity_events(events)
                self._tracker.record_alerts(alerts)

                for line in _format_spotted_lines(frame, events, self._tracker):
                    self._write_log_line(line)
                for alert in alerts:
                    self._write_log_line(_format_alert_line(alert))

                frame_buf.append((frame, detections))
                event_buf.extend(events)
                alert_buf.extend(alerts)
                since_snapshot += 1

                if len(frame_buf) >= self._batch_size:
                    self._flush(frame_buf, event_buf, alert_buf)
                    frame_buf, event_buf, alert_buf = [], [], []

                if since_snapshot >= self._snapshot_every:
                    self._tracker.snapshot_to(self._index)
                    since_snapshot = 0

                yield PipelineTickResult(frame=frame, detections=detections, events=events, alerts=alerts)

            self._flush(frame_buf, event_buf, alert_buf)
            self._tracker.snapshot_to(self._index)
        finally:
            self.close()

    def run(self) -> PipelineStats:
        """Fully drain `.frames()`, returning summary counts."""
        stats = PipelineStats()
        for tick in self.frames():
            stats.frames_processed += 1
            stats.events_recorded += len(tick.events)
            stats.alerts_raised += len(tick.alerts)
            for alert in tick.alerts:
                stats.alerts_by_severity[alert.severity] = stats.alerts_by_severity.get(alert.severity, 0) + 1
        return stats
