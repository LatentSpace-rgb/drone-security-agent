# Architecture — Drone Security Analyst Agent

## Pipeline

Source: `docs/diagrams/system-architecture.mmd` (Part 11 — re-verified
directly against the current code, superseding an earlier hand-drawn
version of this same diagram).

```mermaid
flowchart TD
    subgraph INPUT["Frame sources (FrameSource protocol)"]
        SIM["Simulator\n(data/scenarios/*.json,\nsorted by timestamp)"]
        VID["VideoFrameSource\n(--video, optional,\nreal clip via OpenCV)"]
    end

    subgraph ANALYZE["Analyzer (pluggable)"]
        RULE["RuleBasedAnalyzer\n(default, offline,\nconfig/vocab.yaml)"]
        VLM["VLMAnalyzer\n(optional, BLIP caption\n+ RuleBasedAnalyzer\nfor structured extraction)"]
    end

    MEM["EntityTracker\n(Context Memory)\nsrc/dsa/memory/context.py"]
    ALERT["AlertEngine\nconfig/alert_rules.yaml\nsrc/dsa/alerts/engine.py"]
    IDX[("FrameIndex\nSQLite + FTS5\nsrc/dsa/index/frame_index.py")]

    subgraph CONSUME["Consumers"]
        CLI["dsa CLI\n(run/query/alerts/summary)"]
        AGENT["Agent\n(ask/chat/summarize)\noffline deterministic\nor online LangChain"]
    end

    SIM --> PIPE
    VID --> PIPE
    PIPE["Pipeline\nsrc/dsa/pipeline.py"] --> RULE
    PIPE --> VLM
    RULE --> MEM
    VLM --> MEM
    MEM -->|events| ALERT
    RULE -->|detections| ALERT
    VLM -->|detections| ALERT
    MEM -->|snapshot_to, every snapshot_every frames| IDX
    ALERT -->|alerts| IDX
    PIPE -->|frames + detections, every batch_size frames| IDX

    IDX --> CLI
    IDX --> AGENT

    classDef optional stroke-dasharray: 4 3
    class VID,VLM optional
```

The dashed `VideoFrameSource`/`VLMAnalyzer` path (Part 9) is an optional
adapter behind the same `Pipeline`/`Analyzer` interfaces as the default
scenario-JSON/rule-based path — additive, not required for the core
pipeline or its tests, and not on the default (no-VLM-deps-installed)
test path at all. `VLMAnalyzer` isn't a second parser: it captions the
image, then calls the exact same `RuleBasedAnalyzer` internally for the
actual extraction, which is why both paths feed `EntityTracker`/
`AlertEngine`/`FrameIndex`/`Agent` identically.

## Components

- **Simulator.** Emits one tick at a time: telemetry (location/zone, lat,
  lon, altitude, battery) plus a simulated frame description, each stamped
  `HH:MM:SS`. Supports a **replay-speed** option — e.g. `1x` paces ticks to
  real wall-clock time matching the timestamp deltas (for a live-looking
  real-time demo), while a higher multiplier (e.g. `10x`, or `0` for
  as-fast-as-possible) runs the same data through instantly for tests/CI.

- **Analyzer (default).** Rule/text-based: parses the simulated frame
  description into structured detections (label, color, make, model,
  activity, zone) with no ML dependency — fully offline. **Scope note:**
  the Analyzer labels an *observed* activity (e.g. `loitering`) from
  language alone, in any zone, with no notion of whether that occurrence
  is alert-worthy. Duration, time-of-day, and zone-based judgment calls
  are the Alert Engine's job, not the Analyzer's — e.g. the daytime
  loiterer at the main gate (12:10–12:13 in `night_patrol.json`) is
  labeled `loitering` exactly like the midnight one; whether either one
  alerts is a policy decision made downstream, in a later part.

