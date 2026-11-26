"""Experiment harness (Part 9): rule-based analyzer vs. the optional BLIP
VLM analyzer (and, with --clip, CLIP zero-shot classification) on two
dimensions. Every real-clip run is persisted as its own timestamped file
under docs/experiments/, keyed by its configuration (downscale/prompt/
crop/tiles); docs/EXPERIMENTS.md is always *regenerated* from the latest
persisted result **per configuration**, so running one mode (e.g.
--tiles 2x2) never erases another's last recorded result (e.g. a plain
full-frame run) the way plain overwriting used to.

(a) tests/data/heldout_descriptions.json -- text only. BLIP/CLIP are not
    applicable (no images in this set); reports the rule-based
    analyzer's own precision/recall, explicitly labeled "dev held-out
    (seen by the assistant during Part 3 development)" -- this is NOT a
    blind test set, and the report says so rather than implying it is.
(b) a real video clip + your own hand-labeled JSON (requires --video and
    --labels). BLIP always runs; CLIP only with --clip. Per-field
    accuracy is computed only over fields actually present (non-null) in
    each label entry; `label: null` is a strict true-negative check --
    entries with a "difficulty" tag (e.g. "occluded") are scored in their
    own section and never treated as true negatives. "Coverage" (how many
    label timestamps had a sampled frame nearby) is reported separately
    from scoring failures. Latency excludes model load time and the
    first (warm-up) call entirely (both affected by first-download/disk-
    cache effects and not representative of steady state) -- only the
    reported "warm" per-frame average is ever persisted or shown.

Usage:
    python scripts/compare_analyzers.py                      # (a) only
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \\
        --labels tests/data/vlm_labels.json [--fps 1.0] [--max-frames 60] \\
        [--downscale 0.5] [--cache-dir data/videos/.caption_cache] \\
        [--prompt TEXT | --no-prompt] [--crop x0,y0,x1,y1] \\
        [--tiles RxC] [--clip]

    # downscale {0.5, 1.0} x prompt {default, none} ablation, one command:
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \\
        --labels tests/data/vlm_labels.json --ablation

    # the 4-configuration comparison table (run each once, in any order --
    # each persists its own result; EXPERIMENTS.md always shows all of them):
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --crop 0.25,0.25,0.75,0.75 --clip
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 2x2 --clip
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 3x2 --clip
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
import shlex
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

HELDOUT_PATH = REPO_ROOT / "tests" / "data" / "heldout_descriptions.json"
EXPERIMENTS_PATH = REPO_ROOT / "docs" / "EXPERIMENTS.md"
EXPERIMENTS_DIR = REPO_ROOT / "docs" / "experiments"

# guarantees a unique, strictly-increasing filename suffix per persist_run()
# call within this process -- time.monotonic_ns() was tried first but ties
# on this machine's actual clock resolution for two fast back-to-back calls
# (e.g. --ablation's own combos), which a plain counter cannot.
_persist_run_counter = itertools.count()

_SCORED_FIELDS = ("color", "vehicle_type", "activity")


# -- (a) text dimension -------------------------------------------------------


def run_text_dimension() -> dict[str, Any]:
    """Rule-based analyzer accuracy on tests/data/heldout_descriptions.json.
    No VLM import at all -- this dimension never needs requirements-vlm.txt.
    """
    from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer
    from dsa.models import Frame, Telemetry

    analyzer = RuleBasedAnalyzer()
    entries = json.loads(HELDOUT_PATH.read_text(encoding="utf-8"))
    tp = fp = fn = 0
    for i, entry in enumerate(entries, start=1):
        telemetry = Telemetry(
            timestamp="00:00:00", location=entry["location"], lat=0.0, lon=0.0, altitude=0.0, battery=90.0
        )
        frame = Frame(frame_id=i, timestamp="00:00:00", telemetry=telemetry, description=entry["description"])
        actual = analyzer.analyze(frame)
        remaining = list(actual)
        for exp in entry["expected"]:
            found = next((a for a in remaining if a.label == exp["label"] and a.zone == exp["zone"]), None)
            if found is not None:
                tp += 1
                remaining.remove(found)
            else:
                fn += 1
        fp += len(remaining)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return {"n": len(entries), "tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall}


# -- (b) real clip dimension --------------------------------------------------


def _nearest_frame(frames: list[Any], target_seconds: float, tolerance_seconds: float) -> Any | None:
    from dsa.models import timestamp_to_seconds

    best = None
    best_diff = tolerance_seconds + 1
    for frame in frames:
        diff = abs(timestamp_to_seconds(frame.timestamp) - target_seconds)
        if diff < best_diff:
            best_diff = diff
            best = frame
    # a tiny epsilon guards the exact-boundary case (e.g. target_seconds
    # compared against frame_id / fps can land a hair past tolerance_seconds
    # due to ordinary float imprecision, not a real mismatch)
    return best if best_diff <= tolerance_seconds + 1e-9 else None


def _score_label_entry(detections: list[Any], label_entry: dict[str, Any]) -> dict[str, bool]:
    """Scores one label entry against a frame's detections. Only fields
    actually present (and non-null) in `label_entry` are scored -- a
    `null`/omitted color, for example, is never counted right or wrong.
    `label: null` is a strict true-negative check (nothing at all should
    be detected) -- callers must never route a `difficulty`-tagged entry
    here expecting null semantics; that combination isn't meaningful and
    isn't specially handled.
    """
    expected_label = label_entry.get("label")
    if expected_label is None:
        return {"label": len(detections) == 0}

    match = next((d for d in detections if d.label == expected_label), None)
    result = {"label": match is not None}
    if match is None:
        return result
    for field in _SCORED_FIELDS:
        if label_entry.get(field) is not None:
            result[field] = match.attributes.get(field) == label_entry[field]
    return result


def _score_entries(
    entries: list[dict[str, Any]],
    all_frames: list[Any],
    detections_by_frame: dict[int, list[Any]],
    captions_by_frame: dict[int, tuple[str, str]],
    sample_interval: float,
) -> dict[str, Any]:
    """Scores one group of label entries (either the "standard" set or
    one difficulty bucket). Coverage (did a label's timestamp have a
    nearby sampled frame at all) is tracked separately from scoring
    failures -- a missing frame is a sampling/coverage gap, not a model
    mistake, and must not be reported as one.
    """
    field_hits: dict[str, int] = {}
    field_totals: dict[str, int] = {}
    null_checked = 0
    null_correct = 0
    matched = 0
    unmatched_entries: list[dict[str, Any]] = []
    failures: list[str] = []

    for entry in entries:
        frame = _nearest_frame(all_frames, float(entry["t"]), tolerance_seconds=sample_interval / 2)
        if frame is None:
            unmatched_entries.append(entry)
            continue
        matched += 1
        detections = detections_by_frame[frame.frame_id]
        scores = _score_label_entry(detections, entry)
        for field, correct in scores.items():
            field_totals[field] = field_totals.get(field, 0) + 1
            if correct:
                field_hits[field] = field_hits.get(field, 0) + 1
            else:
                raw, cleaned = captions_by_frame[frame.frame_id]
                failures.append(
                    f"t={entry['t']} (frame {frame.frame_id}): field={field!r} "
                    f"expected={entry.get(field) or entry.get('label')!r} "
                    f"raw_caption={raw!r} cleaned_caption={cleaned!r} note={entry.get('note', '')!r}"
                )
        if entry.get("label") is None:
            null_checked += 1
            if scores.get("label"):
                null_correct += 1

    field_accuracy = {f: (field_hits.get(f, 0) / field_totals[f]) for f in field_totals}
    return {
        "n_entries": len(entries),
        "coverage": {"matched": matched, "total": len(entries), "unmatched": unmatched_entries},
        "field_accuracy": field_accuracy,
        "field_totals": field_totals,
        "null_checked": null_checked,
        "null_correct": null_correct,
        "failures": failures,
    }


def run_real_clip_dimension(
    video_path: Path,
    labels_path: Path,
    fps: float,
    max_frames: int | None,
    downscale: float | None,
    cache_dir: Path | None,
    run_clip: bool,
    prompt: str | None = None,
    crop: tuple[float, float, float, float] | None = None,
    tiles: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """`prompt`: `None` uses VLMAnalyzer's config default; `""` forces
    unconditional captioning (--no-prompt); any other string is used
    as-is (and, if it names a candidate object directly, is a *leading*
    prompt -- see `_leading_prompt_warning`, surfaced by the caller).
    Model load time and the first (warm-up) inference are measured but
    deliberately **excluded** from the returned report's latency figures
    (and never persisted) -- both are skewed by first-download/disk-cache
    effects and aren't representative of steady-state per-frame cost; the
    caller may still want them printed to stdout for its own diagnostics,
    so they're returned alongside under `_debug_only` keys.
    """
    from dsa.analyzer.vlm_analyzer import VLMAnalyzer
    from dsa.video_source import VideoFrameSource

    labels_data = json.loads(labels_path.read_text(encoding="utf-8"))
    label_entries = labels_data["labels"]
    standard_entries = [e for e in label_entries if not e.get("difficulty")]
    difficulty_groups: dict[str, list[dict[str, Any]]] = {}
    for e in label_entries:
        if e.get("difficulty"):
            difficulty_groups.setdefault(e["difficulty"], []).append(e)

    source = VideoFrameSource(video_path, fps=fps, max_frames=max_frames, downscale=downscale)
    vlm = VLMAnalyzer(source, cache_dir=cache_dir, prompt=prompt, crop=crop, tiles=tiles)

    # -- warm-up: separate model load time from inference latency, and
    # exclude the very first (often slower) inference from the averaged
    # stats below -- both measured (for stdout diagnostics only, never
    # persisted/reported), neither silently absorbed into the per-frame
    # numbers.
    import numpy as np

    dummy_image = np.zeros((64, 64, 3), dtype=np.uint8)
    t0 = time.perf_counter()
    vlm.preload()
    blip_load_time = time.perf_counter() - t0
    t0 = time.perf_counter()
    vlm.caption(dummy_image)
    blip_warmup_time = time.perf_counter() - t0

    clip_load_time = None
    clip_warmup_time = None
    if run_clip:
        t0 = time.perf_counter()
        _load_clip_model()
        clip_load_time = time.perf_counter() - t0
        t0 = time.perf_counter()
        _classify_with_clip(dummy_image)
        clip_warmup_time = time.perf_counter() - t0

    # labels actually present in *this clip's* ground truth (standard +
    # difficulty entries alike) -- anything a model reports outside this
    # set is a false positive by construction, e.g. a "person" detection
    # when every real label in the clip is "vehicle."
    ground_truth_labels = {e["label"] for e in label_entries if e.get("label") is not None}

    all_frames: list[Any] = []
    detections_by_frame: dict[int, list[Any]] = {}
    captions_by_frame: dict[int, tuple[str, str]] = {}
    blip_latencies: list[float] = []
    blip_fp_count = 0
    clip_results: dict[int, tuple[str | None, float]] = {}
    clip_posthoc_results: dict[int, tuple[str | None, float]] = {}
    clip_latencies: list[float] = []
    clip_fp_count = 0
    clip_posthoc_fp_count = 0

    sample_interval = 1.0 / fps
    for frame in source.frames():
        image = source.get_image(frame.frame_id)
        was_cached = vlm.is_fully_cached(image)

        t0 = time.perf_counter()
        detections = vlm.analyze(frame)
        elapsed = time.perf_counter() - t0
        if not was_cached:
            blip_latencies.append(elapsed)

        all_frames.append(frame)
        detections_by_frame[frame.frame_id] = detections
        captions_by_frame[frame.frame_id] = vlm.caption_raw_and_cleaned(image)
        if any(d.label not in ground_truth_labels for d in detections):
            blip_fp_count += 1

        if run_clip:
            t0 = time.perf_counter()
            tile_scores = _clip_tile_scores(image, tiles, crop)
            clip_latencies.append(time.perf_counter() - t0)
            clip_label, clip_score = _aggregate_max_per_candidate(tile_scores)
            clip_results[frame.frame_id] = (clip_label, clip_score)
            if clip_label is not None and clip_label not in ground_truth_labels:
                clip_fp_count += 1
            if tiles is not None:
                posthoc_label, posthoc_score = _aggregate_any_tile_argmax(tile_scores)
                clip_posthoc_results[frame.frame_id] = (posthoc_label, posthoc_score)
                if posthoc_label is not None and posthoc_label not in ground_truth_labels:
                    clip_posthoc_fp_count += 1

    standard_report = _score_entries(standard_entries, all_frames, detections_by_frame, captions_by_frame, sample_interval)
    difficulty_reports = {
        tag: _score_entries(entries, all_frames, detections_by_frame, captions_by_frame, sample_interval)
        for tag, entries in difficulty_groups.items()
    }

    def _label_accuracy(results: dict[int, tuple[str | None, float]]) -> tuple[float | None, int]:
        hits = totals = 0
        for entry in standard_entries:
            if entry.get("label") is None:
                continue
            frame = _nearest_frame(all_frames, float(entry["t"]), tolerance_seconds=sample_interval / 2)
            if frame is None:
                continue
            totals += 1
            label, _ = results.get(frame.frame_id, (None, 0.0))
            if label == entry["label"]:
                hits += 1
        return (hits / totals if totals else None), totals

    clip_label_accuracy, clip_label_n = (_label_accuracy(clip_results) if run_clip else (None, None))
    clip_posthoc_accuracy, clip_posthoc_n = (
        _label_accuracy(clip_posthoc_results) if (run_clip and tiles is not None) else (None, None)
    )

    blip_latency_avg = (sum(blip_latencies) / len(blip_latencies)) if blip_latencies else None
    clip_latency_avg = (sum(clip_latencies) / len(clip_latencies)) if (run_clip and clip_latencies) else None

    return {
        "n_frames": len(all_frames),
        "n_labels": len(label_entries),
        "standard": standard_report,
        "difficulty": difficulty_reports,
        "blip_warm_latency_avg": blip_latency_avg,
        "blip_warm_latency_n": len(blip_latencies),
        "clip_label_accuracy": clip_label_accuracy,
        "clip_label_n": clip_label_n,
        "clip_warm_latency_avg": clip_latency_avg,
        "clip_warm_latency_n": len(clip_latencies) if run_clip else None,
        "clip_posthoc_any_tile_argmax": (
            {"label_accuracy": clip_posthoc_accuracy, "label_n": clip_posthoc_n,
             "false_positive": {"count": clip_posthoc_fp_count, "total": len(all_frames)}}
            if (run_clip and tiles is not None) else None
        ),
        "false_positive": {
            "blip": {"count": blip_fp_count, "total": len(all_frames)},
            "clip": {"count": clip_fp_count, "total": len(all_frames)} if run_clip else None,
        },
        "prompt_used": prompt,
        "crop_used": crop,
        "tiles_used": tiles,
        # diagnostics only -- never persisted, never shown in EXPERIMENTS.md
        # (first-download/disk-cache effects make these non-representative)
        "_debug_only": {
            "blip_load_time": blip_load_time,
            "blip_warmup_time": blip_warmup_time,
            "clip_load_time": clip_load_time,
            "clip_warmup_time": clip_warmup_time,
        },
    }


# -- CLIP (optional, --clip) ----------------------------------------------

_CLIP_CANDIDATES: list[tuple[str, str | None]] = [
    ("a photo of a person", "person"),
    ("a photo of a vehicle", "vehicle"),
    ("an empty scene with no person or vehicle", None),
]
_clip_model: Any = None
_clip_processor: Any = None


def _load_clip_model(model_name: str = "openai/clip-vit-base-patch32", device: str = "cpu") -> None:
    global _clip_model, _clip_processor
    if _clip_model is not None:
        return
    from transformers import CLIPModel, CLIPProcessor  # lazy: requirements-vlm.txt

    _clip_processor = CLIPProcessor.from_pretrained(model_name)
    _clip_model = CLIPModel.from_pretrained(model_name).to(device)


def _clip_scores_for_image(image: Any, device: str) -> dict[str | None, float]:
    """One image's softmax score per candidate label (not just the
    argmax) -- the caller combines these across tiles."""
    from PIL import Image

    prompts = [c[0] for c in _CLIP_CANDIDATES]
    pil_image = Image.fromarray(image).convert("RGB")
    inputs = _clip_processor(text=prompts, images=pil_image, return_tensors="pt", padding=True).to(device)
    outputs = _clip_model(**inputs)
    probs = outputs.logits_per_image.softmax(dim=1)[0]
    return {label: float(probs[i].item()) for i, (_, label) in enumerate(_CLIP_CANDIDATES)}


def _clip_tile_scores(
    image: Any,
    tiles: tuple[int, int] | None,
    crop: tuple[float, float, float, float] | None,
    model_name: str = "openai/clip-vit-base-patch32",
    device: str = "cpu",
) -> list[dict[str | None, float]]:
    """One score dict per tile (a single-element list if `tiles` is
    None) -- computed once per frame and shared by both aggregation
    strategies below, so comparing them costs no extra model calls."""
    from dsa.analyzer.vlm_analyzer import _apply_crop, _split_tiles

    _load_clip_model(model_name, device)
    base_image = _apply_crop(image, crop)
    pieces = _split_tiles(base_image, tiles) if tiles is not None else [base_image]
    return [_clip_scores_for_image(piece, device) for piece in pieces]


def _aggregate_max_per_candidate(tile_scores: list[dict[str | None, float]]) -> tuple[str | None, float]:
    """Primary aggregation: per candidate label, the max score observed
    across all tiles -- so a vehicle visible in just one tile of a busy
    frame isn't diluted by the other, empty tiles -- then whichever
    candidate's per-tile-max is highest overall. With a single tile
    (no --tiles), this is just that tile's own argmax."""
    best_scores: dict[str | None, float] = {label: 0.0 for _, label in _CLIP_CANDIDATES}
    for scores in tile_scores:
        for label, score in scores.items():
            if score > best_scores[label]:
                best_scores[label] = score
    best_label = max(best_scores, key=best_scores.get)  # type: ignore[arg-type]
    return best_label, best_scores[best_label]


