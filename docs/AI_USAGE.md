# AI Usage Log

This file tracks what AI-generated code was added, part by part, and what
the human should review or customize before trusting it.

Format per entry:

```
## Part N — <title> (YYYY-MM-DD)
What was generated:
- ...

Review / customize:
- ...
```

---

## Part 0 — Project scaffolding (2026-11-25)

What was generated:
- Directory layout: `src/dsa/`, `tests/`, `data/scenarios/`, `docs/`, `scripts/`
- `requirements.txt` (pytest, langchain, langchain-anthropic, pydantic, rich)
- `requirements-vlm.txt` (optional: opencv-python, transformers, torch)
- `pyproject.toml` (package config, pytest config), `.gitignore`, `README.md`
- `CLAUDE.md` with the standing development rules for this repo
- Empty `src/dsa/__init__.py` and `tests/__init__.py`
- Git repo initialized, Python 3.11 venv created

Review / customize:
- No feature code exists yet — nothing to review functionally.
- Confirm `langchain` / `langchain-anthropic` version pins aren't needed yet;
  currently unpinned (latest). Pin versions once Part 1 depends on specific
  API behavior.
- `requirements-vlm.txt` installs nothing by default — install only when a
  part explicitly requires it (per CLAUDE.md, offline/no-optional-deps by
  default).

---

## Part 1 — Feature Spec & Architecture docs (2026-11-25)

What was generated:
- `docs/FEATURE_SPEC.md`: value statement, 3 key requirements (real-time
  rule-based alerts; per-object logging with context/recurrence;
  frame-by-frame searchable index by time/object), non-goals, assumptions.
- `docs/ARCHITECTURE.md`: Mermaid pipeline diagram (Simulator → Analyzer →
  Context Memory → Alert Engine → Event Log/Alerts/Notification; Analyzer →
  Frame Index → Query API → Agent; telemetry feeding the Alert Engine
  directly; an optional VLM Analyzer branch), per-component explanations,
  one-frame data-flow walkthrough, full SQLite schema (`frames`,
  `frames_fts`, `detections`, `entities`, `entity_visits`, `events`,
  `alerts`, with indexes on timestamp/label), scalability notes, and a
  3-point self-critique intended for reuse in the assignment's PDF report.
- No code, no tests — docs-only part, so no pytest run applies.

Review / customize:
- Confirm the schema (especially `detections`' denormalized `timestamp`
  column and `alerts` being its own table with a `frame_id` FK) matches
  what Part 2's implementation actually needs before code is written
  against it — this is a design doc, not yet verified against real code.
- Confirm Context Memory's documented persistence model (in-RAM +
  periodic SQLite snapshot, not durable per-event) is the intended
  behavior; this is a design decision stated here but not yet implemented
  or tested.
- Confirm the replay-speed concept (simulator pacing option for the
  real-time demo) matches how you want the demo/video recording to work.
- Review the non-goals wording for the VLM analyzer (in-scope, optional,
  later part, same Analyzer interface) — matches your correction, but
  worth a read before it's load-bearing for later parts.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 1 (Feature Spec) — `docs/FEATURE_SPEC.md`.
- Core Requirement 2 (Design/Architecture) — `docs/ARCHITECTURE.md`.
- Contributes to "Reasoning & Scalability" (scalability notes, self-critique)
  and "Documentation & Code Quality" assessment metrics. The self-critique
  section is written to be usable directly in the PDF report's
  assumptions/limitations section.

---

## Part 2 — Data models & simulator (2026-11-25)

What was generated:
- `src/dsa/models.py`: `Telemetry`, `Frame`, `Detection`, `Event`, `Alert`
  pydantic models (plus a shared `_HasTimestamp` mixin, `validate_timestamp`,
  and `timestamp_to_seconds` helpers). `Alert.severity` is a `Literal["info",
  "warning", "critical"]` — this vocabulary didn't exist anywhere before
  this part, so it's now also documented in `docs/ARCHITECTURE.md` next to
  the `alerts` schema.
