# Demo video script (Part 12)

A shot-by-shot script for the required screen recording + voiceover
(`docs/Assignment.md`'s Submission Deliverables: "Screen recordings
showing video processing, context summaries, scalability, and agent
recommendations, with a required voiceover"). Target: 5–7 minutes.

**Voiceover text below is plain first-person notes to adapt out loud,
not a polished script to read verbatim** — say it in your own words.

**Numbers rule**: anything from a live command on screen, read it off
the terminal as it appears — don't pre-state a number before the
command has actually printed it. Anything *not* run live in this
recording (pytest's exact pass count, the coverage percentage, the
benchmark table, the EXPERIMENTS.md numbers) is cited by source file
only (`docs/TESTING.md`, `docs/BENCHMARKS.md`, `docs/EXPERIMENTS.md`) —
never a number typed into this script from memory.

Total: ~45+40+40+45+45+20+70+50+35 = **390s ≈ 6.5 minutes** (within the
5–7 minute target).

---

## Segment 1 — Problem and architecture (~45s)

**Show**: open `docs/diagrams/system-architecture.svg` (or scroll to the
`## Pipeline` Mermaid block in `docs/ARCHITECTURE.md` if presenting in an
editor instead of an image viewer).

**Voiceover notes**:
- One drone, one property, no human watching the feed live — that's the
  problem this solves.
- Point at the diagram: frames come in from a simulator (or real video),
  go through an analyzer, get tracked as entities over time, get checked
  against alert rules, and land in a searchable index.
- Mention: default path is fully offline, no API key or GPU needed — the
  video/LLM pieces are optional add-ons behind the same interfaces.

## Segment 2 — Simulated telemetry + text frames (~40s)

**Command**:
```
dsa run data/scenarios/night_patrol.json --db out/demo.db --overwrite
```
**Show**: the real output as it prints — frame/event/alert counts and
the severity table (confirmed real in `README.md`'s Quickstart; if
`out/demo.db` already exists from a rehearsal, `--overwrite` avoids a
dead stop on camera).

**Voiceover notes**:
- This is a full day of a simulated patrol — 62 frames, each with a
  timestamp, a zone, and a text description standing in for what a
  camera would have seen.
- As it runs, it's already logging events and raising alerts in real
  time, not in a separate batch step afterward.
- Point at the severity table once it prints — mention there's a
  critical one we'll look at in a second.

## Segment 3 — Queries by time, object, and text (~40s)

**Commands** (run all three back to back):
```
dsa query --db out/demo.db --from 00:00:00 --to 06:00:00
dsa query --db out/demo.db --vehicle-type truck
dsa query --db out/demo.db --text truck
```
**Show**: the three real result tables (verbatim in `README.md`'s
Quickstart).

**Voiceover notes**:
- First one: everything between midnight and 6am — a time-range query.
- Second: every frame with a truck, by its own structured field.
- Third: the same truck frames again, but this time by a free-text
  search over the frame description — worth saying out loud that it
  found the Ford F150 by "truck" even though the frame text only ever
  says "F150" — that's the full-text index picking up the
  analyzer-derived vehicle type, not just literal words.

## Segment 4 — Alerts and Context Memory recurrence (~45s)

**Commands**:
```
dsa alerts --db out/demo.db --severity critical
dsa summary --db out/demo.db
```
**Show**: the real critical-alerts table and the real summary output
(both verbatim in `README.md`).

**Voiceover notes**:
- Two critical alerts: someone in the restricted zone, and the battery
  dropping critically low later in the patrol.
- Now look at the summary — specifically the Blue Ford F150 line: "2
  visit(s)". That's the recurrence piece — the system recognized the
  *same* vehicle coming back a second time, not just two unrelated
  sightings. That's what the info-level "entered twice today" alert is
  built on.

## Segment 5 — Agent: ask, then a multi-turn follow-up (~45s)

**Commands**:
```
dsa ask --db out/demo.db "What happened last night?" --offline
dsa ask --db out/demo.db "Show the truck events" --offline
dsa ask --db out/demo.db "How many alerts were critical?" --offline
dsa chat --db out/demo.db --offline
```
Inside the `chat` session, type:
```
Tell me about the Ford F150
When did it leave?
exit
```
**Show**: the three real one-shot answers (verbatim in `README.md`), then
the real multi-turn chat exchange. Confirmed for real just now:
```
dsa chat -- type 'exit' or 'quit' to leave.
> Found 4 matching event(s): Blue Ford F150 entering at Garage, 12:00:00 (frame 30); Blue Ford F150 parked at Garage, 12:01:00 (frame 31); Blue Ford F150 leaving at Garage, 12:02:00 (frame 32); Blue
Ford F150 entering at Garage, 16:30:00 (frame 46).
> Blue Ford F150 left Garage at 12:02:00 (frame 32).
```
Run it live anyway rather than reading this transcript on screen — it's
real and reproducible (deterministic offline router, same database), so
there's no risk in typing it again on camera.

**Voiceover notes**:
- This is the bonus Q&A layer — fully offline, no API key, deterministic.
- The three one-shot questions show it answering from the actual indexed
  data, not a canned response.
- The chat part is the interesting one: ask about the F150 first, then
  just ask "when did it leave?" with no name this time — it has to
  resolve "it" back to the same vehicle from the previous turn. That's
  the follow-up-question requirement from the assignment.
- Mention once, plainly: there's also an online mode using Claude
  through LangChain — not shown here live because it needs a real API
  key; `docs/SUBMISSION_CHECKLIST.md` has the exact commands if you want
  to demo that separately.

## Segment 6 — Video summarization (~20s)

**Command**:
```
dsa summarize --db out/demo.db --offline
```
**Show**: the real one-paragraph summary (verbatim in `README.md`).

**Voiceover notes**:
- One paragraph covering the whole patrol — vehicles seen, notable
  episodes, and the alerts raised, security and system issues called
  out separately.

## Segment 7 — Real-video BLIP/CLIP experiment, live (~70s)

This step is **live and real**, not a recording of someone else's run —
but it needs a one-time pre-warm *before* you hit record, because the
very first BLIP call on an unprimed cache is slow (see the recording
checklist below for exactly why and how).

**Before recording** (off camera, once): run the exact command below
once so `data/videos/.caption_cache/` gets populated. Confirmed for
real just now: this took **~26s wall-clock** (most of it one-time model
load, ~20s) on this machine.
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --fps 1.0 --max-frames 45 --downscale 1.0
```

**On camera**, run the *same* command again:
```
python scripts/compare_analyzers.py --video data/videos/clip1.mp4 --labels tests/data/vlm_labels.json --fps 1.0 --max-frames 45 --downscale 1.0
```
**Confirmed for real just now**: with the cache warm, this returns in
**~11 seconds** (almost entirely model load; the 42 captions themselves
are cache hits, so there's no multi-minute wait on camera).

**Show**: the real terminal output as it prints, then open
`docs/EXPERIMENTS.md` and scroll to the configuration table.

**Voiceover notes**:
- This is the same pipeline, but pointed at a real video clip instead
  of simulated text — BLIP captions each frame, then the exact same
  rule-based extraction step used for text frames turns that caption
  into structured detections.
- Say explicitly, out loud: every number in `docs/EXPERIMENTS.md` is
  from **one clip, with 9 matched ground-truth labels across 42 sampled
  frames** — this is exploratory, not a generalization claim, and the
  document says so itself.
- Read 2–3 real numbers directly off `docs/EXPERIMENTS.md`'s table —
  don't restate them from memory here, read them off the screen so
  there's no chance of a stale number on camera.
- Point at a real failure example in the file — show the raw caption
  next to what was actually expected, so a viewer sees *why* a score is
  what it is, not just the number.
- Mention the CLIP comparison column too, and that it's never wired
  into the live pipeline — it's a side-by-side harness comparison, not
  a second analyzer the agent actually uses.

## Segment 8 — Scale and QA (~50s)

**Show**: open `docs/BENCHMARKS.md`'s configuration table on screen
first.

**Voiceover notes**:
- This benchmark ran the real pipeline into a real SQLite database at
  10,000 and 100,000 frames, varying batch size and WAL mode — point at
  the ingest-throughput column and say it's measured, not estimated.
- Say explicitly: this is the ingest-only number — the full run per
  configuration takes longer because of a separate query-latency pass
  and a separate memory-measurement pass (say so, don't quote a
  specific wall-clock number here — read it off `docs/BENCHMARKS.md`
  if you want one on screen).
- Point at the real `EXPLAIN QUERY PLAN` output for the object query in
  the file — say it shows a full table scan, not an index lookup, and
  that this was a genuine thing found by actually running the benchmark
  at scale, not something anyone noticed by reading the code. Cite
  `docs/ARCHITECTURE.md`'s Scalability Notes for the exact measured
  ratio — read it from that file, don't restate a specific multiplier
  from memory here.

**Command** (run live):
```
pytest -m "not slow"
```
**Show**: let it run to completion on screen.

**Voiceover notes**:
- Watch the real pass/fail count print at the end — read it straight
  off the terminal, don't say a number before it finishes.
- Mention there's a real coverage percentage too, measured with
  `pytest-cov` — cite `docs/TESTING.md` for the exact figure and the
  per-module breakdown rather than stating a number here from memory.

## Segment 9 — Honest limitations and what's next (~35s)

**Show**: `README.md`'s Limitations section, or `docs/REPORT.md`'s §8.

**Voiceover notes**:
- Say plainly: color accuracy on the real clip was poor — BLIP's own
  captions mostly don't mention color at all.
- The online agent path (Claude via LangChain) has never been run
  against a real API key in this environment — structurally wired up,
  not verified end to end.
- Two real indexing bottlenecks were found by the benchmark and
  documented, not fixed — they'd need a schema change.
- A known gap with frames arriving out of order from a non-default
  source is proven by a deliberately-failing test, not hidden.
- Next steps: fix the two indexing issues, try the online agent for
  real, and look at an async ingestion queue if a real VLM ever becomes
  the bottleneck instead of the database.

---

## Recording checklist

- **Terminal**: increase font size before recording (18–20pt is usually
  readable on a recorded video at normal viewing size); widen the window
  so table output (`dsa query`/`dsa alerts`) doesn't wrap.
- **Clean prompt**: `cd` into the repo root and clear the terminal
  (`clear` / `cls`) right before you start recording each segment, so
  there's no leftover scrollback from a rehearsal in frame.
- **Pre-run before recording** (so on-camera output appears instantly,
  not after a visible pause):
  - Have the venv already activated.
  - Run `dsa run data/scenarios/night_patrol.json --db out/demo.db` once
    beforehand if you want Segment 2 itself to use `--overwrite`
    (otherwise a fresh `--db` path avoids needing the flag at all).
  - **Pre-warm the BLIP cache** before Segment 7 — see that segment's
    exact off-camera command. This is the single most important
    pre-run step: skipping it means the on-camera command actually
    re-captions all 42 frames live, which is slow and risky to record.
- **Handling the slow BLIP step specifically**: never run an uncached
  `--video` command live. If you want to show real-video processing
  happening *without* a pre-warmed cache for some reason, say out loud
  that you're doing so and expect it to take real time — don't cut away
  and imply the fast version always applies.

## Fallback plan if a command is slow or hangs

- Have `out/demo.db` already built *before* recording starts, as a
  safety net — if `dsa run` on camera is slow for any reason, you can
  still show every subsequent query/alert/summary/agent command against
  the pre-built database without re-running it live.
- If `pytest -m "not slow"` is slow on the recording machine for any
  reason, it's fine to run a smaller, still-real subset on camera (e.g.
  `pytest tests/test_alert_engine.py tests/test_pipeline.py -m "not slow"`)
  and say explicitly "the full suite is larger — see `docs/TESTING.md`
  for the complete real number" rather than waiting on camera.
- If anything hangs or errors unexpectedly on camera: stop, don't
  improvise a fake explanation — cut the segment, fix it off camera,
  and re-record just that segment. Every number and every piece of
  output in the final video should be something that actually happened
  during recording (or clearly labeled as read from a file, per the
  numbers rule at the top of this document).
