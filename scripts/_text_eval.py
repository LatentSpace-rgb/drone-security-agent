"""Shared text-only scoring logic for the rule-based analyzer (Part 10) --
used by both scripts/compare_analyzers.py (the dev held-out
tests/data/heldout_descriptions.json dimension) and scripts/eval_blind.py
(a blind file the user provides separately, same format), so the TP/FP/FN
matching logic lives in exactly one place.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def score_descriptions_file(path: Path) -> dict[str, Any]:
    """Scores the real `RuleBasedAnalyzer` against a descriptions file in
    the same format as tests/data/heldout_descriptions.json: a JSON list of
    `{"location": str, "description": str, "expected": [{"label": str, "zone": str}, ...]}`
    entries. Returns n/tp/fp/fn/precision/recall, plus `"misses"`: a list of
    per-entry mismatch detail (expected-but-missing and found-but-
    unexpected), so a low score is diagnosable, not just a number.

    Raises `FileNotFoundError` (uncaught) if `path` doesn't exist -- this
    function never creates or fabricates the file itself.
    """
    from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer
    from dsa.models import Frame, Telemetry

    analyzer = RuleBasedAnalyzer()
    entries = json.loads(path.read_text(encoding="utf-8"))
    tp = fp = fn = 0
    misses: list[dict[str, Any]] = []
    for i, entry in enumerate(entries, start=1):
        telemetry = Telemetry(
            timestamp="00:00:00", location=entry["location"], lat=0.0, lon=0.0, altitude=0.0, battery=90.0
        )
        frame = Frame(frame_id=i, timestamp="00:00:00", telemetry=telemetry, description=entry["description"])
        actual = analyzer.analyze(frame)
        remaining = list(actual)
        missed_expected: list[dict[str, Any]] = []
        for exp in entry["expected"]:
            found = next((a for a in remaining if a.label == exp["label"] and a.zone == exp["zone"]), None)
            if found is not None:
                tp += 1
                remaining.remove(found)
            else:
                fn += 1
                missed_expected.append(exp)
        fp += len(remaining)
        if missed_expected or remaining:
            misses.append({
                "index": i,
                "description": entry["description"],
                "missed_expected": missed_expected,  # expected but not found -- false negatives
                "unexpected_actual": [
                    {"label": a.label, "attributes": a.attributes, "zone": a.zone} for a in remaining
                ],  # found but not expected -- false positives
            })
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return {
        "n": len(entries), "tp": tp, "fp": fp, "fn": fn,
        "precision": precision, "recall": recall, "misses": misses,
    }
