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

---

## Part 4 — Frame Index: SQLite + FTS5 (2026-11-25)

**FTS5 availability check (asked for explicitly)**: confirmed directly —
SQLite 3.45.1 (bundled with this Python 3.11.9 venv's `sqlite3` module)
creates and queries an `fts5` virtual table with no extra install. Also
asserted as a real test (`test_fts5_is_available`), not just this chat.

What was generated:
- **`vehicle_type` added to the Analyzer first** (Part 3 follow-up, not
  Part 4 code): `config/vocab.yaml` gained a `model_types` mapping
  (`F150→truck`, `Corolla`/`Civic→car`, `Delivery Van→van`, plus generic
  nouns `truck`/`van`/`sedan`/`car`/`pickup` mapped to themselves/`car`),
  and `rule_analyzer.py`'s `_merge` now sets
  `attributes["vehicle_type"]` for vehicle entities. Re-ran all of Part
  3's tests after this change — 6 of my own hand-written unit-test
  expectations needed updating to include the new field (not a
  regression; they hardcode exact `Detection` equality). **The two
  required accuracy reports did not regress**: scenario and held-out are
  still precision=1.000/recall=1.000/no mismatches, because `vehicle_type`
  is purely additive and neither ground-truth file asserts it. No other
  vocab entries were touched.
- `src/dsa/index/frame_index.py`: `FrameIndex` — schema
  (`frames`/`frames_fts`/`detections`/`entities`/`entity_visits`, the
  last two created but unfilled per your instruction), `add_frame`,
  `add_frames_batch` (one transaction via `with self._conn:` — a raised
  `sqlite3.Error` anywhere in the batch rolls back everything inserted so
  far in that call, re-raised as `FrameIndexError`), `query_by_time`
  (inclusive both ends), `query_by_object` (label/color/make/model/
  vehicle_type/activity/zone/time-range, all optional and AND-combined,
  built as parameterized `"col = ?"` fragments — no value is ever
  string-formatted into SQL), `search_text` (FTS5, bm25-ranked),
  `count_by_label`, `get_frame`, `get_detections`. `PRAGMA foreign_keys =
  ON` set on the connection.
- **Schema change vs. the `docs/ARCHITECTURE.md` I wrote in Part 1**: added
  an `identity` column to `detections` (real Analyzer output —
  `attributes["identity"]="unknown"` — had nowhere to live) and a
  `vehicle_type` column (this part's new attribute). Updated
  `ARCHITECTURE.md`'s schema block to match, and also corrected its
  `frames_fts` definition: it's no longer the external-content-over-
  `frames.description` table I originally wrote — see the content-design
  change below.
- **FTS content = description + detection fields** (not just description):
  `_build_fts_content` concatenates each frame's description with every
  detection's `label`/`color`/`make`/`model`/`vehicle_type`/`activity`/
  `identity`/`zone`. This is *why* `search_text("truck")` finds the F150
  frames — the raw text only ever says "F150", never "truck";
  `vehicle_type` is Analyzer-derived and folded into the indexed text at
  write time. `frames_fts` is now a standalone FTS5 table (`content`
  column, `tokenize = 'porter unicode61'`), populated manually alongside
  `frames`/`detections` in the same insert — not SQLite's external-content
  mode, since the content no longer mirrors a single source column.
- `search_text`'s query handling: split the query into words, quote each
  individually (doubling internal `"`), join with spaces. FTS5 ANDs
  adjacent quoted terms by default, so multi-word queries still require
  every word, but every special character (`"`, `*`, `AND`/`OR`/`NOT`,
  `-`, parens) is matched as literal text inside quotes — never parsed as
  FTS5 query syntax. Documented, with the tradeoff (no exposed
  phrase/boolean query language), in `docs/INDEXING_NOTES.md`.
- `docs/INDEXING_NOTES.md`: the FTS5 explanation above, why not a vector
  DB yet (offline-by-default, small per-run data volume, literal queries
  are what's actually required), when I'd switch to embeddings
  (semantic/paraphrase queries, multi-drone/long-retention scale, synonym
  growth outpacing `vocab.yaml`), and the one-DB-per-run note below.
- **One DB per run, documented**: `frames.id` = `Frame.frame_id`, and the
  Simulator assigns that sequentially *per scenario file* — so
  `night_patrol.json` and `normal_day.json` both start at 1. Loading two
  scenarios into the same `FrameIndex` would collide. Noted in
  `INDEXING_NOTES.md`; this part never indexes two scenarios into one
  instance.
- `tests/test_frame_index.py`: FTS5 sanity check, round-trip, inclusive
  time-range boundaries, combined object+time filtering, batch atomicity
  (duplicate `frame_id` → nothing from that batch persists, including the
  batch's own earlier, individually-valid item), empty-index queries,
  7 special-character `search_text` cases (`"`, `*`, `AND`, an
  injection-shaped string, two operator words, a mid-word `*`, and empty
  string) — all assert "doesn't crash, returns a list", `count_by_label`,
  a full `Simulator → RuleBasedAnalyzer → FrameIndex` integration test
  over `night_patrol.json`, and a 10k-synthetic-frame timing test.

Real pytest output (`.venv`, `-v -s`):
```
collected 88 items
... all 88 PASSED ...

--- 10k-FRAME TIMING ---
insert 10000 frames (1 transaction): 0.0444s
query_by_time (full range):          0.0693s
query_by_object(vehicle_type='truck'): 0.0043s
search_text('truck'):                0.0058s

88 passed in 0.39s
```

Review / customize:
- `query_by_object`/`search_text` return `list[Frame]` (distinct matching
  frames), not detections — if a frame has multiple detections and only
  one matches a filter, you get the frame but not which detection matched
  without a follow-up `get_detections(frame_id)` call. This was a
  judgment call for this part's scope; flagging it in case the later
  Query API wants detection-level results directly.
- `search_text`'s literal-word-AND behavior (see above) means there's
  currently no way to do an exact phrase or OR/NOT query — intentional
  for now, not reconsidered against any real requirement yet.
- The `entities`/`entity_visits` tables exist but nothing writes to them;
  they'll need the Context Memory part to do anything.
- `FrameIndex` catches `sqlite3.Error` (broad) and re-raises as
  `FrameIndexError` — this also catches programming errors (e.g. a typo'd
  column name), not just the duplicate-key case it's tested against.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 4 (Cross-Domain/Indexing) — "a basic frame-by-frame
  indexing system stored in a database with timestamps," queryable by
  time or object, is exactly this part.
- Expected Output "Indexed Frames: Queryable by time or object" —
  `query_by_time`/`query_by_object`/`search_text` are the direct
  implementation of that line.
- Contributes to "Experimentation & Innovation" (deriving `vehicle_type`
  and folding it into the FTS content so a derived attribute, not just
  literal text, is searchable) and "Reasoning & Scalability" (the
  10k-frame timing numbers and `INDEXING_NOTES.md`'s discussion of when
  this approach would need to change).

---

## Part 5 — Alert Engine (2026-11-26)

What was generated:
- `config/alert_rules.yaml`: one section per rule (`loitering`,
  `restricted_zone`, `unknown_vehicle`, `low_battery`), each with its
  label/activity/identity values, time window(s), cooldown, and severity —
  nothing threshold-like lives in Python. `loitering.min_consecutive_frames:
  2` and `loitering.max_gap_seconds: 300` per your review changes.
  `low_battery.tiers` is a list of two independent tiers (`warning`
  <20%/recover>25%, `critical` <10%/recover>15%), each with its own
  hysteresis arm/disarm state.
- `src/dsa/alerts/engine.py`: `AlertEngine.evaluate(frame, detections) ->
  list[Alert]`, `AlertConfigError`, plus `reload_config()`. Implements the
  four rules that need no persisted entity memory (rule 5 — same vehicle
  entering N+ times — needs that and is deferred to Part 6; see the new
  note in `docs/ARCHITECTURE.md`'s Alert Engine section).
- `src/dsa/alerts/__init__.py`: re-exports, mirroring the `analyzer`/`index`
  package pattern.
- `docs/ARCHITECTURE.md`: updated the severity-vocabulary note (loitering
  and unknown-vehicle are now `warning`, restricted-zone and battery-critical
  are `critical` — per your review change) and added a "Part 5 scope"
  paragraph under the Alert Engine bullet describing its short-window state
  and the rule-5 deferral.

**Design decisions made in this part (per your review instructions):**
- **Alert.timestamp vs. the sample message.** `Alert.timestamp` is the time
  the engine *confirms* the episode (the frame where the consecutive-frame
  minimum is reached — `00:02:00` for the real midnight episode, now that
  `min_consecutive_frames=2`), not the episode's start; the message embeds
  the start time explicitly (`"...since 00:01:00"`). Rationale: the engine
  can't know frame 1 is loitering rather than a momentary pause until the
  minimum streak is observed, so "when was this raised" and "since when
  has this been going on" are genuinely different timestamps, and the
  message is where the sample's intent ("since <start>") belongs.
- **Loitering streak reset rules** (your correction to my original design,
  which reset a zone's streak whenever the drone wasn't currently detecting
  loitering there, including just being elsewhere): a zone's streak now
  resets *only* when (a) the drone's current frame is physically at that
  zone (`frame.telemetry.location == zone`) and sees no loitering there, or
  (b) the gap since that zone's last loitering observation exceeds
  `max_gap_seconds`. Being elsewhere no longer clears an in-progress streak
  — tested directly (`test_loitering_not_reset_when_drone_is_elsewhere` vs.
  `test_loitering_resets_when_drone_observes_zone_quiet` vs.
  `test_loitering_gap_reset`).
- **Cooldown uses simulated (frame) time, not wall-clock**, and handles a
  day wrap: `now_s < last_alert_s` is treated as having rolled into a new
  day (`+86400`) rather than going negative — tested at an exact boundary
  (`180s` elapsed across midnight, under a `300s` cooldown, suppressed;
  `360s` elapsed, allowed).
- **Cooldown/dedup generalized to all three detection-based rules** (the
  prompt only named loitering explicitly), since the same "one alert per
  ongoing condition, not one per frame" problem applies to a multi-frame
  restricted-zone trespass or idling unknown vehicle just as much — flagging
  this since it's broader than literally asked for.
- **Restricted-zone rule keys off the Analyzer's existing `trespassing`
  activity tag** (`rule_analyzer.py` already sets this for a `person` in a
  `zone_categories.restricted` zone), not a hardcoded zone-name string —
  avoids duplicating zone-category data into a second config file and
  avoids a hardcoded zone name in Python. Tested directly
  (`test_restricted_zone_requires_trespassing_tag_not_zone_string`).

Real pytest output (`.venv`, `-v -s`, full suite):
```
collected 116 items
... all 116 PASSED ...

--- SCENARIO ACCURACY (night_patrol.json + normal_day.json) ---
TP=19 FP=0 FN=0
precision=1.000 recall=1.000
--- HELD-OUT ACCURACY (tests/data/heldout_descriptions.json) ---
TP=18 FP=0 FN=0
precision=1.000 recall=1.000
--- 10k-FRAME TIMING ---
insert 10000 frames (1 transaction): 0.0431s
query_by_time (full range):          0.0706s
query_by_object(vehicle_type='truck'): 0.0048s
search_text('truck'):                0.0048s

116 passed in 0.52s
```
28 of those 116 are new (`tests/test_alert_engine.py`); the other 88 are
the unchanged Part 2–4 suite, confirming no regression.

Review / customize:
- Default thresholds (`min_consecutive_frames=2`, `max_gap_seconds=300`,
  `cooldown_seconds=300` across all three rules, `recover_above_pct=25.0`/
  `15.0`) are proposals sized to exercise the real scenario data cleanly —
  worth a deliberate second look before relying on them for a real
  deployment, since they weren't derived from any real-world loitering/
  battery-recovery timing data.
- The generalized cooldown on restricted-zone and unknown-vehicle (not just
  loitering) means a trespasser staying in a restricted zone for several
  minutes only alerts once per `cooldown_seconds`, not continuously — this
  was my call, not explicitly requested; reconsider if you'd rather have a
  trespass re-alert on every frame regardless of cooldown.
- `AlertEngine` is a stateful object (loitering streaks, battery arm/disarm,
  cooldown timestamps all live on the instance) — reusing one instance
  across unrelated scenario runs, or two drones, will cross-contaminate
  that state; each run/drone needs its own `AlertEngine()`.
- Low-battery alerts carry no `entity_id` (telemetry-only, matches
  `Alert`'s existing nullable-by-omission shape); loitering/restricted/
  vehicle alerts also currently carry no `entity_id` even though they're
  object-driven, since there's no Context Memory yet to supply one — this
  will likely need revisiting in Part 6.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 1 (Real-time rule-based alerts) — this part *is* that
  requirement: declarative rules, configurable thresholds, dedup/cooldown,
  and a console-ready `list[Alert]` output per frame.
- Core Requirement 5 (QA & Testing) — exact-expectation tests against both
  real scenarios (not just synthetic cases), plus boundary, hysteresis,
  dedup, gap-reset, "elsewhere vs. observed-quiet," day-wrap, config-reload,
  and malformed-config tests.
- Contributes to "Correctness & Model Performance" (the exact
  `night_patrol.json`/`normal_day.json` alert-count assertions are the
  evidence) and "Reasoning & Scalability" (the short-window-vs-persisted-
  memory tradeoff is explicit, with rule 5's deferral to Part 6 documented
  rather than faked with a stub).

## Part 6 — Context Memory: entity tracking (2026-11-26)

What was generated:
- `config/memory.yaml`: `visit_gap_minutes` (5.0), `leaving_activity`
  ("leaving"), bounded-window sizes (`recent_events_window: 200`,
  `recent_alerts_window: 50`), and `eviction.{max_inactive_hours,
  max_standalone_entities}` (2.0h / 500) — nothing hardcoded in Python.
- `src/dsa/memory/context.py`: `EntityTracker.update(frame, detections) ->
  list[Event]`, `MemoryConfigError`, `TrackedEntity`/`Visit` dataclasses,
  plus `get_entity`, `visits_today`, `entity_count`, `recent_events`,
  `summary_text`, `record_alerts`, `snapshot_to`/`restore_from`.
- `src/dsa/memory/__init__.py`: re-exports, mirroring the existing package
  pattern.
- `src/dsa/index/frame_index.py`: added `zones_visited`/`last_activity`
  columns to `entities` (additive, same precedent as Part 3/4's
  `detections.identity`/`vehicle_type`), plus `save_entities_snapshot`/
  `load_entities_snapshot` (full-replace, one transaction, explicit `id`s
  so a restored tracker's entity_id matches what it was snapshotted with).
- `src/dsa/alerts/engine.py`: Rule 5 (`repeat_vehicle_entry`, new
  `config/alert_rules.yaml` section, `min_visits: 2`/`severity: info`) as
  a **separate** `evaluate_entity_events(events: list[Event]) ->
  list[Alert]` method — `evaluate()`'s Part 5 signature is unchanged.
- `docs/ARCHITECTURE.md`: expanded the Context Memory bullet with the
  Part 6 implementation (identity/episode design, state-aware visits, day
  wrap, bounded memory, snapshot/restore limitation), the `entities`
  schema's two new columns, and marked Rule 5 implemented in the Alert
  Engine section.

**Design decisions made in this part (per your review instructions):**
- **Vehicle identity threshold.** A `vehicle` detection is "identifiable"
  (gets a persistent cross-gap identity) if **any** of color/make/model is
  stated — not all three. A vehicle with **none** of the three (e.g. the
  23:10 "unfamiliar vehicle") is never merged with anything, even a later
  sighting with the same blank attributes, because there is no way to tell
  two such sightings apart; merging would risk a false "recurring visitor"
  claim, which is worse for a security tool than under-counting. Persons
  get the same treatment (no identity signal exists at all) — tracked as
  zone-scoped episodes, not identities. Within this, I added a refinement
  beyond your wording: an unidentifiable vehicle/person *does* merge across
  **consecutive** sightings with no gap (that's ordinary object
  persistence, not a recurrence claim) — it just can never survive a gap.
  Tested directly (`test_unknown_vehicle_not_merged_across_a_gap`,
  `test_standalone_gap_G_plus_1_creates_a_new_entity_not_merged`).
- **State-aware visits.** Implemented via a per-entity `last_activity`
  field: a re-sighting extends the current visit unconditionally if the
  entity's last known activity wasn't "leaving" (presumed still present);
  otherwise a gap > `visit_gap_minutes` starts a new visit. Verified against
  your exact example (`test_parked_twice_30_minutes_apart_is_one_visit`)
  and both sides of the gap boundary when the last state *was* "leaving".
- **Eviction.** Only standalone (episode) entities are evicted — persistent
  vehicle identities never are, since that's real state (bounded by how
  many *distinct named* vehicles are ever seen), not a leak. Two
  independent bounds: inactivity (`max_inactive_hours`) and a hard cap
  (`max_standalone_entities`) applied every `update()` call, so a steady
  stream of distinct never-repeating sightings can't grow memory
  unboundedly even if every single one is still "fresh" — proven by
  `test_10k_standalone_entities_stay_bounded` (10,000 distinct entities in,
  exactly 500 — the cap — out).
- **Day wrap.** Detected the same way as Part 5's cooldown day-wrap (a
  frame's timestamp numerically earlier than the previous one). On wrap,
  every entity's `visits_today` resets to 0; `visit_count` (lifetime) does
  not. Documented limitation: a vehicle continuously present across
  midnight will show `visits_today` restarting at 0 even though it never
  left — there's no mid-visit "spans two days" distinction.
- **`summary_text()` for Part 8.** Includes tracked vehicles (visits,
  zones, first/last seen), the 10 most recent person/unidentified-vehicle
  episodes, and the 10 most recent alerts (fed in via the new
  `record_alerts()` method, since `AlertEngine` and `EntityTracker` are
  otherwise independent objects with no reference to each other).
- **Snapshot/restore.** Fully resumable for persistent vehicle identities
  (verified by extending a visit on a *restored* tracker). Standalone
  episodes round-trip their data exactly but are restored as closed (no
  "still open" flag in the schema) — documented as a limitation, not
  silently glossed over, and directly tested
  (`test_snapshot_restore_round_trip_resumes_vehicle_and_preserves_episode_data`).

Real pytest output (`.venv`, `-v -s`, full suite):
```
collected 144 items
... all 144 PASSED ...

--- SCENARIO ACCURACY (night_patrol.json + normal_day.json) ---
TP=19 FP=0 FN=0
precision=1.000 recall=1.000
--- HELD-OUT ACCURACY (tests/data/heldout_descriptions.json) ---
TP=18 FP=0 FN=0
precision=1.000 recall=1.000
--- 10k STANDALONE-ENTITY TIMING ---
10,000 updates, each a brand-new standalone entity: 9.7105s
final entity_count(): 500
--- 10k-FRAME TIMING ---
insert 10000 frames (1 transaction): 0.0637s
query_by_time (full range):          0.0999s
query_by_object(vehicle_type='truck'): 0.0062s
search_text('truck'):                0.0058s

144 passed in 10.21s
```
28 of those 144 are new in `tests/test_context_memory.py`; 3 more are new
in `tests/test_alert_engine.py` (Rule 5's `evaluate_entity_events`); 3 more
are new in `tests/test_frame_index.py` (the snapshot round trip); the
remaining 110 are the unchanged Part 2–5 suite, confirming no regression.

Review / customize:
- `max_standalone_entities=500`/`max_inactive_hours=2.0` are proposals, not
  derived from any real deployment's traffic — the 10k-entity test proves
  boundedness, not that 500 is the *right* number for a real property.
- The eviction sweep is O(standalone entity count) per `update()` call —
  fine at the 500-entity cap used here (the 10k test takes ~10s mostly from
  this, not from insertion itself), but would want a smarter structure
  (e.g. a min-heap by `last_seen`) if the cap were raised significantly.
- `Alert` still has no `entity_id` field (flagged as a gap in Part 5's
  entry) — Rule 5's alert is object-driven and arguably should carry one,
  but I didn't want to change the `Alert` model/schema without being asked;
  worth deciding before Part 7/8 build on top of it.
- Restored standalone episodes can't be resumed (see above) — if Part 7/8
  need that, the snapshot schema would need an explicit "open" flag, which
  I deliberately didn't add to avoid widening `entities` further than this
  part's requirements called for.
- `visits_today` after a day wrap is a simplification (see above) — revisit
  if a later part needs exact cross-midnight visit semantics.

Assignment requirements/metrics satisfied (per `docs/ASSIGNMENT.md`):
- Core Requirement 2 (Design/Architecture) — fills in the `entities`/
  `entity_visits` tables that were deliberately left open in Part 1/4's
  design, closing the loop on the storage design for alerting.
- Core Requirement 3 (Development/Prototype) — a second AI-generated core
  component (entity tracking + recurrence alerting) beyond Part 5's rule
  engine.
- Core Requirement 5 (QA & Testing) — exact-expectation tests against both
  real scenarios, plus state-awareness, gap-boundary, no-merge-across-gap,
  day-wrap, eviction/bounded-memory, and snapshot/restore tests.
- Expected Output ("Blue Ford F150 spotted at garage, 12:00") — now backed
  by real entity identity and visit tracking, not just a per-frame log line.
- Contributes to "Reasoning & Scalability" (the identity-threshold and
  no-merge-across-a-gap choices are argued, not assumed; the bounded-memory
  proof is a direct test, not a claim) and "Correctness & Model
  Performance" (exact visit-count assertions against the real scenarios).

### Addendum — demo_memory.py + Alert.entity_id (2026-11-26)

What was generated:
- `scripts/demo_memory.py`: runs `night_patrol.json` through Simulator ->
  RuleBasedAnalyzer -> `EntityTracker` (+ `AlertEngine.evaluate_entity_events`),
  printing each memory Event (magenta `new_entity`, green `new_visit`) and
  Rule 5 Alert (blue `info`) as they happen, then a rich table of
  `tracker.all_entities()` and the final `summary_text()`.
- `dsa.models.Alert.entity_id: int | None = None` — matches the `entity_id`
  column `docs/ARCHITECTURE.md`'s documented `alerts` table already had
  (from Part 1), now actually present on the model. Populated in
  `AlertEngine.evaluate_entity_events` (Rule 5) from the triggering Event's
  `entity_id`; still `None` for rules 1–4 (loitering/restricted/vehicle/
  battery), since those aren't run through Context Memory's identity
  resolution — noted as a gap, not silently left inconsistent.
- **Persistence ("where relevant"):** there is still no durable `alerts`
  table in code (only documented, for a future part) — the only place
  `Alert` data is held at all is `EntityTracker`'s bounded `_recent_alerts`
  buffer (`record_alerts()`). That buffer previously wasn't snapshotted at
  all; I added `recent_alerts` to `FrameIndex`'s schema plus
  `save_alerts_snapshot`/`load_alerts_snapshot`, and wired them into
  `EntityTracker.snapshot_to`/`restore_from` alongside entities/visits, so
  `entity_id` (and the rest of a buffered Alert) now survives a snapshot/
  restore round trip. This is explicitly documented in
  `docs/ARCHITECTURE.md` as distinct from — not a replacement for — the
  still-unbuilt durable `alerts` table.
- `EntityTracker.all_entities()`: small new public accessor (ordered by
  entity_id) so the demo script doesn't need to reach into the private
  `_entities` dict.

Real pytest output (`.venv`, `-v -s`, full suite): `149 passed` (5 new:
2 in `tests/test_models.py` for `entity_id` default/set, 1 in
`tests/test_alert_engine.py` asserting Rule 5 carries it through, 3 in
`tests/test_frame_index.py` for the `recent_alerts` snapshot round trip —
plus the existing snapshot/restore test in `tests/test_context_memory.py`
extended to cover the alert round trip rather than added as a new test).

Real demo output (`python scripts/demo_memory.py`): events print in frame
order (`new_entity`/`new_visit`), the Rule 5 alert fires once at `16:30:00`
with `entity 4` (the F150's id in this run), and the final table/
`summary_text()` show 2 visits for the F150, 1 each for the white van and
the standalone unknown vehicle. (Table columns wrap in a narrow terminal —
cosmetic, same as Part 5's `demo_alerts.py` note, not a bug.)

Review / customize:
- Entity ids are assigned in detection order within a run (not stable
  across runs/scenarios) — fine for this demo and the tests, but don't
  hardcode an id anywhere that needs to survive a different run.
- Rules 1–4 still don't carry `entity_id` on their alerts — if a later
  part wants that, it would need those rules to consult Context Memory
  too (they currently only see raw `(frame, detections)`), which is a
  bigger change than this request asked for.
