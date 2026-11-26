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

---

## Part 7 — Pipeline integration and CLI (2026-11-26)

What was generated:
- `src/dsa/pipeline.py`: `Pipeline` — Simulator → Analyzer → EntityTracker
  → AlertEngine → FrameIndex, generator-based (`Pipeline.frames()` yields
  one `PipelineTickResult` per frame; `Simulator.frames()` is never
  materialized into a list). Buffers frames/events/alerts and flushes them
  to `FrameIndex` atomically every `batch_size` frames (`batch_size=50`
  default), snapshots Context Memory every `snapshot_every` frames
  (default 100) and once more at the end. Feeds **every** alert (not just
  Rule 5 — the gap Part 6 flagged) into `EntityTracker.record_alerts()`.
  Writes `logs/events.log` (gitignored) incrementally as frames are
  processed: a "spotted" line per Context Memory `Event` (never per frame)
  and an `ALERT [...] (raised ...)` line per `Alert` — exact format/verb
  rules below. `resume=True` restores `EntityTracker.restore_from(index)`
  and skips any frame at or below a watermark (explicit
  `resume_after_frame_id`, or auto-detected via the new
  `FrameIndex.max_frame_id()`).
- `src/dsa/cli.py`: `dsa run/query/alerts/summary`, `argparse` + `rich`
  (no new dependency — `rich` was already a dependency, used the same way
  `scripts/demo_*.py` already use it). `dsa run` refuses an existing
  `--db` unless `--overwrite` (which deletes the file, and any `-wal`/
  `-shm` sidecars, first). `dsa query` adds `--activity`/`--make`/
  `--model` to the object filters already in `FrameIndex.query_by_object`
  and shows the *matched detections* (via `get_detections`), not just the
  matching frames. `pyproject.toml` gained `[project.scripts] dsa =
  "dsa.cli:main"`.
- `src/dsa/index/frame_index.py`: `events`/`alerts` tables actually
  implemented (Part 1 only ever documented their shape) —
  `add_events_batch`/`add_alerts_batch`/`get_events`/`get_alerts`, plus
  `max_frame_id()`. New `transaction()` context manager: lets a caller
  commit several inserts (a chunk's frames + events + alerts) as one
  SQLite transaction instead of three independent ones — see the design
  decision below. `entities.vehicle_type` column added (threads through
  `save_entities_snapshot`/`load_entities_snapshot`). New
  `episode_digest`/`episode_zone_counts` tables +
  `save_episode_digest_snapshot`/`load_episode_digest_snapshot` (see
  Context Memory below).
- `src/dsa/memory/context.py`: standalone episodes now emit event type
  `"new_episode"`, not `"new_entity"` (reserved for an actual new vehicle
  *identity*). `TrackedEntity.vehicle_type` + a `description()` fallback
  chain: make/model → color+vehicle_type ("White van") →
  "Unidentified vehicle" → "Person". New bounded **episode digest**
  (`deque[EpisodeDigestEntry]`, `episode_digest_window` in
  `config/memory.yaml`) recording `{description, zone, start_ts, end_ts}`
  at the moment a standalone episode is evicted, plus an unbounded
  `zone -> count` tally incremented per new episode. Both round-trip
  through `snapshot_to`/`restore_from` — required specifically because
  `dsa summary` only ever sees Context Memory via `restore_from()`.
  `summary_text()` gained "Episode digest" + "Episode counts by zone"
  sections, and its existing live-episode line now uses `description()`
  instead of raw `entity.label` (a pre-existing Part 6 inconsistency this
  surfaced and fixed).
- `config/memory.yaml`: new `episode_digest_window: 100`.
- `docs/ARCHITECTURE.md`: Pipeline + CLI components, the atomic-
  transaction/resume design, the event-log format/verb rules, the
  `new_episode`/`description()`/episode-digest changes, "every alert
  recorded" note, and the `events`/`alerts`/`episode_digest`/
  `episode_zone_counts` schema additions.
- `README.md`: CLI usage + `--speed` semantics (simulated seconds per
  real second).

**Design decisions made in this part:**
- **Fresh-DB enforcement lives in the CLI, not `FrameIndex`.** `dsa run`
  refuses an existing `--db` path (clear error) unless `--overwrite` is
  passed; `FrameIndex` itself is unchanged (`CREATE TABLE IF NOT EXISTS`).
- **`events.entity_id`/`alerts.entity_id` are not foreign keys**, unlike
  `recent_alerts.entity_id`. This was a real bug caught by the first
  pytest run, not a design foresight: `entities` is a periodic, full-
  replace snapshot, while events/alerts are appended every chunk, so
  `PRAGMA foreign_keys = ON` spuriously rejected an `entity_id` referencing
  an entity not yet snapshotted. Dropping the FK (keeping the column) was
  the correct fix given the periodic-snapshot design, not a workaround.
- **One atomic transaction per chunk** (`FrameIndex.transaction()`), not
  three independent ones (frames, then events, then alerts) — per your
  review request. This makes `max_frame_id()` a safe resume watermark: a
  frame can never be persisted without its own events/alerts. Verified
  with a real (non-mocked) mid-chunk failure test: an alert whose
  `frame_id` doesn't exist yet trips the `frames` FK *after* the frame/
  event inserts in the same transaction already ran, proving the whole
  chunk — including the parts that "succeeded" — rolls back together; a
  resume afterward reprocesses exactly the missing frames with no gaps or
  duplicates (`test_resume_after_mid_chunk_failure_no_loss_or_duplication`,
  `test_transaction_rolls_back_everything_on_mid_chunk_failure_and_retry_is_clean`).
  The event log is explicitly *not* covered by this guarantee (documented
  in `ARCHITECTURE.md`) — it's written per-frame before a chunk's flush,
  so a failed-then-resumed chunk's frames get re-logged; accepted since the
  log is for a human tailing a live run, not a queryable record.
- **One spotted line per visit, not per entity-creating-event.** A
  persistent vehicle's first-ever visit emits both `new_entity` and
  `new_visit` in the same tick; the log writer skips the `new_entity` line
  and writes only the `new_visit` one ("... spotted ..."), per your review
  request. Both events still persist separately to the durable `events`
  table (10 rows for `night_patrol.json`, vs. 8 spotted lines in the log).
- **Spotted-line verb**: "spotted" specifically for a first-ever visit
  (`new_entity`+`new_visit` merged, or a brand-new `new_episode`'s
  activity when none is known); otherwise the triggering detection's
  *activity* (e.g. "Blue Ford F150 **entering** at Garage, 16:30:00." for
  the F150's *return* visit, vs. "**spotted**" for its first one;
  "Person **loitering** at Main Gate, 00:01:00." for a fresh episode).
- **Resume doesn't restore `AlertEngine` state.** Only Context Memory is
  snapshotted/restored; a rule's cooldown/streak/hysteresis state is not.
  `test_pipeline_resume_matches_unbroken_run` deliberately resumes at a
  boundary (frame 37, 12:30:00) clear of any in-progress loitering streak
  or cooldown so the comparison is exact — documented as a real limitation
  in `ARCHITECTURE.md`, not glossed over.

Real pytest output (`.venv`, `-v -s`, full suite):
```
collected 177 items
... 176 passed, 1 skipped ...

--- SCENARIO ACCURACY (night_patrol.json + normal_day.json) ---
TP=19 FP=0 FN=0
precision=1.000 recall=1.000
--- HELD-OUT ACCURACY (tests/data/heldout_descriptions.json) ---
TP=18 FP=0 FN=0
precision=1.000 recall=1.000
--- 10k STANDALONE-ENTITY TIMING ---
10,000 updates, each a brand-new standalone entity: 8.2248s
final entity_count(): 500
--- 10k-FRAME TIMING ---
insert 10000 frames (1 transaction): 0.0432s
query_by_time (full range):          0.0491s
query_by_object(vehicle_type='truck'): 0.0297s
search_text('truck'):                0.0044s

176 passed, 1 skipped in 9.90s
```
The 1 skip is `test_dsa_console_script_runs_end_to_end` — `shutil.which("dsa")`
found nothing because this shell's PATH doesn't include `.venv/Scripts`
(the venv isn't "activated" in this tool's shell); confirmed separately
that `.venv/Scripts/dsa.exe run ...` works correctly, and the module-level
equivalent (`python -m dsa.cli run ...`, `test_cli_module_runs_via_python_dash_m`)
passes. After `pip install -e .` (re-registers the entry point), re-running
the full suite: `180 passed, 1 skipped` — still just that one PATH-related
skip, not a regression.

27 of the 180 passing tests are new in `tests/test_pipeline.py`; 17 are new
in `tests/test_cli.py`; the rest are new/updated assertions across
`tests/test_frame_index.py` (events/alerts/transaction/episode-digest
tables) and `tests/test_context_memory.py` (`new_episode` rename,
`description()` fallback, episode digest) — the remaining ~130 are the
unchanged Part 2–6 suite, confirming no regression.

Real CLI output (`dsa run data/scenarios/night_patrol.json --db out/run.db`,
fresh `logs/events.log`):
```
Run complete: 62 frames, 10 events, 6 alerts
 Alerts by severity
+------------------+
| Severity | Count |
|----------+-------|
| critical |     2 |
| warning  |     3 |
| info     |     1 |
+------------------+
```
`logs/events.log` (14 lines — 8 spotted, 6 alert):
```
Person loitering at Main Gate, 00:01:00.
ALERT [WARNING] Person loitering at Main Gate since 00:01:00 (raised 00:02:00)
Person walking at Main Gate, 02:00:00.
Person trespassing at Restricted Zone, 03:00:00.
ALERT [CRITICAL] Person in restricted zone: Restricted Zone (raised 03:00:00)
Blue Ford F150 spotted at Garage, 12:00:00.
Person loitering at Main Gate, 12:10:00.
White van spotted at Loading Dock, 12:45:00.
Blue Ford F150 entering at Garage, 16:30:00.
ALERT [INFO] Blue Ford F150 entered Garage (visit 2 today) (raised 16:30:00)
ALERT [WARNING] Drone battery warning: 18.0% at Front Yard (raised 18:30:00)
ALERT [CRITICAL] Drone battery critical: 8.0% at East Perimeter (raised 22:00:00)
Unidentified vehicle idling at Main Gate, 23:10:00.
ALERT [WARNING] Unidentified vehicle detected at Main Gate after hours (raised 23:10:00)
```
`dsa query --db out/run.db --vehicle-type truck` → the F150's 4 frames
(12:00/12:01/12:02/16:30), each with its matched detection's attributes.
`dsa query --db out/run.db --from 00:00:00 --to 01:00:00` → the 4 midnight
loitering frames. `dsa query --db out/run.db --activity loitering` → those
4 plus the 3 daytime-loiterer frames (12:10/12:11/12:12 — 12:13 is
"walking", correctly excluded). `dsa alerts --db out/run.db` → all 6
alerts. `dsa summary --db out/run.db`:
```
Context Memory summary:
Tracked vehicles:
  - Blue Ford F150 (id 4): 2 visit(s), zones=[Garage], first_seen=12:00:00, last_seen=16:30:00
  - White van (id 6): 1 visit(s), zones=[Loading Dock], first_seen=12:45:00, last_seen=12:45:00
Recent person/unidentified-vehicle episodes (1 shown):
  - Unidentified vehicle in Main Gate from 23:10:00 to 23:10:00
Episode digest, older episodes (4 shown):
  - Person in Main Gate from 00:01:00 to 00:04:00
  - Person in Main Gate from 02:00:00 to 02:00:00
  - Person in Restricted Zone from 03:00:00 to 03:00:00
  - Person in Main Gate from 12:10:00 to 12:13:00
Episode counts by zone:
  - Main Gate: 4
  - Restricted Zone: 1
Recent alerts:
  - [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00)
  - [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00)
  - [INFO] Blue Ford F150 entered Garage (visit 2 today) (16:30:00)
  - [WARNING] Drone battery warning: 18.0% at Front Yard (18:30:00)
  - [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00)
  - [WARNING] Unidentified vehicle detected at Main Gate after hours (23:10:00)
```
This is the concrete proof for requirement (b): all 5 expected episodes
(00:01 loiterer, 02:00 walker, 03:00 trespasser, 12:10 loiterer, 23:10
vehicle) are present even though 4 of them were long evicted from live
memory by the time this summary was generated — 3 via the episode digest,
which only works because it's persisted through `restore_from()` (a gap
caught and fixed mid-part: without that persistence, `dsa summary`
specifically — as opposed to the in-process `EntityTracker` the unit tests
exercise — would show an empty digest, since it only ever reads a restored
tracker).

