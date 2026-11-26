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
    each label entry; a label of `null` is a true-negative check (no
    detection expected at that time). Reports real per-frame latency
    (cache hits excluded, since they don't reflect model latency) and
    failure examples showing the raw AND cleaned caption, so a caption/
    vocab mismatch is diagnosable, not just a wrong number.

Usage:
    python scripts/compare_analyzers.py                      # (a) only
    python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \\
        --labels tests/data/vlm_labels.json [--fps 1.0] [--max-frames 60] \\
        [--downscale 0.5] [--cache-dir data/videos/.caption_cache] [--clip]
"""
from __future__ import annotations

import argparse
import json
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
    # computed as frame_id / fps can land a hair past tolerance_seconds
    # due to ordinary float imprecision, not a real mismatch)
    return best if best_diff <= tolerance_seconds + 1e-9 else None


def _score_label_entry(detections: list[Any], label_entry: dict[str, Any]) -> dict[str, bool]:
    """Scores one label entry against a frame's detections. Only fields
    actually present (and non-null) in `label_entry` are scored --
    `null`/omitted color, for example, is never counted right or wrong.
    `label: null` is a true-negative check (nothing should be detected).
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


def run_real_clip_dimension(
    video_path: Path,
    labels_path: Path,
    fps: float,
    max_frames: int | None,
    downscale: float | None,
    cache_dir: Path | None,
    run_clip: bool,
) -> dict[str, Any]:
    from dsa.analyzer.vlm_analyzer import VLMAnalyzer, _cache_key
    from dsa.video_source import VideoFrameSource

    labels_data = json.loads(labels_path.read_text(encoding="utf-8"))
    label_entries = labels_data["labels"]

    source = VideoFrameSource(video_path, fps=fps, max_frames=max_frames, downscale=downscale)
    vlm = VLMAnalyzer(source, cache_dir=cache_dir)

    all_frames: list[Any] = []
    detections_by_frame: dict[int, list[Any]] = {}
    captions_by_frame: dict[int, tuple[str, str]] = {}
    blip_latencies: list[float] = []
    clip_results: dict[int, tuple[str | None, float]] = {}
    clip_latencies: list[float] = []

    sample_interval = 1.0 / fps
    for frame in source.frames():
        image = source.get_image(frame.frame_id)
        key = _cache_key(image, vlm._model_name, vlm._max_new_tokens, vlm._prompt)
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

    field_hits: dict[str, int] = {}
    field_totals: dict[str, int] = {}
    null_checked = 0
    null_correct = 0
    clip_label_hits = 0
    clip_label_totals = 0
    failures: list[str] = []

    for entry in label_entries:
        frame = _nearest_frame(all_frames, float(entry["t"]), tolerance_seconds=sample_interval / 2)
        if frame is None:
            failures.append(f"t={entry['t']}: no sampled frame within tolerance -- increase --fps or check the clip length")
            continue
        detections = detections_by_frame[frame.frame_id]
        scores = _score_label_entry(detections, entry)
        for field, correct in scores.items():
            field_totals[field] = field_totals.get(field, 0) + 1
            if correct:
                field_hits[field] = field_hits.get(field, 0) + 1
            else:
                raw, cleaned = captions_by_frame[frame.frame_id]
                failures.append(
                    f"t={entry['t']} (frame {frame.frame_id}): field={field!r} expected={entry.get(field) or entry.get('label')!r} "
                    f"raw_caption={raw!r} cleaned_caption={cleaned!r} note={entry.get('note', '')!r}"
                )
        if entry.get("label") is None:
            null_checked += 1
            if scores.get("label"):
                null_correct += 1

        if run_clip and entry.get("label") is not None:
            clip_label_totals += 1
            clip_label, _ = clip_results.get(frame.frame_id, (None, 0.0))
            if clip_label == entry["label"]:
                clip_label_hits += 1

    field_accuracy = {f: (field_hits.get(f, 0) / field_totals[f]) for f in field_totals}
    return {
        "n_frames": len(all_frames),
        "n_labels": len(label_entries),
        "field_accuracy": field_accuracy,
        "field_totals": field_totals,
        "null_checked": null_checked,
        "null_correct": null_correct,
        "blip_latencies": blip_latencies,
        "clip_latencies": clip_latencies if run_clip else None,
        "clip_label_accuracy": (clip_label_hits / clip_label_totals) if run_clip and clip_label_totals else None,
        "failures": failures,
    }


_CLIP_CANDIDATES: list[tuple[str, str | None]] = [
    ("a photo of a person", "person"),
    ("a photo of a vehicle", "vehicle"),
    ("an empty scene with no person or vehicle", None),
]
_clip_model: Any = None
_clip_processor: Any = None


def _classify_with_clip(image: Any, model_name: str = "openai/clip-vit-base-patch32", device: str = "cpu") -> tuple[str | None, float]:
    """Zero-shot classification over `_CLIP_CANDIDATES` -- lazy-imported,
    only reachable via --clip. Returns (predicted_label_or_None, score).
    """
    global _clip_model, _clip_processor
    from PIL import Image
    from transformers import CLIPModel, CLIPProcessor

    if _clip_model is None:
        _clip_processor = CLIPProcessor.from_pretrained(model_name)
        _clip_model = CLIPModel.from_pretrained(model_name).to(device)

    prompts = [c[0] for c in _CLIP_CANDIDATES]
    pil_image = Image.fromarray(image).convert("RGB")
    inputs = _clip_processor(text=prompts, images=pil_image, return_tensors="pt", padding=True).to(device)
    outputs = _clip_model(**inputs)
    probs = outputs.logits_per_image.softmax(dim=1)[0]
    best_idx = int(probs.argmax().item())
    return _CLIP_CANDIDATES[best_idx][1], float(probs[best_idx].item())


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

**Measured numbers only** -- no invented ones. BLIP's latency/accuracy
numbers below come from an actual run (or are marked pending yours).
CLIP is **not run in this environment** (no VLM deps installed here) and
no CLIP number is stated anywhere in this document unless `--clip` was
used on a real run that produced it.
"""

_RISKS_SECTION = """## Risks

1. **Model download size.** `Salesforce/blip-image-captioning-base` and
   `openai/clip-vit-base-patch32` are well-known public Hugging Face
   models; their approximate sizes are documented on their own model
   cards. Not independently verified in this environment (no download
   was attempted here) -- record your actual `pip install -r
   requirements-vlm.txt` + model download size when you run this.
2. **CPU latency.** Measured directly in this harness
   (`time.perf_counter()` around each real, non-cached caption/
   classification call) -- see the per-frame latency numbers below (or
   their pending placeholder).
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
        "",
        "### BLIP (per-field accuracy -- only fields present in each label entry are scored)",
        "",
        "| Field | Accuracy | n |",
        "|---|---|---|",
    ]
    for field, acc in report["field_accuracy"].items():
        lines.append(f"| {field} | {acc:.3f} | {report['field_totals'][field]} |")
    if report["null_checked"]:
        lines.append(
            f"| label:null true-negative rate | {report['null_correct'] / report['null_checked']:.3f} | {report['null_checked']} |"
        )
    lines.append("")
    if report["blip_latencies"]:
        avg = sum(report["blip_latencies"]) / len(report["blip_latencies"])
        lines.append(f"BLIP latency (real model calls only, cache hits excluded): avg {avg:.3f}s over {len(report['blip_latencies'])} call(s).")
    else:
        lines.append("BLIP latency: all frames were cache hits this run (no real model call timed).")
    lines.append("")
    if report["clip_label_accuracy"] is not None:
        lines.append(f"### CLIP (`--clip`): label accuracy {report['clip_label_accuracy']:.3f}")
        if report["clip_latencies"]:
            avg = sum(report["clip_latencies"]) / len(report["clip_latencies"])
            lines.append(f"CLIP latency: avg {avg:.3f}s over {len(report['clip_latencies'])} call(s).")
        lines.append("")
    if report["failures"]:
        lines.append(f"### Failure examples ({len(report['failures'])})")
        lines.extend(f"- {f}" for f in report["failures"])
        lines.append("")
    return "\n".join(lines)


