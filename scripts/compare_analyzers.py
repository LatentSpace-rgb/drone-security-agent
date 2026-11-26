"""Experiment harness (Part 9): rule-based analyzer vs. the optional BLIP
VLM analyzer (and, with --clip, CLIP zero-shot classification) on two
dimensions, and writes a markdown report to docs/EXPERIMENTS.md -- only
ever from numbers this run actually measured.

(a) tests/data/heldout_descriptions.json -- text only. BLIP/CLIP are not
    applicable (no images in this set); reports the rule-based
    analyzer's own precision/recall, explicitly labeled "dev held-out
    (seen by the assistant during Part 3 development)" -- this is NOT a
    blind test set, and the report says so rather than implying it is.
(b) a real video clip + your own hand-labeled JSON (requires --video and
    --labels). BLIP always runs; CLIP only with --clip. Per-field
    accuracy is computed only over fields actually present (non-null) in
    each label entry; `label: null` is a strict true-negative check (no
    detection expected at all) -- entries with a "difficulty" tag (e.g.
    "occluded") are scored in their own section and never treated as
    true negatives. Reports "coverage" (how many label timestamps had a
    sampled frame nearby) separately from scoring failures. Latency
    excludes model load time and the first (warm-up) call, both reported
    separately, and only ever covers real (non-cached) calls.

Usage:
    python scripts/compare_analyzers.py                      # (a) only
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \\
        --labels tests/data/vlm_labels.json [--fps 1.0] [--max-frames 60] \\
        [--downscale 0.5] [--cache-dir data/videos/.caption_cache] \\
        [--prompt TEXT | --no-prompt] [--crop x0,y0,x1,y1] [--clip]

    # downscale {0.5, 1.0} x prompt {default, none} ablation, one command:
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \\
        --labels tests/data/vlm_labels.json --ablation
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

HELDOUT_PATH = REPO_ROOT / "tests" / "data" / "heldout_descriptions.json"
EXPERIMENTS_PATH = REPO_ROOT / "docs" / "EXPERIMENTS.md"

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
) -> dict[str, Any]:
    """`prompt`: `None` uses VLMAnalyzer's config default; `""` forces
    unconditional captioning (--no-prompt); any other string is used
    as-is (and, if it names a candidate object directly, is a *leading*
    prompt -- see `_leading_prompt_warning`, surfaced by the caller).
    """
    from dsa.analyzer.vlm_analyzer import VLMAnalyzer, _cache_key
    from dsa.video_source import VideoFrameSource

    labels_data = json.loads(labels_path.read_text(encoding="utf-8"))
    label_entries = labels_data["labels"]
    standard_entries = [e for e in label_entries if not e.get("difficulty")]
    difficulty_groups: dict[str, list[dict[str, Any]]] = {}
    for e in label_entries:
        if e.get("difficulty"):
            difficulty_groups.setdefault(e["difficulty"], []).append(e)

    source = VideoFrameSource(video_path, fps=fps, max_frames=max_frames, downscale=downscale)
    vlm = VLMAnalyzer(source, cache_dir=cache_dir, prompt=prompt, crop=crop)

    # -- warm-up: separate model load time from inference latency, and
    # exclude the very first (often slower) inference from the averaged
    # stats below -- both measured, neither silently absorbed into the
    # per-frame numbers.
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

    all_frames: list[Any] = []
    detections_by_frame: dict[int, list[Any]] = {}
    captions_by_frame: dict[int, tuple[str, str]] = {}
    blip_latencies: list[float] = []
    clip_results: dict[int, tuple[str | None, float]] = {}
    clip_latencies: list[float] = []

    sample_interval = 1.0 / fps
    for frame in source.frames():
        image = source.get_image(frame.frame_id)
        key = _cache_key(image, vlm._model_name, vlm._max_new_tokens, vlm._prompt, vlm._crop)
        was_cached = key in vlm._cache

        t0 = time.perf_counter()
        detections = vlm.analyze(frame)
        elapsed = time.perf_counter() - t0
        if not was_cached:
            blip_latencies.append(elapsed)

        all_frames.append(frame)
        detections_by_frame[frame.frame_id] = detections
        captions_by_frame[frame.frame_id] = vlm.caption_raw_and_cleaned(image)

        if run_clip:
            t0 = time.perf_counter()
            clip_label, clip_score = _classify_with_clip(image)
            clip_latencies.append(time.perf_counter() - t0)
            clip_results[frame.frame_id] = (clip_label, clip_score)

    standard_report = _score_entries(standard_entries, all_frames, detections_by_frame, captions_by_frame, sample_interval)
    difficulty_reports = {
        tag: _score_entries(entries, all_frames, detections_by_frame, captions_by_frame, sample_interval)
        for tag, entries in difficulty_groups.items()
    }

    clip_label_hits = 0
    clip_label_totals = 0
    if run_clip:
        for entry in standard_entries:
            if entry.get("label") is None:
                continue
            frame = _nearest_frame(all_frames, float(entry["t"]), tolerance_seconds=sample_interval / 2)
            if frame is None:
                continue
            clip_label_totals += 1
            clip_label, _ = clip_results.get(frame.frame_id, (None, 0.0))
            if clip_label == entry["label"]:
                clip_label_hits += 1

    return {
        "n_frames": len(all_frames),
        "n_labels": len(label_entries),
        "standard": standard_report,
        "difficulty": difficulty_reports,
        "blip_load_time": blip_load_time,
        "blip_warmup_time": blip_warmup_time,
        "blip_latencies": blip_latencies,
        "clip_load_time": clip_load_time,
        "clip_warmup_time": clip_warmup_time,
        "clip_latencies": clip_latencies if run_clip else None,
        "clip_label_accuracy": (clip_label_hits / clip_label_totals) if run_clip and clip_label_totals else None,
        "clip_label_n": clip_label_totals if run_clip else None,
        "prompt_used": prompt,
        "crop_used": crop,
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


def _classify_with_clip(image: Any, model_name: str = "openai/clip-vit-base-patch32", device: str = "cpu") -> tuple[str | None, float]:
    """Zero-shot classification over `_CLIP_CANDIDATES` -- lazy-imported,
    only reachable via --clip. Returns (predicted_label_or_None, score).
    Call `_load_clip_model()` first (separately, so load time can be
    measured apart from inference time) -- this still calls it too, so
    it's safe to call standalone as well.
    """
    _load_clip_model(model_name, device)
    from PIL import Image

    prompts = [c[0] for c in _CLIP_CANDIDATES]
    pil_image = Image.fromarray(image).convert("RGB")
    inputs = _clip_processor(text=prompts, images=pil_image, return_tensors="pt", padding=True).to(device)
    outputs = _clip_model(**inputs)
    probs = outputs.logits_per_image.softmax(dim=1)[0]
    best_idx = int(probs.argmax().item())
    return _CLIP_CANDIDATES[best_idx][1], float(probs[best_idx].item())


# -- prompt/crop CLI parsing -------------------------------------------------


def _parse_crop(raw: str) -> tuple[float, float, float, float]:
    try:
        parts = tuple(float(p) for p in raw.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--crop must be x0,y0,x1,y1 (floats), got {raw!r}") from exc
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(f"--crop must be exactly 4 comma-separated values, got {raw!r}")
    return parts  # type: ignore[return-value]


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


# -- ablation: downscale {0.5, 1.0} x prompt {default, none} ----------------


def run_ablation(
    video_path: Path, labels_path: Path, fps: float, max_frames: int | None, cache_dir: Path | None, crop: tuple[float, float, float, float] | None
) -> list[dict[str, Any]]:
    from dsa.analyzer.vlm_analyzer import load_vlm_config

    default_prompt = load_vlm_config().prompt
    combos = [(0.5, default_prompt, "default"), (0.5, "", "none"), (1.0, default_prompt, "default"), (1.0, "", "none")]
    rows = []
    for downscale, prompt, prompt_label in combos:
        report = run_real_clip_dimension(
            video_path, labels_path, fps, max_frames, downscale, cache_dir, run_clip=False, prompt=prompt, crop=crop
        )
        label_acc = report["standard"]["field_accuracy"].get("label")
        avg_latency = (sum(report["blip_latencies"]) / len(report["blip_latencies"])) if report["blip_latencies"] else None
        rows.append(
            {
                "downscale": downscale,
                "prompt_label": prompt_label,
                "prompt_value": prompt,
                "label_accuracy": label_acc,
                "label_n": report["standard"]["field_totals"].get("label"),
                "avg_latency": avg_latency,
            }
        )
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
   classification call), with model load time and the first (warm-up)
   call measured and reported *separately* from the per-frame averages
   below -- a first-call-includes-load-time average would otherwise
   badly overstate steady-state latency.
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


def _format_score_group(title: str, group_report: dict[str, Any]) -> list[str]:
    lines = [f"### {title}", ""]
    cov = group_report["coverage"]
    lines.append(f"Coverage: matched {cov['matched']} of {cov['total']} label timestamp(s) to a sampled frame.")
    if cov["unmatched"]:
        lines.append(f"  Unmatched (no sampled frame nearby -- a sampling-rate gap, not a model mistake): {[e['t'] for e in cov['unmatched']]}")
    lines.append("")
    if group_report["field_accuracy"]:
        lines.append("| Field | Accuracy | n |")
        lines.append("|---|---|---|")
        for field, acc in group_report["field_accuracy"].items():
            scope = " (given label correctly identified)" if field != "label" else ""
            lines.append(f"| {field}{scope} | {acc:.3f} | {group_report['field_totals'][field]} |")
    if group_report["null_checked"]:
        lines.append(
            f"| label:null true-negative rate | {group_report['null_correct'] / group_report['null_checked']:.3f} | {group_report['null_checked']} |"
        )
    lines.append("")
    if group_report["failures"]:
        lines.append(f"Failure examples ({len(group_report['failures'])}):")
        lines.extend(f"- {f}" for f in group_report["failures"])
        lines.append("")
    return lines


def _format_real_clip_dimension(report: dict[str, Any] | None) -> str:
    if report is None:
        return (
            "## (b) Real clip dimension\n\n"
            "**Pending** -- run this yourself with a real clip + labels:\n\n"
            "```\n"
            "pip install -r requirements-vlm.txt\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 "
            "--labels tests/data/vlm_labels.json --fps 1.0 --max-frames 60 "
            "--downscale 0.5 [--clip]\n"
            "```\n\n"
            "No numbers are stated here until you paste real output back.\n"
        )
    lines = [
        "## (b) Real clip dimension",
        "",
        f"Sampled {report['n_frames']} frame(s) against {report['n_labels']} label entry/entries.",
        f"Prompt used: {report['prompt_used']!r} (`None` = config default, `\"\"` = unconditional/--no-prompt).",
    ]
    leading = _leading_prompt_warning(report["prompt_used"])
    if leading:
        lines.append(leading)
    if report["crop_used"]:
        lines.append(f"Crop used: {report['crop_used']} (fractions of width/height).")
    lines.append("")

    lines.append("### BLIP")
    lines.append(f"Model load time: {report['blip_load_time']:.3f}s (one-time, excluded from latency below).")
    lines.append(f"First (warm-up) inference: {report['blip_warmup_time']:.3f}s (excluded from latency below).")
    if report["blip_latencies"]:
        avg = sum(report["blip_latencies"]) / len(report["blip_latencies"])
        lines.append(f"Latency (warm calls only, cache hits excluded): avg {avg:.3f}s over {len(report['blip_latencies'])} call(s).")
    else:
        lines.append("Latency: every frame was a cache hit this run (no warm model call timed).")
    lines.append("")

    lines.extend(_format_score_group("Standard entries (no difficulty tag)", report["standard"]))
    for tag, group_report in report["difficulty"].items():
        lines.extend(_format_score_group(f'Difficulty: "{tag}" (scored separately, never a true-negative)', group_report))

    if report["clip_label_accuracy"] is not None:
        lines.append(f"### CLIP (`--clip`)")
        lines.append(f"Model load time: {report['clip_load_time']:.3f}s. First (warm-up) inference: {report['clip_warmup_time']:.3f}s.")
        lines.append(f"Label accuracy: {report['clip_label_accuracy']:.3f} (n={report['clip_label_n']}).")
        if report["clip_latencies"]:
            avg = sum(report["clip_latencies"]) / len(report["clip_latencies"])
            lines.append(f"Latency: avg {avg:.3f}s over {len(report['clip_latencies'])} call(s).")
        lines.append("")
    return "\n".join(lines)


def _format_ablation(rows: list[dict[str, Any]] | None) -> str:
    if rows is None:
        return (
            "## Ablation: downscale x prompt\n\n"
            "**Pending** -- run:\n\n"
            "```\n"
            "python scripts/compare_analyzers.py --video data/videos/clip1.mp4 "
            "--labels tests/data/vlm_labels.json --ablation\n"
            "```\n\n"
            "No numbers are stated here until you paste real output back.\n"
        )
    lines = [
        "## Ablation: downscale {0.5, 1.0} x prompt {default, none}",
        "",
        "| Downscale | Prompt | Label accuracy (n) | Avg latency (warm, s) |",
        "|---|---|---|---|",
    ]
    for row in rows:
        acc = f"{row['label_accuracy']:.3f} (n={row['label_n']})" if row["label_accuracy"] is not None else "n/a"
        lat = f"{row['avg_latency']:.3f}" if row["avg_latency"] is not None else "n/a (all cached)"
        prompt_desc = f"{row['prompt_label']} ({row['prompt_value']!r})" if row["prompt_label"] == "default" else row["prompt_label"]
        lines.append(f"| {row['downscale']} | {prompt_desc} | {acc} | {lat} |")
    lines.append("")
    return "\n".join(lines)


def write_experiments_md(
    text_report: dict[str, Any], real_clip_report: dict[str, Any] | None, ablation_rows: list[dict[str, Any]] | None
) -> None:
    content = (
        "# Experiments: rule-based vs. VLM analyzers (Part 9)\n\n"
        "Generated by `scripts/compare_analyzers.py`. Every number below "
        "either came from an actual run of this script, or is explicitly "
        "marked pending -- never invented.\n\n"
        + _format_text_dimension(text_report)
        + "\n"
        + _format_real_clip_dimension(real_clip_report)
        + "\n"
        + _format_ablation(ablation_rows)
        + "\n"
        + _CLIP_VS_BLIP_SECTION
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
    parser.add_argument("--clip", action="store_true", help="Also run CLIP zero-shot classification side by side with BLIP.")
    parser.add_argument("--prompt", type=str, default=None, help="Conditional caption prompt (default: config/vlm.yaml's).")
    parser.add_argument("--no-prompt", action="store_true", help="Force unconditional captioning (overrides --prompt).")
    parser.add_argument("--crop", type=_parse_crop, default=None, metavar="x0,y0,x1,y1", help="Crop fractions of width/height before captioning.")
    parser.add_argument("--ablation", action="store_true", help="Run the downscale{0.5,1.0} x prompt{default,none} ablation (requires --video/--labels).")
    args = parser.parse_args()

    prompt = "" if args.no_prompt else args.prompt

    print("--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---")
    text_report = run_text_dimension()
    print(
        f"n={text_report['n']} TP={text_report['tp']} FP={text_report['fp']} FN={text_report['fn']} "
        f"precision={text_report['precision']:.3f} recall={text_report['recall']:.3f}"
    )
    print("(dev held-out -- seen by the assistant during development, not a blind result)")

    real_clip_report = None
    ablation_rows = None
    if args.video is not None and args.labels is not None:
        if args.ablation:
            print("\n--- ABLATION: downscale {0.5, 1.0} x prompt {default, none} ---")
            ablation_rows = run_ablation(args.video, args.labels, args.fps, args.max_frames, args.cache_dir, args.crop)
            for row in ablation_rows:
                acc = f"{row['label_accuracy']:.3f}" if row["label_accuracy"] is not None else "n/a"
                lat = f"{row['avg_latency']:.3f}s" if row["avg_latency"] is not None else "n/a"
                print(f"  downscale={row['downscale']} prompt={row['prompt_label']}: label_accuracy={acc} avg_latency={lat}")
        else:
            print("\n--- (b) REAL CLIP DIMENSION ---")
            leading = _leading_prompt_warning(prompt)
            if leading:
                print(leading)
            real_clip_report = run_real_clip_dimension(
                args.video, args.labels, args.fps, args.max_frames, args.downscale, args.cache_dir, args.clip,
                prompt=prompt, crop=args.crop,
            )
            print(f"frames={real_clip_report['n_frames']} labels={real_clip_report['n_labels']}")
            std = real_clip_report["standard"]
            print(f"  coverage: matched {std['coverage']['matched']} of {std['coverage']['total']}")
            for field, acc in std["field_accuracy"].items():
                print(f"  {field}: {acc:.3f} (n={std['field_totals'][field]})")
            for tag, group in real_clip_report["difficulty"].items():
                print(f"  [difficulty={tag}] coverage matched {group['coverage']['matched']} of {group['coverage']['total']}")
                for field, acc in group["field_accuracy"].items():
                    print(f"    {field}: {acc:.3f} (n={group['field_totals'][field]})")
            print(f"  BLIP model load: {real_clip_report['blip_load_time']:.3f}s, warm-up: {real_clip_report['blip_warmup_time']:.3f}s")
            if real_clip_report["blip_latencies"]:
                avg = sum(real_clip_report["blip_latencies"]) / len(real_clip_report["blip_latencies"])
                print(f"  BLIP latency (warm): avg {avg:.3f}s over {len(real_clip_report['blip_latencies'])} call(s)")
            if std["failures"]:
                print(f"  {len(std['failures'])} failure example(s) -- see docs/EXPERIMENTS.md")
    elif args.video is not None or args.labels is not None:
        print("\nBoth --video and --labels are required to run dimension (b); skipping it.", file=sys.stderr)

    write_experiments_md(text_report, real_clip_report, ablation_rows)
    print(f"\nWrote {EXPERIMENTS_PATH.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
