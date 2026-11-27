# drone-security-agent

A Drone Security Analyst Agent for a docked drone patrolling a fixed
property. It consumes a sequence of simulated telemetry + text-described
frames (or, optionally, a real video clip), runs them through a
rule-based (or optional BLIP vision-language) analyzer, tracks objects as
persistent entities across frames, raises real-time alerts from a
declarative rule set, and indexes every frame into a queryable SQLite
store. A bonus agent layer (offline deterministic, or online via
LangChain + Claude) answers follow-up questions and summarizes a run.
Built incrementally, one part at a time — see `docs/AI_USAGE.md` for the
full history and `docs/REPORT.md` for the write-up.

## Demo video

[Watch the demo](https://drive.google.com/file/d/1Tyz6cej-A_xrtgQaQ3lSytmcKJOSbY6W/view?usp=drive_link)

Part 1 (architecture, experiments and tests) runs 0:00 to 7:56. Part 2
(live demo) starts at 7:56. Total length 33:12.

PDF report: [`docs/REPORT.pdf`](docs/REPORT.pdf).

## Mapped to the assignment

| Requirement | Where it's implemented | Try it |
|---|---|---|
| Simulated telemetry + text-described frames | `src/dsa/simulator.py` (`Simulator`), `data/scenarios/*.json` | `dsa run data/scenarios/night_patrol.json --db out/demo.db` |
| Event/object logging with context (recurrence, not isolated sightings) | `src/dsa/memory/context.py` (`EntityTracker`) | `dsa summary --db out/demo.db` |
| Rule-based real-time alerts | `src/dsa/alerts/engine.py` (`AlertEngine`), `config/alert_rules.yaml` | `dsa alerts --db out/demo.db --severity critical` |
| Queryable frame index (by time or object) | `src/dsa/index/frame_index.py` (`FrameIndex`, SQLite + FTS5) | `dsa query --db out/demo.db --vehicle-type truck` |
| QA tests | `tests/` (374 tests), `docs/TESTING.md` | `pytest -m "not slow"` |
| Bonus: summarization + follow-up Q&A | `src/dsa/agent/` (`Agent`, offline + online) | `dsa ask --db out/demo.db "What happened last night?" --offline` |

Also in scope, beyond the core requirements: an optional real-video
analyzer (`src/dsa/analyzer/vlm_analyzer.py`, BLIP-based, behind the same
`Analyzer` interface) and a real benchmark harness proving the index
scales (`scripts/benchmark.py`, `docs/BENCHMARKS.md`).

## Setup

**Windows (PowerShell):**
```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .                # editable install, so `import dsa` resolves from src/
```

**Linux/macOS:**
```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

Three requirements files, install only what you need:
- `requirements.txt` — the core package (always needed).
- `requirements-vlm.txt` — optional, only for the real-video/BLIP analyzer
  path (`--video`). Adds `opencv-python`, `transformers`, `torch`,
  `pillow`.
- `requirements-dev.txt` — optional, only for coverage reporting and
  `scripts/benchmark.py`'s memory measurement (`pytest-cov`, `psutil`) —
  not needed to run the agent itself.

```
pip install -r requirements-vlm.txt    # optional
pip install -r requirements-dev.txt    # optional
```

Run the tests (fully offline, no API key or video needed):
```
pytest -m "not slow"
```
With coverage (`requirements-dev.txt` installed):
```
pytest --cov=dsa --cov-report=term-missing -m "not slow"
```

**Real video**: `data/videos/` is gitignored (only `.gitkeep` is
committed). To try `--video`, place your own clip there yourself, e.g.
`data/videos/clip1.mp4`, and point `dsa run --video` at it (see below).

## Quickstart

Every command below was actually run against this repo; output is pasted
verbatim, not representative text.

```
dsa run data/scenarios/night_patrol.json --db out/demo.db
```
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

Query by time range:
```
dsa query --db out/demo.db --from 00:00:00 --to 06:00:00
```
```
                         6 matching frame(s), showing matched detections
+------------------------------------------------------------------------------------------------+
| Frame | Time     | Zone            | Label  | Color | Make | Model | VehicleType | Activity    |
|-------+----------+-----------------+--------+-------+------+-------+-------------+-------------|
| 2     | 00:01:00 | Main Gate       | person | -     | -    | -     | -           | loitering   |
| 3     | 00:02:00 | Main Gate       | person | -     | -    | -     | -           | loitering   |
| 4     | 00:03:00 | Main Gate       | person | -     | -    | -     | -           | loitering   |
| 5     | 00:04:00 | Main Gate       | person | -     | -    | -     | -           | loitering   |
| 10    | 02:00:00 | Main Gate       | person | -     | -    | -     | -           | walking     |
| 12    | 03:00:00 | Restricted Zone | person | -     | -    | -     | -           | trespassing |
+------------------------------------------------------------------------------------------------+
```

Query by object:
```
dsa query --db out/demo.db --vehicle-type truck
```
```
                    4 matching frame(s), showing matched detections
+-------------------------------------------------------------------------------------+
| Frame | Time     | Zone   | Label   | Color | Make | Model | VehicleType | Activity |
|-------+----------+--------+---------+-------+------+-------+-------------+----------|
| 30    | 12:00:00 | Garage | vehicle | blue  | Ford | F150  | truck       | entering |
| 31    | 12:01:00 | Garage | vehicle | blue  | Ford | F150  | truck       | parked   |
| 32    | 12:02:00 | Garage | vehicle | blue  | Ford | F150  | truck       | leaving  |
| 46    | 16:30:00 | Garage | vehicle | blue  | Ford | F150  | truck       | entering |
+-------------------------------------------------------------------------------------+
```

Query by text (full-text search):
```
dsa query --db out/demo.db --text truck
```
(same 4 frames as above — `search_text` finds the Ford F150 by its
Analyzer-derived `vehicle_type`, not a literal "truck" in the text.)

Alerts:
```
dsa alerts --db out/demo.db --severity critical
```
```
                                                     2 alert(s)
+-------------------------------------------------------------------------------------------------------------------+
| Time     | Severity | Rule                      | Message                                        | Frame | Entity |
|----------+----------+---------------------------+------------------------------------------------+-------+--------|
| 03:00:00 | CRITICAL | person_in_restricted_zone | Person in restricted zone: Restricted Zone     | 12    | -      |
| 22:00:00 | CRITICAL | low_battery               | Drone battery critical: 8.0% at East Perimeter | 57    | -      |
+-------------------------------------------------------------------------------------------------------------------+
```

Context Memory summary:
```
dsa summary --db out/demo.db
```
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

Ask (bonus — offline, no API key needed):
```
dsa ask --db out/demo.db "What happened last night?" --offline
```
```
Found 7 matching event(s): Person loitering at Main Gate 00:01:00-00:04:00, frames 2-5; Person walking at Main Gate, 02:00:00 (frame 10); Person trespassing at Restricted Zone, 03:00:00 (frame 12);
Unidentified vehicle idling at Main Gate, 23:10:00 (frame 60).
```
```
dsa ask --db out/demo.db "Show the truck events" --offline
```
```
Found 4 matching event(s): Blue Ford F150 entering at Garage, 12:00:00 (frame 30); Blue Ford F150 parked at Garage, 12:01:00 (frame 31); Blue Ford F150 leaving at Garage, 12:02:00 (frame 32); Blue
Ford F150 entering at Garage, 16:30:00 (frame 46).
```
```
dsa ask --db out/demo.db "How many alerts were critical?" --offline
```
```
Found 2 alert(s): [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00, frame 12); [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00, frame 57).
```

Chat (multi-turn, offline):
```
dsa chat --db out/demo.db --offline
```
```
dsa chat -- type 'exit' or 'quit' to leave.
> What happened at the restricted zone?
Found 1 matching event(s): Person trespassing at Restricted Zone, 03:00:00 (frame 12).
```

Summarize (bonus — one paragraph, offline):
```
dsa summarize --db out/demo.db --offline
```
```
Vehicles observed: Blue Ford F150 (2 visit(s) to Garage); White van (1 visit(s) to Loading Dock). Notable episodes: Person loitering in Main Gate from 00:01:00 to 00:04:00; Person walking in Main Gate
from 02:00:00 to 02:00:00; Person trespassing in Restricted Zone from 03:00:00 to 03:00:00; Person walking in Main Gate from 12:10:00 to 12:13:00; Unidentified vehicle idling in Main Gate from
23:10:00 to 23:10:00. 4 security alert(s) were raised, including: [WARNING] Person loitering at Main Gate since 00:01:00 (00:02:00); [CRITICAL] Person in restricted zone: Restricted Zone (03:00:00);
[INFO] Blue Ford F150 entered Garage (visit 2 today) (16:30:00); [WARNING] Unidentified vehicle detected at Main Gate after hours (23:10:00). System: [WARNING] Drone battery warning: 18.0% at Front
Yard (18:30:00); [CRITICAL] Drone battery critical: 8.0% at East Perimeter (22:00:00).
```

Online, instead of `--offline` (needs a real `ANTHROPIC_API_KEY` —
**unverified in this environment, never actually run against a real
account**): drop `--offline` from any `ask`/`chat`/`summarize` command
above.

`dsa run` always writes a fresh database — it refuses if `--db` already
exists, unless you pass `--overwrite`. `--speed` (simulated seconds per
real second; default `0` = as fast as possible) and `--video`/`--fps`/
`--max-frames`/`--downscale` (the real-clip path) are documented in
`dsa run --help`.

## Design decisions

Each with the reason and what was rejected:

- **Pluggable Analyzer** (`src/dsa/analyzer/base.py`): the default is a
  deterministic rule/vocab-based analyzer (`RuleBasedAnalyzer`,
  `config/vocab.yaml`); an optional BLIP vision-language analyzer
  (`VLMAnalyzer`) sits behind the same interface for real video.
  *Rejected*: building only a real CV pipeline — the assignment
  explicitly allows simulated text frames, and CLAUDE.md requires every
  core feature to run offline with no model/network dependency.
- **Declarative alert rules** (`config/alert_rules.yaml`): every
  threshold/window/cooldown/severity is config, not a Python constant.
  *Rejected*: hardcoding thresholds in `AlertEngine` — would need a code
  change (and a new PR) to retune a single number like the battery
  warning threshold.
- **SQLite + FTS5, not a vector store** (`src/dsa/index/frame_index.py`,
  `docs/INDEXING_NOTES.md`): offline, zero extra dependency, and the
  actual requirement is literal time-or-object lookup over a small
  per-run dataset (tens to ~100 frames), which keyword search answers
  deterministically. *Rejected*: an embedding/vector index — real
  overhead (a model in the loop) for a query shape ("every frame with a
  truck", "00:00–06:00") that doesn't need semantic matching yet; revisit
  if paraphrased natural-language queries or multi-day/fleet scale show
  up (see `docs/INDEXING_NOTES.md`'s own "when I'd switch" list).
- **Context Memory / entity tracking** (`src/dsa/memory/context.py`):
  detections are folded into persistent entities so recurrence is a
  lookup ("Blue Ford F150 entered twice today"), not a re-scan.
  *Rejected*: logging each detection as an independent, identity-less
  sighting — the Feature Spec's own requirement 2 is recurrence
  awareness, which that approach can't give you at all.
- **Offline-first agent with an online path** (`src/dsa/agent/`): the
  default deterministic router needs no API key and is what the test
  suite depends on; an online LangChain + Claude path is additive,
  falling back to offline on any init failure. *Rejected*: requiring
  `ANTHROPIC_API_KEY` always — breaks CLAUDE.md's offline-by-default rule
  and the bonus feature would otherwise be untestable in CI.
- **Bounded tool results** (`src/dsa/agent/tools.py`, `max_tool_results`
  = 20 in `config/agent.yaml`): every tool truncates its own rows and
  reports `{"count", "truncated"}` before the result ever reaches the
  offline formatter or the LLM. *Rejected*: returning every matching row
  always — a "last night" query over a long run could otherwise dump
  hundreds of rows into a prompt or a terminal.
- **A grounding check — real but narrow** (`_check_grounding`,
  `src/dsa/agent/online.py`, online path only): regex-scans every
  timestamp/frame_id the LLM's answer cites against what this turn's
  tool results actually contained, appending a visible warning if one
  wasn't there. *Rejected*: trusting the model's citations unchecked.
  Stated plainly: this is **citation-only** — it does not verify the
  rest of an answer's content is factually correct, and the offline path
  has no equivalent check at all (its answers are grounded by
  construction, since they only ever template tool-returned fields).

## Results at a glance

Every number below names its source file — see that file for the full
table/context, and `docs/REPORT.md` for the full write-up.

- **Rule-based text-description accuracy: precision 1.000, recall 1.000**
  on an 18-entry **development-time** set
  (`tests/data/heldout_descriptions.json`, not a blind result —
  `docs/EXPERIMENTS.md` §(a)).
- **Real-clip BLIP label accuracy: 0.111–0.556** across 7 configurations
  (color accuracy **0.000** in every one) — n=9 matched labels / 42
  sampled frames, **a single clip, exploratory, not a generalization
  claim** (`docs/EXPERIMENTS.md` §(b)).
- **Ingest throughput: ~2,500–4,200 frames/s** (ingest-only measurement;
  see Limitations) and **`query_by_object`'s `label` filter scales
  worse than linear** — latency grew roughly 13x–23x for a 10x increase
  in data (10,000→100,000 frames), e.g. 17.79ms→262.72ms warm p50 at
  `batch=50, WAL=off` (262.72 / 17.79 ≈ 14.8x) — caused by `LOWER()`
  defeating `idx_detections_label` (`docs/BENCHMARKS.md`,
  `docs/ARCHITECTURE.md` Scalability Notes).
- **Test coverage: 94%** (2,279 statements, 142 missed; 372 passed, 1
  skipped, 1 deselected, 1 xfailed) — `docs/TESTING.md`.

## Limitations and honest caveats

- **Color accuracy on real video is 0.000** across every tested
  configuration — BLIP's own captions rarely mention color at all
  (`docs/EXPERIMENTS.md` Limitations). Every BLIP/CLIP number above and
  in `docs/EXPERIMENTS.md` comes from **one clip, n=9 matched labels,
  exploratory** — not a generalization claim.
- **The online LLM agent path has never been run against a real
  Anthropic account** — no API key exists in this development
  environment; it's structurally correct against the installed
  LangChain API but unverified end to end.
- **Two real indexing bottlenecks, found and documented, not fixed**:
  `query_by_object(label=...)` does a full table scan (`LOWER()` defeats
  the index), and `activity`/`color`/`make`/`model`/`vehicle_type`/`zone`
  have no index at all on `detections` — both would need a schema
  change, out of scope for the part that found them
  (`docs/ARCHITECTURE.md` Scalability Notes #1/#2).
- **A documented, proven, not-fixed gap**: a `FrameSource` other than
  `Simulator` that delivers out-of-order frames silently corrupts
  Context Memory's day-wrap/visit counting — proven by a strict `xfail`
  test, not hidden (`docs/ARCHITECTURE.md`'s "Known limitation" note).
- **Zone-based alert rules aren't meaningfully testable on real video**:
  every sampled video frame gets the same synthetic placeholder
  location — there's no real per-segment zone mapping.
- **Benchmark throughput numbers are the ingest-only pass**: the full
  wall-clock time per configuration is longer, because query-latency
  measurement and a separate memory-measurement subprocess (needed so
  `tracemalloc` doesn't skew the throughput timing) both add real time
  on top of ingest — e.g. the `N=10,000, batch=50, WAL=off` config's
  ingest alone was 3.41s, but that configuration's full wall-clock time
  was ~19.0s (`docs/BENCHMARKS.md`).

## AI-tool impact

This project was built with Claude Code across 11 parts; `docs/AI_USAGE.md`
has the full, part-by-part record. Summary:

**Real bugs Claude Code found and fixed** (not exhaustive — see
`docs/AI_USAGE.md` for every part): a typo-normalization cutoff that
silently turned `"walking"` into `"talking"`→`"loitering"`'s synonym
collision (Part 3); a VLM analyzer that captioned a *copy* of a frame
instead of the original, so the caption never reached storage (Part 9);
a cross-thread SQLite error from LangGraph's tool-calling running on a
worker thread (Part 8); `tools.py` reading `Detection` fields directly
instead of through `.attributes` (Part 8); two separate timestamp-tie
bugs in the benchmark's result-persistence logic, caught by a failing
regression test (Part 10); and a `FOREIGN KEY constraint failed` crash
on a database's second Context Memory snapshot cycle, found only once a
real 100,000-frame benchmark run actually triggered it (Part 10).

**Where Claude was wrong or had to self-correct**: undercounted an
alert total by one when predicting output by hand instead of running
the code (Part 8, explicitly flagged as "exactly the kind of thing
'never claim something works without running it' is for"); projected the
Part 10 benchmark matrix's runtime at ~53 minutes due to a math error,
caught and fixed before running the real thing (actual: ~8 minutes
projected, matched by the real run); shipped a second, buggy copy of an
existing description-formatting method instead of reusing the real one
(Part 8 addendum).

**What still needs your own verification/decision**: the online agent
path (no real API key available here); BLIP/CLIP's real numbers (only
run once you supplied `requirements-vlm.txt` deps and a real clip); the
benchmark's synthetic alert rate, which was Claude's own design choice,
not derived from a real deployment's expected rate; and the two unfixed
indexing bottlenecks above, which need a deliberate decision on whether/
when to change the schema.

## Repo layout

```
src/dsa/              # the dsa package
  simulator.py         # scenario JSON -> Frame stream
  video_source.py      # real video -> Frame stream (optional)
  analyzer/            # RuleBasedAnalyzer (default) + VLMAnalyzer (optional)
  memory/context.py    # EntityTracker (Context Memory)
  alerts/engine.py     # AlertEngine (5 rules)
  index/frame_index.py # FrameIndex (SQLite + FTS5)
  agent/               # offline + online Q&A/summarization
  pipeline.py          # wires the above together
  cli.py               # the `dsa` command
config/                # vocab.yaml, alert_rules.yaml, memory.yaml, agent*.yaml, vlm.yaml
data/scenarios/        # scenario JSON fixtures (night_patrol, normal_day, dynamic, emergency, robustness_*)
tests/                 # pytest, mirrors src/dsa/
scripts/               # compare_analyzers.py, benchmark.py, eval_blind.py
docs/
  ARCHITECTURE.md       # design, data flow, schema, scalability (5 Mermaid diagrams)
  FEATURE_SPEC.md        # value, key requirements, non-goals, assumptions
  INDEXING_NOTES.md      # FTS5 design notes, why not a vector DB yet
  EXPERIMENTS.md          # rule-based vs. BLIP vs. CLIP, measured
  BENCHMARKS.md            # Pipeline scalability, measured
  TESTING.md                # QA matrix + real coverage number
  AI_USAGE.md                 # what was generated, part by part
  REPORT.md                    # report draft
  diagrams/                     # Mermaid sources (.mmd) + exported SVGs
```
