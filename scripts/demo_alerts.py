"""Demo: run night_patrol.json then normal_day.json through
Simulator -> RuleBasedAnalyzer -> AlertEngine, printing each Alert
(colored by severity) plus a one-line per-scenario summary.

Run: python scripts/demo_alerts.py
"""
from __future__ import annotations

from pathlib import Path

from rich.console import Console

from dsa.alerts import AlertEngine
from dsa.analyzer import RuleBasedAnalyzer
from dsa.models import Alert
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = [
    REPO_ROOT / "data" / "scenarios" / "night_patrol.json",
    REPO_ROOT / "data" / "scenarios" / "normal_day.json",
]

_SEVERITY_COLOR = {"critical": "red", "warning": "yellow", "info": "blue"}

console = Console()


def _print_alert(alert: Alert) -> None:
    color = _SEVERITY_COLOR[alert.severity]
    console.print(
        f"[{color}]ALERT [{alert.severity.upper()}] {alert.message} "
        f"(frame {alert.frame_id}, {alert.timestamp})[/{color}]"
    )


def run_scenario(scenario_path: Path) -> None:
    console.print(f"\n[bold]=== {scenario_path.name} ===[/bold]")
    analyzer = RuleBasedAnalyzer()
    engine = AlertEngine()
    frame_count = 0
    alert_count = 0
    for frame in Simulator(scenario_path).frames():
        frame_count += 1
        detections = analyzer.analyze(frame)
        for alert in engine.evaluate(frame, detections):
            _print_alert(alert)
            alert_count += 1
    console.print(
        f"[bold]{scenario_path.name}[/bold]: {frame_count} frames processed, {alert_count} alerts raised"
    )


def main() -> None:
    for scenario_path in SCENARIOS:
        run_scenario(scenario_path)


if __name__ == "__main__":
    main()
