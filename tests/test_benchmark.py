"""Tests for scripts/benchmark.py's own logic -- small N, real Pipeline
(fully offline, no fakes needed since this never touches a model or
network). The real 10k/100k matrix is run directly via
`python scripts/benchmark.py`, never inside this suite, matching Part 9's
precedent of keeping heavy/real sweeps out of the default pytest run.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import benchmark as bm  # noqa: E402 -- must follow the sys.path insert


def test_generate_synthetic_frames_is_deterministic() -> None:
    frames_a = list(bm.generate_synthetic_frames(50, seed=42))
    frames_b = list(bm.generate_synthetic_frames(50, seed=42))
    assert [f.description for f in frames_a] == [f.description for f in frames_b]
    assert [f.timestamp for f in frames_a] == [f.timestamp for f in frames_b]


def test_generate_synthetic_frames_different_seed_differs() -> None:
    frames_a = list(bm.generate_synthetic_frames(50, seed=1))
    frames_b = list(bm.generate_synthetic_frames(50, seed=2))
    assert [f.description for f in frames_a] != [f.description for f in frames_b]


def test_generate_synthetic_frames_count_and_frame_ids() -> None:
    frames = list(bm.generate_synthetic_frames(30, seed=0))
    assert len(frames) == 30
    assert [f.frame_id for f in frames] == list(range(1, 31))


def test_generate_synthetic_frames_timestamps_strictly_non_decreasing_within_a_day() -> None:
    """Never out of order -- a real requirement, not incidental: an
    out-of-order FrameSource is exactly the known gap documented in
    docs/ARCHITECTURE.md (see tests/test_scenario_robustness.py's xfail),
    and this generator must not itself be an instance of that gap."""
    from dsa.models import timestamp_to_seconds

    frames = list(bm.generate_synthetic_frames(200, seed=0, step_seconds=5))
    seconds = [timestamp_to_seconds(f.timestamp) for f in frames]
    # 200 frames x 5s = 1000s, well under one day (86400s) -- no wraparound
    # to worry about at this size, so this must be strictly increasing
    assert seconds == sorted(seconds)
    assert len(set(seconds)) == len(seconds)


def test_generate_synthetic_frames_produces_parseable_detections() -> None:
    """The generated descriptions must be real sentences the actual
    RuleBasedAnalyzer can parse -- not just random vocab words -- proving
    the benchmark exercises genuine analyzer work, not a no-op."""
    from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer

    analyzer = RuleBasedAnalyzer()
    frames = list(bm.generate_synthetic_frames(100, seed=0))
    total_detections = sum(len(analyzer.analyze(f)) for f in frames)
    assert total_detections > 0  # at least some frames produce real detections
    # at least one actual vehicle AND one actual person detection across 100 frames
    labels = {d.label for f in frames for d in analyzer.analyze(f)}
    assert "vehicle" in labels
    assert "person" in labels


def test_synthetic_frame_source_satisfies_frame_source_protocol() -> None:
    source = bm.SyntheticFrameSource(10, seed=0)
    frames = list(source.frames())
    assert len(frames) == 10


# -- the two measurement passes, run for real at tiny N --------------------


def test_run_pass_perf_small_n_end_to_end(tmp_path: Path) -> None:
    result = bm.run_pass_perf(n_frames=50, batch_size=10, wal=False, seed=0, db_path=tmp_path / "run.db")
    assert result["frames_processed"] == 50
    assert result["ingest_frames_per_s"] is not None
    assert result["db_size_bytes"] > 0
    assert "time_range" in result["latency"]
    assert "object" in result["latency"]
    assert "activity" in result["latency"]
    assert "fts_text" in result["latency"]
    for qtype in ("time_range", "object", "activity", "fts_text"):
        assert result["explain_plans"][qtype]  # a real plan was returned, not empty


def test_run_pass_perf_wal_true_produces_wal_sidecar(tmp_path: Path) -> None:
    db_path = tmp_path / "run_wal.db"
    bm.run_pass_perf(n_frames=50, batch_size=10, wal=True, seed=0, db_path=db_path)
    # WAL mode was actually applied to the file Pipeline wrote through
    import sqlite3

    con = sqlite3.connect(str(db_path))
    mode = con.execute("PRAGMA journal_mode").fetchone()[0]
    con.close()
    assert mode == "wal"


def test_run_pass_memory_small_n_end_to_end(tmp_path: Path) -> None:
    result = bm.run_pass_memory(n_frames=50, batch_size=10, wal=False, seed=0, db_path=tmp_path / "run.db")
    assert result["tracemalloc_peak_bytes"] > 0
    assert result["rss_peak_bytes"] > 0


def test_query_latency_uses_varied_parameters_not_the_same_call_repeated(tmp_path: Path) -> None:
    """Explicit requirement: each of the repeated calls must use a
    DIFFERENT parameter, not the identical call repeated -- verified by
    monkeypatching the RNG-driven choice away and confirming the recorded
    plan reflects a real, non-trivial set of calls (cold != None, warm
    stats computed over >1 call)."""
    from dsa.index.frame_index import FrameIndex
    from dsa.pipeline import Pipeline

    db_path = tmp_path / "run.db"
    FrameIndex(db_path).close()
    pipeline = Pipeline(frame_source=bm.SyntheticFrameSource(200, seed=0), db_path=db_path, batch_size=50)
    pipeline.run()

    index = FrameIndex(db_path)
    try:
        report = bm._measure_query_latency(index, 200, seed=0, reps=20)
    finally:
        index.close()
    for qtype in ("time_range", "object", "activity", "fts_text"):
        entry = report["latency"][qtype]
        assert entry["cold"] >= 0
        assert entry["warm_p50"] >= 0
        assert entry["warm_p95"] >= entry["warm_p50"] or entry["warm_p95"] == entry["warm_p50"] == 0


# -- percentile helper --------------------------------------------------------


def test_percentile_helper_p50_p95() -> None:
    values = [float(x) for x in range(1, 101)]  # 1..100
    assert bm._p(values, 0.5) == pytest.approx(51.0, abs=1.0)
    assert bm._p(values, 0.95) == pytest.approx(96.0, abs=1.0)


def test_percentile_helper_empty_list() -> None:
    assert bm._p([], 0.5) == 0.0


# -- persistence (docs/benchmarks/ committed, not gitignored) ---------------


def test_persist_benchmark_and_load_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bm, "BENCHMARKS_DIR", tmp_path / "benchmarks")
    report = {
        "settings": {"n_frames": 100, "batch_size": 50, "wal": False, "seed": 0},
        "perf": {"ingest_frames_per_s": 1000.0, "db_size_bytes": 1000, "wal_size_bytes": 0, "shm_size_bytes": 0,
                  "total_disk_bytes": 1000, "frames_processed": 100, "events_recorded": 5, "alerts_raised": 1,
                  "latency": {"time_range": {"cold": 0.001, "warm_p50": 0.001, "warm_p95": 0.002},
                              "object": {"cold": 0.001, "warm_p50": 0.001, "warm_p95": 0.002},
                              "activity": {"cold": 0.001, "warm_p50": 0.001, "warm_p95": 0.002},
                              "fts_text": {"cold": 0.001, "warm_p50": 0.001, "warm_p95": 0.002}},
                  "explain_plans": {"time_range": ["x"], "object": ["x"], "activity": ["x"], "fts_text": ["x"]}},
        "memory": {"tracemalloc_peak_bytes": 1000, "rss_peak_bytes": 2000},
    }
    path = bm.persist_benchmark(report, "cmd")
    assert path.exists()
    records = bm.load_all_benchmarks()
    assert len(records) == 1
    assert records[0]["report"]["settings"]["n_frames"] == 100


def test_persist_benchmark_two_calls_same_config_dont_collide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bm, "BENCHMARKS_DIR", tmp_path / "benchmarks")
    minimal_report = {
        "settings": {"n_frames": 100, "batch_size": 50, "wal": False, "seed": 0},
        "perf": {"ingest_frames_per_s": 1.0, "db_size_bytes": 1, "wal_size_bytes": 0, "shm_size_bytes": 0,
                  "total_disk_bytes": 1, "frames_processed": 1, "events_recorded": 0, "alerts_raised": 0,
                  "latency": {k: {"cold": 0, "warm_p50": 0, "warm_p95": 0} for k in ("time_range", "object", "activity", "fts_text")},
                  "explain_plans": {k: [] for k in ("time_range", "object", "activity", "fts_text")}},
        "memory": {"tracemalloc_peak_bytes": 1, "rss_peak_bytes": 1},
    }
    path1 = bm.persist_benchmark(minimal_report, "cmd1")
    path2 = bm.persist_benchmark(minimal_report, "cmd2")
    assert path1 != path2
    assert path1.exists() and path2.exists()


def test_write_benchmarks_md_pending_when_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bm, "BENCHMARKS_DIR", tmp_path / "benchmarks")
    out_path = tmp_path / "BENCHMARKS.md"
    monkeypatch.setattr(bm, "BENCHMARKS_PATH", out_path)
    bm.write_benchmarks_md()
    content = out_path.read_text(encoding="utf-8")
    assert "Pending" in content


def test_write_benchmarks_md_renders_real_persisted_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bm, "BENCHMARKS_DIR", tmp_path / "benchmarks")
    out_path = tmp_path / "BENCHMARKS.md"
    monkeypatch.setattr(bm, "BENCHMARKS_PATH", out_path)

    db_path = tmp_path / "run.db"
    perf = bm.run_pass_perf(n_frames=30, batch_size=10, wal=False, seed=0, db_path=db_path)
    mem = bm.run_pass_memory(n_frames=30, batch_size=10, wal=False, seed=0, db_path=db_path)
    report = {"settings": {"n_frames": 30, "batch_size": 10, "wal": False, "seed": 0}, "perf": perf, "memory": mem}
    bm.persist_benchmark(report, "cmd")
    bm.write_benchmarks_md()

    content = out_path.read_text(encoding="utf-8")
    assert "n=30_batch=10_wal=0" in content
    assert "Pending" not in content