def write_experiments_md(text_report: dict[str, Any], real_clip_report: dict[str, Any] | None) -> None:
    content = (
        "# Experiments: rule-based vs. VLM analyzers (Part 9)\n\n"
        "Generated by `scripts/compare_analyzers.py`. Every number below "
        "either came from an actual run of this script, or is explicitly "
        "marked pending -- never invented.\n\n"
        + _format_text_dimension(text_report)
        + "\n"
        + _format_real_clip_dimension(real_clip_report)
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
    args = parser.parse_args()

    print("--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---")
    text_report = run_text_dimension()
    print(
        f"n={text_report['n']} TP={text_report['tp']} FP={text_report['fp']} FN={text_report['fn']} "
        f"precision={text_report['precision']:.3f} recall={text_report['recall']:.3f}"
    )
    print("(dev held-out -- seen by the assistant during development, not a blind result)")

    real_clip_report = None
    if args.video is not None and args.labels is not None:
        print("\n--- (b) REAL CLIP DIMENSION ---")
        real_clip_report = run_real_clip_dimension(
            args.video, args.labels, args.fps, args.max_frames, args.downscale, args.cache_dir, args.clip
        )
        print(f"frames={real_clip_report['n_frames']} labels={real_clip_report['n_labels']}")
        for field, acc in real_clip_report["field_accuracy"].items():
            print(f"  {field}: {acc:.3f} (n={real_clip_report['field_totals'][field]})")
        if real_clip_report["blip_latencies"]:
            avg = sum(real_clip_report["blip_latencies"]) / len(real_clip_report["blip_latencies"])
            print(f"  BLIP latency: avg {avg:.3f}s over {len(real_clip_report['blip_latencies'])} real call(s)")
        if real_clip_report["failures"]:
            print(f"  {len(real_clip_report['failures'])} failure example(s) -- see docs/EXPERIMENTS.md")
    elif args.video is not None or args.labels is not None:
        print("\nBoth --video and --labels are required to run dimension (b); skipping it.", file=sys.stderr)

    write_experiments_md(text_report, real_clip_report)
    print(f"\nWrote {EXPERIMENTS_PATH.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