- `src/dsa/simulator.py`: `Simulator` class — loads a scenario JSON file,
  stable-sorts frames by timestamp, *then* assigns `frame_id` in that sorted
  order, and yields `Frame`s via `.frames()`. `speed=0` yields with no delay;
  `speed>0` paces yields via an injectable `sleep` callable (defaults to
  `time.sleep`) so tests can assert on requested delays without depending on
  wall-clock time. Malformed JSON / missing-field scenarios raise a
  `ScenarioError` naming the file and, for field errors, the frame index.
  An optional per-frame `"expected"` ground-truth field in the scenario JSON
  is parsed but deliberately kept off the `Frame` model — it's exposed via
  `Simulator.expected[frame_id]` for later analyzer-accuracy tests.
- `data/scenarios/night_patrol.json` (62 frames, 00:00–23:55): night
  loitering at the main gate (00:01–00:04), a non-loitering walk-through
  (02:00), an unknown person in the restricted zone (03:00), the blue Ford
  F150 entering/parked/leaving the garage in three consecutive frames
  (12:00–12:02) then returning (16:30), a daytime loiterer at the main gate
  (12:10–12:13, same pattern as the night one but — intentionally — should
  not alert, since the eventual alert rule is expected to be time-of-day
  aware), a delivery van (12:45), an unfamiliar vehicle idling after hours
  (23:10), a gradual battery drain to a low point of 8% at 22:00, and quiet
  filler frames rotating through three perimeter zones. Each zone has a
  fixed lat/lon/altitude used consistently everywhere it appears. **Fixed in
  review:** the 22:30 frame said "drone recharging at dock" while its
  location/altitude were still West Perimeter — the wording was removed so
  the frame is a plain West Perimeter entry, consistent with its telemetry
  (the battery numbers still tick back up afterward; it's just no longer
  narrated as a dock recharge at a non-dock location).
- `data/scenarios/normal_day.json` (26 frames): routine hourly patrol, plus
  3 benign, non-suspicious detections added in review so false-positive
  testing has something to actually test against — a daytime delivery van
  at the loading dock (10:30), a person walking through the front yard at
  midday (12:00, replacing what was a quiet frame), and a daytime vehicle
  parked in the garage (15:30). Each carries matching `"expected"` ground
  truth, deliberately free of any "unknown identity"/"loitering"/
  "trespassing"/"idling" markers, so later Alert Engine tests can assert
  these specifically do *not* fire.
- `tests/test_models.py` (26 tests) and `tests/test_simulator.py` (21 tests):
  timestamp/field validation, severity enum, scenario loading/counts,
  time-ordering, frame_id-after-sort behavior, malformed-JSON and
  missing-field errors, injected-sleep pacing (both `speed=0` and `speed>0`,
  no real wall-clock dependency), `expected` ground-truth access, and
  content/battery sanity checks on both scenario files, including that the
  `normal_day.json` benign detections carry ground truth while its quiet
  frames don't, and that none of its detections look suspicious.
- `pip install -e .` was needed for `import dsa` to resolve from `src/` in
  tests — not a new third-party dependency, just registering this repo's own
  package; added to `README.md`'s setup steps.

Pytest output (real run, `.venv`, after the review fixes):
```
collected 47 items
...
47 passed in 0.07s
```

Review / customize:
- `Detection.attributes` is a loose `dict[str, str]` rather than fixed
  `color`/`make`/`model`/`activity` fields — intentional, for parsing
  flexibility, but worth confirming before the Analyzer (next part) commits
  to specific attribute keys.
- The daytime-loiterer scenario beat (12:10–12:13) is specifically designed
  to *not* trigger an alert once the Alert Engine exists — confirm that's
  the intended behavior (vs. always alerting on loitering regardless of
  time) before the alert-rule part is built against it.
- `Alert` has no `entity_id` field yet (matches your exact spec); the schema
  allows one (nullable) for telemetry-only alerts — will add when the Alert
  Engine part needs it.