def _aggregate_any_tile_argmax(tile_scores: list[dict[str | None, float]]) -> tuple[str | None, float]:
    """**Post-hoc, exploratory** alternative aggregation -- designed
    after inspecting this clip's actual results, specifically because a
    confidently-"empty" tile can swamp a weaker but real signal in a
    different tile under the primary (max-per-candidate) aggregation.
    Checks each tile's own argmax, in tile order, and returns the first
    one that names a real object (not the "empty" candidate) -- i.e. "if
    any tile's own best guess is a person/vehicle, believe it," ignoring
    cross-tile score magnitude entirely. This is NOT offered as a
    generalization claim -- it is reported as a clearly separate,
    secondary number precisely because it was shaped by looking at this
    one clip's failures, not derived first and validated after.
    """
    for scores in tile_scores:
        label = max(scores, key=scores.get)  # type: ignore[arg-type]
        if label is not None:
            return label, scores[label]
    last_scores = tile_scores[-1] if tile_scores else {None: 0.0}
    return None, last_scores.get(None, 0.0)


def _classify_with_clip(
    image: Any,
    model_name: str = "openai/clip-vit-base-patch32",
    device: str = "cpu",
    tiles: tuple[int, int] | None = None,
    crop: tuple[float, float, float, float] | None = None,
) -> tuple[str | None, float]:
    """Zero-shot classification over `_CLIP_CANDIDATES`, using the
    primary (max-per-candidate) aggregation -- see `_aggregate_max_per_candidate`.
    """
    tile_scores = _clip_tile_scores(image, tiles, crop, model_name, device)
    return _aggregate_max_per_candidate(tile_scores)


