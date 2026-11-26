"""Part 10: benchmarks the real Pipeline (Analyzer -> Context Memory ->
AlertEngine -> FrameIndex) on synthetic, seeded frames at scale, writing
into a real on-disk SQLite database -- not :memory:. Measures and persists
(docs/benchmarks/*.json, timestamped, committed as evidence -- not
gitignored) ingest throughput, DB size on disk, peak memory, and query
latency (p50/p95, cold vs. warm), comparing batch sizes and WAL on/off.
`docs/BENCHMARKS.md` is regenerated from everything persisted so far.

Every number reported is measured, never invented; anything extrapolated
beyond an actual run is explicitly labeled as such in the output.

Two design choices, both required by review feedback on this part:

1. Each (n_frames, batch_size, wal) configuration runs as its own
   subprocess (`--run-one`), so peak RSS measured for one configuration
   is never contaminated by an earlier one in the same process.
2. Throughput/query-latency and memory are measured in two SEPARATE
   passes per configuration (`--pass perf` / `--pass memory`) -- running
   `tracemalloc` during the throughput measurement would itself skew the
   timing, so memory is measured in its own, separate run whose own
   throughput number is discarded.

Usage:
    python scripts/benchmark.py --calibrate                  # one small run, estimates full-matrix runtime
    python scripts/benchmark.py                               # full matrix: n in {10000,100000} x batch in {50,500,5000} x wal in {off,on}
    python scripts/benchmark.py --n-values 10000 --batch-sizes 50 --wal-values 0   # a trimmed subset
    python scripts/benchmark.py --run-one --n-frames 1000 --batch-size 50 --wal 0 --pass perf   # one raw subprocess run (internal)
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

BENCHMARKS_DIR = REPO_ROOT / "docs" / "benchmarks"  # committed evidence, NOT gitignored
BENCHMARKS_PATH = REPO_ROOT / "docs" / "BENCHMARKS.md"
VOCAB_PATH = REPO_ROOT / "config" / "vocab.yaml"

_SECONDS_PER_DAY = 86400


# -- synthetic frame generation ----------------------------------------------


def _seconds_to_timestamp(seconds: int) -> str:
    seconds %= _SECONDS_PER_DAY
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def generate_synthetic_frames(n_frames: int, seed: int = 0, step_seconds: int = 5) -> Iterator[Any]:
    """Deterministically generates `n_frames` Frame objects -- lazily, no
    JSON file on disk -- reusing config/vocab.yaml's real zones/colors/
    makes-models/activity phrasing so the real RuleBasedAnalyzer does
    genuine parsing work every frame, and a real pool of distinct vehicle
    identities (every color x make/model combo in vocab.yaml) so Context
    Memory's identity matching does real work too -- not a raw-insert-only
    benchmark. Battery follows a repeating sawtooth so low_battery's two
    hysteresis tiers are exercised periodically and genuinely, not just
    once. frame_id is assigned 1..n_frames in generation order, which is
    already strictly increasing in simulated time -- never out of order.
    """
    import random

    import yaml

    from dsa.models import Frame, Telemetry

    vocab = yaml.safe_load(VOCAB_PATH.read_text(encoding="utf-8"))
    zones = vocab["zone_names"]
    colors = vocab["colors"]
    makes_models = vocab["makes_models"]
    vehicle_activities = vocab["vehicle_activities"]
    person_activities = vocab["person_activities"]
    identity_unknown = vocab["identity_unknown_keywords"]

    identities = [(c, mm["make"], mm["model"]) for c in colors for mm in makes_models]
    rng = random.Random(seed)

    battery = 100.0
    seconds = 0
    for i in range(1, n_frames + 1):
        ts = _seconds_to_timestamp(seconds)
        zone = zones[i % len(zones)]
        battery -= 0.08
        if battery < 3.0:
            battery = 100.0  # resets -- so both low_battery tiers get crossed repeatedly, not just once
        roll = rng.random()
        if roll < 0.55:
            color, make, model = identities[i % len(identities)]
            activity = rng.choice(list(vehicle_activities.keys()))
            phrase = rng.choice(vehicle_activities[activity])
            unknown = f" ({rng.choice(identity_unknown)})" if roll < 0.05 else ""
            description = f"{color.capitalize()} {make} {model} {phrase} near the {zone.lower()}{unknown}."
        elif roll < 0.85:
            activity = rng.choice(list(person_activities.keys()))
            phrase = rng.choice(person_activities[activity])
            description = f"A person is {phrase} near the {zone.lower()}."
        else:
            description = f"{zone} quiet, no activity."
        telemetry = Telemetry(
            timestamp=ts, location=zone, lat=37.4220, lon=-122.0842, altitude=15.0,
            battery=max(0.0, min(100.0, battery)),
        )
        yield Frame(frame_id=i, timestamp=ts, telemetry=telemetry, description=description)
        seconds += step_seconds


class SyntheticFrameSource:
    """Satisfies dsa.pipeline.FrameSource -- a thin wrapper so `Pipeline`
    can consume `generate_synthetic_frames` exactly like it consumes
    `Simulator`/`VideoFrameSource`."""

    def __init__(self, n_frames: int, seed: int = 0) -> None:
        self._n_frames = n_frames
        self._seed = seed

    def frames(self) -> Iterator[Any]:
        return generate_synthetic_frames(self._n_frames, self._seed)


# -- query latency: varied parameters per call, cold vs. warm --------------


def _p(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    idx = min(len(values) - 1, int(round(pct * (len(values) - 1))))
    return values[idx]


def _measure_query_latency(index: Any, n_frames: int, seed: int, reps: int = 100) -> dict[str, Any]:
    """Times `reps` calls to each of the 4 query shapes, each call using a
    *different* parameter (different time window / label / FTS term), and
    reports cold (the first call) vs. warm (the rest) p50/p95 separately.
    """
    import random

    import yaml

    from dsa.models import timestamp_to_seconds

    vocab = yaml.safe_load(VOCAB_PATH.read_text(encoding="utf-8"))
    zones = vocab["zone_names"]
    labels = ["vehicle", "person", "truck", "van", "car"]
    fts_terms = ["Ford", "Civic", "loitering", "parked", "quiet", "van", "Toyota", "garage"]
    rng = random.Random(seed + 1)

    total_seconds = n_frames * 5
    results: dict[str, Any] = {}
    plans: dict[str, list[str]] = {}

    def _time_calls(fn) -> list[float]:
        latencies = []
        for _ in range(reps):
            t0 = time.perf_counter()
            fn()
            latencies.append(time.perf_counter() - t0)
        return latencies

    # time-range
    def _time_range_call() -> None:
        start_s = rng.randint(0, max(0, total_seconds - 3600))
        index.query_by_time(_seconds_to_timestamp(start_s), _seconds_to_timestamp(start_s + 3600))

    lat = _time_calls(_time_range_call)
    results["time_range"] = {"cold": lat[0], "warm_p50": _p(lat[1:], 0.5), "warm_p95": _p(lat[1:], 0.95)}
    plans["time_range"] = index.explain_query_by_time("00:00:00", "01:00:00")

    # object (label)
    def _object_call() -> None:
        index.query_by_object(label=rng.choice(labels))

    lat = _time_calls(_object_call)
    results["object"] = {"cold": lat[0], "warm_p50": _p(lat[1:], 0.5), "warm_p95": _p(lat[1:], 0.95)}
    plans["object"] = index.explain_query_by_object(label="vehicle")

    # activity (via query_by_object(activity=...) -- no separate method exists)
    activities = ["parked", "entering", "leaving", "idling", "loitering", "walking", "delivering"]

    def _activity_call() -> None:
        index.query_by_object(activity=rng.choice(activities))

    lat = _time_calls(_activity_call)
    results["activity"] = {"cold": lat[0], "warm_p50": _p(lat[1:], 0.5), "warm_p95": _p(lat[1:], 0.95)}
    plans["activity"] = index.explain_query_by_object(activity="parked")

    # FTS text
    def _fts_call() -> None:
        index.search_text(rng.choice(fts_terms))

    lat = _time_calls(_fts_call)
    results["fts_text"] = {"cold": lat[0], "warm_p50": _p(lat[1:], 0.5), "warm_p95": _p(lat[1:], 0.95)}
    plans["fts_text"] = index.explain_search_text("Ford")
    _ = zones  # zones already used indirectly via generated data; kept for clarity of intent

    return {"latency": results, "explain_plans": plans}


# -- the two measurement passes --------------------------------------------


def run_pass_perf(n_frames: int, batch_size: int, wal: bool, seed: int, db_path: Path) -> dict[str, Any]:
    """Throughput + query latency, WITHOUT tracemalloc (which would itself
    skew the timing) -- see module docstring."""
    from dsa.index.frame_index import FrameIndex
    from dsa.pipeline import Pipeline

    if db_path.exists():
        os.remove(db_path)
    for sidecar in (f"{db_path}-wal", f"{db_path}-shm"):
        if os.path.exists(sidecar):
            os.remove(sidecar)
    # journal_mode is a property of the database FILE, not the connection
    # -- setting it once here and closing is enough for Pipeline's own,
    # separate FrameIndex(db_path) (no wal= passed through; Pipeline has
    # no such parameter) to inherit it when it opens the same file next.
    FrameIndex(db_path, wal=wal).close()

    pipeline = Pipeline(frame_source=SyntheticFrameSource(n_frames, seed), db_path=db_path, batch_size=batch_size)

    t0 = time.perf_counter()
    stats = pipeline.run()
    ingest_elapsed = time.perf_counter() - t0

    db_size = db_path.stat().st_size if db_path.exists() else 0
    wal_size = Path(f"{db_path}-wal").stat().st_size if Path(f"{db_path}-wal").exists() else 0
    shm_size = Path(f"{db_path}-shm").stat().st_size if Path(f"{db_path}-shm").exists() else 0

    index = FrameIndex(db_path, wal=wal)
    try:
        query_report = _measure_query_latency(index, n_frames, seed)
    finally:
        index.close()

    return {
        "n_frames": n_frames,
        "frames_processed": stats.frames_processed,
        "events_recorded": stats.events_recorded,
        "alerts_raised": stats.alerts_raised,
        "ingest_elapsed_s": ingest_elapsed,
        "ingest_frames_per_s": stats.frames_processed / ingest_elapsed if ingest_elapsed > 0 else None,
        "db_size_bytes": db_size,
        "wal_size_bytes": wal_size,
        "shm_size_bytes": shm_size,
        "total_disk_bytes": db_size + wal_size + shm_size,
        **query_report,
    }


def run_pass_memory(n_frames: int, batch_size: int, wal: bool, seed: int, db_path: Path) -> dict[str, Any]:
    """Peak memory ONLY (tracemalloc Python-level peak + psutil RSS peak,
    sampled via a background thread) -- this pass's own throughput number
    is not reported (tracemalloc overhead would skew it)."""
    import tracemalloc

    import psutil

    from dsa.index.frame_index import FrameIndex
    from dsa.pipeline import Pipeline

    if db_path.exists():
        os.remove(db_path)
    for sidecar in (f"{db_path}-wal", f"{db_path}-shm"):
        if os.path.exists(sidecar):
            os.remove(sidecar)
    FrameIndex(db_path, wal=wal).close()

    process = psutil.Process()
    peak_rss = [process.memory_info().rss]
    stop_sampling = threading.Event()

    def _sample() -> None:
        while not stop_sampling.is_set():
            peak_rss[0] = max(peak_rss[0], process.memory_info().rss)
            stop_sampling.wait(0.02)

    sampler = threading.Thread(target=_sample, daemon=True)
    sampler.start()

    tracemalloc.start()
    pipeline = Pipeline(frame_source=SyntheticFrameSource(n_frames, seed), db_path=db_path, batch_size=batch_size)
    pipeline.run()
    _, tracemalloc_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    stop_sampling.set()
    sampler.join(timeout=1.0)
    peak_rss[0] = max(peak_rss[0], process.memory_info().rss)

    return {
        "n_frames": n_frames,
        "tracemalloc_peak_bytes": tracemalloc_peak,
        "rss_peak_bytes": peak_rss[0],
    }


# -- subprocess driver --------------------------------------------------------


def _run_one_subprocess(n_frames: int, batch_size: int, wal: bool, seed: int, pass_name: str, workdir: Path) -> dict[str, Any]:
    """Spawns `python scripts/benchmark.py --run-one ...` as its own
    subprocess (isolates peak RSS per configuration) and returns the
    parsed JSON result it printed to stdout."""
    db_path = workdir / f"bench_{n_frames}_{batch_size}_{int(wal)}_{pass_name}.db"
    cmd = [
        sys.executable, str(Path(__file__).resolve()), "--run-one",
        "--n-frames", str(n_frames), "--batch-size", str(batch_size),
        "--wal", "1" if wal else "0", "--pass", pass_name,
        "--seed", str(seed), "--db-path", str(db_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"subprocess failed (n={n_frames} batch={batch_size} wal={wal} pass={pass_name}):\n{proc.stderr}")
    for sidecar in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        if sidecar.exists():
            sidecar.unlink()
    return json.loads(proc.stdout)


def run_configuration(n_frames: int, batch_size: int, wal: bool, seed: int, workdir: Path) -> dict[str, Any]:
    """Runs both passes (perf, then memory) for one configuration, each in
    its own subprocess, and combines them into one report."""
    perf = _run_one_subprocess(n_frames, batch_size, wal, seed, "perf", workdir)
    memory = _run_one_subprocess(n_frames, batch_size, wal, seed, "memory", workdir)
    return {"settings": {"n_frames": n_frames, "batch_size": batch_size, "wal": wal, "seed": seed}, "perf": perf, "memory": memory}


# -- persistence (committed evidence, not gitignored) -----------------------


def persist_benchmark(report: dict[str, Any], command: str) -> Path:
    BENCHMARKS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    settings = report["settings"]
    key = f"n={settings['n_frames']}_batch={settings['batch_size']}_wal={int(settings['wal'])}"
    safe_key = key.replace("=", "").replace(",", "_")
    record = {"timestamp": timestamp, "command": command, "settings": settings, "report": report}
    import re

    safe_ts = re.sub(r"[^a-zA-Z0-9_.-]", "-", timestamp)
    seq = next(_persist_counter)
    path = BENCHMARKS_DIR / f"{safe_ts}-{seq:04d}__{safe_key}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


import itertools  # noqa: E402

_persist_counter = itertools.count()


def load_all_benchmarks() -> list[dict[str, Any]]:
    if not BENCHMARKS_DIR.exists():
        return []
    records = []
    for path in sorted(BENCHMARKS_DIR.glob("*.json")):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return records


def _latest_per_config(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for record in records:  # already in filename (write) order
        s = record["settings"]
        key = f"n={s['n_frames']}_batch={s['batch_size']}_wal={int(s['wal'])}"
        latest[key] = record
    return latest


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def write_benchmarks_md() -> None:
    records = load_all_benchmarks()
    latest = _latest_per_config(records)
    lines = [
        "# Benchmarks: Pipeline scalability (Part 10)",
        "",
        "Generated by `scripts/benchmark.py`. Every number below came from an "
        "actual run, persisted under `docs/benchmarks/` (committed evidence, "
        "not gitignored -- only the generated `.db`/`-wal`/`-shm` files used "
        "during a run are gitignored and cleaned up after). Throughput/latency "
        "and memory are measured in two SEPARATE passes per configuration "
        "(tracemalloc would itself skew timing if active during the throughput "
        "pass), each in its own subprocess (so peak RSS is never contaminated "
        "by an earlier configuration). Any number beyond what was actually run "
        "is explicitly labeled EXTRAPOLATED -- never shown unlabeled next to "
        "real numbers.",
        "",
    ]
    if not latest:
        lines.append("**Pending** -- run `python scripts/benchmark.py` to populate this file.")
        BENCHMARKS_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return

    lines.append(
        "| Config | Ingest (frames/s) | DB size | Total disk (+WAL/SHM) | "
        "tracemalloc peak | RSS peak | time-range warm p50/p95 | object warm p50/p95 | "
        "activity warm p50/p95 | FTS warm p50/p95 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for key in sorted(latest):
        record = latest[key]
        perf = record["report"]["perf"]
        mem = record["report"]["memory"]
        lat = perf["latency"]

        def _fmt_lat(entry: dict[str, float]) -> str:
            return f"{entry['warm_p50'] * 1000:.2f}ms / {entry['warm_p95'] * 1000:.2f}ms"

        lines.append(
            f"| `{key}` | {perf['ingest_frames_per_s']:.1f} | {_fmt_bytes(perf['db_size_bytes'])} | "
            f"{_fmt_bytes(perf['total_disk_bytes'])} | {_fmt_bytes(mem['tracemalloc_peak_bytes'])} | "
            f"{_fmt_bytes(mem['rss_peak_bytes'])} | {_fmt_lat(lat['time_range'])} | {_fmt_lat(lat['object'])} | "
            f"{_fmt_lat(lat['activity'])} | {_fmt_lat(lat['fts_text'])} |"
        )
    lines.append("")
    lines.append(
        "Cold (first call) latency and `EXPLAIN QUERY PLAN` output for every "
        "query shape are in each configuration's persisted JSON under "
        "`docs/benchmarks/` -- omitted from the table above for width."
    )
    lines.append("")

    for key in sorted(latest):
        record = latest[key]
        perf = record["report"]["perf"]
        lines.append(f"### `{key}`")
        lines.append(f"Command: `{record['command']}`")
        lines.append(f"Recorded: {record['timestamp']}")
        lines.append(
            f"frames_processed={perf['frames_processed']} events_recorded={perf['events_recorded']} "
            f"alerts_raised={perf['alerts_raised']}"
        )
        for qtype, lat in perf["latency"].items():
            lines.append(f"- `{qtype}`: cold={lat['cold'] * 1000:.2f}ms warm_p50={lat['warm_p50'] * 1000:.2f}ms warm_p95={lat['warm_p95'] * 1000:.2f}ms")
        for qtype, plan in perf["explain_plans"].items():
            lines.append(f"  `EXPLAIN QUERY PLAN` ({qtype}): {plan}")
        lines.append("")
    BENCHMARKS_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


# -- CLI ----------------------------------------------------------------------


def _run_one_cli(args: argparse.Namespace) -> int:
    """`--run-one` entry point: runs exactly one (n_frames, batch_size,
    wal, pass) combination in THIS process and prints its JSON result to
    stdout -- this is what the driver spawns as a subprocess."""
    db_path = Path(args.db_path)
    if args.pass_name == "perf":
        result = run_pass_perf(args.n_frames, args.batch_size, bool(args.wal), args.seed, db_path)
    else:
        result = run_pass_memory(args.n_frames, args.batch_size, bool(args.wal), args.seed, db_path)
    print(json.dumps(result))
    return 0


_FIXED_SUBPROCESS_OVERHEAD_S = 2.0  # rough: Python interpreter + import startup per subprocess call


def _estimate_and_report(calibration: dict[str, Any], n_values: list[int], batch_sizes: list[int], wal_values: list[bool]) -> None:
    """Separates the FIXED per-subprocess startup cost from the VARIABLE
    per-frame ingest cost and projects each separately -- conflating them
    (e.g. dividing a fixed cost by frame count and scaling it back up
    linearly) wildly overstates large-N runtime, since the fixed cost is
    the SAME regardless of N."""
    n_configs = len(n_values) * len(batch_sizes) * len(wal_values)
    n_subprocess_calls = n_configs * 2  # perf + memory pass, each its own subprocess

    cal_n = calibration["settings"]["n_frames"]
    cal_ingest_s = calibration["perf"]["ingest_elapsed_s"]
    frames_per_s = cal_n / cal_ingest_s if cal_ingest_s > 0 else float("inf")

    total_frame_work = sum(n_values) * len(batch_sizes) * len(wal_values) * 2  # x2: perf pass + memory pass both ingest
    projected_ingest_s = total_frame_work / frames_per_s
    projected_fixed_s = n_subprocess_calls * _FIXED_SUBPROCESS_OVERHEAD_S
    projected_total_s = projected_ingest_s + projected_fixed_s

    print("\n--- CALIBRATION ---")
    print(f"n={cal_n}: perf pass ingest took {cal_ingest_s:.3f}s ({frames_per_s:.1f} frames/s, measured)")
    print(
        f"EXTRAPOLATED (not measured), from this one small calibration run only -- batch_size/wal may "
        f"change throughput non-linearly, so treat this as a rough order of magnitude, not a precise ETA:\n"
        f"  {n_configs} configurations x 2 passes = {n_subprocess_calls} subprocess calls\n"
        f"  projected ingest time (frames/measured_rate): ~{projected_ingest_s:.0f}s\n"
        f"  projected fixed subprocess startup overhead ({_FIXED_SUBPROCESS_OVERHEAD_S:.1f}s x {n_subprocess_calls}): ~{projected_fixed_s:.0f}s\n"
        f"  projected total: ~{projected_total_s:.0f}s (~{projected_total_s / 60:.1f} min)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-one", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--n-frames", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--wal", type=int, choices=[0, 1], default=None)
    parser.add_argument("--pass", dest="pass_name", choices=["perf", "memory"], default=None)
    parser.add_argument("--db-path", type=str, default=None)
    parser.add_argument("--seed", type=int, default=0)

    parser.add_argument("--calibrate", action="store_true", help="Run one small configuration and project the full matrix's runtime, then stop.")
    parser.add_argument("--n-values", type=str, default="10000,100000")
    parser.add_argument("--batch-sizes", type=str, default="50,500,5000")
    parser.add_argument("--wal-values", type=str, default="0,1")
    args = parser.parse_args()

    if args.run_one:
        return _run_one_cli(args)

    command = "python " + " ".join([Path(sys.argv[0]).as_posix(), *sys.argv[1:]])
    workdir = Path(tempfile.mkdtemp(prefix="dsa_benchmark_"))
    try:
        if args.calibrate:
            print("Running one small calibration configuration (n=1000, batch=50, wal=off)...")
            result = run_configuration(1000, 50, False, args.seed, workdir)
            _estimate_and_report(
                result,
                [int(x) for x in args.n_values.split(",")],
                [int(x) for x in args.batch_sizes.split(",")],
                [bool(int(x)) for x in args.wal_values.split(",")],
            )
            return 0

        n_values = [int(x) for x in args.n_values.split(",")]
        batch_sizes = [int(x) for x in args.batch_sizes.split(",")]
        wal_values = [bool(int(x)) for x in args.wal_values.split(",")]

        for n_frames in n_values:
            for batch_size in batch_sizes:
                for wal in wal_values:
                    label = f"n={n_frames} batch={batch_size} wal={'on' if wal else 'off'}"
                    print(f"\n--- Running {label} ---")
                    t0 = time.perf_counter()
                    result = run_configuration(n_frames, batch_size, wal, args.seed, workdir)
                    elapsed = time.perf_counter() - t0
                    perf = result["perf"]
                    mem = result["memory"]
                    print(
                        f"  ingest: {perf['ingest_frames_per_s']:.1f} frames/s "
                        f"({perf['ingest_elapsed_s']:.2f}s) | db: {_fmt_bytes(perf['total_disk_bytes'])} | "
                        f"tracemalloc peak: {_fmt_bytes(mem['tracemalloc_peak_bytes'])} | "
                        f"RSS peak: {_fmt_bytes(mem['rss_peak_bytes'])} | wall time for this config: {elapsed:.1f}s"
                    )
                    saved_path = persist_benchmark(result, command)
                    print(f"  persisted {saved_path.relative_to(REPO_ROOT)}")

        write_benchmarks_md()
        print(f"\nWrote {BENCHMARKS_PATH.relative_to(REPO_ROOT)}")
        return 0
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
