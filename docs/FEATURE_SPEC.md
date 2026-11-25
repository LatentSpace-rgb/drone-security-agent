# Feature Spec — Drone Security Analyst Agent

## Value

A property owner with a docked drone that runs a daily fixed-property
patrol has footage but no analyst watching it. The Drone Security Analyst
Agent turns that patrol run into security awareness without a human
reviewing a live feed: it raises alerts the moment something rule-worthy
happens, keeps a per-object log that understands repeat visits (not just
isolated sightings), and leaves behind a searchable index so any past
frame can be found by time or by what was in it.

## Key Requirements

1. **Real-time rule-based alerts.** As telemetry and frames arrive, a rule
   engine evaluates them immediately and raises an alert the moment a
   condition is met — e.g. "Person loitering at main gate, 00:01." Alerts
   must not wait for a batch/offline pass.

2. **Per-object event logging with context and recurrence.** Every
   detected object is tracked as an entity across frames, not logged as a
   disconnected sighting. The log should surface recurrence — e.g. "Blue
   Ford F150 entered twice today" — by tying sightings of the same object
   back to one entity and counting/timing its visits.

3. **Frame-by-frame searchable index, queryable by time or object.** Every
   processed frame (its description, detections, and telemetry) is indexed
   so it can be queried later — "what happened at 00:00–06:00" or "every
   frame with a truck" — without re-processing the patrol run.

## Non-Goals

- **Not** building or requiring a real computer-vision pipeline for the
  core system: the default, always-tested path uses frames simulated as
  text descriptions (per the assignment), and all core features and tests
  run offline on that path.
  - A real-video analyzer **is in scope**, as an optional adapter: the
    Analyzer component is pluggable, and a BLIP-based VLM analyzer that
    consumes real video frames is planned as a later part, behind the same
    Analyzer interface used by the default text/rule-based analyzer. It is
    additive, not a replacement — the text-simulated path keeps working
    and stays the one the test suite depends on.
- Not coordinating multiple drones or multiple properties — single docked
  drone, single fixed property.
- Not controlling physical drone flight (takeoff, navigation, docking) —
  the drone's own flight stack is out of scope; this agent only consumes
  the telemetry/frame stream it produces.
- Not building a live video-streaming UI — outputs are logs, alerts, and
  query results, not a video player.
- Not requiring any network/cloud dependency for core functionality — an
  LLM-backed agent (LangChain + Anthropic) is an optional enhancement over
  a deterministic offline fallback, never a hard requirement.

## Assumptions

- Single docked drone, single fixed property, one patrol run at a time.
- Frames arrive as an ordered sequence of simulated text descriptions,
  each paired with telemetry (location/zone, lat, lon, altitude, battery)
  and a timestamp in `HH:MM:SS` within one simulated day.
- Rules, vocabulary, and thresholds used by the analyzer/alert engine are
  configuration (under `config/`), not hardcoded, so they can be tuned
  without code changes.
- "Recurrence" is scoped to one patrol run's worth of data (one simulated
  day) unless/until multi-day retention is explicitly built.