- Severity vocabulary (`info`/`warning`/`critical`) was decided now, since
  nothing had defined it before — confirm the names and the example mapping
  in `docs/ARCHITECTURE.md` match what you want.
- Scenario frame counts (62 / 26) are asserted as hardcoded constants in
  the tests — if the JSON files are edited later, update those constants.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 3 (Development/Prototype) — simulated telemetry/frames
  via text descriptions, per the assignment's own example format.
- Lays groundwork for Core Requirement 5 (QA & Testing) — this part's own
  tests, and the `expected` ground-truth field reserved for the Analyzer's
  accuracy tests in a later part.
- Contributes to "Correctness & Model Performance" (typed, validated data
  shapes) and "Documentation & Code Quality" (tested, typed, docstringed
  modules) assessment metrics.

---

## Part 3 — Analyzer: text → structured Detections (2026-11-25)

What was generated:
- `src/dsa/analyzer/base.py`: abstract `Analyzer` with `analyze(frame) ->
  list[Detection]`.
- `src/dsa/analyzer/rule_analyzer.py`: `RuleBasedAnalyzer` — segments a
  description on sentence/connector boundaries, further splits a segment
  that names two different-labeled entities with no connector (cutting at
  the nearest preposition so modifiers stay with the right entity, e.g.
  "...waving at a white delivery truck"), then walks segments carrying an
  "open entity" so a label-less trailing clause (e.g. "...and drives off")
  merges into the entity opened earlier instead of being dropped. Absence
  phrases ("quiet", "has left", …) are checked per segment, not per frame,
  so a real detection earlier in a description survives a "quiet" clause
  later in it. Zone comes from a zone name literally in the segment's
  text, else `frame.telemetry.location`. All vocab/zone tables live in
  `config/vocab.yaml` — nothing zone-related is hardcoded in code.
- `config/vocab.yaml`: person/vehicle keywords, colors, make/model pairs,
  identity-unknown and absence phrases, person/vehicle activity synonym
  tables (with basic verb-form coverage — "loiter/loiters/loitering",
  etc.), zone names and zone *categories* (`restricted`, `loading`,
  `gate` — only `restricted` is consulted by the Analyzer today, to
  trigger `trespassing`; the others are pre-populated for the Alert
  Engine, a later part).
- Typo tolerance via `difflib` (stdlib, no new dependency): a per-word
  normalization pass before matching, gated by a length floor (5 chars)
  and a 0.9 cutoff.
- `docs/ARCHITECTURE.md`: added a note that the Analyzer labels observed
  activity from language alone, in any zone — duration/time-of-day/zone
  *judgment* (is this alert-worthy) is explicitly the Alert Engine's job,
  later. This also means the daytime loiterer in `night_patrol.json`
  (12:10–12:13) is labeled `loitering` exactly like the midnight one; the
  Analyzer itself makes no day/night distinction.
- `tests/test_analyzer.py`: 15 hand-written unit cases (incl. both of your
  correction examples — the per-segment-absence case and the
  no-connector dual-object cases) plus edge cases (empty/whitespace,
  unrecognized object, mixed case, a typo), a scenario accuracy report
  over both `data/scenarios/*.json` files, and a held-out accuracy report
  over your real `tests/data/heldout_descriptions.json` (read, not
  modified or created — it already had your 18 real entries).
- **New dependency**: `PyYAML`, added to `requirements.txt` — needed to
  parse `config/vocab.yaml`; it was already present transitively via
  `langchain`, but the Analyzer is the first code to `import yaml`
  directly.