Review / customize:
- `batch_size=50`/`snapshot_every=100` are proposals sized for this
  scenario's scale, not derived from any real throughput requirement —
  worth a deliberate second look before a real deployment.
- The event log's lack of a transactional guarantee with the database
  (see design decisions above) means a human watching `logs/events.log`
  live during a run that later needs to resume will see some lines twice.
  If that's unacceptable, the log writer would need to defer writing until
  its chunk actually commits — not done here since it would make the log
  no longer live-tailable during a real-time-paced run, which seemed like
  the wrong tradeoff for a "human-readable, live" log specifically.
- `dsa query` ANDs all given filters and otherwise behaves exactly like
  `FrameIndex.query_by_object`/`search_text` (e.g. `--text` ignores the
  other filters, consistent with those methods already not composing) —
  no new query semantics were invented for the CLI.
- `--overwrite` deletes `-wal`/`-shm` sidecars defensively even though
  `FrameIndex` never enables WAL mode today (no sidecars currently exist)
  — harmless now, future-proofs the flag if that ever changes.
- The episode digest's `episode_digest_window: 100` default is a proposal,
  not derived from any real deployment's episode volume.

Assignment requirements/metrics satisfied (per `docs/ASSIGNMENT.md`):
- Core Requirement 3 (Development/Prototype) — this part is what actually
  makes the system runnable end-to-end as a single command, closing the
  gap between "the components exist and are tested" and "a user can run
  this." The CLI is the first part with no code/test-reading required to
  use the system.
- Core Requirement 5 (QA & Testing) — exact-expectation end-to-end tests
  (log content, persisted alert sequence) against real scenario data, a
  streaming test proving generator-based processing, and a genuine
  (non-mocked) failure-injection + resume test proving no data loss or
  duplication, not just a happy-path demo.
- Expected Output ("Indexed Frames: Queryable by time or object",
  "real-time alerts," "Blue Ford F150 spotted at Garage, 12:00") — `dsa
  query`/`dsa alerts`/the event log are the direct, user-facing
  implementation of these lines, not just internal data structures.
- Contributes to "Reasoning & Scalability" (the atomic-transaction/resume-
  watermark design is argued and tested against a real failure, not
  assumed) and "Correctness & Model Performance" (the exact alert
  sequence/log-content assertions, and the summary-digest proof that
  requirement (b) is actually satisfiable through the CLI, not just in a
  unit test that never exercises `restore_from()`).

### Addendum — 5 post-review fixes (2026-11-26)

