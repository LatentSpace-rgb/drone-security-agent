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