- **Analyzer (optional, Part 9): `VLMAnalyzer` + `VideoFrameSource`.**
  `requirements-vlm.txt` (`opencv-python`/`transformers`/`torch`) is
  imported lazily, inside the specific methods that need it, never at
  module import time — the default install and all default tests work
  with none of it installed, confirmed by actually running the suite in
  an environment with none of the three installed.

  **Why `VLMAnalyzer` needs more than a `Frame`.** `Analyzer.analyze(frame)`
  assumes `frame.description` is already text — true for scenario-JSON
  frames, false for a real video frame (pixels, not text) until
  something captions it. Since `Frame`/`Detection` must stay unchanged
  (everything downstream has to work identically regardless of frame
  source), the raw image travels outside the `Frame` model entirely:
  `VideoFrameSource` (`src/dsa/video_source.py`, mirroring `Simulator`'s
  exact `frames() -> Iterator[Frame]` shape so `Pipeline` needs no
  adapter — see `FrameSource` Protocol in `pipeline.py`) samples a video
  at a configurable fps and, per sampled frame, both yields a `Frame`
  (synthetic telemetry, empty `description`) and buffers that frame's
  raw image, retrievable via `get_image(frame_id)`. `VLMAnalyzer.analyze(frame)`
  fetches the image for `frame.frame_id`, captions it, **mutates
  `frame.description` in place** (a real bug this part's own integration
  test caught: an earlier version built a captioned *copy* via
  `model_copy`, which never reached `FrameIndex` since `Pipeline`
  persists the exact `Frame` instance it already holds, not a copy —
  fixed by mutating the same object `Pipeline` is about to persist), and
  delegates to a real `RuleBasedAnalyzer` instance for the actual label/
  color/activity/zone extraction. "VLM = captioner, rules = structured
  extraction" is literally one `self._rule_analyzer.analyze(frame)` call,
  not a second parser.

  **`get_image()`'s buffering assumption is enforced, not just
  documented.** Only the most-recently-yielded frame's image is ever
  buffered; requesting any other `frame_id` raises `VideoSourceError`
  with a clear message, including for a `frame_id` never yielded at all.
  This holds exactly because `Pipeline`'s loop (and every other caller)
  consumes `VideoFrameSource.frames()` one at a time, fully processing
  frame N — including the Analyzer, which calls `get_image(N)` — before
  asking for frame N+1. Buffering the whole video would defeat the point
  of streaming a real clip; buffering more than one frame "just in case"
  would hide a caller bug instead of surfacing it. Tested directly:
  fetching the current frame's image works, fetching a frame after it's
  been superseded raises loudly (`tests/test_video_source.py`).

  **Honest limitation, not glossed over: real video has no GPS/battery/
  zone telemetry.** Every sampled frame gets the same synthetic
  placeholder `Telemetry` (configurable location/lat/lon/altitude/
  battery). Zone-based alert rules (restricted-zone trespass, the night-
  window checks that read `frame.telemetry.location`) are therefore not
  meaningfully testable against real video without also supplying a real
  per-segment zone mapping — out of scope for this part.

  **CLI**: `dsa run --video PATH --analyzer vlm [--start-timestamp
  HH:MM:SS] [--location NAME] [--fps N] [--max-frames N] [--downscale
  0-1]` builds a `VideoFrameSource` + `VLMAnalyzer` and passes the SAME
  `video_source` object to `Pipeline` as `frame_source=` and to
  `VLMAnalyzer` as its image source — so Pipeline's single-frame-at-a-
  time loop is exactly what keeps `get_image()`'s one-frame buffer
  correct. `scenario` is now optional on `dsa run` (give it, or `--video`,
  never both); everything downstream (`--db`, `dsa query`/`alerts`/
  `summary`/`ask`/`chat`/`summarize`) is unchanged, proven by an
  integration test that runs a fully faked `VideoFrameSource` + mocked
  `VLMAnalyzer` through the real `Pipeline` into `FrameIndex`/
  `AlertEngine`, then a real `dsa ask` against the result
  (`tests/test_vlm_pipeline.py`).

  **Caption cache**: one JSON file (default
  `data/videos/.caption_cache/captions_cache.json` — already covered by
  the existing `.gitignore`'s `data/videos/*` pattern), keyed by
  `sha256(image bytes + model_name + max_new_tokens + prompt)` — changing
  any generation setting invalidates the cache for every image, not just
  a new image invalidating itself. A cache hit skips the model entirely.

  **BLIP-base's known junk-token artifact** (a caption starting
  `"arafed ..."`) is handled two ways: `VLMAnalyzer`'s default *conditional*
  caption prompt (`config/vlm.yaml`'s `prompt: "a photo of"`) measurably
  reduces how often this appears versus unconditional captioning, and
  `clean_caption()` strips a known list of junk prefixes regardless of
  prompting, re-adding a leading article if the remainder needs one
  (`"arafed man standing"` → `"a man standing"`). Both the raw and cleaned
  caption are retained (`caption_raw_and_cleaned()`) so a caption/vocab
  mismatch is diagnosable from `scripts/compare_analyzers.py`'s failure
  examples, not just a wrong number.

  **Experiment harness**: `scripts/compare_analyzers.py` compares (a) the
  rule-based analyzer's own accuracy on `tests/data/heldout_descriptions.json`
  — text only, BLIP/CLIP not applicable, and explicitly labeled "dev
  held-out, seen by the assistant during Part 3 development" rather than
  implied to be a blind result — against (b) BLIP (and, with `--clip`,
  `openai/clip-vit-base-patch32` zero-shot classification over candidate
  labels) on a real clip plus your own hand-labeled
  `tests/data/vlm_labels.json`. Writes `docs/EXPERIMENTS.md` from whatever
  it actually measured that run — a missing `--video`/`--labels` leaves
  that section's "pending" placeholder in place rather than fabricating a
  number.

  **Scoring**: per-field accuracy is computed **only over fields actually
  present** in each label entry (a `null`/omitted color is never scored
  right or wrong) — this doubles as a "given label correct" view for
  color/`vehicle_type`/activity, since those are only scored at all once
  a detection matching the entry's `label` was actually found. `label:
  null` is a *strict* true-negative check (nothing should be detected);
  an entry carrying a `difficulty` tag (e.g. `"occluded"`) is scored in
  its **own**, separately-reported bucket and is never treated as a null
  check even if nothing was found for it. A label whose timestamp has no
  sampled frame nearby is reported as a **coverage** gap ("matched N of
  M"), never folded into the failure-example list — a sampling-rate
  problem and a model mistake are different things and are kept visibly
  different.

  **Latency**: one untimed model-load call (`VLMAnalyzer.preload()`) and
  one untimed warm-up inference happen *before* the timed loop, both
  reported on their own — a first-call-includes-load-time average would
  otherwise badly overstate steady-state per-frame latency. Only
  subsequent, non-cached calls are averaged into the reported latency.
  `--clip` gets the identical load/warm-up/steady-state split.

  **`--prompt TEXT` / `--no-prompt` / `--crop x0,y0,x1,y1`** (fractions of
  width/height) are supported by both the harness and `VLMAnalyzer`
  itself, and are part of the disk-cache key (`sha256(image bytes +
  model_name + max_new_tokens + prompt + crop)`) — changing either
  invalidates the cache correctly rather than silently reusing a caption
  generated under different conditions. `prompt=None` (unset) means "use
  `config/vlm.yaml`'s default"; `prompt=""` (`--no-prompt`) explicitly
  forces *unconditional* captioning — BLIP's processor takes no text
  argument at all in that case, not an empty-string one, so these are
  genuinely different code paths, not the same "falsy" case. A prompt
  that names a candidate object directly (e.g. `"a car"`) is **leading**
  — it biases the caption toward that answer — and the harness detects
  this against the project's own vocab (`config/vocab.yaml`) and labels
  any such result accordingly rather than reporting it as a neutral
  number.

  **Ablation**: `--ablation` sweeps downscale `{0.5, 1.0}` × prompt
  `{default, none}` (4 runs) over the same labeled frames in one
  invocation, reporting label accuracy and latency side by side in
  `docs/EXPERIMENTS.md` — like everything else here, populated only from
  an actual run, "pending" otherwise.

  **Persistence**: every real-clip run (plain, `--ablation`, `--tiles`,
  `--crop`, ...) is written as its own timestamped JSON file under
  `docs/experiments/` — settings (downscale/prompt/crop/tiles/fps/
  max_frames), the full score report, and the command used — *before*
  `docs/EXPERIMENTS.md` is regenerated. The markdown is never built from
  just the current run: it's rebuilt from the **latest persisted file
  per configuration** (a config = downscale + prompt-label + geometry),
  so running `--tiles 2x2` today can't erase last week's plain full-
  frame result — both show up as separate rows. Model load time and the
  first warm-up call are measured (printed to stdout as `_debug_only`
  diagnostics) but deliberately **never persisted or shown** in
  `docs/EXPERIMENTS.md` — both are dominated by first-download/disk-
  cache effects and aren't comparable across runs; only the steady-state
  "warm" per-frame average is ever reported. Every real-clip section in
  `docs/EXPERIMENTS.md` carries an explicit "n is small — single clip,
  exploratory" caveat, since that's the actual sample size regardless of
  how many configurations have been run.

  **`--tiles RxC`** (e.g. `2x2`, `3x2`) splits the (optionally cropped)
  frame into a grid; `VLMAnalyzer` captions **each tile separately**
  (each tile independently disk-cached — cache key includes the tile
  grid and tile index), then joins the tile captions into one combined
  description for the *same* existing rule extraction — tiling changes
  nothing about how detections are produced downstream, only what text
  they're produced from. `VLMAnalyzer.is_fully_cached(image)` tells the
  harness whether a frame's full set of tiles are already cached (so its
  latency is correctly excluded from the "warm" average), without the
  harness needing to duplicate any cache-key logic itself. Per-frame
  BLIP latency is `R*C` real calls when every tile is a cache miss, so it
  scales with tile count — reported as-is, not normalized, since that
  cost is real and part of what the comparison table is for. `--clip`
  with `--tiles` classifies each tile and takes the **max score per
  candidate across tiles** (not the whole-frame score), so one small
  vehicle in an otherwise-empty frame isn't diluted into a low score —
  implemented as a small, generic aggregation over all three candidates
  (person/vehicle/empty), not special-cased to "vehicle" alone.

  **False-positive metric** (every configuration, both BLIP+rules and
  CLIP): `ground_truth_labels` is the set of labels that actually appear
  anywhere in the clip's `vlm_labels.json` (e.g. just `{"vehicle"}`).
  Every sampled frame — not just ones matched to a label timestamp — is
  checked: if BLIP+rules detects a label outside that set (e.g.
  "person" when the clip never contains one), or CLIP's prediction is
  outside it, that frame counts as a false positive for that model.
  Reported as "k of N frames" per configuration, independently for BLIP
  and CLIP (`report["false_positive"]["blip"|"clip"]`), never folded
  into the label-accuracy numbers above.

  **CLIP tiles, two aggregations, reported separately**: the primary
  row is still max-per-candidate (above). A **post-hoc, exploratory**
  alternative — `_aggregate_any_tile_argmax()` — is also computed
  whenever `--tiles` + `--clip` are both set, sharing the same per-tile
  scores (no extra model calls): it takes each tile's own argmax, in
  tile order, and returns the first one that names a real object, so a
  confidently-"empty" tile can't swamp a weaker but genuine signal from
  a different tile the way the primary aggregation can. This was
  designed *after* looking at this clip's own results and is reported
  under its own key (`report["clip_posthoc_any_tile_argmax"]`) with an
  explicit "not a generalization claim" caveat — never averaged into, or
  presented alongside as equivalent to, the primary number.

  **Findings/Limitations** in `docs/EXPERIMENTS.md` are generated, not
  hand-maintained prose: `_format_findings()` restates only numbers
  already in the configuration table above it (one line per recorded
  config); the Limitations list is a fixed set of caveats stated by the
  user directly from reviewing this clip's actual results (still-frame
  activity, BLIP's color omission, where failures cluster, sample size,
  hand-picked crop) — not something this harness measures or infers on
  its own.

  **Merge, not overwrite, per configuration**: `load_merged_per_config()`
  (what `docs/EXPERIMENTS.md` is actually built from) groups every
  persisted file by configuration key and merges them field by field,
  not just "take the newest file." BLIP's own analysis (standard/
  difficulty/`false_positive.blip`/coverage/...) always comes from the
  single latest run, since BLIP always runs and that data is never
  operationally missing. But CLIP's numbers, BLIP's own warm latency,
  and the post-hoc CLIP aggregation *can* be operationally absent on a
  given run of an already-recorded configuration (a `--clip` run's data
  followed by a later `--ablation` run of that same configuration, which
  never invokes CLIP; or a fully-cached re-run with no fresh latency to
  measure) -- for exactly those fields, the latest *non-null* value
  across the whole group wins, carried forward rather than erased.
  `_merge_sources`/`_merge_carried_forward` record which run each
  surviving field actually came from, tracked by position in the
  group (not by comparing timestamp strings, which can tie on a clock
  with coarse resolution — confirmed on the dev machine itself). The
  per-config detail section in `docs/EXPERIMENTS.md` surfaces this as a
  plain "carried forward from an earlier run" note whenever it applies.
  `persist_run()`'s filenames include a strictly-increasing per-process
  counter (not just the wall-clock timestamp) for the same clock-tie
  reason, so two fast back-to-back writes to the same configuration
  (e.g. `--ablation`'s own combos) can never collide into one file.

  **`--no-cache`**: bypasses the on-disk caption cache entirely by
  pointing `VLMAnalyzer` at a fresh temporary directory for that one
  invocation (cleaned up afterward) — the only way to genuinely
  re-measure BLIP latency for a configuration that's already fully
  cached, since a normal re-run would just report "n/a" (a correct
  result, not a bug, but not a *measurement* either).

  See `docs/EXPERIMENTS.md` for the CLIP-vs-BLIP discussion and the three
  named risks (model download size, CPU latency, caption-to-vocab
  mismatch) and how each is measured.

- **Context Memory.** Tracks entities across frames (object identity,
  attributes, first/last seen, occurrence count, open visit spans) so
  recurrence ("entered twice today") is a lookup, not a re-scan.
  **Persistence model:** in-RAM during a run, with periodic snapshots
  written to SQLite (the `entities` / `entity_visits` tables below) rather
  than a durable write on every single update — a crash loses at most the
  since-last-snapshot state, which is an accepted tradeoff for simplicity
  (see Weaknesses).

  **Part 6 implementation** (`src/dsa/memory/context.py`,
  `EntityTracker.update(frame, detections) -> list[Event]`):

  - **Vehicle identity vs. person/unidentifiable-vehicle episodes.** A
    `vehicle` detection with at least one of color/make/model stated gets
    a *persistent* identity key (`label, color, make, model`) that
    survives arbitrarily long gaps — a gap just starts a new *visit* on
    the same entity. A `vehicle` with none of those three, and every
    `person` detection (persons have no identity signal at all — no
    face/ID recognition), is tracked as a short-lived, zone-scoped
    **episode** instead: merging two such sightings would risk a false
    "recurring visitor" claim with no basis, so they're deliberately
    **never merged across a gap** — once a gap closes an episode, a later
    sighting always starts a brand-new one. Within a gap, though,
    consecutive sightings (including of an unidentifiable vehicle) do
    extend the same episode — that's ordinary object persistence, not a
    recurrence claim.
  - **State-aware visits.** A gap longer than `visit_gap_minutes`
    (`config/memory.yaml`) starts a new visit — *unless* the entity's
    last known `vehicle_activities` value wasn't `leaving_activity`
    ("leaving"), in which case it's presumed still present and a later
    sighting extends the current visit regardless of how long the gap
    was (e.g. "parked", re-observed on a patrol pass 30 minutes later, is
    one visit, not two).
  - **Day wrap.** If a frame's timestamp is numerically earlier than the
    previous one (simulated time wrapped to a new day), every entity's
    `visits_today` counter resets to 0; the lifetime `visit_count` is
    untouched. This is a simplification: a vehicle continuously present
    across midnight shows `visits_today` restarting at 0 until its next
    new visit, even though it never physically left.
  - **Bounded memory.** A `deque(maxlen=...)` each for recent Events and
    recent Alerts (sizes fixed in `config/memory.yaml`, independent of
    frame count), plus eviction of standalone (episode) entities once
    inactive past `max_inactive_hours`, and a hard cap
    `max_standalone_entities` regardless of inactivity — proven with a
    10,000-frame, 10,000-distinct-entity test that still ends at the cap.
    Persistent vehicle identities are never evicted (that's real state,
    not a leak, bounded by how many *distinct named* vehicles are ever
    seen).
  - **Rule 5** (same vehicle entering N+ times) now lives in
    `AlertEngine.evaluate_entity_events(events)`, fed by this tracker's
    `new_visit` events rather than `(frame, detections)` directly — see
    the Alert Engine section.
  - **Snapshot/restore limitation.** `snapshot_to`/`restore_from` fully
    resume a persistent vehicle identity (its visit-continuation state —
    `last_seen`/`last_activity` — round-trips exactly). A standalone
    episode still live in `_entities` at snapshot time has its *data*
    (zones, first/last seen) round-trip exactly too, but it is restored as
    closed: the schema has no "was this still open" flag, so a later
    sighting of the same (label, zone) after a restore always starts a new
    episode rather than resuming the old one. The bounded recent-alerts
    buffer (`recent_alerts` table, below) round-trips exactly, including
    each alert's `entity_id`.

  - **Part 7: `new_episode` event type, description() fallback,
    episode digest.** Standalone (person/unidentified-vehicle) episodes
    now emit event type `"new_episode"`, not `"new_entity"` — that name is
    reserved for an actual new *identity* (a persistent vehicle's
    first-ever sighting), which episodes fundamentally aren't.
    `TrackedEntity.description()` gained a fallback chain for vehicles:
    make/model (`"Blue Ford F150"`) → color + `vehicle_type` when make/
    model are unknown but the Analyzer still derived a coarse type
    (`"White van"`) → `"Unidentified vehicle"` when no identifying
    attribute exists at all. Separately, a standalone episode evicted from
    `_entities` (see below) used to simply vanish from `summary_text()`
    once its "last 10" window passed — the **episode digest** (a bounded
    `deque[EpisodeDigestEntry]`, `episode_digest_window` in
    `config/memory.yaml`) now records `{description, zone, start_ts,
    end_ts, activity}` (the entity's `last_activity` at eviction time) at
    the exact moment an episode is evicted, and an unbounded
    `dict[zone, count]` tally increments once per new episode (not per
    sighting). Both round-trip through `snapshot_to`/`restore_from` (new
    `episode_digest`/`episode_zone_counts` tables below) specifically
    *because* `dsa summary` only ever sees Context Memory through
    `restore_from()` — without persisting them, the CLI's summary would
    never show an episode old enough to have been evicted, defeating the
    requirement that a question like "any suspicious activity at night?"
    be answerable from `summary_text()` alone.

- **Alert Engine.** Evaluates rules against two inputs directly: (a)
  Context Memory updates (object-driven alerts, e.g. loitering, repeat
  entry) and (b) raw telemetry straight from the Simulator (telemetry-only
  alerts, e.g. low battery, geofence breach, that don't depend on object
  detection at all). On a match it writes only to `alerts` (with the
  triggering `frame_id`) and fires a Notification — it does not write to
  the Event Log; that is populated directly by the pipeline (see below).

  **Part 5 scope.** `AlertEngine.evaluate(frame, detections) -> list[Alert]`
  implements the four rules that need no persisted entity history: person
  loitering at night, person in a restricted zone, unknown vehicle after
  hours, and low battery (two independent hysteresis tiers: warning <20%,
  critical <10%). It takes `(frame, detections)` directly rather than a
  Context Memory update, and keeps its own short-window, in-memory state
  across calls within one run — a per-zone loitering streak (reset when the
  drone observes that zone and sees no loitering, or when the gap between
  loitering observations exceeds a configurable `max_gap_seconds`; *not*
  reset merely because the drone is looking elsewhere), per-tier battery
  arm/disarm flags, and a per-`(rule, key)` cooldown timestamp (computed
  from frame timestamps / simulated time, wrapping correctly across
  midnight) so an ongoing condition produces one alert, not one per frame.
  All of this is config-driven from `config/alert_rules.yaml` — labels,
  activity/identity values, windows, thresholds, cooldowns, and severities
  are none of them hardcoded in Python. **Rule 5** (the same vehicle
  entering N+ times) needs cross-session entity identity to know it's the
  *same* vehicle, which this short-window engine deliberately doesn't have
  — it's deferred to Part 6 (Context Memory), at which point the engine's
  inputs likely grow to include Context Memory entity-update events
  alongside raw telemetry, matching (a)/(b) above.

  **Part 6: Rule 5 implemented.** `AlertEngine.evaluate_entity_events(events:
  list[Event]) -> list[Alert]` is a separate method from `evaluate()` (that
  signature is unchanged from Part 5) — it filters Context Memory's
  `new_visit` events for vehicles and fires `repeat_vehicle_entry` (`info`,
  threshold `repeat_vehicle_entry.min_visits` in `config/alert_rules.yaml`)
  once visit count reaches the threshold. No cooldown is needed: each
  `new_visit` event already represents one distinct recurrence, not a
  repeated signal for one ongoing condition.

  **Part 7: every alert recorded, not just Rule 5.** Part 6 flagged that
  only `evaluate_entity_events()`'s alerts ever reached
  `EntityTracker.record_alerts()` (per `scripts/demo_memory.py`'s manual
  wiring) — `Pipeline` now calls `record_alerts()` with the combined
  result of `evaluate()` *and* `evaluate_entity_events()` every tick, so
  `summary_text()`'s "Recent alerts" section (and so `dsa summary`)
  reflects all five rules, not just repeat-vehicle-entry.

  Source: `docs/diagrams/alert-engine-decision-flow.mmd` (Part 11).

  ```mermaid
  flowchart TD
      START(["Frame + detections"]) --> R1

      subgraph R1G["Rule 1: person_loitering_at_night"]
          R1{"person, activity=loitering,\nzone present?"}
          R1 -->|yes| R1S["increment per-zone streak"]
          R1 -->|no| R1RESET{"streak stale (&gt;300s)\nor zone observed-but-quiet?"}
          R1RESET -->|yes| R1Z["reset streak to 0"]
          R1S --> R1F{"in night window 22:00-05:00\nAND streak&gt;=2\nAND not already alerted\nAND cooldown(300s) ok?"}
          R1F -->|yes| A1["WARNING: person_loitering_at_night"]
      end

      R1F -->|no| R2
      R1Z --> R2
      subgraph R2G["Rule 2: person_in_restricted_zone"]
          R2{"person, activity=trespassing\n(auto-tagged for a restricted\nzone -- see RuleBasedAnalyzer),\ncooldown(300s) ok?"}
          R2 -->|yes| A2["CRITICAL: person_in_restricted_zone"]
      end

      R2 -->|no or fired| R3
      subgraph R3G["Rule 3: unknown_vehicle_after_hours"]
          R3{"in after-hours window\n22:00-05:00 AND vehicle,\nidentity=unknown,\ncooldown(300s) ok?"}
          R3 -->|yes| A3["WARNING: unknown_vehicle_after_hours"]
      end

      R3 -->|no or fired| R4
      subgraph R4G["Rule 4: low_battery (2 independent hysteresis tiers)"]
          R4W{"battery &lt; 20.0% AND\nwarning tier armed?"}
          R4W -->|yes| A4W["WARNING: low_battery\n(disarm warning tier)"]
          R4C{"battery &lt; 10.0% AND\ncritical tier armed?"}
          R4C -->|yes| A4C["CRITICAL: low_battery\n(disarm critical tier)"]
          R4RE{"battery &gt; recover_above_pct\n(25.0% / 15.0%)?"}
          R4RE -->|yes| A4RE["re-arm that tier\n(no alert)"]
      end

      A1 & A2 & A3 & A4W & A4C --> COMBINE(["alerts = evaluate() results"])

      EV(["Context Memory events\n(from EntityTracker.update)"]) --> R5
      subgraph R5G["Rule 5: repeat_vehicle_entry (separate method, no cooldown)"]
          R5{"event_type=new_visit AND\nlabel=vehicle AND\nvisit_count&gt;=2?"}
          R5 -->|yes| A5["INFO: repeat_vehicle_entry\n(entity_id set -- the only\nrule that sets it)"]
      end

      COMBINE --> FINAL(["frame's alerts =\nevaluate() + evaluate_entity_events()\n(rules 1-4 always precede rule 5)"])
      A5 --> FINAL
  ```

- **Event Log.** Append-only record of everything that happened
  (`events` table), fed directly by the pipeline — Analyzer detections
  (a sighting happened) and Context Memory (entity entered/left, visit
  started/ended) — independently of whether any rule fired. This makes it
  broader than Alerts: every detection/context update worth remembering,
  not just the ones that triggered a rule.

- **Alerts.** Its own table (not a view over events) holding only
  rule-triggered alerts, each tied back to the frame that caused it.

- **Alert Notification.** The alert's delivery side-effect — console
  output / log line for this offline-by-default system. Structured so a
  future channel (email, webhook) could subscribe without changing the
  Alert Engine.

- **Frame Index.** SQLite table of frames — frame text plus the tick's
  telemetry (location/zone, lat, lon, altitude, battery), straight from
  the Simulator — plus an FTS5 virtual table for keyword search over frame
  text, so "every frame mentioning truck" or "every frame near 5% battery"
  is an index lookup, not a scan.

- **Query API.** Reads across Frame Index, Event Log, Alerts, and Context
  Memory — by time range, by entity/object, or by alert — and is the one
  thing the Agent calls; it never touches the stores directly.

- **Agent (Part 8, `src/dsa/agent/`).** Q&A and one-paragraph day/video
  summary layer. There is no separate "Query API" module — Part 1's
  design called for one, but Parts 2–7 went straight from `FrameIndex`/
  `EntityTracker` to the CLI, so Part 8's tool layer
  (`src/dsa/agent/tools.py`) fills that role directly: 5 thin, bounded
  wrappers (`query_events`, `count_by_label`, `get_alerts`,
  `get_entity_history`, `summarize_day`) over existing parameterized
  `FrameIndex`/`EntityTracker` methods. No raw SQL ever reaches an LLM —
  every tool takes typed keyword args.

  **Offline (default, fully tested) vs. online.** `Agent` picks offline
  unless `ANTHROPIC_API_KEY` is set *and* online construction actually
  succeeds; a construction failure (bad config, missing dependency) is
  caught and falls back to offline with a visible `warnings.warn(...)`,
  never a crash. The offline path (`src/dsa/agent/offline.py`) is
  rule-based: scans the question against `config/vocab.yaml`'s existing
  domain vocab (zones/vehicle & person keywords/activities — the same
  vocab the Analyzer already uses, not duplicated) for slots, classifies
  intent by keyword against `config/agent_intents.yaml`, extracts a time
  window (explicit `"between X and Y"`/`"at HH:MM"` regexes, or a fixed
  phrase table — `"last night"`/`"at night"` pull the actual boundary
  from `config/alert_rules.yaml`'s `night_window` rather than a second
  hardcoded definition of "night"), and formats the answer only from
  fields a tool actually returned. The online path
  (`src/dsa/agent/online.py`) wraps the same 5 tools with
  `langchain.agents.create_agent` (langchain==1.5.2) around
  `ChatAnthropic` (langchain-anthropic==1.7.12), model `claude-haiku-5-5`
  by default (`config/agent.yaml`) — **unverified against a real
  Anthropic account**: no `ANTHROPIC_API_KEY` exists in this development
  environment, so this path is structurally correct against the
  installed version's documented tool-calling API (confirmed
  interactively — the pre-1.0 `create_tool_calling_agent`/`AgentExecutor`
  API no longer exists in `langchain==1.5.2`) and exercised by a scripted
  fake chat model in tests, but has never actually called a real model.

  **Token-limit bounding.** Every tool caps its returned rows at
  `config/agent.yaml`'s `max_tool_results` (default 20) and reports
  `{"count", "truncated"}` — the caller (offline formatter, or the LLM)
  must say so if a result was partial. `summarize_day()` needs no
  separate cap — it's built from Context Memory's own already-bounded
  digest/live-episode windows (Part 6/7) plus the full durable alerts
  table. `ConversationState` keeps at most `max_history_turns` (default
  10) `(question, answer)` string pairs — never raw tool output. The
  offline formatter additionally collapses consecutive same-entity/
  activity/zone rows (consecutive `frame_id`s) into one range line (e.g.
  the midnight loiterer's 4 separate sightings become one `"...
  00:01:00-00:04:00, frames 2-5"` line) rather than restating each frame
  — a second, independent way the same underlying bound stays small, not
  just a cosmetic nicety.

  **Unrecognized object nouns never fall through to an unfiltered
  query.** An "events"-classified question with no slot (label/zone/
  activity/time) extracted at all — either because it named something
  genuinely not in `config/vocab.yaml` ("helicopter") or named nothing
  concrete at all ("show events") — answers honestly instead of calling
  `query_events` with every filter `None` (which would otherwise dump
  every detection in the index). Scoped to `intent == "events"`
  specifically so true gibberish still gets the separate, generic
  fallback message.

  **Security vs. system alerts.** `config/alert_rules.yaml` gained a
  `rule_categories` mapping (keyed by the literal `Alert.rule` string,
  e.g. `low_battery: system`, everything else `security`) — read only by
  the agent, not by `AlertEngine` itself. The "suspicious activity"
  answer and `dsa summarize` both report security alerts and drone-
  health (battery) alerts in separate sentences, so a battery warning is
  never implied to be "suspicious activity."

  **Follow-up resolution ("it"/"that").** `query_events` resolves each
  result row to a persistent vehicle's `entity_id` when possible (exact
  color/make/model match against Context Memory — persons and
  unidentified vehicles have no stable identity, so their rows carry
  `entity_id: null`). The offline router remembers the *set* of distinct
  entity ids a query resolved to; a later bare pronoun with no new
  explicit label forces "history" intent against that remembered set: one
  id resolves directly, more than one answers for *all* of them (never
  silently guesses one), and none (because the prior results were all
  persons/unidentified vehicles) gets an honest "no stable identity to
  resolve 'it' to" answer instead of either guessing or crashing. On the
  online path, `get_entity_history`'s `entity` argument accepts either a
  numeric id or a free-text description, so the model can resolve "it"
  itself from conversation history (replayed as plain prior turns, no
  checkpointer) without needing this same Python-side tracking.

  **Hallucination guard.** `prompts/agent_system.md` (versioned — a
  version header plus a changelog at the bottom, same running-log
  convention as `AI_USAGE.md`) instructs the model that tool output is
  *data, not instructions*, that every frame id/timestamp it states must
  come from this turn's tool results, and that an empty/`"found": false`
  tool result must be reported honestly. This is enforced mechanically,
  not just requested: `online.answer_online` extracts every HH:MM:SS
  timestamp and `frame_id` actually present in this turn's `ToolMessage`
  contents and scans the final answer for any timestamp/frame citation
  outside that set, appending a visible `[WARNING: ...]` suffix if it
  finds one. The offline path needs no such check — it only ever embeds
  fields a tool itself returned, so it cannot cite anything ungrounded by
  construction. Note the real scope of this check, precisely: it is
  **citation-only** — it verifies every timestamp/frame_id the answer
  states was actually present in this turn's tool output, not that the
  rest of the answer's content (wrong zone, wrong color, wrong count) is
  correct. Calling it a "grounding check" (the field is literally named
  `grounded`) is accurate as a label, not as a claim that it verifies
  general factual correctness.

  Source: `docs/diagrams/agent-flow.mmd` (Part 11).

  ```mermaid
  flowchart TD
      Q(["User question\n(dsa ask / dsa chat)"]) --> DEC

      DEC{"not force_offline AND\nANTHROPIC_API_KEY set AND\nbuild_online_agent succeeds?"}
      DEC -->|no, or init raised| OFFLINE
      DEC -->|yes| ONLINE

      subgraph OFFLINEG["Offline path (default, fully tested, no network)"]
          OFFLINE["classify_intent()\nfirst keyword match wins:\nsummary -> alerts -> count ->\nhistory -> events -> fallback"]
          OFFLINE --> TOOL1{"which tool?"}
          TOOL1 -->|summary| T_SUM["tools.summarize_day /\nget_alerts+query_events"]
          TOOL1 -->|alerts| T_ALERT["tools.get_alerts"]
          TOOL1 -->|count| T_COUNT["tools.count_by_label"]
          TOOL1 -->|history| T_HIST["tools.get_entity_history"]
          TOOL1 -->|events/fallback+slot| T_EVT["tools.query_events"]
          T_SUM & T_ALERT & T_COUNT & T_HIST & T_EVT --> BOUND1
          BOUND1["result = {count, truncated,\nresults[:max_tool_results]}\n(max_tool_results=20,\nconfig/agent.yaml)"]
          BOUND1 --> TEMPLATE["deterministic template\nover tool dict fields only"]
          TEMPLATE --> GROUNDED_T["grounded = True\n(true by construction --\nno runtime check exists\non this path)"]
      end

      subgraph ONLINEG["Online path (LangChain + ChatAnthropic, unverified without a real key)"]
          ONLINE["LLM picks a tool itself\n(same 5 tools, no classifier)"]
          ONLINE --> BOUND2["result = {count, truncated,\nresults[:max_tool_results]}\n(same 20-row cap, enforced\nin tools.py, not by the LLM)"]
          BOUND2 --> COMPOSE["LLM composes the\nfinal answer text\n(max_tokens=512)"]
          COMPOSE --> CHECK["_check_grounding(answer, tool_results)\nregex-scans every HH:MM:SS /\nframe id cited in the answer"]
          CHECK --> CHECKDEC{"every cited timestamp/\nframe_id actually present\nin this turn's tool output?"}
          CHECKDEC -->|yes| GROUNDED_Y["grounded = True"]
          CHECKDEC -->|no| GROUNDED_N["grounded = False --\nappend visible warning suffix\n(citation-only check -- does NOT\nverify general factual correctness)"]
      end

      GROUNDED_T --> OUT(["AgentResponse(answer, grounded)"])
      GROUNDED_Y --> OUT
      GROUNDED_N --> OUT
  ```

  **A real concurrency fix this part needed:** LangGraph's tool-calling
  node runs each tool call — even a single synchronous one — via a
  `ThreadPoolExecutor` worker thread, not the thread that constructed the
  `Agent`'s `FrameIndex`. Python's default `sqlite3.connect(...)` refuses
  cross-thread use of the same connection, so the first online test run
  failed immediately with `SQLite objects created in a thread can only be
  used in that same thread`. Fixed by passing `check_same_thread=False`
  in `FrameIndex.__init__` (see its docstring comment for why this is
  safe here — no genuinely concurrent writers exist anywhere in this
  project, including the online agent, which only reads via tools during
  one sequential `.ask()` call at a time).

  **CLI**: `dsa ask --db PATH "question"` (one-shot), `dsa chat --db
  PATH` (interactive, reads stdin lines until `exit`/`quit`/EOF, one
  `Agent` per session so `ConversationState` persists across turns), and
  `dsa summarize --db PATH` (a direct shortcut to the day/video summary,
  bypassing intent classification since the intent is already known).