What was generated/fixed:
1. **Log truncation.** `Pipeline` now opens `logs/events.log` in `"w"`
   mode for a fresh (non-resume) run and `"a"` only when `resume=True` —
   previously it always appended, so re-running the same scenario (e.g.
   repeated `dsa run --overwrite` calls during manual testing) kept
   accumulating every prior run's lines in the same default log file (210
   lines = 15 runs' worth, caught in review). New test:
   `test_fresh_run_truncates_log_not_appends` (two fresh runs to the same
   log path, asserts exactly one run's lines).
2. **`--label` resolves semantically.** New `_resolve_label_clause` in
   `frame_index.py`, used by `query_by_object(label=...)`: matches
   `label`, `vehicle_type`, `make`, OR `model` (case-insensitive, one
   parameterized OR-clause) instead of only the literal `label` column —
   `--label truck` previously returned nothing because no detection's
   `label` column is ever literally `"truck"` (only `"vehicle"`/
   `"person"`). New test:
   `test_query_by_object_label_resolves_semantically` (truck → frames
   30/31/32/46 exactly, van → the 12:45 frame, person still works,
   `"bicycle"` → `[]`), plus `--label truck`/`--label van` CLI tests.
3. **Chronological sort everywhere.** `search_text` ordered by
   `bm25(frames_fts)` (FTS5 relevance), not time — for a multi-frame match
   this could return e.g. 30, 31, 46, 32 instead of frame order. Changed
   to `ORDER BY frames.timestamp`, matching `query_by_time`/
   `query_by_object`. New test:
   `test_search_text_results_are_chronological_not_bm25_ranked`.
   `docs/INDEXING_NOTES.md` updated with a "Result order" note.
4. **10 events vs. 8 logged lines, now explained in `ARCHITECTURE.md`**
   (not just `AI_USAGE.md`): the Pipeline section now states explicitly
   that a persistent vehicle's `new_entity` event is *always* skipped in
   the log in favor of its paired `new_visit` line, and that this is
   exactly the 2-event gap (F150's and the white van's first visits) —
   `tests/test_pipeline.py` already asserted both the 10 and the 8.
5. **Consistent vehicle wording + activity in the digest.** All vehicle
   lines (first visit, return visit, or a standalone/unidentified-vehicle
   episode) now read `"<description> spotted at <zone> (<activity>),
   <time>."` — previously a return visit said "entering" instead of
   "spotted," and a standalone vehicle episode said "idling" instead of
   "spotted (idling)," an inconsistency flagged in review. Person lines
   are unchanged (activity is still the verb). `EpisodeDigestEntry`
   gained an `activity` field (the entity's `last_activity` at eviction
   time), now shown in both `summary_text()`'s episode-digest *and* live-
   episode sections (e.g. `"Person loitering in Main Gate from 00:01:00
   to 00:04:00"`) for consistency between the two — persisted through
   `episode_digest.activity` (new column) so it survives snapshot/
   restore the same way the rest of the digest does.

Real pytest output (`.venv`, `-v -s`, full suite):
```
collected 184 items
... 183 passed, 1 skipped ...
183 passed, 1 skipped in 9.94s
```
Same single skip as before (`test_dsa_console_script_runs_end_to_end`,
PATH-related, not a regression) — 7 new tests this round, no failures.

Real CLI output (fresh `out/run.db`, fresh `logs/events.log`):
```
$ dsa query --db out/run.db --label truck
                    4 matching frame(s), showing matched detections
+-------------------------------------------------------------------------------------+
| Frame | Time     | Zone   | Label   | Color | Make | Model | VehicleType | Activity |
|-------+----------+--------+---------+-------+------+-------+-------------+----------|
| 30    | 12:00:00 | Garage | vehicle | blue  | Ford | F150  | truck       | entering |
| 31    | 12:01:00 | Garage | vehicle | blue  | Ford | F150  | truck       | parked   |
| 32    | 12:02:00 | Garage | vehicle | blue  | Ford | F150  | truck       | leaving  |
| 46    | 16:30:00 | Garage | vehicle | blue  | Ford | F150  | truck       | entering |
+-------------------------------------------------------------------------------------+

$ dsa query --db out/run.db --label van
                        1 matching frame(s), showing matched detections
+---------------------------------------------------------------------------------------------+
| Frame | Time     | Zone         | Label   | Color | Make | Model | VehicleType | Activity   |
|-------+----------+--------------+---------+-------+------+-------+-------------+------------|
| 38    | 12:45:00 | Loading Dock | vehicle | white | -    | -     | van         | delivering |
+---------------------------------------------------------------------------------------------+
```
`logs/events.log` (exactly 14 lines, confirmed with `wc -l`):
```
Person loitering at Main Gate, 00:01:00.
ALERT [WARNING] Person loitering at Main Gate since 00:01:00 (raised 00:02:00)
Person walking at Main Gate, 02:00:00.
Person trespassing at Restricted Zone, 03:00:00.
ALERT [CRITICAL] Person in restricted zone: Restricted Zone (raised 03:00:00)
Blue Ford F150 spotted at Garage (entering), 12:00:00.
Person loitering at Main Gate, 12:10:00.
White van spotted at Loading Dock (delivering), 12:45:00.
Blue Ford F150 spotted at Garage (entering), 16:30:00.
ALERT [INFO] Blue Ford F150 entered Garage (visit 2 today) (raised 16:30:00)
ALERT [WARNING] Drone battery warning: 18.0% at Front Yard (raised 18:30:00)
ALERT [CRITICAL] Drone battery critical: 8.0% at East Perimeter (raised 22:00:00)
Unidentified vehicle spotted at Main Gate (idling), 23:10:00.
ALERT [WARNING] Unidentified vehicle detected at Main Gate after hours (raised 23:10:00)
```
`dsa summary --db out/run.db`:
```
Context Memory summary:
Tracked vehicles:
  - Blue Ford F150 (id 4): 2 visit(s), zones=[Garage], first_seen=12:00:00, last_seen=16:30:00
  - White van (id 6): 1 visit(s), zones=[Loading Dock], first_seen=12:45:00, last_seen=12:45:00
Recent person/unidentified-vehicle episodes (1 shown):
  - Unidentified vehicle idling in Main Gate from 23:10:00 to 23:10:00
Episode digest, older episodes (4 shown):
  - Person loitering in Main Gate from 00:01:00 to 00:04:00
  - Person walking in Main Gate from 02:00:00 to 02:00:00
  - Person trespassing in Restricted Zone from 03:00:00 to 03:00:00
  - Person walking in Main Gate from 12:10:00 to 12:13:00
Episode counts by zone:
  - Main Gate: 4
  - Restricted Zone: 1
Recent alerts:
  - [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00)
  - [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00)
  - [INFO] Blue Ford F150 entered Garage (visit 2 today) (16:30:00)
  - [WARNING] Drone battery warning: 18.0% at Front Yard (18:30:00)
  - [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00)
  - [WARNING] Unidentified vehicle detected at Main Gate after hours (23:10:00)
```
Note the last digest line reads "Person **walking** in Main Gate from
12:10:00 to 12:13:00" rather than "loitering" — that episode's detected
activity changed from loitering (12:10–12:12) to walking (12:13) before
it closed, and the digest records `last_activity` (final observed state
at eviction), not first. This is correct, not a bug: a compact digest
necessarily summarizes to one activity per episode, and "what it was
last seen doing" is at least as defensible a choice as "what it started
doing" — flagging for awareness, not proposing a fix.

Review / customize:
- `--label`'s OR-across-four-columns resolution means a term that happens
  to match two different things ambiguously (not possible with today's
  vocab, but e.g. if a future `make`/`model` value collided with a
  `vehicle_type` string) would match both without distinction — fine
  given today's actual vocab, worth knowing if `config/vocab.yaml` grows.
- Dropping bm25 ranking from `search_text` in favor of chronological order
  is a real behavior change for anyone who *wanted* relevance ranking —
  not requested here, but worth knowing if a future part wants both (e.g.
  a `--sort relevance` option).

---

## Part 8 — Agent layer: Q&A, follow-up resolution, video summary (2026-11-26)

**Online path status, stated plainly up front**: no `ANTHROPIC_API_KEY`
exists anywhere in this development environment. The online
LangChain+ChatAnthropic path was never actually run against a real model
— it is structurally complete against `langchain==1.5.2`'s documented
`create_agent` tool-calling API (verified interactively, see below) and
exercised by tests via a scripted fake chat model, but that is not the
same as having been proven against a real API call. Treat it as
unverified until you run it with a key. The offline deterministic path
is fully tested and is what every example below actually exercises.

What was generated:
- `src/dsa/agent/tools.py`: 5 thin, bounded wrappers over existing
  `FrameIndex`/`EntityTracker` methods — `query_events`, `count_by_label`,
  `get_alerts`, `get_entity_history`, `summarize_day`. Every result caps
  at `max_tool_results` and reports `{"count", "truncated"}`.
  `query_events`/`get_alerts` auto-split a day-wrapping window (e.g.
  "last night" = 22:00:00..05:00:00) into two sub-queries and merge them
  — `FrameIndex.query_by_object`'s plain `timestamp >= ? AND timestamp <=
  ?` can't express a wrap on its own. `query_events` also resolves each
  result row to a persistent vehicle's Context Memory `entity_id` when
  possible (exact color/make/model match), `None` for persons/
  unidentified vehicles.
- `src/dsa/agent/config.py`: loaders for the two new config files below,
  plus three tiny re-reads of single values other parts' config files
  already own (alert_rules.yaml's `night_window`, memory.yaml's
  `leaving_activity`, vocab.yaml's zone/vehicle/person/activity terms) —
  same pattern every config loader in this project already uses, not a
  new shared abstraction.
- `src/dsa/agent/offline.py`: rule-based intent routing (summary > alerts
  > count > history > events > fallback, by keyword against
  `config/agent_intents.yaml`) + deterministic answer formatting, no
  network, no LangChain import at all. `ConversationState` tracks the set
  of entity ids the last query resolved to, for follow-up pronoun
  resolution.
- `src/dsa/agent/online.py`: `langchain.agents.create_agent` +
  `ChatAnthropic`, the 5 tools wrapped as `@tool`-decorated closures
  returning JSON strings, `prompts/agent_system.md` as the system prompt.
  Mechanical grounding check: extracts every timestamp/frame_id actually
  present in this turn's tool results and flags the final answer if it
  cites one that isn't.
- `src/dsa/agent/agent.py`: the public `Agent` class — `.ask()`,
  `.summarize()` — picks offline unless a key is set *and* online
  construction succeeds; catches any construction failure and falls back
  to offline with `warnings.warn(...)`, never a crash.
- `config/agent.yaml` (model/temperature/max_tokens/max_tool_results/
  max_history_turns) and `config/agent_intents.yaml` (intent keywords,
  pronouns, suspicious-activity list, time phrases) — new, nothing
  hardcoded in Python.
- `prompts/agent_system.md`: new, versioned (header + changelog, same
  convention as this file).
- `src/dsa/cli.py`: `dsa ask`, `dsa chat`, `dsa summarize`, each with an
  `--offline` flag to force the deterministic path regardless of
  environment.
- `src/dsa/memory/context.py`: two small new public accessors,
  `episode_digest()`/`episode_zone_counts()` — `summarize_day()` needed
  structured access to these, and reaching into `EntityTracker`'s
  underscore-prefixed internals from another package would have broken
  encapsulation for no good reason.
- `requirements.txt`: pinned `langchain==1.5.2`, `langchain-anthropic==1.7.12`,
  `langchain-core==1.8.4` (previously unpinned) — these were already
  installed in `.venv` from Part 0; pinning just records what's actually
  there, no new install.

**Design decisions and real bugs found by actually running this (per
your review requests):**
- **LangChain's agent API moved.** Checked interactively before writing
  any code: `langchain==1.5.2` only exposes `langchain.agents.create_agent`
  (a thin wrapper around a LangGraph `create_react_agent`-style tool-
  calling loop) — the pre-1.0 `create_tool_calling_agent`/`AgentExecutor`
  API your review flagged as having "moved in recent versions" no longer
  exists at all in this version. Pinned all three packages to what's
  actually installed so this can't silently drift again.
- **Testing the loop without a key**: `FakeMessagesListChatModel` doesn't
  implement `bind_tools` by default, so `create_agent` fails wiring tools
  to it (`NotImplementedError`) — confirmed by trying it directly.
  `tests/test_agent_online.py`'s `ScriptedFakeChatModel` is a 2-line
  subclass overriding `bind_tools` to return `self`; validated the whole
  tool-call → `ToolMessage` → final-answer loop interactively before
  writing the test suite against it.
- **A real cross-thread SQLite bug, not anticipated in the plan.**
  LangGraph's tool-calling node runs even a single synchronous tool call
  through a `ThreadPoolExecutor` worker thread. The first online test run
  failed with `sqlite3.ProgrammingError: SQLite objects created in a
  thread can only be used in that same thread`. Fixed with
  `check_same_thread=False` in `FrameIndex.__init__`, documented inline
  as safe here specifically because nothing in this project writes
  concurrently (see `docs/ARCHITECTURE.md`).
- **A real attribute-access bug caught by the first `get_entity_history`
  test run**: `tools.py` initially read `d.color`/`d.make`/`d.model`/
  `d.activity` directly off a `Detection` — but `Detection` only has
  `label`/`attributes: dict[str, str]`/`zone`; those four are keys inside
  `attributes`, not top-level fields. Fixed to `d.attributes.get(...)`.
- **Time-windowed "suspicious activity" is its own formatter, not
  `summarize_day()` filtered after the fact.** "Any suspicious activity
  last night?" calls `get_alerts`+`query_events` scoped to the night
  window and a fixed `suspicious_activities` list
  (loitering/trespassing/idling — deliberately excluding benign
  activities like walking/parked/entering), not the unscoped full-day
  summary. This is what makes the 12:10 daytime loiterer excluded by
  construction (outside the time window), not a special case.
- **Ambiguous multi-entity follow-up: answer for all, don't ask.** Per
  your instruction, when a remembered query resolved to more than one
  entity (e.g. "show all vehicle events" matches the F150, the white van,
  *and* the unidentified vehicle), a later "it" answers `get_entity_history`
  for every remembered id rather than guessing one or refusing — tested
  directly (`test_followup_ambiguous_multiple_entities_answers_for_all`).
  A remembered query that resolved to *no* stable identity at all (all
  persons/unidentified vehicles) gets an honest "no stable identity to
  resolve 'it' to" answer instead
  (`test_followup_person_has_no_stable_identity_honest_answer`).

Real pytest output (`.venv`, `-v -s`, full suite):
```
collected 231 items
... 230 passed, 1 skipped ...
230 passed, 1 skipped in 14.13s
```
The 1 skip is the pre-existing PATH-related `test_dsa_console_script_runs_end_to_end`
from Part 7 (not new, not a regression). 47 of the 230 passing tests are
new this part, across `tests/test_agent_tools.py`, `tests/test_agent_offline.py`,
`tests/test_agent_online.py`, and `tests/test_cli_agent.py` — the rest are
the unchanged Part 2–7 suite, confirming no regression.

Real CLI output (offline path — no `ANTHROPIC_API_KEY` in this
environment; `dsa run data/scenarios/night_patrol.json --db out/run.db
--overwrite` run first):

`dsa summarize --db out/run.db --offline` (real output, one paragraph —
wrapped below only by the terminal's column width, no literal newlines):
```
Vehicles observed: Blue Ford F150 (2 visit(s) to Garage); White van (1 visit(s) to Loading Dock). Notable episodes: Person loitering in Main Gate from 00:01:00 to 00:04:00; Person walking in Main Gate from 02:00:00 to 02:00:00; Person trespassing in Restricted Zone from 03:00:00 to 03:00:00; Person walking in Main Gate from 12:10:00 to 12:13:00; Unidentified vehicle idling in Main Gate from 23:10:00 to 23:10:00. 6 alert(s) were raised, including: [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00); [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00); [INFO] Blue Ford F150 entered Garage (visit 2 today) (16:30:00); [WARNING] Drone battery warning: 18.0% at Front Yard (18:30:00); [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00) and more.
```

`dsa ask --db out/run.db --offline "Any suspicious activity last night?"`
(real output — note this is 4 alerts, not the 3 I'd mentally predicted
before running it: the unknown-vehicle alert at 23:10:00 also falls
inside the 22:00:00–23:59:59 half of the wrapping window, which I'd
forgotten when sketching the expected answer by hand — exactly the kind
of thing CLAUDE.md's "never claim something works without running it"
rule is for):
```
Between 22:00:00 and 05:00:00: 4 alert(s) were raised: [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00, frame 3); [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00, frame 12); [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00, frame 57); [WARNING] Unidentified vehicle detected at Main Gate after hours (23:10:00, frame 60). Notable activity: person loitering at Main Gate (00:01:00, frame 2); person loitering at Main Gate (00:02:00, frame 3); person loitering at Main Gate (00:03:00, frame 4); person loitering at Main Gate (00:04:00, frame 5); person trespassing at Restricted Zone (03:00:00, frame 12); vehicle idling at Main Gate (23:10:00, frame 60).
```
(The 12:10 daytime loiterer is correctly absent — it falls outside the
22:00:00–05:00:00 window.)

`dsa chat --db out/run.db --offline` (scripted session: `show all truck
events` → `when did it leave?` → `exit`):
```
dsa chat -- type 'exit' or 'quit' to leave.
> Found 4 matching event(s): Blue Ford F150 entering at Garage, 12:00:00 (frame 30); Blue Ford F150 parked at Garage, 12:01:00 (frame 31); Blue Ford F150 leaving at Garage, 12:02:00 (frame 32); Blue Ford F150 entering at Garage, 16:30:00 (frame 46).
> Blue Ford F150 left Garage at 12:02:00 (frame 32).
```
The second answer correctly resolves "it" to the F150 from the first
turn's results and cites the real leaving sighting (frame 32, 12:02:00) —
the concrete proof of the follow-up-resolution requirement. (First real
run of this showed "blue Ford F150" lowercase — `_describe_row`'s color
wasn't capitalized like `TrackedEntity.description()`'s is. Fixed and
re-run for the output above; full suite re-confirmed at 230 passed, 1
skipped after the fix.)

Review / customize:
- `claude-haiku-5-5` (the `config/agent.yaml` default model) is **not
  verified against a real Anthropic account** — confirm it's a model
  your account can actually call before relying on the online path at
  all.
- The online path's grounding check only catches citations of a
  timestamp/frame id *not present* in this turn's tool results — it
  can't catch a model that paraphrases a real fact incorrectly (e.g.
  mangling a real message's meaning while still citing a real frame/
  time). That's a narrower guarantee than "never wrong," by design — a
  stronger check would need semantic verification this part doesn't
  attempt.
- The ambiguous-multi-entity "answer for all" behavior could get verbose
  if a query ever resolved to many entities (not a concern at this
  project's data scale, but worth revisiting before a larger deployment).
- Mixed-results follow-up (a remembered query matched *both* some
  vehicles with stable identity *and* some persons without) currently
  just answers for the resolved vehicles and silently drops the "there
  were also unidentified persons" caveat — a known, minor gap, not
  silently glossed over here.
- `config/agent_intents.yaml`'s fixed time-of-day phrases
  ("this afternoon" = 12:00–17:00, etc.) are common-sense proposals, not
  derived from any stated requirement.

Assignment requirements/metrics satisfied (per `docs/ASSIGNMENT.md`):
- Bonus requirement ("Video summarization feature and follow-up question
  capabilities") — `dsa summarize`/`summarize_day()` is the video
  summary; the chat follow-up test above is the follow-up-question
  capability, both working end to end through the CLI.
- "Private GitHub Repo: Include ... LangChain agent code" — `src/dsa/agent/`
  is that code; its online half is honestly flagged as unverified rather
  than silently assumed working.
- Core Requirement 5 (QA & Testing) — tool-level tests against real
  pipeline output, 8–10 example-question tests, a dedicated follow-up-
  resolution test, empty-result/unknown-entity/person-identity honesty
  tests, a genuine (scripted, not mocked-away) tool-calling-loop test for
  the online wiring, and a hard guarantee (autouse fixture) that no test
  in this part can reach a real LLM.
- Contributes to "Correctness & Model Performance" (the grounding check
  and the honesty tests are the actual evidence that answers don't
  fabricate) and "Reasoning & Scalability" (the bounded-tool-result
  design, and the day-wrapping-window merge needed for "last night" to
  work at all).

### Addendum — 4 post-review fixes (2026-11-26)

What was generated/fixed:
1. **Unknown object nouns no longer fall through to an unfiltered query.**
   "show the helicopter events" previously returned all 16 detections in
   the index, because "helicopter" isn't in `vocab.yaml` so no `label`
   slot was extracted, and the code then called `query_events` with
   every filter `None`. New `_attempted_label`/`_format_unrecognized_object`
   in `offline.py`: an "events"-classified question with zero recognized
   slots now either names the unrecognized word honestly ("No helicopter
   events found; I don't recognize that object. Known objects: ...") or,
   if no content word at all was named ("show events"), asks which
   object/zone/time was meant — in both cases without calling any tool.
   Scoped specifically to `intent == "events"` so genuine gibberish
   (no intent keyword matched either) still gets the existing generic
   fallback message, not this more specific one.
2. **`_describe_row` now reuses `TrackedEntity.description()` instead of
   a second, buggy copy of its fallback logic.** The prior version
   printed "White delivering at Loading Dock" for the 12:45 van —
   dropping "van" — because it checked "is `parts` non-empty" (true as
   soon as *color alone* is present) instead of "is make or model
   present" before deciding whether to fall back to `vehicle_type`.
   Fixed by building a throwaway `TrackedEntity` from the row and calling
   its real `.description()`, so this can't drift from the pipeline's
   own log line or `summary_text()` again.
3. **Security vs. system (drone-health) alerts, via a new
   `rule_categories` mapping in `config/alert_rules.yaml`** (keyed by the
   literal `Alert.rule` string, e.g. `low_battery: system`, everything
   else `security` — read by new `src/dsa/agent/config.py:
   load_alert_categories()`, not consulted by `AlertEngine` itself). Both
   `_format_windowed_suspicious_activity` (the "last night" answer) and
   `format_day_summary` (`dsa summarize`) now report security alerts and
   battery alerts in separate sentences ("N security alert(s) were
   raised: ..." / "System: [CRITICAL] Drone battery critical: ...")
   instead of one undifferentiated list.
4. **Consecutive same-entity/activity/zone detections collapse into a
   range.** New `_collapse_ranges`/`_format_event_rows` in `offline.py`,
   shared by `_format_events` and the windowed-summary's "Notable
   activity" section: the midnight loiterer's 4 separate frame-by-frame
   sightings now read as one line, `"Person loitering at Main Gate
   00:01:00-00:04:00, frames 2-5"`, not four nearly-identical lines. Only
   collapses when frame ids are *literally consecutive* and description/
   activity/zone all match — the F150's 4 sightings (entering/parked/
   leaving/entering, non-matching activities) correctly stay separate.

