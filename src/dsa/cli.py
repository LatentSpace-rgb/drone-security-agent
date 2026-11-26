"""`dsa` command-line interface (Part 7): run a scenario through the full
pipeline, then query the resulting database -- the first part where a
user can do this without writing Python or reading test code.

Each `dsa run` is expected to write a fresh database (see docs/
ARCHITECTURE.md's one-DB-per-run note and INDEXING_NOTES.md); this is
enforced here (not in FrameIndex/Pipeline) by refusing to run against an
existing `--db` path unless `--overwrite` is explicitly given.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.table import Table

from dsa.agent import Agent, AgentConfigError
from dsa.alerts.engine import AlertConfigError
from dsa.analyzer.base import Analyzer
from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer
from dsa.analyzer.vlm_analyzer import VLMAnalyzerError
from dsa.index.frame_index import FrameIndex, FrameIndexError
from dsa.memory.context import EntityTracker, MemoryConfigError
from dsa.pipeline import Pipeline, PipelineError
from dsa.simulator import ScenarioError
from dsa.video_source import VideoSourceError

_ANALYZERS: dict[str, Callable[[], Analyzer]] = {"rule": RuleBasedAnalyzer}
# "vlm" isn't in _ANALYZERS (it needs a frame_source, not a zero-arg
# constructor) -- listed here only so --analyzer's argparse choices
# include it for self-documenting `dsa run --video ... --analyzer vlm`
# invocations; see _cmd_run, which always uses VLMAnalyzer when --video
# is given, regardless of --analyzer's value.
_ANALYZER_CHOICES = sorted({*_ANALYZERS, "vlm"})
_SEVERITY_COLOR = {"critical": "red", "warning": "yellow", "info": "blue"}

# A fixed, generous width avoids column truncation when stdout isn't a
# real terminal (e.g. captured in tests or piped) -- rich otherwise
# defaults to 80 columns in that case, which clips timestamps/messages.
console = Console(width=200)


class CliError(Exception):
    """Raised for a user-facing CLI error (bad path/argument); caught in `main()`."""


_KNOWN_ERRORS = (
    CliError,
    PipelineError,
    ScenarioError,
    FrameIndexError,
    AlertConfigError,
    MemoryConfigError,
    AgentConfigError,
    VideoSourceError,
    VLMAnalyzerError,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dsa", description="Drone security agent CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run a scenario or a real video clip through the full pipeline.")
    run_p.add_argument(
        "scenario", type=Path, nargs="?", default=None, help="Path to a scenario JSON file (omit if --video is given)."
    )
    run_p.add_argument(
        "--db", type=Path, required=True, help="SQLite database to write (must not already exist, unless --overwrite)."
    )
    run_p.add_argument(
        "--speed",
        type=float,
        default=0.0,
        help=(
            "Simulated seconds per real second (e.g. --speed 600 replays a "
            "~24h scenario in about 2.5 real minutes). 0 (default) replays "
            "as fast as possible, with no pacing delay. Ignored for --video."
        ),
    )
    run_p.add_argument(
        "--analyzer", choices=_ANALYZER_CHOICES, default="rule", help="Analyzer to use (default: rule)."
    )
    run_p.add_argument("--log", type=Path, default=None, help="Event log path (default: logs/events.log).")
    run_p.add_argument(
        "--overwrite",
        action="store_true",
        help="Delete an existing --db file (and any -wal/-shm sidecars) before running. Default: refuse.",
    )
    run_p.add_argument(
        "--video", type=Path, default=None, help="Path to a real video clip -- uses the VLM (BLIP) analyzer via VideoFrameSource instead of a scenario JSON (Part 9)."
    )
    run_p.add_argument(
        "--start-timestamp",
        dest="start_timestamp",
        default="00:00:00",
        metavar="HH:MM:SS",
        help="--video only: simulated start time for the first sampled video frame.",
    )
    run_p.add_argument(
        "--location",
        default="Video Frame",
        help="--video only: placeholder zone/location for every frame sampled from the clip (real video has no telemetry).",
    )
    run_p.add_argument("--fps", type=float, default=1.0, help="--video only: frames per second to sample from the clip.")
    run_p.add_argument(
        "--max-frames", dest="max_frames", type=int, default=None, help="--video only: cap the number of sampled frames."
    )
    run_p.add_argument(
        "--downscale",
        type=float,
        default=None,
        help="--video only: resize factor in (0, 1] applied to each sampled frame before captioning.",
    )

    query_p = sub.add_parser("query", help="Query indexed frames by object attributes, time, or text.")
    query_p.add_argument("--db", type=Path, required=True)
    query_p.add_argument("--label")
    query_p.add_argument("--color")
    query_p.add_argument("--make")
    query_p.add_argument("--model")
    query_p.add_argument("--vehicle-type", dest="vehicle_type")
    query_p.add_argument("--activity")
    query_p.add_argument("--zone")
    query_p.add_argument("--from", dest="time_from", metavar="HH:MM:SS")
    query_p.add_argument("--to", dest="time_to", metavar="HH:MM:SS")
    query_p.add_argument("--text", help="Full-text search over frame descriptions + detection fields.")

    alerts_p = sub.add_parser("alerts", help="List persisted alerts.")
    alerts_p.add_argument("--db", type=Path, required=True)
    alerts_p.add_argument("--severity", choices=["info", "warning", "critical"])

    summary_p = sub.add_parser("summary", help="Print the Context Memory summary.")
    summary_p.add_argument("--db", type=Path, required=True)

    ask_p = sub.add_parser("ask", help="Ask the agent a one-shot question.")
    ask_p.add_argument("--db", type=Path, required=True)
    ask_p.add_argument("question")
    ask_p.add_argument(
        "--offline", action="store_true", help="Force the offline deterministic agent even if ANTHROPIC_API_KEY is set."
    )

    chat_p = sub.add_parser(
        "chat", help="Interactive multi-turn agent session (reads questions from stdin until 'exit'/'quit'/EOF)."
    )
    chat_p.add_argument("--db", type=Path, required=True)
    chat_p.add_argument("--offline", action="store_true")

    summarize_p = sub.add_parser("summarize", help="Shortcut for the one-paragraph day/video summary.")
    summarize_p.add_argument("--db", type=Path, required=True)
    summarize_p.add_argument("--offline", action="store_true")

    return parser


def _require_db(db_path: Path) -> None:
    if not db_path.exists():
        raise CliError(f"database not found: {db_path}")


def _cmd_run(args: argparse.Namespace) -> None:
    db_path: Path = args.db

    if args.video is not None and args.scenario is not None:
        raise CliError("give either a scenario file or --video, not both")
    if args.video is None and args.scenario is None:
        raise CliError("give either a scenario file or --video")

    if args.video is not None and not args.video.exists():
        raise CliError(f"video file not found: {args.video}")
    if args.scenario is not None and not args.scenario.exists():
        raise CliError(f"scenario file not found: {args.scenario}")

    if db_path.exists():
        if not args.overwrite:
            raise CliError(
                f"database already exists: {db_path} -- choose a new path, "
                "delete it yourself, or pass --overwrite"
            )
        db_path.unlink()
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
        console.print(f"[yellow]--overwrite: deleted existing database {db_path}[/yellow]")

    db_path.parent.mkdir(parents=True, exist_ok=True)

    if args.video is not None:
        from dsa.analyzer.vlm_analyzer import VLMAnalyzer
        from dsa.video_source import VideoFrameSource

        video_source = VideoFrameSource(
            args.video,
            fps=args.fps,
            max_frames=args.max_frames,
            downscale=args.downscale,
            start_timestamp=args.start_timestamp,
            location=args.location,
        )
        pipeline = Pipeline(
            frame_source=video_source,
            db_path=db_path,
            analyzer=VLMAnalyzer(video_source),
            log_path=args.log,
        )
    else:
        analyzer_cls = _ANALYZERS[args.analyzer] if args.analyzer in _ANALYZERS else _ANALYZERS["rule"]
        pipeline = Pipeline(
            scenario_path=args.scenario,
            db_path=db_path,
            analyzer=analyzer_cls(),
            speed=args.speed,
            log_path=args.log,
        )
    stats = pipeline.run()

    console.print(
        f"[bold]Run complete:[/bold] {stats.frames_processed} frames, "
        f"{stats.events_recorded} events, {stats.alerts_raised} alerts"
    )
    if stats.alerts_by_severity:
        table = Table(title="Alerts by severity")
        table.add_column("Severity")
        table.add_column("Count", justify="right")
        for severity in ("critical", "warning", "info"):
            if severity in stats.alerts_by_severity:
                color = _SEVERITY_COLOR[severity]
                table.add_row(f"[{color}]{severity}[/{color}]", str(stats.alerts_by_severity[severity]))
        console.print(table)


def _cmd_query(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        if args.text:
            frames = index.search_text(args.text)
        else:
            filters = (
                args.label,
                args.color,
                args.make,
                args.model,
                args.vehicle_type,
                args.activity,
                args.zone,
                args.time_from,
                args.time_to,
            )
            if not any(filters):
                raise CliError(
                    "query: specify at least one of --label/--color/--make/--model/"
                    "--vehicle-type/--activity/--zone/--from/--to/--text"
                )
            frames = index.query_by_object(
                label=args.label,
                color=args.color,
                make=args.make,
                model=args.model,
                vehicle_type=args.vehicle_type,
                activity=args.activity,
                zone=args.zone,
                start=args.time_from,
                end=args.time_to,
            )

        if not frames:
            console.print("[yellow]No matching frames.[/yellow]")
            return

        table = Table(title=f"{len(frames)} matching frame(s), showing matched detections")
        for column in ("Frame", "Time", "Zone", "Label", "Color", "Make", "Model", "VehicleType", "Activity"):
            table.add_column(column)
        for frame in frames:
            detections = index.get_detections(frame.frame_id)
            if not detections:
                table.add_row(str(frame.frame_id), frame.timestamp, frame.telemetry.location, "-", "-", "-", "-", "-", "-")
                continue
            for d in detections:
                table.add_row(
                    str(frame.frame_id),
                    frame.timestamp,
                    frame.telemetry.location,
                    d.label,
                    d.attributes.get("color", "-"),
                    d.attributes.get("make", "-"),
                    d.attributes.get("model", "-"),
                    d.attributes.get("vehicle_type", "-"),
                    d.attributes.get("activity", "-"),
                )
        console.print(table)
    finally:
        index.close()


def _cmd_alerts(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        alerts = index.get_alerts(severity=args.severity)
        if not alerts:
            console.print("[yellow]No alerts.[/yellow]")
            return
        table = Table(title=f"{len(alerts)} alert(s)")
        for column in ("Time", "Severity", "Rule", "Message", "Frame", "Entity"):
            table.add_column(column)
        for alert in alerts:
            color = _SEVERITY_COLOR[alert.severity]
            table.add_row(
                alert.timestamp,
                f"[{color}]{alert.severity.upper()}[/{color}]",
                alert.rule,
                alert.message,
                str(alert.frame_id),
                str(alert.entity_id) if alert.entity_id is not None else "-",
            )
        console.print(table)
    finally:
        index.close()


def _cmd_summary(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        tracker = EntityTracker.restore_from(index)
        console.print(tracker.summary_text())
    finally:
        index.close()


def _cmd_ask(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        agent = Agent(index, force_offline=args.offline)
        response = agent.ask(args.question)
        console.print(response.answer)
        if not response.grounded:
            console.print("[yellow](warning: this answer was flagged as possibly ungrounded)[/yellow]")
    finally:
        index.close()


def _cmd_chat(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        agent = Agent(index, force_offline=args.offline)
        console.print("[bold]dsa chat[/bold] -- type 'exit' or 'quit' to leave.")
        for line in sys.stdin:
            question = line.strip()
            if not question:
                continue
            if question.lower() in ("exit", "quit"):
                break
            response = agent.ask(question)
            console.print(f"> {response.answer}")
            if not response.grounded:
                console.print("[yellow](warning: this answer was flagged as possibly ungrounded)[/yellow]")
    finally:
        index.close()


def _cmd_summarize(args: argparse.Namespace) -> None:
    _require_db(args.db)
    index = FrameIndex(args.db)
    try:
        agent = Agent(index, force_offline=args.offline)
        response = agent.summarize()
        console.print(response.answer)
    finally:
        index.close()


_DISPATCH: dict[str, Callable[[argparse.Namespace], None]] = {
    "run": _cmd_run,
    "query": _cmd_query,
    "alerts": _cmd_alerts,
    "summary": _cmd_summary,
    "ask": _cmd_ask,
    "chat": _cmd_chat,
    "summarize": _cmd_summarize,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        _DISPATCH[args.command](args)
    except _KNOWN_ERRORS as exc:
        console.print(f"[red]Error: {exc}[/red]")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
