"""Demo: run night_patrol.json through Simulator -> RuleBasedAnalyzer ->
EntityTracker, printing each memory Event (new_entity/new_visit) and any
Rule 5 (repeat_vehicle_entry) Alert as they happen, then a table of
tracked entities and the final summary_text().

Run: python scripts/demo_memory.py
"""
from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.table import Table

from dsa.alerts import AlertEngine
from dsa.analyzer import RuleBasedAnalyzer
from dsa.memory import EntityTracker, TrackedEntity
from dsa.models import Alert, Event
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIO_PATH = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"

_EVENT_COLOR = {"new_entity": "magenta", "new_visit": "green"}
_SEVERITY_COLOR = {"critical": "red", "warning": "yellow", "info": "blue"}

console = Console()


def _print_event(event: Event) -> None:
    event_type = (event.context or {}).get("event_type", "event")
    color = _EVENT_COLOR.get(event_type, "white")
    console.print(f"[{color}]EVENT [{event_type.upper()}] {event.message} (frame {event.frame_id}, {event.timestamp})[/{color}]")


def _print_alert(alert: Alert) -> None:
    color = _SEVERITY_COLOR[alert.severity]
    console.print(
        f"[{color}]ALERT [{alert.severity.upper()}] {alert.message} "
        f"(frame {alert.frame_id}, {alert.timestamp}, entity {alert.entity_id})[/{color}]"
    )


def _entity_attrs(entity: TrackedEntity) -> str:
    parts = [p for p in (entity.color, entity.make, entity.model) if p]
    return "/".join(parts) if parts else "-"


def print_entities_table(entities: list[TrackedEntity]) -> None:
    table = Table(title="Tracked entities")
    table.add_column("ID", justify="right")
    table.add_column("Label")
    table.add_column("Color/Make/Model")
    table.add_column("Visits", justify="right")
    table.add_column("Zones")
    table.add_column("First seen")
    table.add_column("Last seen")

    for entity in entities:
        table.add_row(
            str(entity.entity_id),
            entity.label,
            _entity_attrs(entity),
            str(entity.visit_count),
            ", ".join(sorted(entity.zones_visited)) or "-",
            entity.first_seen,
            entity.last_seen,
        )

    console.print(table)


def main() -> None:
    console.print(f"[bold]=== {SCENARIO_PATH.name} ===[/bold]\n")

    analyzer = RuleBasedAnalyzer()
    tracker = EntityTracker()
    engine = AlertEngine()

    for frame in Simulator(SCENARIO_PATH).frames():
        events = tracker.update(frame, analyzer.analyze(frame))
        for event in events:
            _print_event(event)
        alerts = engine.evaluate_entity_events(events)
        tracker.record_alerts(alerts)
        for alert in alerts:
            _print_alert(alert)

    console.print()
    print_entities_table(tracker.all_entities())

    console.print()
    console.rule("summary_text()")
    console.print(tracker.summary_text())


if __name__ == "__main__":
    main()