**A real bug the held-out test caught, fixed in code (not vocab.yaml):**
the first version of `_fuzzy_normalize` used cutoff 0.8 with no length
floor. Running the held-out set surfaced it immediately: `"an"` was being
"corrected" to `"van"` (ratio 0.80) and `"for"` to `"ford"` (ratio 0.857)
— both short, common words colliding with short vocab words purely from
string-length sensitivity in difflib's ratio — and separately `"talking"`
was colliding with `"walking"` (ratio 0.857) in the scenario data, which
silently overwrote a correct `loitering` activity with `walking` on one
`night_patrol.json` frame. Fixed by raising the cutoff to 0.9 and adding a
5-character minimum before a word is even considered for fuzzy
correction. This is a code fix to the matching logic, not a vocab.yaml
change — no vocab words were added, removed, or reworded in response to
held-out results, per your instruction.

Real pytest output (`.venv`, after that fix, `-v -s`):
```
collected 70 items
... all 70 PASSED ...

--- SCENARIO ACCURACY (night_patrol.json + normal_day.json) ---
TP=19 FP=0 FN=0
precision=1.000 recall=1.000
activity_accuracy=1.0
3 mismatch(es):
  - [night_patrol@12:45:00] attribute mismatch: expected_extra={'make': 'Unknown', 'model': 'Delivery Van'} actual={'color': 'white', 'activity': 'delivering'}
  - [night_patrol@23:10:00] attribute mismatch: expected_extra={'color': 'unknown', 'make': 'Unknown', 'model': 'Unknown'} actual={'identity': 'unknown', 'activity': 'idling'}
  - [normal_day@10:30:00] attribute mismatch: expected_extra={'make': 'Unknown', 'model': 'Delivery Van'} actual={'color': 'white', 'activity': 'delivering'}

--- HELD-OUT ACCURACY (tests/data/heldout_descriptions.json) ---
TP=18 FP=0 FN=0
precision=1.000 recall=1.000
activity_accuracy=1.0
no mismatches

70 passed in 0.21s
```

**Correction applied after review**: the 3 scenario mismatches above were
a pre-existing Part 2 issue — `expected` ground truth used literal
placeholder strings (`make`/`model`/`color`: `"Unknown"`/`"unknown"`) for
attributes the description never actually states. Fixed by editing those
3 `expected` blocks (2 in `night_patrol.json` at 12:45:00 and 23:10:00,
1 in `normal_day.json` at 10:30:00) to drop the placeholder keys, keeping
only attributes the text supports — e.g. the delivery van's `expected`
is now `{"color": "white", "activity": "delivering"}` with no
`make`/`model`, matching how your held-out set's own gold answers already
handle generic vehicles. No change was made to the Analyzer or
`config/vocab.yaml`. Re-running pytest after that edit:
```
--- SCENARIO ACCURACY (night_patrol.json + normal_day.json) ---
TP=19 FP=0 FN=0
precision=1.000 recall=1.000
activity_accuracy=1.0
no mismatches

70 passed in 0.13s
```

Review / customize:
- `_detect_label` breaks ties in favor of "person" when (rarely) a single
  already-split segment somehow still contains both a person and a
  vehicle trigger — shouldn't happen given the dual-label splitting, but
  it's an arbitrary tie-break worth knowing about.
- Typo tolerance is deliberately narrow (whole-word fuzzy correction at a
  conservative threshold) — it handles the three typos in held-out #18 but
  makes no general claim beyond that; `test_typo_does_not_crash` only
  asserts no crash, not correctness, for a second typo'd case.
- `config/vocab.yaml`'s `zone_categories.loading` and `.gate` are defined
  but unused by the Analyzer itself right now — they're there for the
  Alert Engine (per the new ARCHITECTURE.md note) and may need revisiting
  once that part is built.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 3 (Development/Prototype) — "Use AI to generate at
  least one core component (e.g., object detection logic...)" — this part
  *is* that component.
- Core Requirement 5 (QA & Testing) — unit tests, two correction-driven
  regression tests, and two independent accuracy reports (scenario +
  held-out) with every mismatch listed, not just a pass/fail.
- Contributes to "Correctness & Model Performance" (the accuracy reports
  above are the actual evidence for this) and "Experimentation &
  Innovation" (the segment/open-entity design for multi-object sentences).