# -- prompt/crop/tiles CLI parsing -------------------------------------------


def _parse_crop(raw: str) -> tuple[float, float, float, float]:
    try:
        parts = tuple(float(p) for p in raw.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--crop must be x0,y0,x1,y1 (floats), got {raw!r}") from exc
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(f"--crop must be exactly 4 comma-separated values, got {raw!r}")
    return parts  # type: ignore[return-value]


def _parse_tiles(raw: str) -> tuple[int, int]:
    m = re.match(r"^(\d+)x(\d+)$", raw.strip())
    if not m:
        raise argparse.ArgumentTypeError(f'--tiles must be "RxC" (e.g. "2x2"), got {raw!r}')
    rows, cols = int(m.group(1)), int(m.group(2))
    if rows < 1 or cols < 1:
        raise argparse.ArgumentTypeError(f"--tiles must have rows,cols >= 1, got {raw!r}")
    return rows, cols


def _leading_prompt_warning(prompt: str | None) -> str | None:
    """A prompt that directly names a candidate object (e.g. "a car") is
    *leading* -- it biases the caption toward that answer rather than
    describing what's actually seen, which would inflate accuracy
    dishonestly if not labeled as such. Checked against this project's
    own vocab (config/vocab.yaml), not a separate hardcoded list.
    """
    if not prompt:
        return None
    from dsa.agent.config import load_vocab_terms

    vocab = load_vocab_terms()
    candidate_words = {w.lower() for w in (*vocab.vehicle_keywords, *vocab.person_keywords, *vocab.makes_models)}
    words = set(re.findall(r"[a-z]+", prompt.lower()))
    if words & candidate_words:
        return (
            f'NOTE: prompt {prompt!r} names a candidate object directly and is a LEADING prompt -- '
            "it biases captions toward that answer rather than describing what's actually seen. "
            "Any accuracy numbers using it must be labeled as using a leading prompt, not compared "
            "directly against a neutral-prompt or no-prompt run."
        )
    return None


# -- persistence: one timestamped file per run, regenerate EXPERIMENTS.md
# from the latest file per CONFIGURATION, so running one mode never
# erases the last recorded result for a different one. ----------------------


def _geometry_label(crop: tuple[float, float, float, float] | None, tiles: tuple[int, int] | None) -> str:
    if tiles is not None:
        return f"tiles_{tiles[0]}x{tiles[1]}"
    if crop is not None:
        return "crop_" + "-".join(f"{v:g}" for v in crop)
    return "full_frame"


def _config_key(settings: dict[str, Any]) -> str:
    prompt_label = "none" if settings["prompt"] == "" else ("custom" if settings["prompt"] else "default")
    geometry = _geometry_label(settings.get("crop"), settings.get("tiles"))
    return f"downscale={settings.get('downscale')}_prompt={prompt_label}_{geometry}"


def persist_run(report: dict[str, Any], settings: dict[str, Any], command: str) -> Path:
    EXPERIMENTS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    record = {
        "timestamp": timestamp,
        "command": command,
        "settings": settings,
        "report": {k: v for k, v in report.items() if k != "_debug_only"},  # load/warmup never persisted
    }
    key = _config_key(settings)
    safe_key = re.sub(r"[^a-zA-Z0-9_=.-]", "_", key)
    safe_ts = re.sub(r"[^a-zA-Z0-9_.-]", "-", timestamp)
    # a strictly-increasing per-process counter, zero-padded so it still
    # sorts correctly as a plain string, as a tiebreaker -- two runs of
    # the SAME configuration landing in the same wall-clock tick
    # (observed for real on this machine's clock resolution -- even
    # time.monotonic_ns() ties for two fast back-to-back calls here)
    # would otherwise produce filenames that either collide outright
    # (clobbering the earlier record) or sort in no reliable order
    # relative to each other. Sorting filenames (what
    # load_latest_per_config/_group_records_by_config actually do)
    # reproduces true write order even when `timestamp` itself ties.
    seq = f"{next(_persist_run_counter):010d}"
    path = EXPERIMENTS_DIR / f"{safe_ts}-{seq}__{safe_key}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def load_latest_per_config() -> dict[str, dict[str, Any]]:
    """{config_key: record}, keeping only the most recently persisted run
    for each configuration -- this is what lets `--tiles 2x2` and a plain
    full-frame run coexist in EXPERIMENTS.md instead of one erasing the
    other. Relies on `sorted(glob(...))` giving filenames in true write
    order (see `persist_run`'s monotonic suffix) rather than comparing
    `record["timestamp"]` strings directly -- two records can carry the
    exact same wall-clock timestamp (observed for real on this machine's
    clock resolution), which would make a string comparison pick between
    them arbitrarily.
    """
    if not EXPERIMENTS_DIR.exists():
        return {}
    latest: dict[str, dict[str, Any]] = {}
    for path in sorted(EXPERIMENTS_DIR.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        latest[_config_key(record["settings"])] = record  # later in filename order always wins
    return latest


def _group_records_by_config() -> dict[str, list[dict[str, Any]]]:
    """Every persisted record, grouped by configuration key, each
    group's records in oldest-to-newest write order (used by the merge
    below -- `load_latest_per_config` above stays a simple, separate
    "just the newest file" primitive for anything that genuinely wants
    that). Relies on `sorted(glob(...))` for true write order rather
    than re-sorting by `record["timestamp"]` -- see `load_latest_per_config`'s
    docstring for why that string can tie between two real records.
    """
    if not EXPERIMENTS_DIR.exists():
        return {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(EXPERIMENTS_DIR.glob("*.json")):  # already oldest -> newest
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        groups.setdefault(_config_key(record["settings"]), []).append(record)
    return groups


# fields that can be genuinely, operationally absent on a given run of a
# configuration that HAS been run before with that field present -- e.g.
# CLIP simply wasn't invoked this time (--ablation never runs it), or
# every BLIP call was a cache hit. Each pair's first field is the gate:
# if it's None, that run contributed nothing for either field, and the
# merge falls back to the latest *earlier* run where it wasn't None.
_PAIRED_MERGE_FIELDS = [
    ("blip_warm_latency_avg", "blip_warm_latency_n"),
    ("clip_label_accuracy", "clip_label_n"),
    ("clip_warm_latency_avg", "clip_warm_latency_n"),
]


def _merge_config_group(group: list[dict[str, Any]]) -> dict[str, Any]:
    """One merged view of every run ever persisted for one
    configuration (oldest to newest). BLIP's own analysis (standard/
    difficulty/false_positive.blip/coverage/n_frames/...) always comes
    from the single latest run -- BLIP always runs, so none of that is
    ever operationally missing, and mixing two different runs' BLIP
    output would misleadingly blend two separate executions. CLIP's
    numbers and BLIP's own warm latency *can* be operationally absent on
    a given run without that meaning the metric was never measured --
    for those (`_PAIRED_MERGE_FIELDS` plus the post-hoc CLIP aggregation
    and `false_positive.clip`), the latest non-null value across the
    *whole* group wins, so e.g. a later --ablation run of the same
    configuration (CLIP never invoked) can't erase an earlier --clip
    run's real CLIP measurement. `_merge_sources` records which run's
    timestamp each merged field actually came from; `_merge_carried_forward`
    says, per field, whether that source is NOT the group's own latest
    run -- tracked by position in `group`, not by comparing timestamp
    strings, since two real runs can share an identical wall-clock
    timestamp on a clock with coarse resolution (observed on this
    machine), which would make a string-equality check unreliable.
    """
    merged = dict(group[-1])
    merged["report"] = dict(group[-1]["report"])
    merged_fp = dict(merged["report"].get("false_positive") or {})
    source_index: dict[str, int] = {}
    latest_index = len(group) - 1

    for i, record in enumerate(group):
        report = record["report"]
        for avg_field, n_field in _PAIRED_MERGE_FIELDS:
            value = report.get(avg_field)
            if value is not None:
                merged["report"][avg_field] = value
                merged["report"][n_field] = report.get(n_field)
                source_index[avg_field] = i
        posthoc = report.get("clip_posthoc_any_tile_argmax")
        if posthoc is not None:
            merged["report"]["clip_posthoc_any_tile_argmax"] = posthoc
            source_index["clip_posthoc_any_tile_argmax"] = i
        clip_fp = (report.get("false_positive") or {}).get("clip")
        if clip_fp is not None:
            merged_fp["clip"] = clip_fp
            source_index["false_positive.clip"] = i

    merged["report"]["false_positive"] = merged_fp
    merged["_merge_sources"] = {field: group[i]["timestamp"] for field, i in source_index.items()}
    merged["_merge_carried_forward"] = {field: (i != latest_index) for field, i in source_index.items()}
    merged["_merged_from"] = [r["timestamp"] for r in group]
    return merged


def load_merged_per_config() -> dict[str, dict[str, Any]]:
    """{config_key: merged_record} -- what `docs/EXPERIMENTS.md` is
    actually built from (see `_merge_config_group`'s docstring for why
    this isn't just `load_latest_per_config`)."""
    return {key: _merge_config_group(group) for key, group in _group_records_by_config().items()}


# -- ablation: downscale {0.5, 1.0} x prompt {default, none} ----------------


def run_ablation(
    video_path: Path, labels_path: Path, fps: float, max_frames: int | None, cache_dir: Path | None, crop: tuple[float, float, float, float] | None, command: str
) -> list[dict[str, Any]]:
    """Runs (and persists, same as any other configuration) all 4
    downscale x prompt combinations -- each becomes its own row in
    EXPERIMENTS.md's configuration table alongside any crop/tiles runs
    recorded on other occasions, via the same persist_run/
    load_merged_per_config mechanism everything else uses. Since
    run_clip is always False here, a run of this same configuration's
    CLIP numbers from an earlier --clip run are preserved by the merge,
    never erased by this one."""
    # `prompt=None` (not the resolved default text) is deliberate here --
    # it's what makes an ablation "default" row collapse into the same
    # `_config_key()` as a plain run that also didn't pass --prompt;
    # `VLMAnalyzer`/`run_real_clip_dimension` already resolve `None` to
    # config/vlm.yaml's default prompt internally.
    combos = [(0.5, None, "default"), (0.5, "", "none"), (1.0, None, "default"), (1.0, "", "none")]
    rows = []
    for downscale, prompt, prompt_label in combos:
        report = run_real_clip_dimension(
            video_path, labels_path, fps, max_frames, downscale, cache_dir, run_clip=False, prompt=prompt, crop=crop
        )
        settings = {
            "downscale": downscale, "prompt": prompt, "crop": crop, "tiles": None, "fps": fps, "max_frames": max_frames,
        }
        persist_run(report, settings, command)
        rows.append({
            "downscale": downscale,
            "prompt_label": prompt_label,
            "label_accuracy": report["standard"]["field_accuracy"].get("label"),
            "report": report,
        })
    return rows


# -- report generation ---------------------------------------------------------

_CLIP_VS_BLIP_SECTION = """## CLIP vs. BLIP

**BLIP** (`Salesforce/blip-image-captioning-base`, used by `VLMAnalyzer`)
*generates* a free-text caption for an image -- "a blue truck parked in
a garage" -- which this project then runs through the exact same
rule-based vocabulary extraction (`RuleBasedAnalyzer`) used for scenario-
JSON text. This fits here specifically because the rest of the pipeline
(Context Memory, AlertEngine, FrameIndex, the agent) already operates on
free text, not on a fixed label set.

**CLIP** (`openai/clip-vit-base-patch32`, used only by `--clip` in this
harness, not wired into the live pipeline) does *zero-shot
classification/retrieval*: it scores an image against a small set of
candidate text prompts you supply ("a photo of a person", "a photo of a
vehicle", ...) and returns the best-scoring one -- it never generates
free text. That makes it a poor fit for *this* project's downstream
vocabulary-extraction step (there's no caption to extract color/make/
model/activity from), but a potentially faster, simpler fit for a
narrower question this project doesn't actually need answered here: "is
there a person or a vehicle in this frame, yes or no" -- e.g. as a cheap
pre-filter before running BLIP only on frames CLIP flags as non-empty.
With `--tiles`, CLIP classifies each tile and takes the per-candidate
**max** score across tiles, so one small vehicle in an otherwise empty
frame isn't diluted into a low whole-frame score.

**When each fits:** BLIP (or any captioning model) when you need
structured attributes (color, make/model, activity) out of what's
described, which is this project's whole point. CLIP (or any zero-shot
classifier) when the question is closed-set membership against a small,
fixed list of candidates and you don't need a description at all.

**Measured numbers only** -- no invented ones. BLIP's/CLIP's numbers
below come only from an actual `--video`/`--clip` run of this script (or
are marked pending) -- never run proactively by the assistant without
being asked, regardless of what's installed in a given environment.
"""

_RISKS_SECTION = """## Risks

1. **Model download size.** `Salesforce/blip-image-captioning-base` and
   `openai/clip-vit-base-patch32` are well-known public Hugging Face
   models; their approximate sizes are documented on their own model
   cards. This harness never triggers or measures the download itself --
   record your actual `pip install -r requirements-vlm.txt` + model
   download size from your own run.
2. **CPU latency.** Measured directly in this harness
   (`time.perf_counter()` around each real, non-cached caption/
   classification call). Model load time and the first (warm-up) call
   are measured for stdout diagnostics only and are **never** persisted
   or shown here -- both are dominated by first-download/disk-cache
   effects (a first-ever run downloads/decompresses a multi-GB model;
   every run after that loads from local disk cache), so they aren't
   comparable numbers across runs or environments. Only the steady-state
   "warm" per-frame average (over non-cached calls after warm-up) is ever
   reported.
3. **Caption-to-vocab mismatch.** BLIP's phrasing may not match
   `config/vocab.yaml`'s synonym tables, and separately, BLIP (and CLIP)
   have no way to know a real property's zone names at all --
   `VideoFrameSource` gives every sampled frame the same synthetic
   placeholder location, so zone-based alert rules aren't meaningfully
   testable against real video without a real per-segment zone mapping
   (a documented limitation, not a silent assumption -- see
   `docs/ARCHITECTURE.md`). Measured via the per-field accuracy numbers
   below *and* the failure-example list, which shows the raw and cleaned
   caption next to each mismatch so a vocab gap is diagnosable, not just
   a number.
"""

_SAMPLE_SIZE_CAVEAT = (
    "**n is small here -- every number below comes from a single clip and is "
    "exploratory, not a statistically meaningful sample.** Treat differences "
    "between configurations as suggestive, not conclusive, until run on more data.\n"
)


def _format_text_dimension(report: dict[str, Any]) -> str:
    lines = [
        "## (a) Text dimension: rule-based analyzer accuracy",
        "",
        "**`tests/data/heldout_descriptions.json` is dev held-out data --",
        "seen by the assistant during Part 3 development (it caught a real",
        "`_fuzzy_normalize` cutoff bug there). This is not a blind test set;",
        "treat the number below as a sanity check, not a generalization claim.**",
        "BLIP/CLIP are not applicable here: there are no images in this set.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Entries | {report['n']} |",
        f"| TP / FP / FN | {report['tp']} / {report['fp']} / {report['fn']} |",
        f"| Precision | {report['precision']:.3f} |",
        f"| Recall | {report['recall']:.3f} |",
        "",
    ]
    return "\n".join(lines)


def _fmt(value: float | None, fmt: str = ".3f") -> str:
    return format(value, fmt) if value is not None else "n/a"


def _format_configuration_table(records: dict[str, dict[str, Any]]) -> str:
    if not records:
        return (
            "## (b) Real clip: configuration comparison\n\n"
            "**Pending** -- run one or more of:\n\n"
            "```\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --crop 0.25,0.25,0.75,0.75 --clip\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 2x2 --clip\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 3x2 --clip\n"
            "```\n\n"
            "Each run persists its own result under docs/experiments/ and is\n"
            "shown here automatically, regardless of order. No numbers are\n"
            "stated here until you paste real output back.\n"
        )
    lines = [
        "## (b) Real clip: configuration comparison",
        "",
        _SAMPLE_SIZE_CAVEAT,
        "| Config | Recorded | Matched | Label acc | Color acc | VType acc | Activity acc | BLIP latency (warm) | BLIP FP | CLIP label acc | CLIP latency (warm) | CLIP FP |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for key in sorted(records):
        record = records[key]
        report = record["report"]
        std = report["standard"]
        fa = std["field_accuracy"]
        cov = std["coverage"]
        fp = report.get("false_positive", {})
        blip_fp = fp.get("blip")
        clip_fp = fp.get("clip")
        blip_fp_str = f"{blip_fp['count']} of {blip_fp['total']} frames" if blip_fp else "n/a"
        clip_fp_str = f"{clip_fp['count']} of {clip_fp['total']} frames" if clip_fp else "n/a"
        lines.append(
            f"| `{key}` | {record['timestamp']} | {cov['matched']}/{cov['total']} | "
            f"{_fmt(fa.get('label'))} | {_fmt(fa.get('color'))} | {_fmt(fa.get('vehicle_type'))} | {_fmt(fa.get('activity'))} | "
            f"{_fmt(report.get('blip_warm_latency_avg'))} | {blip_fp_str} | "
            f"{_fmt(report.get('clip_label_accuracy'))} | {_fmt(report.get('clip_warm_latency_avg'))} | {clip_fp_str} |"
        )
        posthoc = report.get("clip_posthoc_any_tile_argmax")
        if posthoc:
            posthoc_fp = posthoc["false_positive"]
            posthoc_fp_str = f"{posthoc_fp['count']} of {posthoc_fp['total']} frames"
            lines.append(
                f"| `{key}` -- post-hoc any-tile (**exploratory**) | -- | -- | "
                f"-- | -- | -- | -- | -- | -- | {_fmt(posthoc['label_accuracy'])} | -- | {posthoc_fp_str} |"
            )
    lines.append("")
    lines.append(
        '"BLIP FP"/"CLIP FP" = sampled frames where a label *not present anywhere in this '
        "clip's ground truth* was detected (e.g. a \"person\" detection when every real label "
        'in the clip is "vehicle"). "n/a" means that model wasn\'t run for that configuration, '
        'not that it had zero false positives. The "post-hoc any-tile" row (only for `--tiles` '
        'configs that ran `--clip`) is a secondary, exploratory CLIP aggregation -- see Limitations.'
    )
    lines.append("")

    for key in sorted(records):
        record = records[key]
        report = record["report"]
        lines.append(f"### `{key}`")
        lines.append(f"Command (latest run of this configuration): `{record['command']}`")
        sources = record.get("_merge_sources", {})
        is_carried = record.get("_merge_carried_forward", {})
        carried_forward = {field: sources[field] for field, carried in is_carried.items() if carried}
        if carried_forward:
            lines.append(
                "Carried forward from an earlier run of this same configuration (not "
                "measured by the latest run above, but not erased either): "
                + "; ".join(f"`{field}` from {ts}" for field, ts in sorted(carried_forward.items()))
                + "."
            )
        lines.append("")
        std = report["standard"]
        if std["coverage"]["unmatched"]:
            lines.append(f"Unmatched (no sampled frame nearby): {[e['t'] for e in std['coverage']['unmatched']]}")
        if std["failures"]:
            lines.append(f"Failure examples ({len(std['failures'])}):")
            lines.extend(f"- {f}" for f in std["failures"])
        for tag, group in report["difficulty"].items():
            fa = group["field_accuracy"]
            lines.append(
                f'Difficulty "{tag}": matched {group["coverage"]["matched"]}/{group["coverage"]["total"]}, '
                f"label acc {_fmt(fa.get('label'))} (never a true-negative check)."
            )
            if group["failures"]:
                lines.extend(f"- {f}" for f in group["failures"])
        posthoc = report.get("clip_posthoc_any_tile_argmax")
        if posthoc:
            lines.append(
                '**Post-hoc, exploratory** CLIP aggregation ("any-tile argmax", row above -- '
                "designed after inspecting this clip's results, NOT a generalization claim; "
                "see `docs/ARCHITECTURE.md`), reported separately, never averaged into the "
                "primary max-per-candidate row."
            )
        lines.append("")
    return "\n".join(lines)


def _recall_fp_tradeoff_sentence(records: dict[str, dict[str, Any]]) -> str | None:
    """One measured-only sentence comparing label accuracy (as a recall
    proxy, since most ground-truth entries here are positive -- "vehicle")
    against the BLIP false-positive rate across recorded configurations --
    numbers pulled directly from the configuration table, nothing new
    computed. Returns None with fewer than 2 usable configs (nothing to
    compare)."""
    rows = []
    for key, record in records.items():
        report = record["report"]
        acc = report["standard"]["field_accuracy"].get("label")
        fp = report.get("false_positive", {}).get("blip")
        if acc is not None and fp and fp["total"]:
            rows.append((key, acc, fp["count"], fp["total"], fp["count"] / fp["total"]))
    if len(rows) < 2:
        return None
    best_acc = max(rows, key=lambda r: r[1])
    best_fp = min(rows, key=lambda r: r[4])
    if best_acc[0] == best_fp[0]:
        return (
            f"Measured recall/false-positive trade-off: `{best_acc[0]}` has both the highest "
            f"label accuracy ({best_acc[1]:.3f}) and the lowest BLIP false-positive rate "
            f"({best_acc[2]} of {best_acc[3]} frames) among recorded configurations -- no "
            f"trade-off observed here."
        )
    return (
        f"Measured recall/false-positive trade-off: `{best_acc[0]}` has the highest label "
        f"accuracy ({best_acc[1]:.3f}) but a BLIP false-positive rate of {best_acc[2]} of "
        f"{best_acc[3]} frames, while `{best_fp[0]}` has the lowest false-positive rate "
        f"({best_fp[2]} of {best_fp[3]} frames) at a lower label accuracy ({best_fp[1]:.3f}) -- "
        f"in this clip, higher recall did not come free of more false positives."
    )


def _format_findings(records: dict[str, dict[str, Any]]) -> str:
    """Restates only numbers already shown in the configuration table
    above -- no new computation beyond the one trade-off sentence below
    (itself derived only from those same table numbers), just a
    plain-language summary so the comparison doesn't require reading
    every row."""
    if not records:
        return "## Findings\n\n**Pending** -- no real-clip configuration has been recorded yet.\n"
    lines = ["## Findings", ""]
    for key in sorted(records):
        report = records[key]["report"]
        std = report["standard"]
        fa = std["field_accuracy"]
        fp = report.get("false_positive", {})
        blip_fp = fp.get("blip")
        parts = [f"label acc {_fmt(fa.get('label'))}"]
        if fa.get("color") is not None:
            parts.append(f"color acc {_fmt(fa.get('color'))}")
        if blip_fp:
            parts.append(f"BLIP FP {blip_fp['count']}/{blip_fp['total']} frames")
        if report.get("clip_label_accuracy") is not None:
            parts.append(f"CLIP label acc {_fmt(report['clip_label_accuracy'])}")
        lines.append(f"- `{key}`: {', '.join(parts)} (matched {std['coverage']['matched']}/{std['coverage']['total']}).")
    tradeoff = _recall_fp_tradeoff_sentence(records)
    if tradeoff:
        lines.append("")
        lines.append(tradeoff)
    lines.append("")
    return "\n".join(lines)


_LIMITATIONS_SECTION = """## Limitations

- **Activity cannot be reliably inferred from a single still frame.**
  "idling" vs. "entering" vs. "parked" often depends on motion across
  frames, which a single BLIP caption of one frame structurally cannot
  capture.
- **Color is frequently absent from BLIP's own captions**, even when
  the vehicle's color is visually obvious -- `Salesforce/blip-image-
  captioning-base` was not trained to reliably report it, so this is a
  limitation of the captioning model itself, not of the rule-extraction
  step downstream.
- **Failures cluster at the last few labelled frames of the clip**, as
  the subject becomes more distant and the scene darker -- a visibility/
  distance limitation of the clip and the model's input resolution, not
  evenly distributed across the whole timeline.
- **n is small: a single clip (9 standard-scored labels).** Every
  number in this document is exploratory, not a statistically
  meaningful sample -- see the caveat repeated above the configuration
  table.
- **The crop rectangle used for any `--crop` run is hand-picked** for
  this specific clip's framing, not learned or validated against a
  held-out clip -- it won't necessarily transfer to a different camera
  angle or property.
"""



def write_experiments_md(text_report: dict[str, Any]) -> None:
    records = load_merged_per_config()
    content = (
        "# Experiments: rule-based vs. VLM analyzers (Part 9)\n\n"
        "Generated by `scripts/compare_analyzers.py`. Every number below "
        "either came from an actual run of this script (persisted under "
        "`docs/experiments/`, latest per configuration), or is explicitly "
        "marked pending -- never invented.\n\n"
        + _format_text_dimension(text_report)
        + "\n"
        + _format_configuration_table(records)
        + "\n"
        + _CLIP_VS_BLIP_SECTION
        + "\n"
        + _format_findings(records)
        + "\n"
        + _LIMITATIONS_SECTION
        + "\n"
        + _RISKS_SECTION
    )
    EXPERIMENTS_PATH.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--video", type=Path, default=None)
    parser.add_argument("--labels", type=Path, default=None)
    parser.add_argument("--fps", type=float, default=1.0)
    parser.add_argument("--max-frames", dest="max_frames", type=int, default=None)
    parser.add_argument("--downscale", type=float, default=None)
    parser.add_argument("--cache-dir", dest="cache_dir", type=Path, default=None)
    parser.add_argument(
        "--no-cache", action="store_true",
        help="Ignore/bypass the on-disk caption cache (use a fresh temporary cache dir for this run only), "
             "so BLIP latency is genuinely re-measured instead of reporting a cache-hit 'n/a'.",
    )
    parser.add_argument("--clip", action="store_true", help="Also run CLIP zero-shot classification side by side with BLIP.")
    parser.add_argument("--prompt", type=str, default=None, help="Conditional caption prompt (default: config/vlm.yaml's).")
    parser.add_argument("--no-prompt", action="store_true", help="Force unconditional captioning (overrides --prompt).")
    parser.add_argument("--crop", type=_parse_crop, default=None, metavar="x0,y0,x1,y1", help="Crop fractions of width/height before captioning.")
    parser.add_argument("--tiles", type=_parse_tiles, default=None, metavar="RxC", help='Split each frame into an RxC grid (e.g. "2x2") before captioning/classifying.')
    parser.add_argument("--ablation", action="store_true", help="Run the downscale{0.5,1.0} x prompt{default,none} ablation (requires --video/--labels).")
    args = parser.parse_args()

    prompt = "" if args.no_prompt else args.prompt
    command = "python " + shlex.join([Path(sys.argv[0]).as_posix(), *sys.argv[1:]])

    temp_cache_dir: Any = None
    if args.no_cache:
        import tempfile

        temp_cache_dir = tempfile.TemporaryDirectory(prefix="dsa_vlm_nocache_")
        cache_dir = Path(temp_cache_dir.name)
        print(f"--no-cache: using a fresh temporary cache dir ({cache_dir}), real captions will be re-measured")
    else:
        cache_dir = args.cache_dir

    print("--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---")
    text_report = run_text_dimension()
    print(
        f"n={text_report['n']} TP={text_report['tp']} FP={text_report['fp']} FN={text_report['fn']} "
        f"precision={text_report['precision']:.3f} recall={text_report['recall']:.3f}"
    )
    print("(dev held-out -- seen by the assistant during development, not a blind result)")

    if args.video is not None and args.labels is not None:
        if args.ablation:
            print("\n--- ABLATION: downscale {0.5, 1.0} x prompt {default, none} ---")
            rows = run_ablation(args.video, args.labels, args.fps, args.max_frames, cache_dir, args.crop, command)
            for row in rows:
                report = row["report"]
                acc = _fmt(report["standard"]["field_accuracy"].get("label"))
                lat = _fmt(report["blip_warm_latency_avg"])
                fp = report["false_positive"]["blip"]
                print(
                    f"  downscale={row['downscale']} prompt={row['prompt_label']}: "
                    f"label_accuracy={acc} warm_latency={lat}s (n/a if fully cached) "
                    f"FP={fp['count']}/{fp['total']}"
                )
            print("  (results persisted; EXPERIMENTS.md regenerated below)")
        else:
            print("\n--- (b) REAL CLIP DIMENSION ---")
            leading = _leading_prompt_warning(prompt)
            if leading:
                print(leading)
            report = run_real_clip_dimension(
                args.video, args.labels, args.fps, args.max_frames, args.downscale, cache_dir, args.clip,
                prompt=prompt, crop=args.crop, tiles=args.tiles,
            )
            debug = report["_debug_only"]
            print(f"frames={report['n_frames']} labels={report['n_labels']}")
            print(f"  [diagnostic only, not persisted] BLIP load={debug['blip_load_time']:.3f}s warm-up={debug['blip_warmup_time']:.3f}s")
            std = report["standard"]
            print(f"  coverage: matched {std['coverage']['matched']} of {std['coverage']['total']}")
            for field, acc in std["field_accuracy"].items():
                print(f"  {field}: {acc:.3f} (n={std['field_totals'][field]})")
            for tag, group in report["difficulty"].items():
                print(f"  [difficulty={tag}] coverage matched {group['coverage']['matched']} of {group['coverage']['total']}")
                for field, acc in group["field_accuracy"].items():
                    print(f"    {field}: {acc:.3f} (n={group['field_totals'][field]})")
            print(f"  BLIP warm latency: {_fmt(report['blip_warm_latency_avg'])}s over {report['blip_warm_latency_n']} call(s)")
            blip_fp = report["false_positive"]["blip"]
            print(f"  BLIP false positives: {blip_fp['count']} of {blip_fp['total']} frames")
            if report["clip_label_accuracy"] is not None:
                print(f"  CLIP label accuracy: {report['clip_label_accuracy']:.3f} (n={report['clip_label_n']})")
                print(f"  CLIP warm latency: {_fmt(report['clip_warm_latency_avg'])}s")
                clip_fp = report["false_positive"]["clip"]
                print(f"  CLIP false positives: {clip_fp['count']} of {clip_fp['total']} frames")
            posthoc = report.get("clip_posthoc_any_tile_argmax")
            if posthoc:
                print(
                    f"  [post-hoc, exploratory] CLIP any-tile-argmax: label accuracy "
                    f"{_fmt(posthoc['label_accuracy'])} (n={posthoc['label_n']}), "
                    f"FP {posthoc['false_positive']['count']} of {posthoc['false_positive']['total']} frames "
                    f"-- designed after seeing this clip's results, not a generalization claim"
                )
            if std["failures"]:
                print(f"  {len(std['failures'])} failure example(s) -- see docs/EXPERIMENTS.md")

            settings = {
                "downscale": args.downscale, "prompt": prompt, "crop": args.crop, "tiles": args.tiles,
                "fps": args.fps, "max_frames": args.max_frames,
            }
            saved_path = persist_run(report, settings, command)
            print(f"\nPersisted {saved_path.relative_to(REPO_ROOT)}")
    elif args.video is not None or args.labels is not None:
        print("\nBoth --video and --labels are required to run dimension (b); skipping it.", file=sys.stderr)

    write_experiments_md(text_report)
    print(f"Wrote {EXPERIMENTS_PATH.relative_to(REPO_ROOT)}")
    if temp_cache_dir is not None:
        temp_cache_dir.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
