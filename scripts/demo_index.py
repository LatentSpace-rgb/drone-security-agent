"""Demo: index night_patrol.json via Simulator -> RuleBasedAnalyzer ->
FrameIndex (a file DB under out/, gitignored), then run and print a few
representative queries with rich tables.

Run: python scripts/demo_index.py
"""
from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.table import Table

from dsa.analyzer import RuleBasedAnalyzer
from dsa.index import FrameIndex
from dsa.models import Detection, Frame
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIO_PATH = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"
OUT_DIR = REPO_ROOT / "out"
DB_PATH = OUT_DIR / "demo_index.db"

console = Console()


def build_index() -> FrameIndex:
    OUT_DIR.mkdir(exist_ok=True)
    DB_PATH.unlink(missing_ok=True)  # re-runnable: frame_id must be unique per DB

    sim = Simulator(SCENARIO_PATH)
    analyzer = RuleBasedAnalyzer()
    idx = FrameIndex(DB_PATH)
    items = [(frame, analyzer.analyze(frame)) for frame in sim.frames()]
    idx.add_frames_batch(items)
    return idx


def _describe_detections(detections: list[Detection]) -> str:
    if not detections:
        return "-"
    parts = []
    for d in detections:
        attrs = ", ".join(f"{k}={v}" for k, v in d.attributes.items())
        parts.append(f"{d.label}({attrs})" if attrs else d.label)
    return "; ".join(parts)


def print_frames_table(title: str, frames: list[Frame], idx: FrameIndex) -> None:
    table = Table(title=title)
    table.add_column("Frame ID", justify="right")
    table.add_column("Timestamp")
    table.add_column("Zone")
    table.add_column("Description")
    table.add_column("Detections")

    for frame in frames:
        detections = idx.get_detections(frame.frame_id)
        description = frame.description if len(frame.description) <= 60 else frame.description[:57] + "..."
        table.add_row(
            str(frame.frame_id),
            frame.timestamp,
            frame.telemetry.location,
            description,
            _describe_detections(detections),
        )

    if not frames:
        table.add_row("-", "-", "-", "(no matching frames)", "-")

    console.print(table)
    console.print()


def print_label_counts(counts: dict[str, int]) -> None:
    table = Table(title="count_by_label()")
    table.add_column("Label")
    table.add_column("Count", justify="right")
    for label, count in sorted(counts.items()):
        table.add_row(label, str(count))
    console.print(table)
    console.print()


def main() -> None:
    idx = build_index()
    console.print(f"Indexed [bold]{SCENARIO_PATH.name}[/bold] into [bold]{DB_PATH}[/bold]\n")

    print_frames_table(
        "Show all truck events (query_by_object(vehicle_type='truck'))",
        idx.query_by_object(vehicle_type="truck"),
        idx,
    )

    print_frames_table(
        "All person events between 00:00:00 and 01:00:00 "
        "(query_by_object(label='person', start=..., end=...))",
        idx.query_by_object(label="person", start="00:00:00", end="01:00:00"),
        idx,
    )

    print_frames_table(
        "Frames at Garage (query_by_object(zone='Garage'))",
        idx.query_by_object(zone="Garage"),
        idx,
    )

    vehicle_frames = idx.query_by_object(label="vehicle")
    unknown_vehicle_frames = [
        frame
        for frame in vehicle_frames
        if any(d.attributes.get("identity") == "unknown" for d in idx.get_detections(frame.frame_id))
    ]
    print_frames_table(
        "Unknown vehicles (query_by_object(label='vehicle') filtered on identity='unknown')",
        unknown_vehicle_frames,
        idx,
    )

    print_frames_table(
        "search_text('loitering')",
        idx.search_text("loitering"),
        idx,
    )

    print_label_counts(idx.count_by_label())

    idx.close()


if __name__ == "__main__":
    main()
