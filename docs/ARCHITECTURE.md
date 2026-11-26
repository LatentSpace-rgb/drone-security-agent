# Architecture — Drone Security Analyst Agent

## Pipeline

```mermaid
flowchart LR
    SIM["Simulator<br/>telemetry + frame text<br/>replay-speed control"]
    AN["Analyzer (default)<br/>rule/text-based"]
    VLM["Analyzer (optional)<br/>VLM / BLIP, later part"]
    CM["Context Memory<br/>entity tracking<br/>in-RAM + snapshot"]
    AE["Alert Engine"]
    EL[("Event Log")]
    AL[("Alerts")]
    NOTIFY["Alert Notification<br/>console / log"]
    FI[("Frame Index<br/>SQLite + FTS5")]
    QA["Query API"]
    AGENT["Agent<br/>Q&A + summary"]

    SIM -- "frame text" --> AN
    SIM -. "frame (optional)" .-> VLM
    VLM -. "detections" .-> CM
    AN -- "detections" --> CM
    AN -- "detections" --> EL
    CM -- "entity events" --> EL
    SIM -- "telemetry" --> AE
    CM --> AE
    AE --> AL
    AE --> NOTIFY
    AN -- "frame + detections" --> FI
    SIM -- "telemetry" --> FI
    FI --> QA
    EL --> QA
    AL --> QA
    CM --> QA
    QA --> AGENT
```

The VLM branch (dashed) is an optional, later-part adapter behind the same
Analyzer interface as the default text/rule-based path — it is additive,
not required for the core pipeline or its tests.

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

- **Analyzer (optional, later part).** A BLIP-based VLM analyzer consuming
  real video frames, implementing the same Analyzer interface so it can be
  swapped in without changing anything downstream. Requires
  `requirements-vlm.txt` extras; not on the default/tested path.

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
    episode's *data* (zones, first/last seen) round-trips exactly too,
    but it is restored as closed: the schema has no "was this still open"
    flag, so a later sighting of the same (label, zone) after a restore
    always starts a new episode rather than resuming the old one. The
    bounded recent-alerts buffer (`recent_alerts` table, below) round-trips
    exactly, including each alert's `entity_id`.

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

- **Agent.** LangChain-based Q&A/summary layer over the Query API. Falls
  back to a deterministic, offline Q&A implementation when
  `ANTHROPIC_API_KEY` is unset, so the agent layer is usable with no
  credentials; live LLM calls are an enhancement, not a requirement.

## Data Flow (one frame)

1. Simulator emits telemetry + frame text for tick `t`, paced by the
   configured replay speed.
2. Analyzer (default, text-based) parses the frame text into detections,
   and writes a sighting event to `events`.
3. Detections update Context Memory: new entity, or an existing entity's
   `last_seen`/`occurrence_count`/open visit span; Context Memory writes
   its own entity event (e.g. entered/left) to `events`.
4. In parallel, the Alert Engine evaluates rules against (a) the Context
   Memory update and (b) the raw telemetry for tick `t`. A rule match
   writes to `alerts` (with the triggering `frame_id`) and fires a
   console/log Notification — the Alert Engine never writes to `events`
   directly.
5. The frame (including tick `t`'s telemetry) and its detections are
   written to `frames`/`detections` and indexed into `frames_fts`.
6. Later, the Query API can retrieve this frame/entity/alert by time or
   object, and the Agent can answer questions or summarize over it.

## Storage Schema (SQLite)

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
-- identity/vehicle_type added in Part 3/4.
CREATE TABLE entities (
    id               INTEGER PRIMARY KEY,
    label            TEXT NOT NULL,
    color            TEXT,
    make             TEXT,
    model            TEXT,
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

-- append-only log of everything worth remembering
CREATE TABLE events (
    id         INTEGER PRIMARY KEY,
    timestamp  TEXT NOT NULL,
    entity_id  INTEGER REFERENCES entities(id),
    frame_id   INTEGER REFERENCES frames(id),
    message    TEXT NOT NULL,
    context    TEXT
);
CREATE INDEX idx_events_timestamp ON events(timestamp);

-- rule-triggered alerts only, own table (not a view over events)
-- severity is one of: "info" | "warning" | "critical" (see models.Severity)
CREATE TABLE alerts (
    id             INTEGER PRIMARY KEY,
    timestamp      TEXT NOT NULL,
    frame_id       INTEGER NOT NULL REFERENCES frames(id),
    entity_id      INTEGER REFERENCES entities(id),  -- nullable: telemetry-only alerts
    rule_triggered TEXT NOT NULL,
    severity       TEXT NOT NULL,
    message        TEXT NOT NULL
);
CREATE INDEX idx_alerts_timestamp ON alerts(timestamp);
```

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