Real pytest output (`.venv`, full suite):
```
239 passed, 1 skipped in 12.09s
```
Same single pre-existing PATH-related skip as before (not new, not a
regression). 9 new tests this round, all in `tests/test_agent_offline.py`/
`tests/test_agent_tools.py`; every previously-passing test (including the
ones these fixes directly touch, like the truck/van/follow-up tests)
still passes unchanged.

Real CLI output (`--offline`, same `out/run.db` as before):
```
$ dsa ask --db out/run.db --offline "show the helicopter events"
No helicopter events found; I don't recognize that object. Known objects: car, figure, guy, individual, man, person, pickup, sedan, someone, truck, van, vehicle, woman.

$ dsa ask --db out/run.db --offline "show all dragon events"
No dragon events found; I don't recognize that object. Known objects: car, figure, guy, individual, man, person, pickup, sedan, someone, truck, van, vehicle, woman.

$ dsa ask --db out/run.db --offline "show events"
No filter recognized for that question -- which object, zone, or time range did you mean?

$ dsa ask --db out/run.db --offline "show all truck events"
Found 4 matching event(s): Blue Ford F150 entering at Garage, 12:00:00 (frame 30); Blue Ford F150 parked at Garage, 12:01:00 (frame 31); Blue Ford F150 leaving at Garage, 12:02:00 (frame 32); Blue Ford F150 entering at Garage, 16:30:00 (frame 46).

$ dsa ask --db out/run.db --offline "show the van events"
Found 1 matching event(s): White van delivering at Loading Dock, 12:45:00 (frame 38).

$ dsa ask --db out/run.db --offline "Any suspicious activity last night?"
Between 22:00:00 and 05:00:00: 3 security alert(s) were raised: [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00, frame 3); [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00, frame 12); [WARNING] Unidentified vehicle detected at Main Gate after hours (23:10:00, frame 60). Notable activity: Person loitering at Main Gate 00:01:00-00:04:00, frames 2-5; Person trespassing at Restricted Zone, 03:00:00 (frame 12); Unidentified vehicle idling at Main Gate, 23:10:00 (frame 60). System: [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00, frame 57).
```
The suspicious-activity answer now visibly separates the 3 "security
alert(s)" from the 1 "System:" (battery) alert, and the midnight
loiterer's frames collapse to one `00:01:00-00:04:00, frames 2-5` range
in the "Notable activity" sentence — both exactly as requested.

Review / customize:
- `_attempted_label`'s stopword list and "pick the first non-stopword
  word" heuristic is simple on purpose — it won't always pick the
  *intended* noun in a more complex sentence (e.g. a question with two
  unrecognized nouns), but every case in this project's actual test
  questions has exactly one.
- `rule_categories` defaults an unrecognized rule string to `"security"`
  (`categories.get(rule, "security")`) rather than erroring, so a future
  new alert rule that forgets to add itself to this mapping fails safe
  (shown as a security alert) rather than silently vanishing from either
  bucket — worth revisiting if "system" alerts grow beyond just battery.
- The online path's `summarize_day` tool result still hands the LLM one
  undifferentiated `alerts` list with no category field — the security/
  system separation above is offline-only. Not fixed here since it would
  mean either changing the tool's JSON shape (affecting the untested
  online path) or adding prompt instructions I can't verify against a
  real model; flagging it rather than guessing at a fix.

---

## Part 9 — Optional VLM analyzer (BLIP) on real video frames (2026-11-26)

**Status up front, per your instructions**: built and tested fully
offline/mocked in this environment (no `opencv-python`/`torch`/
`transformers` installed here, confirmed by running the suite). No real
video clip or model download was attempted by me. Dimension (a) of
`scripts/compare_analyzers.py` (rule-based accuracy on held-out text) *is*
a real run with real numbers. Dimension (b) (the real clip) is pending
your run — exact commands at the bottom of this entry.

What was generated:
- `src/dsa/video_source.py`: `VideoFrameSource` — mirrors `Simulator`'s
  exact `frames() -> Iterator[Frame]` shape (now formalized as a
  `FrameSource` Protocol in `pipeline.py`, with `Simulator`/
  `VideoFrameSource` both satisfying it with no adapter). Samples a video
  at a configurable fps via OpenCV (imported lazily, only inside
  `frames()`'s default capture path — an injectable `capture_factory`,
  exactly like `Simulator`'s injectable `sleep`, means every default test
  needs no real `cv2` installed at all), synthesizes placeholder
  telemetry per frame, and buffers exactly one frame's raw image at a
  time (`get_image(frame_id)`, raising `VideoSourceError` for any other
  id).
- `src/dsa/analyzer/vlm_analyzer.py`: `VLMAnalyzer` — captions a frame's
  image (BLIP, lazy-imported, disk-cached) and delegates to a real
  `RuleBasedAnalyzer` for extraction. `clean_caption()` strips BLIP-base's
  known junk-token artifact. `config/vlm.yaml` holds model/prompt/
  caching settings.
- `src/dsa/pipeline.py`: generalized to accept either `scenario_path`
  (constructs a `Simulator` as before) or a pre-built `frame_source` —
  `VideoFrameSource` satisfies the same `FrameSource` Protocol, so
  nothing else in `Pipeline` changed.
- `src/dsa/cli.py`: `dsa run` now takes `scenario` OR `--video` (never
  both, never neither) plus `--start-timestamp`/`--location`/`--fps`/
  `--max-frames`/`--downscale`; `--video` always builds a
  `VideoFrameSource` + `VLMAnalyzer` and passes the *same* `video_source`
  object to both, which is what makes `get_image()`'s one-frame-buffer
  assumption hold.
- `scripts/compare_analyzers.py`: the two-dimension harness described in
  `ARCHITECTURE.md`'s new Analyzer bullet, writing `docs/EXPERIMENTS.md`.
- `config/vlm.yaml`, `data/videos/.gitkeep` (the directory `.gitignore`
  referenced since Part 0 but that had never actually been created),
  `pyproject.toml`'s new `slow` marker.
- Tests: `tests/test_video_source.py`, `tests/test_vlm_analyzer.py`
  (mocked captioner + 1 real-model test gated by `pytest.importorskip`),
  `tests/test_vlm_pipeline.py` (the fake-capture + mocked-captioner +
  real `Pipeline` + real `dsa ask` integration test you asked for),
  `tests/test_compare_analyzers.py` (the harness's own scoring/matching
  logic, including a full fake-clip run through `run_real_clip_dimension`
  — written specifically so a scoring bug gets caught here, not on your
  real clip).

