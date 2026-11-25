"""Tests for the rule-based Analyzer: unit cases, scenario accuracy, and a
held-out accuracy report (tests/data/heldout_descriptions.json is real data
supplied by the user — this file only reads it, never writes to it)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dsa.analyzer import RuleBasedAnalyzer
from dsa.models import Detection, Frame, Telemetry
from dsa.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIOS_DIR = REPO_ROOT / "data" / "scenarios"
HELDOUT_PATH = Path(__file__).resolve().parent / "data" / "heldout_descriptions.json"


def _frame(description: str, location: str = "Front Yard", timestamp: str = "12:00:00") -> Frame:
    telemetry = Telemetry(
        timestamp=timestamp, location=location, lat=37.4220, lon=-122.0842, altitude=15.0, battery=90.0
    )
    return Frame(frame_id=1, timestamp=timestamp, telemetry=telemetry, description=description)


@pytest.fixture(scope="module")
def analyzer() -> RuleBasedAnalyzer:
    return RuleBasedAnalyzer()


# -- hand-written unit cases -------------------------------------------------

UNIT_CASES: list[tuple[str, str, list[Detection]]] = [
    (
        "Person standing near main gate, appears to be waiting.",
        "Main Gate",
        [Detection(label="person", attributes={"activity": "loitering"}, zone="Main Gate")],
    ),
    (
        "Person walks past main gate and continues down the street.",
        "Main Gate",
        [Detection(label="person", attributes={"activity": "walking"}, zone="Main Gate")],
    ),
    (
        "Unknown person spotted inside the restricted zone near the rear fence.",
        "Restricted Zone",
        [
            Detection(
                label="person",
                attributes={"identity": "unknown", "activity": "trespassing"},
                zone="Restricted Zone",
            )
        ],
    ),
    (
        "Blue Ford F150 pulls into the garage.",
        "Garage",
        [
            Detection(
                label="vehicle",
                attributes={
                    "color": "blue",
                    "make": "Ford",
                    "model": "F150",
                    "vehicle_type": "truck",
                    "activity": "entering",
                },
                zone="Garage",
            )
        ],
    ),
    (
        "Blue Ford F150 parked inside the garage.",
        "Garage",
        [
            Detection(
                label="vehicle",
                attributes={
                    "color": "blue",
                    "make": "Ford",
                    "model": "F150",
                    "vehicle_type": "truck",
                    "activity": "parked",
                },
                zone="Garage",
            )
        ],
    ),
    (
        "White delivery van arrives at the loading dock.",
        "Loading Dock",
        [
            Detection(
                label="vehicle",
                attributes={"color": "white", "vehicle_type": "van", "activity": "delivering"},
                zone="Loading Dock",
            )
        ],
    ),
    (
        "Unfamiliar vehicle idling near main gate after hours.",
        "Main Gate",
        [Detection(label="vehicle", attributes={"identity": "unknown", "activity": "idling"}, zone="Main Gate")],
    ),
    ("Front yard quiet, no activity.", "Front Yard", []),
    ("Main gate clear, person has left.", "Main Gate", []),
    ("", "Front Yard", []),
    ("   ", "Front Yard", []),
    ("A strange shape moves near the fence.", "Front Yard", []),
    (
        "A BLUE FORD F150 PULLS INTO THE GARAGE.",
        "Garage",
        [
            Detection(
                label="vehicle",
                attributes={
                    "color": "blue",
                    "make": "Ford",
                    "model": "F150",
                    "vehicle_type": "truck",
                    "activity": "entering",
                },
                zone="Garage",
            )
        ],
    ),
    (
        "A gray sedan pulls into the garage and parks.",
        "Garage",
        [
            Detection(
                label="vehicle",
                attributes={"color": "gray", "vehicle_type": "car", "activity": "parked"},
                zone="Garage",
            )
        ],
    ),
    (
        "A person walks past the east perimeter fence.",
        "East Perimeter",
        [Detection(label="person", attributes={"activity": "walking"}, zone="East Perimeter")],
    ),
]


@pytest.mark.parametrize(("description", "location", "expected"), UNIT_CASES)
def test_unit_case(
    analyzer: RuleBasedAnalyzer, description: str, location: str, expected: list[Detection]
) -> None:
    assert analyzer.analyze(_frame(description, location)) == expected


def test_absence_is_checked_per_segment_not_per_frame(analyzer: RuleBasedAnalyzer) -> None:
    # Correction (1): a trailing "quiet" clause must not wipe out a real
    # detection found earlier in the same description.
    frame = _frame("Person standing at main gate. Rest of the perimeter quiet.", "Main Gate")
    result = analyzer.analyze(frame)
    assert result == [Detection(label="person", attributes={"activity": "loitering"}, zone="Main Gate")]


def test_trailing_clause_with_no_label_merges_into_open_entity(analyzer: RuleBasedAnalyzer) -> None:
    # Correction (2): "...and drives off" has no label keyword of its own
    # and must merge into the vehicle opened by the first clause, not be
    # dropped or treated as an orphan.
    frame = _frame("Blue Ford F150 backs out of the garage and drives off.", "Garage")
    result = analyzer.analyze(frame)
    assert result == [
        Detection(
            label="vehicle",
            attributes={
                "color": "blue",
                "make": "Ford",
                "model": "F150",
                "vehicle_type": "truck",
                "activity": "leaving",
            },
            zone="Garage",
        )
    ]


def test_two_object_sentence_with_connector_yields_two_detections(analyzer: RuleBasedAnalyzer) -> None:
    frame = _frame(
        "Blue Ford F150 pulls into the garage while a person waits near the main gate.", "Garage"
    )
    result = analyzer.analyze(frame)
    assert len(result) == 2
    labels = {d.label for d in result}
    assert labels == {"person", "vehicle"}
    person = next(d for d in result if d.label == "person")
    vehicle = next(d for d in result if d.label == "vehicle")
    assert person.zone == "Main Gate"
    assert person.attributes.get("activity") == "loitering"
    assert vehicle.zone == "Garage"
    assert vehicle.attributes.get("activity") == "entering"


def test_two_object_sentence_with_no_connector_yields_two_detections(analyzer: RuleBasedAnalyzer) -> None:
    # Correction (2): no connector at all between the two entities.
    frame = _frame(
        "A person at the main gate standing still waving to the red corolla parked in garage", "Garage"
    )
    result = analyzer.analyze(frame)
    assert len(result) == 2
    person = next(d for d in result if d.label == "person")
    vehicle = next(d for d in result if d.label == "vehicle")
    assert person.zone == "Main Gate"
    assert person.attributes.get("activity") == "loitering"
    assert vehicle.zone == "Garage"
    assert vehicle.attributes.get("color") == "red"
    assert vehicle.attributes.get("model") == "Corolla"
    assert vehicle.attributes.get("activity") == "parked"


def test_second_no_connector_example_yields_two_detections(analyzer: RuleBasedAnalyzer) -> None:
    frame = _frame("A person is waving at a white delivery truck near the loading area.", "Loading Dock")
    result = analyzer.analyze(frame)
    assert len(result) == 2
    person = next(d for d in result if d.label == "person")
    vehicle = next(d for d in result if d.label == "vehicle")
    assert person.zone == "Loading Dock"  # no zone named for the person -> telemetry fallback
    assert vehicle.attributes.get("color") == "white"
    assert vehicle.attributes.get("activity") == "delivering"


def test_typo_does_not_crash(analyzer: RuleBasedAnalyzer) -> None:
    # Documented limitation: typo tolerance is best-effort (difflib), not
    # guaranteed. This only asserts the analyzer doesn't crash.
    result = analyzer.analyze(_frame("Persom standing near mian gate", "Main Gate"))
    assert isinstance(result, list)


# -- accuracy helpers ---------------------------------------------------------


def _match(actual: list[Detection], expected: list[dict]) -> tuple[list[tuple[Detection, dict]], list[dict], list[Detection]]:
    """Match on (label, zone). Returns (matches, missed, false_positives)."""
    remaining = list(actual)
    matches: list[tuple[Detection, dict]] = []
    missed: list[dict] = []
    for exp in expected:
        found = next((a for a in remaining if a.label == exp["label"] and a.zone == exp["zone"]), None)
        if found is not None:
            matches.append((found, exp))
            remaining.remove(found)
        else:
            missed.append(exp)
    return matches, missed, remaining


def _evaluate(cases: list[tuple[str, Frame, list[dict]]], analyzer: RuleBasedAnalyzer) -> dict:
    tp = fp = fn = 0
    activity_correct = 0
    activity_total = 0
    mismatches: list[str] = []
    for label, frame, expected in cases:
        actual = analyzer.analyze(frame)
        matches, missed, extra = _match(actual, expected)
        tp += len(matches)
        fn += len(missed)
        fp += len(extra)
        for act, exp in matches:
            exp_activity = exp.get("attributes", {}).get("activity")
            if exp_activity is not None:
                activity_total += 1
                act_activity = act.attributes.get("activity")
                if act_activity == exp_activity:
                    activity_correct += 1
                else:
                    mismatches.append(
                        f"[{label}] activity mismatch: expected={exp_activity!r} "
                        f"actual={act_activity!r} on {exp}"
                    )
            exp_attrs = exp.get("attributes", {})
            extra_keys = {k: v for k, v in exp_attrs.items() if k != "activity" and act.attributes.get(k) != v}
            if extra_keys:
                mismatches.append(f"[{label}] attribute mismatch: expected_extra={extra_keys} actual={act.attributes}")
        for exp in missed:
            mismatches.append(f"[{label}] MISSED: expected {exp}, got {actual}")
        for act in extra:
            mismatches.append(f"[{label}] FALSE POSITIVE: {act}")

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    activity_accuracy = (activity_correct / activity_total) if activity_total else None
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "activity_accuracy": activity_accuracy,
        "mismatches": mismatches,
    }


def _print_report(title: str, report: dict) -> None:
    print(f"\n--- {title} ---")
    print(f"TP={report['tp']} FP={report['fp']} FN={report['fn']}")
    print(f"precision={report['precision']:.3f} recall={report['recall']:.3f}")
    print(f"activity_accuracy={report['activity_accuracy']}")
    if report["mismatches"]:
        print(f"{len(report['mismatches'])} mismatch(es):")
        for m in report["mismatches"]:
            print(f"  - {m}")
    else:
        print("no mismatches")


# -- scenario accuracy test ---------------------------------------------------


def test_scenario_accuracy_report(analyzer: RuleBasedAnalyzer) -> None:
    cases: list[tuple[str, Frame, list[dict]]] = []
    for scenario_name, path in [
        ("night_patrol", SCENARIOS_DIR / "night_patrol.json"),
        ("normal_day", SCENARIOS_DIR / "normal_day.json"),
    ]:
        sim = Simulator(path)
        for frame in sim.frames():
            expected = sim.expected[frame.frame_id] or []
            cases.append((f"{scenario_name}@{frame.timestamp}", frame, expected))

    report = _evaluate(cases, analyzer)
    _print_report("SCENARIO ACCURACY (night_patrol.json + normal_day.json)", report)

    # Primary (label, zone) detection is asserted strictly: this vocab was
    # built to handle this data. Attribute-level mismatches (e.g. the
    # placeholder "Unknown" make/model strings on a couple of frames —
    # a Part 2 ground-truth authoring choice, not text the analyzer could
    # ever literally match) are reported above, not gated on here.
    assert report["precision"] == 1.0
    assert report["recall"] == 1.0


# -- held-out accuracy test ---------------------------------------------------


def _frame_from_heldout(entry: dict, index: int) -> Frame:
    telemetry = Telemetry(
        timestamp="00:00:00", location=entry["location"], lat=37.4220, lon=-122.0842, altitude=15.0, battery=90.0
    )
    return Frame(frame_id=index, timestamp="00:00:00", telemetry=telemetry, description=entry["description"])


def test_heldout_accuracy_report(analyzer: RuleBasedAnalyzer) -> None:
    entries = json.loads(HELDOUT_PATH.read_text(encoding="utf-8"))
    cases: list[tuple[str, Frame, list[dict]]] = []
    for i, entry in enumerate(entries, start=1):
        frame = _frame_from_heldout(entry, i)
        cases.append((f"heldout#{i}: {entry['description']!r}", frame, entry["expected"]))

    report = _evaluate(cases, analyzer)
    _print_report("HELD-OUT ACCURACY (tests/data/heldout_descriptions.json)", report)

    # No pass/fail threshold here on purpose: this is real, user-supplied
    # held-out data, and the point is to see the real number, not to tune
    # vocab.yaml until it's forced to pass. Only sanity-check the harness.
    assert report["tp"] + report["fn"] == sum(len(e["expected"]) for e in entries)