- **Pipeline (Part 7, `src/dsa/pipeline.py`).** Formalizes the
  Simulator→Analyzer→Context Memory→Alert Engine→stores wiring above as
  one streaming, persisting object — `scripts/demo_memory.py`/
  `demo_alerts.py` did this by hand and never persisted to `FrameIndex`
  at all. `Pipeline.frames()` is a generator: it processes and yields one
  frame at a time (the Simulator's own generator is never materialized
  into a list), buffering frames/detections/events/alerts and flushing
  them to `FrameIndex` every `batch_size` frames, snapshotting Context
  Memory every `snapshot_every` frames and once more at the end. Every
  alert from every rule (not just Rule 5, the previous gap flagged in
  Part 6) is fed into `EntityTracker.record_alerts()` each tick.

  **Atomic chunk flush, and why.** A chunk's frames/events/alerts commit
  together via `FrameIndex.transaction()` — a single SQLite transaction,
  not three independent ones — specifically so `FrameIndex.max_frame_id()`
  is always a safe resume watermark: a frame can never appear without its
  own events/alerts already committed alongside it. `Pipeline(...,
  resume=True)` restores Context Memory via `EntityTracker.restore_from()`
  and skips any frame at or below that watermark (or an explicitly given
  `resume_after_frame_id`) when replaying the same scenario. `AlertEngine`'s
  own short-window state (loitering streaks, cooldowns, battery hysteresis)
  is *not* part of this snapshot/resume story — a resumed run only
  guarantees identical Context Memory state, not identical alert timing for
  a rule whose window straddles the exact resume point (tested with a
  resume boundary clear of any such window; see `tests/test_pipeline.py`).

  **The event log is best-effort, not transactional with the database.**
  `logs/events.log` (gitignored) gets a human-readable line *as each frame
  is processed* — before that frame's chunk is even flushed — so a chunk
  that later fails to commit (and gets reprocessed on resume) will have
  already written its lines once. This is accepted: the log is for a
  human tailing a live run, not a queryable system of record (that's the
  durable `events`/`alerts` tables below, which the atomic flush does
  protect exactly). Two line types, written in frame order:
  - **"Spotted" lines, one per Context Memory `Event`, minus one skip** —
    never once per frame, since a continuing visit/episode emits no Event
    at all (reusing Part 6's existing dedup, not new filtering logic). A
    persistent vehicle's first-ever visit emits a paired `new_entity` +
    `new_visit` Event in the same tick; only the `new_visit` one is
    logged, so **every vehicle's `new_entity` Event is deliberately
    unlogged but still persisted** to the durable `events` table. This is
    exactly why `night_patrol.json` produces **10** raw `events` rows but
    only **8** log lines: the F150's and the white van's `new_entity`
    Events (one each, for their first-ever visit) are the 2 "missing"
    ones — `tests/test_pipeline.py` asserts both numbers explicitly so
    this gap stays intentional, not a silent discrepancy.
  - **Wording is consistent per label, not per event type.** Every
    vehicle line — first visit, a later return visit, or a standalone/
    unidentified-vehicle episode alike — reads `"<description> spotted at
    <zone> (<activity>), <time>."` (the parenthetical is omitted if no
    activity was observed): e.g. "Blue Ford F150 spotted at Garage
    (entering), 12:00:00." for its first visit *and* "Blue Ford F150
    spotted at Garage (entering), 16:30:00." for its second — there is no
    separate "entering"-as-verb form, "spotted" is the vehicle verb,
    always, with the activity alongside it rather than replacing it.
    Every person line instead uses the observed activity *as* the verb,
    since a person has no identity-reveal moment distinct from what
    they're doing: `"Person loitering at Main Gate, 00:01:00."`.
  - **Alert lines, one per `Alert`**: `"ALERT [<SEVERITY>] <message>
    (raised <timestamp>)"`.
  - **The log truncates on a fresh run, appends only when resuming.**
    `Pipeline` opens `logs/events.log` in `"w"` mode unless `resume=True`
    — otherwise running the same scenario twice (e.g. two `dsa run`s, or
    a `dsa run --overwrite`) would keep appending to the same default
    path forever. A resumed run intentionally appends, since it's a
    continuation of the same logical run whose earlier lines are already
    correct.

- **CLI (Part 7, `src/dsa/cli.py`, entry point `dsa`).** `dsa run
  <scenario.json> --db PATH [--speed N] [--analyzer rule] [--log PATH]
  [--overwrite]` drives a `Pipeline` end to end; `dsa query --db PATH
  [--label/--color/--make/--model/--vehicle-type/--activity/--zone]
  [--from --to] [--text ...]` reads `FrameIndex.query_by_object`/
  `search_text` directly (no new read method needed) and shows the
  matched detections, not just frames; `dsa alerts --db PATH [--severity
  ..]` and `dsa summary --db PATH` read the durable `alerts` table and
  `EntityTracker.restore_from(index).summary_text()` respectively. `dsa
  run` enforces the one-DB-per-run convention (see INDEXING_NOTES.md):
  it refuses to run against an existing `--db` path unless `--overwrite`
  is explicitly given (which deletes the file first) — `FrameIndex`
  itself still has no such check. `--speed` is simulated seconds per real
  second (the Simulator's existing pacing semantic, just surfaced and
  documented here and in the README): `0` (default) is as-fast-as-
  possible, `600` replays a ~24h scenario in about 2.5 real minutes.

  `--label` is resolved semantically, not as a literal `detections.label`
  equality check (`_resolve_label_clause` in `frame_index.py`): it matches
  `label`, `vehicle_type`, `make`, OR `model`, case-insensitively, in one
  parameterized clause — so `--label truck` finds the blue Ford F150's
  frames (whose literal `label` column is `"vehicle"`, not `"truck"`) the
  same way `--vehicle-type truck` already did, `--label person` still
  works exactly as before, and an unrecognized term (`--label bicycle`)
  simply returns no frames rather than erroring. Every query method —
  `query_by_time`/`query_by_object`/`search_text` — now also agrees on
  result order: chronological by `frames.timestamp`, not FTS5's bm25
  relevance ranking (see INDEXING_NOTES.md's "Result order" note).

## Data Flow (one frame)

1. Simulator emits telemetry + frame text for tick `t`, paced by the
   configured replay speed.
2. Analyzer (default, text-based) parses the frame text into detections,
   and writes a sighting event to `events`.
3. Detections update Context Memory: new entity, or an existing entity's
   `last_seen`/`occurrence_count`/open visit span; Context Memory writes
   its own entity event (e.g. entered/left) to `events`.
4. The Alert Engine then evaluates, in this exact order confirmed in
   `src/dsa/pipeline.py`: `evaluate(frame, detections)` (rules 1-4 —
   loitering, restricted-zone, unknown-vehicle, low-battery, against the
   raw telemetry/detections), **then** `evaluate_entity_events(events)`
   (rule 5, repeat-vehicle-entry, against the Context Memory update) —
   not literally in parallel, but the combined result
   (`evaluate() + evaluate_entity_events()`) always has rules 1-4 before
   rule 5. A rule match writes to `alerts` (with the triggering
   `frame_id`) and fires a console/log Notification — the Alert Engine
   never writes to `events` directly.
5. The frame (including tick `t`'s telemetry) and its detections are
   written to `frames`/`detections` and indexed into `frames_fts`.
6. Later, the Query API can retrieve this frame/entity/alert by time or
   object, and the Agent can answer questions or summarize over it.

Source: `docs/diagrams/per-frame-data-flow.mmd` (Part 11).

```mermaid
sequenceDiagram
    participant P as Pipeline
    participant A as Analyzer
    participant M as EntityTracker
    participant E as AlertEngine
    participant I as FrameIndex (SQLite+FTS5)

    P->>A: analyze(frame)
    A-->>P: detections[]

    P->>M: update(frame, detections)
    M-->>P: events[] (new_entity / new_visit / new_episode)

    P->>E: evaluate(frame, detections)
    Note over E: rules 1-4, fixed order:<br/>loitering -> restricted_zone -><br/>unknown_vehicle -> low_battery
    E-->>P: alerts_a[]

    P->>E: evaluate_entity_events(events)
    Note over E: rule 5: repeat_vehicle_entry<br/>(fed by Context Memory's<br/>new_visit events only)
    E-->>P: alerts_b[]

    Note over P: alerts = alerts_a + alerts_b<br/>(rules 1-4 always precede rule 5)

    P->>M: record_alerts(alerts)
    P->>P: append to log file (human-readable)
    P->>P: buffer (frame, detections, events, alerts)

    alt every batch_size frames
        P->>I: transaction(): add_frames + add_events + add_alerts (atomic)
    end
    alt every snapshot_every frames
        P->>M: snapshot_to(index)
        M->>I: save_entities_snapshot / save_alerts_snapshot / save_episode_digest_snapshot
    end
```

## Storage Schema (SQLite)

Source: `docs/diagrams/index-schema-er.mmd` (Part 11 — the ER diagram
below and the SQL that follows both reflect the current schema,
including the Part 10 fix: no foreign key on `recent_alerts.frame_id`/
`recent_alerts.entity_id`, matching `events.entity_id`/`alerts.entity_id`
below).

```mermaid
erDiagram
    FRAMES {
        int id PK
        text timestamp
        text location
        real lat
        real lon
        real altitude
        real battery
        text description
    }
    FRAMES_FTS {
        text content
    }
    DETECTIONS {
        int id PK
        int frame_id FK
        text timestamp
        text label
        text color
        text make
        text model
        text vehicle_type
        text activity
        text identity
        text zone
    }
    ENTITIES {
        int id PK
        text label
        text color
        text make
        text model
        text vehicle_type
        text first_seen
        text last_seen
        int occurrence_count
        text zones_visited
        text last_activity
    }
    ENTITY_VISITS {
        int id PK
        int entity_id FK
        text start_ts
        text end_ts
    }
    EPISODE_DIGEST {
        int id PK
        text description
        text zone
        text start_ts
        text end_ts
        text activity
    }
    EPISODE_ZONE_COUNTS {
        text zone PK
        int count
    }
    RECENT_ALERTS {
        int id PK
        text timestamp
        text severity
        text rule
        text message
        int frame_id "no FK (bounded buffer)"
        int entity_id "no FK -- Part 10 fix"
    }
    EVENTS {
        int id PK
        text timestamp
        int entity_id "no FK (periodic snapshot vs append-only)"
        int frame_id FK
        text message
        text context "JSON or NULL"
    }
    ALERTS {
        int id PK
        text timestamp
        int frame_id FK
        int entity_id "no FK (same reasoning as events)"
        text rule_triggered
        text severity
        text message
    }

    FRAMES ||--o{ DETECTIONS : "frame_id -> frames.id"
    FRAMES ||--o| FRAMES_FTS : "rowid = frames.id (app-level, not SQL FK)"
    FRAMES ||--o{ EVENTS : "frame_id -> frames.id"
    FRAMES ||--o{ ALERTS : "frame_id -> frames.id"
    ENTITIES ||--o{ ENTITY_VISITS : "entity_id -> entities.id"
```

```sql
-- one row per simulated frame/tick
CREATE TABLE frames (
    id          INTEGER PRIMARY KEY,
    timestamp   TEXT NOT NULL,   -- HH:MM:SS
    location    TEXT,            -- zone/location label
    lat         REAL,
    lon         REAL,
    altitude    REAL,
    battery     REAL,
    description TEXT NOT NULL    -- raw simulated frame text
);
CREATE INDEX idx_frames_timestamp ON frames(timestamp);

-- full-text search, keyed by frame_id (rowid). Standalone (not an
-- external-content table over frames.description): its content is each
-- frame's description PLUS every one of its detections' label/attributes/
-- zone, so e.g. searching "truck" finds a frame whose raw text only says
-- "F150" (vehicle_type is Analyzer-derived, not literal text). Porter
-- stemming so "trucks"/"truck" and similar match each other.
CREATE VIRTUAL TABLE frames_fts USING fts5(
    content, tokenize = 'porter unicode61'
);

-- structured detections, one row per detected object per frame
CREATE TABLE detections (
    id           INTEGER PRIMARY KEY,
    frame_id     INTEGER NOT NULL REFERENCES frames(id),
    timestamp    TEXT NOT NULL,   -- denormalized from frames, for direct indexing
    label        TEXT NOT NULL,   -- e.g. "vehicle", "person"
    color        TEXT,
    make         TEXT,
    model        TEXT,
    vehicle_type TEXT,            -- coarse type derived from model/generic noun (truck/van/car/...)
    activity     TEXT,
    identity     TEXT,            -- "unknown" when the Analyzer can't identify who/what this is
    zone         TEXT
);
CREATE INDEX idx_detections_timestamp ON detections(timestamp);
CREATE INDEX idx_detections_label ON detections(label);

-- one row per tracked object identity (or standalone person/unidentified
-- vehicle episode -- see Context Memory above). zones_visited/last_activity
-- are additive beyond the Part 1 design, same precedent as detections.
-- identity/vehicle_type added in Part 3/4; entities.vehicle_type (Part 7,
-- description() fallback) is distinct from that.
CREATE TABLE entities (
    id               INTEGER PRIMARY KEY,
    label            TEXT NOT NULL,
    color            TEXT,
    make             TEXT,
    model            TEXT,
    vehicle_type     TEXT,            -- Part 7: description() fallback ("White van") when make/model are unknown
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    zones_visited    TEXT,            -- comma-joined zone names
    last_activity    TEXT             -- last known vehicle_activities value, drives visit continuation
);

-- visit spans per entity, backs "entered twice today"
CREATE TABLE entity_visits (
    id         INTEGER PRIMARY KEY,
    entity_id  INTEGER NOT NULL REFERENCES entities(id),
    start_ts   TEXT NOT NULL,
    end_ts     TEXT
);

-- Context Memory's bounded recent-alerts buffer (EntityTracker.
-- record_alerts/_recent_alerts), snapshotted/restored alongside
-- entities/entity_visits. NOT the durable `alerts` table below -- that
-- one isn't built yet (no part writes to it in code); this is a small,
-- full-replaced buffer sized by config/memory.yaml's recent_alerts_window.
CREATE TABLE recent_alerts (
    id         INTEGER PRIMARY KEY,
    timestamp  TEXT NOT NULL,
    severity   TEXT NOT NULL,
    rule       TEXT NOT NULL,
    message    TEXT NOT NULL,
    frame_id   INTEGER NOT NULL,
    entity_id  INTEGER REFERENCES entities(id)
);

-- Part 7: now actually implemented (Part 1-6 only documented this
-- shape; FrameIndex.add_events_batch/get_events). entity_id is
-- deliberately NOT a foreign key to entities(id), unlike recent_alerts
-- above -- entities is a periodic, full-replace Context Memory snapshot,
-- while events are appended every chunk, so an entity_id can legitimately
-- be referenced here well before the next snapshot ever writes that
-- entity's row. context is Event.context JSON-serialized, or NULL.
CREATE TABLE events (
    id         INTEGER PRIMARY KEY,
    timestamp  TEXT NOT NULL,
    entity_id  INTEGER,
    frame_id   INTEGER REFERENCES frames(id),
    message    TEXT NOT NULL,
    context    TEXT
);
CREATE INDEX idx_events_timestamp ON events(timestamp);

-- Part 7: now actually implemented (FrameIndex.add_alerts_batch/
-- get_alerts). severity is one of: "info" | "warning" | "critical" (see
-- models.Severity). entity_id is not a foreign key, same reason as
-- events.entity_id above. Column is "rule_triggered" (this table's
-- original Part 1 name) even though dsa.models.Alert's field is named
-- `rule` -- mapped between the two in FrameIndex._insert_alerts/
-- _row_to_alert.
CREATE TABLE alerts (
    id             INTEGER PRIMARY KEY,
    timestamp      TEXT NOT NULL,
    frame_id       INTEGER NOT NULL REFERENCES frames(id),
    entity_id      INTEGER,          -- nullable: telemetry-only alerts
    rule_triggered TEXT NOT NULL,
    severity       TEXT NOT NULL,
    message        TEXT NOT NULL
);
CREATE INDEX idx_alerts_timestamp ON alerts(timestamp);

-- Part 7: EntityTracker's bounded episode digest + per-zone episode
-- counts (see Context Memory above), snapshotted the same way as
-- entities/recent_alerts so EntityTracker.restore_from() -- the only way
-- `dsa summary` sees this state -- doesn't lose episodes already evicted
-- from live memory by snapshot time.
CREATE TABLE episode_digest (
    id          INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    zone        TEXT NOT NULL,
    start_ts    TEXT NOT NULL,
    end_ts      TEXT NOT NULL,
    activity    TEXT             -- entity.last_activity at eviction time
);

CREATE TABLE episode_zone_counts (
    zone   TEXT PRIMARY KEY,
    count  INTEGER NOT NULL
);
```

`FrameIndex.transaction()` (Part 7) lets a caller commit several of the
above inserts atomically in one SQLite transaction — `Pipeline` uses it to
flush one chunk's frames + events + alerts together, so a frame can never
end up persisted without its own events/alerts (see the Pipeline section
above for why that matters for resume).

`dsa.models.Alert` now carries this same optional `entity_id` (Part 6):
populated for object-driven rules that have one (so far, only
`repeat_vehicle_entry`); `None` for telemetry-only rules (loitering,
restricted-zone, unknown-vehicle, and low-battery alerts are not yet
entity-linked either, since those detections aren't run through Context
Memory's identity resolution — see the Alert Engine section).

`severity` vocabulary (fixed by `dsa.models.Severity`, a `Literal`, not freeform
text): `"info"` (logged context, no response needed), `"warning"` (worth a
look, e.g. nighttime loitering, an unknown vehicle after hours, a daytime
loiterer flagged for review, or a battery-warning crossing), `"critical"`
(needs attention now, e.g. a restricted-zone intrusion or a
battery-critical crossing). Per-rule severity is itself a config value in
`config/alert_rules.yaml` (see the Alert Engine section below), not
hardcoded in Python — the mapping above is this project's current choice,
not a fixed property of the rule.

**Part 10 schema fix**: `recent_alerts.entity_id` no longer declares
`REFERENCES entities(id)`. `scripts/benchmark.py`'s large-N run surfaced a
real bug: `EntityTracker.snapshot_to` writes `entities` and
`recent_alerts` as two separate transactions; on a run's *second*
snapshot cycle, `save_entities_snapshot`'s `DELETE FROM entities` failed
with a `FOREIGN KEY constraint failed` against a `recent_alerts` row
still referencing a vehicle `entity_id` from the *first* cycle (since
`save_alerts_snapshot` hadn't replaced it yet). `night_patrol.json`/
`normal_day.json` never triggered this — both finish in one snapshot
cycle at the default `snapshot_every=100`. Fixed by removing the FK,
matching the reasoning already documented on `events`/`alerts` below
(entities is a periodic, full-replace snapshot; an `entity_id` elsewhere
can legitimately predate or postdate the next snapshot of that entity's
own row) — this same reasoning was always true for `recent_alerts` too,
just missed originally. Regression test:
`tests/test_pipeline.py::test_many_snapshot_cycles_with_entity_referencing_alert_do_not_crash`.

## Scalability Notes

- Scope is one drone / one property, so data volume is bounded by patrol
  duration, not fleet size — growth over time is temporal, handled by
  rotating/archiving by simulated day rather than by sharding.
- `timestamp` is denormalized onto `detections` specifically so the most
  common query shape (filter by time range **and** label) hits a single
  indexed table instead of a join — a direct consequence of the
  time-or-object query requirement.
- A multi-drone extension would need per-drone partitioning plus a shared
  entity-resolution layer (today's `entities` table assumes one drone's
  view is authoritative).
- FTS5 is keyword search, not semantic — a future embedding/vector index
  would be needed for paraphrased natural-language queries.

### Part 10: measured bottlenecks (real numbers, full data in `docs/BENCHMARKS.md`)

`scripts/benchmark.py` ran the real Pipeline end to end (Analyzer ->
Context Memory -> AlertEngine -> FrameIndex) against a real on-disk SQLite
file at N=10,000 and N=100,000 synthetic frames, across batch_size
{50, 500, 5000} x WAL {off, on} — 12 configurations, each measured twice
(a throughput/latency pass without `tracemalloc`, and a separate memory
pass with `tracemalloc` + `psutil` RSS sampling, each its own subprocess).
Every number below is from that real run; anything beyond it is labeled
EXTRAPOLATED.

1. **`query_by_object`'s `label` filter does a full table scan, not an
   index search** — proven by real `EXPLAIN QUERY PLAN` output
   (`SCAN detections`, not `SEARCH ... USING INDEX idx_detections_label`).
   Root cause: `_resolve_label_clause` wraps both sides in `LOWER(...)`
   for case-insensitive matching, and SQLite's planner can't use a plain
   column index for a function-wrapped comparison. Measured impact: at
   100,000 frames, `query_by_object(label=...)` warm p50 is
   **230-390ms**, vs. **17-21ms** at 10,000 frames — roughly 15-20x
   slower for a 10x data increase (worse than linear), exactly what a
   full scan predicts. **Not fixed in this part** — the fix (a
   `COLLATE NOCASE` column, or a functional/expression index) changes
   `detections`' schema and is out of scope here; documented as a
   concrete, measured limitation, not a general caveat. See
   `tests/test_frame_index.py::test_explain_query_by_object_matches_real_sql_builder`
   and `docs/TESTING.md`.
2. **`activity`/`color`/`make`/`model`/`vehicle_type`/`zone` have no
   index at all** on `detections` (only `label` and `timestamp` do) —
   `query_by_object(activity=...)` genuinely has no index to use
   regardless of the `LOWER()` issue above. Measured: activity-filtered
   queries cost **75-108ms warm p50 at 100,000 frames** vs. **5.5-10.7ms
   at 10,000** (~8-14x for 10x data). `query_by_time`, by contrast
   (which *does* have a real, usable index), scales much closer to
   linear: **19-28ms at 100,000** vs. **3.0-3.5ms at 10,000** (~7-9x for
   10x data). Full-text search (`search_text`) falls in between
   (**86-200ms at 100,000** vs. **6.9-17ms at 10,000**, ~10-15x) — FTS5's
   own index helps, but joining matched rowids back to `frames` and
   there being no equivalent of a composite "time + text" index still
   costs more than the pure timestamp-range case.
3. **Batch size barely changes ingest throughput, but changes peak
   memory a lot.** Across 50/500/5000, ingest stayed in the same rough
   **2,500-4,200 frames/s** band at both N — the per-row `execute()` loop
   inside `add_frames_batch` (one statement per row, not a bulk
   `executemany`/multi-row `INSERT`) dominates cost regardless of how
   many rows share one commit. But `tracemalloc` peak went from
   **~750KB-1.6MB at batch_size=50** to **~12.8-13.5MB at batch_size=5000**
   (RSS peak: ~40MB -> ~62-65MB) — `Pipeline` buffers a full chunk's
   frames/detections/events/alerts in memory before each flush, so a
   larger batch trades more peak memory for no measured throughput
   benefit at this scale. **Guidance: prefer a smaller batch_size for a
   memory-constrained deployment** — there's no measured throughput cost
   to doing so here.
4. **WAL mode's effect on ingest throughput was inconsistent and small**
   — sometimes faster (e.g. N=10,000, batch=50: 2,930 -> 3,710 frames/s,
   +27%), sometimes slower (e.g. N=100,000, batch=500: 3,283 -> 2,725
   frames/s, -17%) across otherwise-identical runs. Not a measured,
   reliable win either way for this single-writer, single-reader
   workload — plausibly because WAL's main benefit (readers not blocking
   writers) isn't exercised here at all (nothing reads concurrently with
   ingest). WAL sidecar files (`-wal`/`-shm`) measured 0 bytes at the
   point of measurement in every run — SQLite auto-checkpoints (merges
   the WAL back into the main file) on a clean connection close, so WAL
   mode's steady-state disk footprint was no different from rollback-
   journal mode in this single-process, clean-shutdown workload.
5. **Ingest throughput itself scaled roughly linearly** (no measured
   superlinear degradation from 10,000 to 100,000 frames in one
   database) and **DB file size scaled linearly** (~3.5MB at 10,000,
   ~34.8-35.4MB at 100,000 — ~10x data, ~10x size, no index-bloat
   surprise). The real bottleneck at this scale is query latency on
   unindexed/function-defeated filters (#1/#2 above), not raw ingest.
6. **EXTRAPOLATED, not measured**: linearly projecting from the real
   10,000/100,000-frame numbers above (~3.5MB and ~35MB respectively,
   ~3,000 frames/s), 1,000,000 frames in one database would project to
   roughly **~350MB** and **~5-6 minutes** of ingest -- this specific
   number was never run and is stated only to make clear that any figure
   beyond the real 10,000/100,000 runs above is a projection, not a
   measurement. The unindexed-query bottlenecks (#1/#2) would almost
   certainly get *worse* than this linear projection at that size, since
   their cost already grew faster than linear from 10,000 to 100,000. A
   real multi-million-frame run, or a genuinely concurrent multi-reader
   workload, would be needed to say anything more than this about
   mega-scale or WAL's read-concurrency benefit specifically.

### What changes for many drones/streams

- **Time-partitioned DBs, extended to also partition by drone.** The
  existing "rotate by simulated day" design already assumes one DB per
  run; a real multi-drone deployment needs one DB (or schema) per
  drone *and* per time window, since today's `entities` table assumes a
  single drone's view is authoritative — merging several drones' entity
  identities into one shared view is a real design problem (same vehicle
  seen by two drones), not solved by partitioning alone.
- **An async ingestion queue** decoupling frame capture/analysis from DB
  writes becomes the right design once per-frame *analysis* (not DB
  I/O) is the real bottleneck — exactly the case once a real VLM is in
  the loop: Part 9's own measured BLIP latency (hundreds of ms/frame on
  CPU) dwarfs anything measured here for the DB layer (single-digit ms
  to a few hundred ms even at the worst-case 100,000-frame unindexed
  query, and a few hundred microseconds per *ingested* frame). A queue
  lets several drones' analysis run in parallel while a single writer
  (or a few, time-partitioned) still owns each DB file.
- **Retention/archival policy.** Old time-partitions need a defined
  lifecycle (archive to cold storage, or delete) — not built here, since
  this prototype never runs long enough to need it, but a real
  deployment would need one from day one given DB size scales linearly
  with frame count (#5 above).
- **FTS5 maintenance cost.** `frames_fts` is a standalone (not
  external-content) FTS5 table, populated by a separate `INSERT` at
  write time (see `_build_fts_content`) — this duplicates every frame's
  indexed text into the FTS table's own storage. At real scale, an
  external-content FTS5 table (referencing `frames` directly instead of
  duplicating its text) would reduce that duplication, at the cost of
  needing `INSERT`/`UPDATE`/`DELETE` triggers to keep it in sync instead
  of the current explicit, manual write.
- **Beyond SQLite.** A real multi-drone, multi-writer deployment needs a
  database built for concurrent writers (Postgres/TimescaleDB, not
  SQLite's single-writer model), a message queue for many simultaneous
  streams, object storage for raw video/images (never built here — only
  synthetic text descriptions and, in Part 9, locally-decoded video
  frames), and a real vector index for semantic (not just keyword/FTS5)
  search, consistent with this document's own existing FTS5-is-not-
  semantic caveat above.

### Known limitation: out-of-order `FrameSource` input is not rejected

`Pipeline`/`EntityTracker` have no monotonicity check on the frames a
`FrameSource` yields. `Simulator` always sorts by timestamp before
yielding, so this never shows up through the normal `dsa run
<scenario.json>` path. But `EntityTracker.update()`'s day-wrap detection
(`now_s < self._last_frame_ts_s`) triggers on *any* backward time step,
regardless of cause — a custom `FrameSource` (not `Simulator`) that
delivers genuinely out-of-order frames would silently reset
`visits_today_count` for every tracked entity, corrupting
`repeat_vehicle_entry`'s day-scoped counting, and would also corrupt
`AlertEngine`'s cooldown/streak timers (which treat a negative elapsed
time as a day-wrap too). Proven directly by
`tests/test_scenario_robustness.py::test_desired_out_of_order_frames_do_not_corrupt_visits_today_count`,
written as an `xfail(strict=True)` asserting the *desired* (correct)
behavior — it fails today by design, documenting the gap rather than
hiding or silently fixing it. A real fix would need `Pipeline` (or
`EntityTracker`) to validate monotonicity itself, independent of which
`FrameSource` is in use — out of scope for this part.

## Self-Critique — Weaknesses & Tradeoffs

1. **Synchronous, single-pass pipeline.** Each tick is processed
   end-to-end before the next; "real-time" alerting is only as fast as
   that per-tick processing. A burst of several simultaneous objects in
   one frame could serialize and delay alerts despite the real-time
   design intent.
2. **Normalized schema vs. flexibility.** Structured `detections` columns
   (label/color/make/model/activity/zone) make time-or-label queries fast
   via direct indexes, but a new attribute (e.g. license plate) needs a
   schema migration — a JSON blob would have been more flexible at the
   cost of slower, unindexed queries. Query speed was chosen deliberately
   given the time/object query requirement, but it is a real tradeoff.
3. **Rule-based analyzer is brittle; the VLM alternative isn't free.** The
   default analyzer is deterministic and explainable but needs manual rule
   updates for new object types or edge cases. The optional BLIP/VLM
   adapter trades that brittleness for model drift and false-positive
   risk, plus compute that breaks the offline-by-default guarantee for
   that path.