**Two real bugs the tests actually caught (not anticipated in the plan):**
1. **`VLMAnalyzer.analyze()`'s caption never reached storage.** The first
   version built a captioned *copy* of the frame (`frame.model_copy(...)`)
   to hand to `RuleBasedAnalyzer`, and returned only the detections —
   but `Pipeline` persists the *original* `Frame` object it already
   holds, which never saw the caption. `test_video_frames_and_detections_persisted_correctly`
   (checking `frame.description` after a full `Pipeline` run, not just
   `analyze()`'s return value) caught this immediately; a pure unit test
   on `analyze()`'s return value alone would have missed it, since the
   *detections* were already correct from the copy. Fixed by mutating
   `frame.description` in place on the same object `Pipeline` holds.
2. **`clean_caption()` normalized an existing article but never added
   one.** `"arafed man standing..."` → stripped to `"man standing..."`
   instead of `"a man standing..."`, because the regex only replaced an
   *existing* leading "a"/"an", never inserted one when the remainder had
   none at all. Caught by the junk-prefix cleaning test itself (the first
   thing I ran it against). Fixed to insert "a" when the remainder has no
   leading article.
3. **A float-precision edge case in the harness's frame-matching.**
   `_nearest_frame`'s exact-boundary tolerance check (`best_diff <=
   tolerance_seconds`) failed for a label `t` that should have matched
   exactly at the tolerance edge, because `abs(3.0 - 2.4)` isn't exactly
   `0.6` in binary float. Caught by `test_nearest_frame_within_tolerance`
   using boundary values on purpose. Fixed with a tiny epsilon — this
   also protects your real run, since a real label's `t` matched against
   `frame_id / fps` goes through the exact same arithmetic.

Real pytest output (`.venv`, full suite, no VLM deps installed):
```
278 passed, 3 skipped in 12.41s
```
The 3 skips: `test_real_cv2_writes_and_reads_a_tiny_synthetic_clip` and
`test_real_blip_model_captions_a_real_image` (both genuinely skipped —
`opencv-python`/`torch` aren't installed here, confirmed directly, not a
faked skip), plus the pre-existing Part 7 PATH-related `dsa` console-
script skip (unrelated, not new). 38 of the 278 passing tests are new
this part (`test_video_source.py` 11, `test_vlm_analyzer.py` 13,
`test_vlm_pipeline.py` 4, `test_compare_analyzers.py` 8, plus 2 new CLI
error-path tests), none of which require any VLM dependency.

Real `scripts/compare_analyzers.py` output (text dimension only, no
`--video` given):
```
--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---
n=18 TP=18 FP=0 FN=0 precision=1.000 recall=1.000
(dev held-out -- seen by the assistant during development, not a blind result)

Wrote docs\EXPERIMENTS.md
```
`docs/EXPERIMENTS.md` now contains these real numbers, a "pending" real-
clip section with the exact commands below, the CLIP-vs-BLIP discussion,
and the three risks — no BLIP/CLIP number appears anywhere in it, since
none was measured in this environment.

**Exact commands for your machine, once `data/videos/clip1.mp4` and
`tests/data/vlm_labels.json` exist:**
```
pip install -r requirements-vlm.txt
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \
    --labels tests/data/vlm_labels.json --fps 1.0 --max-frames 60 \
    --downscale 0.5
```
Add `--clip` to also run CLIP zero-shot classification side by side
(downloads `openai/clip-vit-base-patch32` in addition to BLIP). Paste the
real stdout output (and/or the regenerated `docs/EXPERIMENTS.md`) back
and I'll fold the real numbers in — none will be added without it.

For the live pipeline path on your clip (not required for the experiment
harness, but exercises the same analyzer against the full system):
```
dsa run --video data/videos/clip1.mp4 --analyzer vlm --db out/video_run.db \
    --fps 1.0 --max-frames 60 --downscale 0.5 --location "Front Yard"
dsa summary --db out/video_run.db
dsa ask --db out/video_run.db --offline "what did you see?"
```

Review / customize:
- `claude-haiku-5-5`... no wait, that's Part 8's agent model — for *this*
  part: `config/vlm.yaml`'s `model_name: Salesforce/blip-image-captioning-base`
  and the `--clip` model `openai/clip-vit-base-patch32` are both well-
  known public models, but neither has been downloaded or run here —
  confirm they're acceptable for your use case/hardware before relying on
  real numbers from them.
- The synthetic placeholder telemetry (`VideoFrameSource`'s single fixed
  `location` for every sampled frame) means zone-based alert rules
  (restricted-zone, night-window) aren't meaningfully exercised by a real
  clip unless you also build a real per-segment zone mapping -- out of
  scope here, flagged in `ARCHITECTURE.md`, not silently glossed over.
- `_JUNK_PREFIXES` in `vlm_analyzer.py` is a short, hand-picked list
  ("arafed"/"araffe"/"arafe"/"arafied") based on this being a widely-
  reported BLIP-base artifact — it has not been verified against this
  project's own real captions yet, since none have been generated. You
  may find additional junk tokens once you run it for real; the list is
  easy to extend.
- `scripts/compare_analyzers.py`'s CLIP integration (`_classify_with_clip`)
  is written but, like BLIP, has never actually been run — it's exercised
  structurally in `tests/test_compare_analyzers.py` only via
  `run_clip=False` (CLIP's own code path isn't covered by a mocked test,
  since lazily importing `transformers.CLIPModel` inside a test would
  require the same deps as a real run). Treat it as unverified until you
  run `--clip` yourself.

Assignment requirements/metrics satisfied (per `docs/ASSIGNMENT.md`):
- Core Requirement 3 (Development/Prototype) — "Use AI to generate at
  least one core component... optionally use a vision-language model
  (VLM)... for object detection on video frames" — this part is exactly
  that optional VLM component, on real video via OpenCV, as specified.
- Core Requirement 5 (QA & Testing) — mocked-captioner tests proving the
  caption → rule-extraction wiring (and catching two real bugs in it), a
  genuine fake-capture-through-real-Pipeline-to-real-`dsa ask` integration
  test, and the harness's own scoring logic tested against a fake clip
  before being handed to you for a real one.
- Contributes to "Experimentation & Innovation" (the BLIP-vs-CLIP
  comparison framing, the "VLM = captioner, rules = structured
  extraction" design that reuses the existing vocabulary extraction
  rather than building a second parser) and "Reasoning & Scalability"
  (the one-frame image-buffering design, the disk cache keyed on every
  generation setting, and the explicit telemetry/zone limitation argued
  rather than assumed away).

---

### Addendum — harness fixes: warm-up latency, coverage, difficulty, prompt/crop, ablation (2026-11-26)

**Environment changed since the last entry, noted for the record**: you
have since installed `requirements-vlm.txt` (`torch`/`transformers`/
`opencv-python` are now all present) and placed real
`data/videos/clip1.mp4` and `tests/data/vlm_labels.json` yourselves. My
own first full `pytest` run after that caused the previously-skipped
`@pytest.mark.slow` real-model test to actually execute (via
`pytest.importorskip`, which now finds `torch` present) — it used the
BLIP model already cached locally (from your own prior run), not a fresh
download. From this point on I ran `pytest -m "not slow"` for my own
iteration to avoid repeatedly invoking the real model, and — per your
standing instruction — **I still did not run the real-clip dimension
myself** even though I now technically could; building/testing continues
against fakes, with real commands handed to you.

What was generated/fixed:
1. **Latency now excludes model load and the first (warm-up) call.**
   `VLMAnalyzer.preload()` (new) loads the model with no captioning; the
   harness also does one untimed warm-up caption (and, with `--clip`, one
   untimed warm-up classification) before the timed loop. Both are
   reported on their own (`blip_load_time`/`blip_warmup_time`,
   `clip_load_time`/`clip_warmup_time`); only subsequent real calls are
   averaged.
2. **"No sampled frame nearby" is now coverage, not a failure.** A label
   timestamp with no nearby sampled frame is counted in a `coverage`
   dict (`matched`/`total`/`unmatched`) and printed as "matched N of M" —
   previously it was appended to the same `failures` list as an actual
   scoring mismatch, conflating a sampling-rate gap with a model mistake.
3. **Per-field scoring is unchanged in substance (every present field
   was already scored independently) but now explicitly presented as a
   "given label correctly identified" view** for color/`vehicle_type`/
   activity, with `n` shown per field — this was already how the scoring
   worked (color/etc. are only ever scored once a matching-label
   detection was found), just not labeled as such before.
4. **A `difficulty` field in `vlm_labels.json`** (your real file already
   uses `"occluded"`) is scored in its own bucket, separate from the
   standard entries, and is never treated as a `label: null` true-
   negative check even when nothing is found for it.
5. **`--prompt TEXT` / `--no-prompt` / `--crop x0,y0,x1,y1`** added to
   both the harness and `VLMAnalyzer` (`prompt=None` vs. `prompt=""` are
   now genuinely distinct — config-default vs. explicitly-unconditional,
   not the same falsy case), both folded into the disk-cache key. A
   `_leading_prompt_warning()` check (against `config/vocab.yaml`, not a
   separate hardcoded list) flags a prompt like `"a car"` as biasing the
   caption toward that answer, so a result using one can't be reported
   as neutral. `--ablation` sweeps downscale `{0.5, 1.0}` × prompt
   `{default, none}` in one command.
6. Tests: `tests/test_vlm_analyzer.py` gained crop/prompt/`preload()`
   tests, including one that exercises the *real* (non-mocked)
   conditional/unconditional branching inside `_generate_raw_caption`
   against a fake BLIP processor, not just a replaced whole-method mock.
   `tests/test_compare_analyzers.py` gained coverage-vs-failures,
   difficulty-bucket, and ablation-sweep tests, all against fakes.

**Bugs/gaps the actual runs caught (not anticipated in the plan):**
- My ablation test initially crashed: `run_ablation` sweeps
  `downscale=0.5`, which calls `VideoFrameSource._resize()` — that needs
  a real array (`.shape`) and `cv2`, which my fake test images don't
  have. Fixed by monkeypatching `_resize` to a no-op in the shared test
  helper (resizing correctness is already covered for real in
  `tests/test_video_source.py`'s real-`cv2` test, which now genuinely
  runs end to end since `opencv-python` is installed).
- The first version of the `_generate_raw_caption`-branching test passed
  a plain object (with just `.to()`) as the fake processor's return
  value, but the real method does `self._model.generate(**inputs, ...)`
  — `inputs` must be dict-like for `**` to work. Fixed by making the
  fake a `dict` subclass.
- Two static strings in `docs/EXPERIMENTS.md`'s generated text ("CLIP is
  not run in this environment (no VLM deps installed here)", "no
  download was attempted here") went stale the moment VLM deps actually
  got installed in this environment — caught by actually re-reading the
  regenerated file after the environment changed, not assumed still
  accurate. Reworded to state the actual invariant (the assistant never
  runs `--video`/`--clip` proactively) rather than a claim about what's
  installed, which can change.

Real pytest output (`.venv`, VLM deps now installed, `-m "not slow"`):
```
296 passed, 1 skipped, 1 deselected in 12.42s
```
The 1 skip is the pre-existing PATH-related `dsa` console-script test
(unrelated); "1 deselected" is the real-model `slow` test, excluded on
purpose per the explanation above. `test_real_cv2_writes_and_reads_a_tiny_synthetic_clip`
now genuinely runs (and passes) rather than skipping, since `cv2` is
actually installed now.

Real `scripts/compare_analyzers.py` output (text dimension only -- I did
not run `--video`):
```
--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---
n=18 TP=18 FP=0 FN=0 precision=1.000 recall=1.000
(dev held-out -- seen by the assistant during development, not a blind result)

Wrote docs\EXPERIMENTS.md
```
`docs/EXPERIMENTS.md` now also has a "pending" ablation section with the
exact command below.

**Commands for the ablation, on your machine** (you already have
`clip1.mp4`/`vlm_labels.json`/VLM deps in place):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \
    --labels tests/data/vlm_labels.json --ablation --fps 1.0 --max-frames 60
```
This runs all 4 downscale×prompt combinations in one command and writes
the ablation table into `docs/EXPERIMENTS.md`. For a single real-clip run
with the new flags (not required, just available):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 \
    --labels tests/data/vlm_labels.json --fps 1.0 --max-frames 60 \
    --downscale 0.5 --prompt "a photo of" --crop 0.1,0.1,0.9,0.9 --clip
```
Paste the real output (or the regenerated `docs/EXPERIMENTS.md`) back and
I'll fold the real numbers in — none will be added without it, including
for the ablation table.

Review / customize:
- Your `tests/data/vlm_labels.json` has no `label: null` entries, so the
  true-negative check currently has nothing to report on for your clip —
  not a bug, just means that part of the scoring won't show a number
  until a labeled "nothing present" moment exists in your data.
- The `difficulty` bucketing groups by the exact string value
  (`"occluded"`, etc.) — if you use multiple distinct difficulty tags,
  each gets its own section automatically; no code change needed.
- `_leading_prompt_warning`'s check is a simple word-overlap heuristic
  against `config/vocab.yaml` — it will flag `"a car"` but wouldn't catch
  a more subtly leading prompt phrased without a vocab word in it.

Assignment requirements/metrics satisfied: unchanged from the prior
entry (Core Requirement 3, Core Requirement 5, "Experimentation &
Innovation," "Reasoning & Scalability") — this addendum is a refinement
of the same harness, not new scope.

---

### Addendum — persisted per-configuration results + --tiles grid captioning (2026-11-26)

**(A) Report persistence.** `docs/EXPERIMENTS.md` used to be overwritten
wholesale on every run, so running e.g. `--tiles 2x2` after a plain run
silently erased the plain run's recorded result. Fixed: every real-clip
run (`run_real_clip_dimension`, including each of `--ablation`'s 4
sub-runs) now writes its own timestamped JSON under `docs/experiments/`
via `persist_run()` — command, settings (downscale/prompt/crop/tiles/
fps/max_frames), and the full score report (coverage, per-field
accuracy, difficulty buckets, failure examples). `docs/EXPERIMENTS.md`
is then *regenerated* by `write_experiments_md()` from
`load_latest_per_config()` — the most recently persisted file **per
configuration** (keyed by downscale + prompt-label + geometry via
`_config_key()`/`_geometry_label()`), so two different configurations'
results now coexist as separate rows in one comparison table instead of
one clobbering the other. Verified directly in
`tests/test_compare_analyzers.py::test_write_experiments_md_keeps_results_from_different_configs`
and the two `load_latest_per_config` persistence tests.

Also per your instruction: model load time and the first warm-up
inference are measured (`VLMAnalyzer.preload()` + one warm-up
`.caption()`/CLIP call before the timed loop, as before) but now live
under a `_debug_only` key, printed to stdout for your own diagnostics
only — **never persisted, never written into `docs/EXPERIMENTS.md`**,
since both are dominated by first-download/disk-cache effects (a
first-ever run downloads a multi-GB model; every run after loads from
local disk cache) and aren't comparable numbers across environments or
runs. Only the steady-state "warm" per-frame average
(`blip_warm_latency_avg`/`clip_warm_latency_avg`, over non-cached calls
after warm-up) is ever reported. Every real-clip section of
`docs/EXPERIMENTS.md` now also states plainly: "n is small here — every
number below comes from a single clip and is exploratory, not a
statistically meaningful sample."

**(B) `--tiles RxC` grid captioning.** Added to both the harness and
`VLMAnalyzer` itself: the (optionally cropped) frame is split into an
`R x C` grid (`_split_tiles()`), each tile is captioned **separately**
and **independently disk-cached** (cache key now includes the tile grid
and tile index, via `_cache_key()`'s new `tiles`/`tile_index`
parameters), and the tile captions are joined with a space into one
combined description that the *same, unmodified* rule extraction runs
against — "VLM = captioner, rules = structured extraction" holds exactly
as before, tiling only changes what text is produced, not how detections
are derived from it. A new `VLMAnalyzer.is_fully_cached(image)` lets the
harness know whether a frame's full set of tiles are already cached
(for excluding it from "warm" latency) without duplicating the cache-key
logic itself. Per-frame BLIP latency is reported as measured — with
every tile a cache miss it's naturally `R*C` times a single-tile call,
and the report states this rather than normalizing it away. For `--clip`
with `--tiles`, each tile is classified independently and, **per
candidate** (person/vehicle/empty — not special-cased to just
"vehicle"), the harness takes the max score observed across tiles, so a
single occupied tile in an otherwise-empty frame isn't diluted by
averaging. `docs/EXPERIMENTS.md`'s configuration table now has one row
per recorded configuration — full frame, a fixed crop, `tiles 2x2`,
`tiles 3x2`, each with BLIP and (if `--clip` was used on that run) CLIP
columns side by side — populated as you run each one, same persistence
mechanism as (A).

Tests added: `tests/test_vlm_analyzer.py` — tiles validation, per-tile
caching/joining, `is_fully_cached` for both the tiled and whole-frame
cases, cache-key uniqueness across tile index, and an end-to-end
analyze()-with-tiles test proving the joined caption still rule-extracts
correctly. `tests/test_compare_analyzers.py` — config-key/geometry-label
distinctness, persist/load-latest-per-config (including that a later
run of the *same* config overwrites only that config's row), tiles
threaded through `run_real_clip_dimension`, and the CLIP max-across-
tiles aggregation (including a case where the winning candidate's best
score came from a *different* tile than any other candidate's).

Real pytest output (`-m "not slow"`):
```
318 passed, 1 skipped, 1 deselected
```
(up from 296 before this addendum — all new tests, nothing regressed).
Confirmed the harness's own test suite writes nothing into the real
`docs/experiments/` directory (every persistence test redirects
`ca.EXPERIMENTS_DIR`/`ca.EXPERIMENTS_PATH` to a pytest `tmp_path` via
monkeypatch) — checked directly after the run: the directory still
doesn't exist in the repo.

Real `scripts/compare_analyzers.py` output (text dimension only -- I did
not run `--video`/`--tiles`/`--ablation` myself, per your standing
instruction):
```
--- (a) TEXT DIMENSION: rule-based analyzer on heldout_descriptions.json ---
n=18 TP=18 FP=0 FN=0 precision=1.000 recall=1.000
(dev held-out -- seen by the assistant during development, not a blind result)
Wrote docs\EXPERIMENTS.md
```

**Commands for you to run** (building the 4-configuration table, each
with BLIP+CLIP; order doesn't matter, each persists independently):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --crop 0.25,0.25,0.75,0.75 --clip
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 2x2 --clip
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --tiles 3x2 --clip
```
The downscale x prompt ablation (unchanged, still one command, now also
persisted so it won't erase/be erased by the above):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --ablation
```
Paste back the printed output or the regenerated `docs/EXPERIMENTS.md` /
`docs/experiments/*.json` files and I'll review the real numbers — none
are invented here.

Review / customize:
- The crop/tiles example values above (`0.25,0.25,0.75,0.75`, `2x2`,
  `3x2`) are placeholders — adjust the crop rectangle to wherever your
  clip's vehicle actually appears for a meaningful comparison, not an
  arbitrary center-crop.
- `_geometry_label()` treats `tiles` as taking precedence over `crop` in
  the configuration *label* when both are set (crop is still applied
  first, then tiling, at runtime) — if you want crop+tiles combinations
  distinguished from tiles-alone in the table, say so and I'll extend
  the label format; not done speculatively.
- Per-frame BLIP latency with tiling is reported as measured (genuinely
  `R*C` times higher, not normalized) — worth keeping in mind when
  picking a grid size for anything beyond this offline comparison.

---

### Addendum — false-positive metric, post-hoc CLIP aggregation, Findings/Limitations (2026-11-26)

You'd already run the 4 real-clip commands yourself by this point --
`docs/experiments/` contains 4 real persisted records (full frame, the
crop `0.35,0.5,0.65,0.95`, tiles 2x2, tiles 3x2, all with `--clip`,
`--max-frames 45 --downscale 1.0`). This addendum's `write_experiments_md()`
run picked those up and rendered them into the configuration table,
Findings, and failure-example sections below -- I verified the real
output by reading the regenerated file, not by assuming the code path
worked.

1. **False-positive metric.** `run_real_clip_dimension()` now computes
   `ground_truth_labels` (every label actually present in `vlm_labels.json`,
   standard + difficulty entries) once, then checks *every* sampled
   frame -- not just label-matched ones -- for a BLIP+rules detection or
   a CLIP prediction outside that set. Reported as `report["false_positive"]
   ["blip"|"clip"] = {"count": k, "total": N}`, shown as "k of N frames"
   in the configuration table, independent of (and never mixed into)
   label accuracy.
2. **CLIP tiles: primary + post-hoc.** Refactored `_classify_with_clip`
   into `_clip_tile_scores()` (shared per-tile scores) +
   `_aggregate_max_per_candidate()` (the existing primary aggregation,
   unchanged) + new `_aggregate_any_tile_argmax()` (the post-hoc
   alternative: each tile's own argmax, in order, first non-empty one
   wins). Both reuse the *same* per-tile model outputs, so comparing
   them costs no extra inference. The post-hoc row only appears when
   `--tiles` is set (without tiling there's only one "tile," so the two
   aggregations are identical and a second row would be redundant), and
   is labeled explicitly as designed after inspecting this clip's
   results, not a generalization claim -- in the markdown, the stdout
   output, and this doc.
3. **Ablation persistence.** Already wired up in the prior round
   (`run_ablation()` calls `persist_run()` per combination) -- added a
   direct end-to-end test (`test_ablation_results_appear_in_experiments_md`)
   proving all 4 downscale x prompt rows actually render in
   `docs/EXPERIMENTS.md`, since you flagged it explicitly. Also fixed a
   real bug this surfaced: the ablation's "default prompt" combination
   was passing the *resolved* prompt text to `run_real_clip_dimension`
   instead of `None`, so `_config_key()` labeled it "custom" instead of
   "default" -- meaning an ablation default row and a plain run's
   default would never collapse into the same configuration. Fixed by
   passing `prompt=None` for that combination (resolution to config's
   default already happens inside `VLMAnalyzer`/`run_real_clip_dimension`,
   so no behavior changed, only the label). Also added a test proving a
   second `--ablation` run against the same cache reports latency as
   `None`/"n/a" (fully cached), not 0 or omitted.
4. **Findings + Limitations** sections added to `docs/EXPERIMENTS.md`.
   `_format_findings()` is generated purely from the already-recorded
   configuration table (one summary line per config, no new numbers).
   The Limitations list is static, stating exactly what you told me
   directly from reviewing this clip's real results: activity can't be
   inferred from a still frame, BLIP's captions tend to omit color,
   failures cluster at the last few (distant/dark) labelled frames, n=9
   standard-scored labels from a single clip, and the crop rectangle is
   hand-picked for this clip -- none of this is something the harness
   measured or inferred itself; it's recorded as your stated finding.

Tests added (`tests/test_compare_analyzers.py`): false-positive counting
for BLIP and for CLIP; the post-hoc aggregation's actual divergence from
the primary one on a constructed case (a confident "empty" tile losing
to a weaker real-object vote in a different tile) and its "all tiles
empty" edge case; post-hoc reported only when `tiles` is set; Findings/
Limitations content; ablation-into-EXPERIMENTS.md end to end; ablation
latency reported as "n/a" on a fully-cached rerun.

Real pytest output (`-m "not slow"`):
```
327 passed, 1 skipped, 1 deselected
```
(up from 318 -- all new, nothing regressed).

**Important: your 4 already-run commands predate this addendum**, so
their persisted JSON files don't have `false_positive`/
`clip_posthoc_any_tile_argmax` at all -- the table correctly shows "n/a"
for those columns on those 4 rows rather than fabricating a number.
**Re-run the same 4 commands to populate them** (BLIP will be instant --
same inputs hit your existing caption cache; CLIP has no cache, so it
recomputes for real, but it's one clip at ~45 frames):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip --fps 1.0 --max-frames 45 --downscale 1.0
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip --fps 1.0 --max-frames 45 --downscale 1.0 --crop 0.35,0.5,0.65,0.95
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip --fps 1.0 --max-frames 45 --downscale 1.0 --tiles 2x2
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --clip --fps 1.0 --max-frames 45 --downscale 1.0 --tiles 3x2
```
Each re-run supersedes its own config's old record (same config key,
newer timestamp) -- nothing needs deleting. If you also want the
ablation table populated for real:
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --ablation --fps 1.0 --max-frames 45
```
(`--ablation` sweeps its own downscale values and ignores `--downscale`
if you pass it alongside -- left out above to avoid implying it does
anything; see the customization note below if you'd rather this be a
hard error instead of a silent no-op.)

Review / customize:
- `--ablation` doesn't take `--downscale` (it sweeps `{0.5, 1.0}` itself)
  -- I left `--downscale` accepted-but-unused there since an earlier
  round didn't wire it through; if that's confusing, say so and I'll
  make `--downscale` with `--ablation` an explicit error instead of a
  silent no-op.
- CLIP classification itself still isn't disk-cached (only BLIP captions
  are) -- re-running `--clip` always re-classifies for real. Not changed
  here since you didn't ask for it, but easy to add if CLIP re-runs
  become a bottleneck.
- The real failure examples in the regenerated `docs/EXPERIMENTS.md`
  independently confirm two of the Limitations you gave me: BLIP's raw
  captions for this clip essentially never mention color ("a photo of a
  car parked in a driveway," no color word), and most `label` misses are
  concentrated at t=20 onward (palm trees / forest captions instead of
  the car) -- consistent with "distant/dark."

---

### Addendum — merge-by-field persistence, --no-cache, post-hoc table row, measured trade-off sentence (2026-11-26)

You'd re-run commands between my last message and this one, and in
doing so hit the exact bug you reported: `docs/experiments/` now holds
12 real files, including a `--clip` run of `downscale=1.0_prompt=default_full_frame`
at 09:37:16 (real CLIP numbers) followed by an `--ablation` run at
09:40:38 that happens to share that *exact same configuration key*
(`--ablation`'s own downscale=1.0/default-prompt combo) and never
invokes CLIP at all. Under the old "latest file wins, whole record"
persistence, that ablation run would have overwritten the earlier
file's CLIP numbers with nulls. I verified the fix against this real
data, not just a constructed test case -- the regenerated
`docs/EXPERIMENTS.md`'s `downscale=1.0_prompt=default_full_frame` row
now correctly shows CLIP label acc 0.333 and CLIP FP "0 of 42 frames,"
carried forward from the 09:37:16 run, timestamped 09:40:38 everywhere
else (BLIP's own numbers, which that run did measure fresh).

1. **Merge, not overwrite, per configuration.** New
   `_group_records_by_config()` + `_merge_config_group()` +
   `load_merged_per_config()`: BLIP's own analysis (standard/difficulty/
   `false_positive.blip`/coverage) always comes from the single latest
   run (never operationally missing, so no merge needed there -- mixing
   two different runs' BLIP output would misleadingly blend two separate
   executions anyway). CLIP's numbers, BLIP's own warm latency, and the
   post-hoc CLIP aggregation *can* be operationally absent on a given
   run without meaning "never measured" -- for exactly those fields, the
   latest non-null value across the *whole* persisted history for that
   configuration wins. `docs/EXPERIMENTS.md`'s per-config section now
   states plainly when a field was "carried forward from an earlier
   run," naming which.
   - **Real bug found and fixed while building this**: my first
     implementation tracked provenance by comparing timestamp *strings*
     for equality ("is this field's source the same timestamp as the
     latest run?"). On this machine, two `persist_run()` calls close
     together can get an **identical** wall-clock timestamp string (the
     system clock's resolution is coarser than back-to-back Python calls)
     -- confirmed for real when the full test suite (not the isolated
     file) ran two of my own test's calls into the same tick. String
     comparison would then wrongly call a genuinely-carried-forward field
     "not carried forward." Fixed by tracking provenance by **position**
     in the write-ordered list instead (`_merge_carried_forward`), never
     by comparing timestamps.
   - **A second, related real bug**: `persist_run()`'s filename was
     `{timestamp}__{config_key}.json` -- two calls landing in the same
     tick for the *same* configuration (certain inside `--ablation`'s own
     back-to-back combos, and observed for real in the test suite) would
     produce an **identical filename**, so the second write would
     silently clobber the first file before any merge logic ever saw it.
     I tried `time.monotonic_ns()` as a tiebreaker first -- it *also*
     tied on this machine's actual clock resolution for two fast calls,
     which I only caught by running the new regression test and reading
     its real failure. Fixed with a plain in-process counter
     (`itertools.count()`, guaranteed strictly increasing regardless of
     any clock), used only in the filename, not the displayed
     `timestamp` field.
2. **`--no-cache`.** Points `VLMAnalyzer` at a fresh `tempfile.TemporaryDirectory`
   for that one invocation (cleaned up at the end of `main()`) instead of
   the real cache dir, so every caption call is a genuine cache miss and
   BLIP latency gets measured for real instead of reported as "n/a."
3. **Post-hoc CLIP any-tile row in the table itself**, not just the
   per-config prose: for a `--tiles` configuration that ran `--clip`, an
   extra table row directly under the primary one, Config column
   suffixed `-- post-hoc any-tile (**exploratory**)`, with only the CLIP
   label-accuracy and CLIP-FP cells filled (others `--`) -- so it's
   visible at a glance without reading every per-config section, while
   staying visually distinct from the primary aggregation's row.
4. **One measured-only recall/false-positive trade-off sentence** in
   Findings (`_recall_fp_tradeoff_sentence()`), computed purely from the
   numbers already in the table: the config with the highest label
   accuracy vs. the config with the lowest BLIP false-positive rate, two
   different sentences depending on whether they're the same
   configuration or not (never forcing a trade-off narrative that isn't
   actually there).

Tests added: the exact bug scenario (a `--clip` run's data surviving a
same-configuration `--ablation` rerun) verified directly against
`load_merged_per_config()`; a single-run group has no carried-forward
fields; the real filename-collision regression (two `persist_run()`
calls with an identical frozen timestamp must still produce two files);
`--no-cache`'s effect (a fresh empty cache dir is never a hit, even when
another cache dir already has that exact image cached); the post-hoc
row's presence/content in the rendered table; the trade-off sentence's
two phrasings and its `None` case with fewer than 2 usable configs.

Real pytest output (`-m "not slow"`, run 4 times in a row to confirm the
clock-tie fix actually holds, not just once):
```
335 passed, 1 skipped, 1 deselected
```
(up from 327 -- all new, nothing regressed; stable across repeated runs,
which the clock-tie bug was not before the fix).

**Commands** (re-running populates FP/posthoc for configs that don't
have them yet, and now safely coexists with your `--ablation` run
without losing anything):
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --no-cache --clip --fps 1.0 --max-frames 45 --downscale 1.0
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --no-cache --clip --fps 1.0 --max-frames 45 --downscale 1.0 --crop 0.35,0.5,0.65,0.95
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --no-cache --clip --fps 1.0 --max-frames 45 --downscale 1.0 --tiles 2x2
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --no-cache --clip --fps 1.0 --max-frames 45 --downscale 1.0 --tiles 3x2
```
`--no-cache` forces real BLIP latency measurement (bypassing your
existing cache) on all four; CLIP was never cached anyway, so it's
always measured fresh. Each run's result merges into (not replaces) the
configuration's accumulated record, so running these in any order, any
number of times, keeps every field's best (latest-non-null) value.

Review / customize:
- The config-key-sharing between your `--ablation` run and a plain
  `downscale=1.0 --prompt`-default run is intentional (same prompt,
  same downscale = same configuration, regardless of which CLI path
  produced it) -- if you'd rather `--ablation`'s rows never merge with
  a plain run's, say so and I'll give ablation-sourced records a
  distinguishing tag in the config key instead.
- `_merge_carried_forward` currently only tracks the specific CLIP/
  latency/posthoc fields listed in `_PAIRED_MERGE_FIELDS` -- BLIP's
  standard/difficulty scoring is deliberately never merged across runs
  (always the latest run's own, complete output), so if a future run
  somehow measures BLIP's label/color/etc. accuracy differently for the
  same configuration, the table will show only the newest number, with
  no "carried forward" fallback for those specific fields.

## Part 10 — QA and scalability (2026-11-26)

What was generated:
- **`scripts/benchmark.py`**: generates N synthetic frames lazily
  (`generate_synthetic_frames`/`SyntheticFrameSource`, no giant JSON file
  on disk), seeded and built from `config/vocab.yaml`'s real zones/
  colors/makes-models/activity phrasing so the real `RuleBasedAnalyzer`
  and `EntityTracker` do genuine work every frame, not a raw-insert-only
  benchmark. Runs the real `Pipeline` into a real on-disk SQLite file.
  Per your review: each (N, batch_size, WAL) configuration runs as its
  own subprocess via `--run-one` (isolates peak RSS per configuration),
  and throughput/query-latency vs. memory are measured in two separate
  passes (`--pass perf` / `--pass memory` — `tracemalloc` would itself
  skew the throughput timing if active during that pass). Query latency
  uses a *different* parameter per repeated call (varied time windows/
  labels/FTS terms), reporting cold (first call) vs. warm p50/p95
  separately. `EXPLAIN QUERY PLAN` is captured via three new, tiny,
  additive `FrameIndex` methods (`explain_query_by_time`/
  `explain_query_by_object`/`explain_search_text`) built from a
  behavior-preserving refactor that extracts each real query's SQL-
  building into a shared private helper, so the explained plan can never
  drift from the real query. Results persist as timestamped JSON under
  `docs/benchmarks/` (committed evidence, **not** gitignored — only the
  working `.db`/`-wal`/`-shm` files are, and are cleaned up after each
  run); `docs/BENCHMARKS.md` is regenerated from everything persisted.
- **`FrameIndex.wal=`** (opt-in, default unchanged) and the three
  `explain_*` methods, in `src/dsa/index/frame_index.py` — both
  additive, existing behavior/tests unaffected.
- **A real, previously-undiscovered bug, found and fixed**: the
  benchmark's large-N run hit a genuine `FOREIGN KEY constraint failed`
  crash on the *second* Context Memory snapshot cycle of any run with a
  vehicle-entity-referencing alert (e.g. `repeat_vehicle_entry`).
  `night_patrol.json`/`normal_day.json` never triggered this — both
  finish in a single snapshot cycle at the default `snapshot_every=100`.
  Root cause and fix are written up in `docs/ARCHITECTURE.md`'s Storage
  Schema section: `recent_alerts.entity_id`'s `REFERENCES entities(id)`
  was removed, for the same reason already documented (but, it turns
  out, not actually applied) for `events`/`alerts`. Regression test:
  `tests/test_pipeline.py::test_many_snapshot_cycles_with_entity_referencing_alert_do_not_crash`.
  This was not anticipated in the plan — found by actually running the
  benchmark at realistic scale, exactly what Part 10 is for.
- **New scenarios** under `data/scenarios/`: `dynamic.json` (dense,
  interleaved persons/vehicles, rapid zone changes — stresses Context
  Memory's identity matching under concurrency), `emergency.json`
  (critical battery + restricted-zone intrusion together, "low
  visibility" as descriptive text only per your direct confirmation, not
  a new rule), `robustness_edge_cases.json` (out-of-order file entries,
  an exact duplicate frame, an empty description — all load and run
  successfully), `robustness_malformed_timestamp.json`/
  `robustness_missing_field.json` (must fail to load, clearly). Per your
  review: every expected alert/event/entity count in the new test files
  (`tests/test_scenario_dynamic.py`, `tests/test_scenario_emergency.py`,
  `tests/test_scenario_robustness.py`) was derived by hand from
  `config/alert_rules.yaml`/`config/memory.yaml`'s real thresholds
  *before* running the code — every one matched on the first real run
  (no expectations were adjusted to match actual output).
- **The documented-but-real out-of-order `FrameSource` gap**: a
  dedicated Pipeline-level test (bypassing `Simulator`) proves a
  non-`Simulator` `FrameSource` delivering out-of-order frames silently
  resets `visits_today_count` via a spurious day-wrap. Written as
  `@pytest.mark.xfail(strict=True)` asserting the *desired* (correct)
  behavior, per your review — it fails today by design; an unexpected
  pass would itself fail the suite, flagging that the gap was fixed and
  the marker should be removed. Documented in `docs/ARCHITECTURE.md`.
- **`docs/TESTING.md`** (new): a QA matrix mapping `docs/Assignment.md`'s
  5 Core Requirements and 4 weighted Assessment Metrics to the real test
  files/functions that cover them (enumerated via `pytest --collect-only`,
  not approximated), a real `pytest-cov` coverage report (94% total, per-
  module breakdown), and an honest "not covered" list (the online agent
  path, the real VLM path, the out-of-order gap, and the newly-found
  `query_by_object` full-table-scan issue below).
- **`scripts/eval_blind.py`** + **`scripts/_text_eval.py`**: the TP/FP/FN
  scoring logic shared between `compare_analyzers.py`'s existing text
  dimension and this new script was extracted into
  `scripts/_text_eval.py::score_descriptions_file(path)` (no behavior
  change to `compare_analyzers.py`). `eval_blind.py` takes `--path`
  (required, no default) and never reads or creates the blind file
  itself — confirmed directly: it errors clearly on a missing path and
  `tests/data/blind_descriptions.json` still doesn't exist.
- **`requirements-dev.txt`** (new): `pytest-cov` (a real coverage number
  was explicitly requested) and `psutil` (OS-level peak RSS, your choice
  over `tracemalloc`-only) — kept separate from `requirements.txt` per
  your review, with a `README.md` setup mention.

Design decisions made in this part:
- **A second real finding from the benchmark itself**: `EXPLAIN QUERY
  PLAN` on `query_by_object(label=...)` shows `SCAN detections`, not an
  index search — `_resolve_label_clause`'s `LOWER(...)` wrapping defeats
  `idx_detections_label`. Measured impact in `docs/BENCHMARKS.md`: 230-
  390ms warm p50 at 100,000 frames vs. 17-21ms at 10,000 (worse than
  linear for 10x the data). **Not fixed** — the fix changes `detections`'
  schema (a `COLLATE NOCASE` column or functional index), out of scope
  here; documented as a concrete, measured bottleneck in
  `docs/ARCHITECTURE.md`'s Scalability Notes, with a dedicated passing
  regression test added only for the *time-range* query (which does use
  its index correctly) per your explicit request, not for this one.
- Calibration before the full run: one small (N=1,000) run projected the
  full 12-configuration, 24-subprocess matrix at ~8 minutes (separating
  fixed per-subprocess startup overhead from the real per-frame ingest
  rate — my first version of this math conflated the two and projected
  ~53 minutes, caught before running the real matrix). ~8 minutes was
  reasonable, so I ran the real thing rather than trimming it.
- An operational note, not a code issue: my first attempt to run the
  full matrix in the background mixed shell `&` backgrounding with the
  tool's own background-tracking, so the tracked "command" returned
  immediately while the real `benchmark.py` process kept running
  untracked. Caught by checking `docs/benchmarks/`'s file count against
  the process's actual PID rather than trusting the premature
  "completed" notification; re-monitored correctly from there. Mentioned
  here only because it's a real lesson about this session's own tooling,
  not a change to anything in the repo.

Real pytest output (`-m "not slow"`, with coverage):
```
TOTAL                                2279    142    94%
372 passed, 1 skipped, 1 deselected, 1 xfailed
```
(up from 343 passed before this part — 29 new tests across
`tests/test_frame_index.py` (wal=/explain_*), `tests/test_pipeline.py`
(the FK regression), `tests/test_benchmark.py`,
`tests/test_scenario_dynamic.py`, `tests/test_scenario_emergency.py`,
`tests/test_scenario_robustness.py`; the 1 xfailed is the out-of-order
gap, expected.)

Real `scripts/benchmark.py` full-matrix output: all 12 configurations
ran for real (not a subset) — see `docs/BENCHMARKS.md` for every number,
and `docs/ARCHITECTURE.md`'s Scalability Notes for the findings derived
from them (query-latency scaling, batch-size-vs-memory tradeoff, WAL's
inconclusive effect here, linear ingest/DB-size scaling).

Review / customize:
- The synthetic generator's alert-worthy-condition rate (a repeating
  battery sawtooth, roughly 5% "unknown"-tagged detections, zones/
  activities cycling via a seeded RNG) was my own design choice to
  guarantee non-trivial `AlertEngine`/`EntityTracker` work at scale — not
  tuned to match any particular real-world alert rate. If you want the
  benchmark's alert *volume* to be more representative of your actual
  expected deployment rate, tell me the target and I'll adjust the
  generator, not just note it.
- `docs/benchmarks/`'s 12 real JSON files and `docs/BENCHMARKS.md` are
  new, untracked files — review before committing, same as everything
  else in this part (nothing was committed).
- The `query_by_object` full-scan finding (and the no-index-on-activity/
  color/etc. one) are real, measured limitations now documented, not
  fixed — worth a deliberate decision from you on whether/when to
  address them, since the fix is a schema change.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Core Requirement 4 (Cross-Domain/Indexing) — `scripts/benchmark.py` +
  `tests/test_frame_index.py`'s new `explain_*`/`wal=` tests prove the
  frame-by-frame index is real and queryable at scale, with indexes
  verified (and, where absent, honestly reported) via `EXPLAIN QUERY
  PLAN`, not assumed.
- Core Requirement 5 (QA & Testing) — the whole of this part:
  `docs/TESTING.md`'s QA matrix, real coverage number, new scenario
  tests with hand-derived-first expectations, and the blind-eval script.
- Contributes to "Reasoning & Scalability" (25%) — real measured
  bottlenecks and scaling behavior in `docs/ARCHITECTURE.md`, not
  speculative; the out-of-order gap documented and proven rather than
  silently patched.
- Contributes to "Correctness & Model Performance" (25%) — the new
  scenario tests' exact alert/event/entity assertions, all matching
  hand-derived expectations on the first real run.
- Contributes to "Documentation & Code Quality" (20%) — `docs/TESTING.md`,
  the expanded Scalability Notes, and the real coverage number.

## Part 11 — README, design diagrams, and report draft (2026-11-26)

Documentation-only part: no `src/`/`tests/` changes (per your explicit
instruction, and none were needed — every documented command worked on
the first real run, so the "minimal fix if a command doesn't work"
allowance was never used).

What was generated:
- **`README.md`** (full rewrite): what-it-is, an assignment-mapped
  table, Windows/Linux setup, a Quickstart with every command's **real**
  output (see below), 7 design decisions each with its rejected
  alternative, 4 headline results each naming its source file, honest
  limitations, an AI-tool-impact summary, and a repo-layout tree.
- **5 Mermaid diagrams** (`docs/diagrams/*.mmd`): system architecture,
  per-frame data flow (sequence), alert-engine decision flow, agent flow
  (offline/online, bounded results, the grounding check), and the index
  schema/ER — each re-verified directly against the current code (not
  redrawn from memory of an earlier part), embedded as `mermaid` code
  blocks at their natural point in `docs/ARCHITECTURE.md`, and exported
  to real SVG files via `npx @mermaid-js/mermaid-cli` — **all 5 exported
  successfully on the first attempt**, confirming all 5 parse (per your
  review instruction to validate export-success count before reporting
  done; no retries were needed). One pre-existing hand-drawn diagram in
  `docs/ARCHITECTURE.md`'s `## Pipeline` section was superseded by the
  freshly-verified `system-architecture.mmd` rather than left duplicated
  alongside it.
- **`docs/REPORT.md`** (new, ~3,100 words / ~5-6 pages at a plain word
  count, more once formatted with the tables/headers a PDF adds):
  Problem and scope, Approach and architecture, Assumptions, Tool and
  model choices (with real `docs/EXPERIMENTS.md` numbers), Experiments
  and results, Scalability and benchmarks (the real 12-configuration
  table, the FK bug and the two indexing bugs from Part 10, with their
  measured impact), Testing and QA (94% coverage), Limitations,
  AI-tool usage, Future work.

Design decisions made in this part:
- **The scaling-ratio wording was computed, not estimated.** Per your
  review, I computed the exact `query_by_object` latency ratio from
  `docs/BENCHMARKS.md`'s real numbers rather than reusing an earlier,
  looser "15-20x worse than linear" phrasing: matched by (batch_size,
  WAL) across all 6 pairs, the ratio ranges from **13.24x to 23.13x**
  for a 10x increase in data (e.g. 262.72ms / 17.79ms ≈ 14.77x at
  `batch=50, WAL=off`) — shown with the arithmetic in `docs/REPORT.md`
  §6 and `README.md`'s Results section, not just asserted. I did not
  force this into "slightly worse than linear" as your instruction
  suggested framing it: the real range (up to 23x for 10x data) is more
  than "slight," so I reported the honest computed range instead of
  fitting the data to a preferred adjective.
- **Every throughput figure is labeled "ingest-only pass."** Per your
  review, `README.md`/`docs/REPORT.md` both state that reported
  frames/s numbers come from the perf pass's ingest phase only, and name
  the real full wall-clock time per configuration (e.g. 3.41s ingest vs.
  ~19.0s total wall-clock at `N=10,000, batch=50, WAL=off`) so a reader
  doesn't mistake "ingest rate" for "how long this configuration took."
- **Verification used your three real questions**, not a placeholder:
  "What happened last night?", "Show the truck events", "How many
  alerts were critical?" — real `dsa ask --offline` output for all
  three is in `README.md`'s Quickstart, pasted verbatim (see below).
- **The rule-based 1.000/1.000 figure and every BLIP/CLIP number** are
  labeled, every time they appear in `README.md`/`docs/REPORT.md`, with
  their real caveats — "measured on a development-time set (n=18), not
  a blind result" for the former, "n=9 matched labels / 42 sampled
  frames from a single clip, exploratory" for every BLIP/CLIP figure —
  per your explicit instruction, not just once at the top of each
  document.

Real commands run to verify `README.md` (every one pasted into the
Quickstart verbatim, not representative text):
```
dsa run data/scenarios/night_patrol.json --db out/demo.db
dsa query --db out/demo.db --from 00:00:00 --to 06:00:00
dsa query --db out/demo.db --vehicle-type truck
dsa query --db out/demo.db --text truck
dsa alerts --db out/demo.db --severity critical
dsa summary --db out/demo.db
dsa ask --db out/demo.db "What happened last night?" --offline
dsa ask --db out/demo.db "Show the truck events" --offline
dsa ask --db out/demo.db "How many alerts were critical?" --offline
dsa chat --db out/demo.db --offline   (piped: "What happened at the restricted zone?" then "exit")
dsa summarize --db out/demo.db --offline
npx @mermaid-js/mermaid-cli -i docs/diagrams/<each of 5>.mmd -o docs/diagrams/<each>.svg
pytest -m "not slow"   (final confirmation; no source/test changes made, so this should be unaffected)
```

Could not verify (stated plainly, not guessed): the online `dsa ask`/
`chat`/`summarize` path (no real `ANTHROPIC_API_KEY` in this
environment — `README.md` says so explicitly rather than showing
fabricated online output); anything about a real video clip beyond
what's already measured in `docs/EXPERIMENTS.md` (not re-run for this
documentation-only part).

Review / customize:
- `docs/REPORT.md` is a **draft** for you to rewrite in your own words
  for the PDF deliverable, per your instruction — it's structured and
  fully cited, not meant to be submitted verbatim.
- The exported `docs/diagrams/*.svg` files are real, committed-ready
  assets (not gitignored — no rule excludes them) — review their visual
  layout; Mermaid's default auto-layout was used, not hand-tuned
  positioning.
- I replaced the one pre-existing diagram in `docs/ARCHITECTURE.md`'s
  `## Pipeline` section rather than leaving two slightly-divergent
  "system architecture" diagrams in the same document — say so if you'd
  rather I'd kept the original and added mine as a second, clearly-
  labeled alternative view instead.
- The Part 10 plan-file sections that were still present from an earlier
  planning session were superseded by this part's own context section,
  per your explicit "ignore the old Part 10 sections" instruction — not
  re-litigated here.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Supports every Core Requirement indirectly (this part documents, maps,
  and diagrams all of them) and directly satisfies the Submission
  Deliverables' README/design-artifacts/report expectations.
- Contributes to "Documentation & Code Quality" (20%) — the primary
  metric this part targets: a rewritten README, 5 verified diagrams, and
  a fully-cited report draft.
- Contributes to "Reasoning & Scalability" (25%) — the report's
  Scalability and benchmarks section restates the real findings with
  corrected, precisely-computed scaling arithmetic.
- Contributes to "Experimentation & Innovation" (30%) and "Correctness &
  Model Performance" (25%) — both sections of the report cite real
  measured numbers only, with every BLIP/CLIP figure's sample-size
  caveat repeated at each occurrence, not stated once and forgotten.

## Part 12 — Demo and submission readiness (2026-11-26)

Tooling + documentation only: no `src/`/`tests/` changes beyond a small,
new `tests/test_preflight.py` (pure-logic tests for the new script
itself) — `scripts/preflight.py` found no real break, so the plan's
"minimal fix" allowance was never used.

What was generated:
- **`docs/DEMO_SCRIPT.md`**: a 9-segment, ~6.5-minute shot-by-shot script
  (command, what the screen shows, first-person voiceover *notes* — not
  polished marketing copy, per your explicit instruction — and an
  approximate duration per segment), plus a recording checklist and a
  slow-command fallback plan. Per your review: pytest's pass count and
  the coverage percentage are **never hardcoded** in this document — the
  script says to read them live off the terminal or cite
  `docs/BENCHMARKS.md`/`docs/TESTING.md` by name instead (checked
  directly: no `372`/`380`/`94%` anywhere in the file).
- **`scripts/preflight.py`**: 8 checks (your 7 plus an explicit `git grep
  -l "sk-ant-"` check for a committed Anthropic key, per your review),
  each printing `PASS`/`FAIL` plus a one-line reason; a failing check's
  message says what to *do* about it (e.g. "run `git push`"), not just
  that it failed. The `dsa <subcommand> --help` check parses the real
  subcommand list out of `README.md`'s own text rather than a hardcoded
  duplicate, so it can't silently drift from what the README actually
  documents.
- **`docs/SUBMISSION_CHECKLIST.md`**: every `docs/Assignment.md`
  deliverable mapped to its real location, a "manual steps only you can
  do" list (contributor, recording, PDF, README read-through, the
  optional real-API-key test with exact commands and what to look for —
  including how to exercise the grounding check specifically), and a
  dedicated note that `docs/Assignment.md` itself names no separate
  submission form/link/deadline beyond the GitHub-contributor step —
  checked directly (`grep -i "submit|deadline|form|link|email"` against
  the real file) rather than assumed.

Design decisions / real findings from actually running this:
- **Segment 7 (real-video BLIP/CLIP) is a live primary demo, not
  optional B-roll, per your review** — but a live, *uncached* `--video`
  run would be slow and risky to record. I actually ran the exact
  two-step sequence the script prescribes, for real, just now:
  `data/videos/.caption_cache/` was empty going in; the off-camera
  pre-warm run (`python scripts/compare_analyzers.py --video
  data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --fps 1.0
  --max-frames 45 --downscale 1.0`) took **~26s wall-clock** (model load
  dominated, ~20s of it); re-running the *identical* command again (the
  on-camera step) took **~11s**, with the BLIP side fully cache-hit.
  Both real numbers are in the demo script instead of estimated ones.
  The real captions in the now-populated cache were spot-checked for
  sanity (e.g. "a photo of a house in the middle of a forest" — matches
  what Part 9/10 already recorded for this exact clip/config) before
  trusting the timing.
- **The 2-turn `dsa chat --offline` follow-up example was run for real**,
  not assumed to work from the single-turn example already in
  `README.md`: "Tell me about the Ford F150" then "When did it leave?"
  correctly resolved "it" back to the Ford F150 and answered "Blue Ford
  F150 left Garage at 12:02:00 (frame 32)." — pasted verbatim into the
  demo script.
- **`scripts/preflight.py`'s real output surfaced an honest nuance**,
  not the exact outcome you predicted: you expected both "clean working
  tree" and "branch is pushed" to FAIL until you commit. Only "clean
  working tree" actually failed — "branch is pushed" compares local
  `HEAD` against its upstream, and since this part's new files are only
  *uncommitted*, not yet in a local commit that's ahead of `origin/main`,
  `HEAD` still equals upstream and that check genuinely passes right
  now. Both checks will reflect reality correctly once you commit and
  push — stated here plainly rather than silently matching your stated
  expectation.

Real `scripts/preflight.py` output (run just now, working tree
intentionally not yet committed, per your instruction to run it now):
```
=== scripts/preflight.py ===

[PASS] Required files exist                             all 7 docs present; 5 .mmd + 5 .svg in docs/diagrams/
[PASS] pytest -m "not slow" passes                      380 passed, 1 skipped, 1 deselected, 1 xfailed in 15.02s
[PASS] No tracked .db/.mp4/secret-looking files         123 tracked files checked, none matched
[PASS] No committed Anthropic API key (sk-ant-)         git grep found no matches
[PASS] .gitignore covers data/videos and out/           both rules present
[PASS] Every `dsa <subcommand> --help` in README works  7 subcommand(s) checked: alerts, ask, chat, query, run, summarize, summary
[FAIL] Working tree is clean                            7 uncommitted change(s) -- run `git status` to review, then `git add` + `git commit` before submitting
[PASS] Branch is pushed                                 'main' matches its upstream (064b8541)

Overall: FAIL -- see the FAIL line(s) above for what to do.
```
(380 passed here vs. 372 in `docs/TESTING.md` — the 8 new
`tests/test_preflight.py` tests account for the difference; re-run
`pytest --cov=dsa --cov-report=term-missing -m "not slow"` yourself if
you want an updated coverage figure reflecting them before finalizing
`docs/TESTING.md`, since I was not asked to regenerate that document
this part and didn't.)

Review / customize:
- `docs/TESTING.md`'s "372 passed" / 94% coverage figures now reflect
  Part 11's test count, not Part 12's (380, including the 8 new
  preflight tests) — I did not regenerate `docs/TESTING.md` in this
  part since it wasn't in scope; say so if you want it refreshed.
- The GitHub access level suggested for the `assignments@flytbase.com`
  contributor step ("Write") is my own reasonable-default judgment call
  — `docs/Assignment.md` doesn't specify a level; change it if you want
  something narrower (e.g. "Read").
- `scripts/preflight.py`'s secret-filename check is name-pattern-based
  (`.env`, `secret`, `credential`, `api_key` in a tracked file's name) —
  it does not scan file *contents* for secrets generically, only the
  literal `sk-ant-` Anthropic prefix via `git grep`. A different
  provider's key in a oddly-named file wouldn't be caught by either
  check.

Assignment requirements/metrics satisfied (per `docs/Assignment.md`):
- Directly satisfies the Submission Deliverables' video (script ready,
  recording itself is manual) and repo-readiness expectations.
- Contributes to "Documentation & Code Quality" (20%) — a real,
  runnable readiness checker and a fully-mapped submission checklist.
- Supports every Core Requirement indirectly (the demo script walks
  through all five, plus the bonus, in order) without re-deriving or
  restating any numbers already established in Parts 9–11.
