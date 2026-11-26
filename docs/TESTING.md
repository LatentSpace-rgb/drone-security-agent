# Testing (Part 10)

This document maps `docs/Assignment.md`'s Core Requirements and Assessment
Metrics to the tests that actually cover them, reports a real, measured
coverage number, and states plainly what is *not* covered.

Every test file/function named below was enumerated directly from the
repository at the time this was written (`pytest --collect-only`), not
approximated from memory.

## QA matrix: Core Requirements

| # | Requirement | Covered by |
|---|---|---|
| 1 | Feature Spec | `docs/FEATURE_SPEC.md` (not a test — a design document; see Documentation & Code Quality below) |
| 2 | Design/Architecture | `docs/ARCHITECTURE.md`, `docs/INDEXING_NOTES.md` (design documents); indirectly verified by every test below actually exercising the architecture as documented |
| 3 | Development (Prototype) | `tests/test_simulator.py` (17), `tests/test_analyzer.py` (9), `tests/test_alert_engine.py` (32), `tests/test_context_memory.py` (28), `tests/test_pipeline.py` (8), `tests/test_cli.py` (13), `tests/test_models.py` (15) — the core offline pipeline end to end |
| 4 | Cross-Domain (Indexing) | `tests/test_frame_index.py` (37, including `test_explain_query_by_time_never_full_table_scans`, `test_10k_frame_insert_and_query_timing`, the `wal=`/`explain_*` tests added in Part 10) |
| 5 | QA & Testing | This document; `scripts/benchmark.py` + `tests/test_benchmark.py`; `tests/test_scenario_dynamic.py`, `tests/test_scenario_emergency.py`, `tests/test_scenario_robustness.py`; `scripts/eval_blind.py` |

Bonus (video summarization + follow-up Q&A): `tests/test_agent_offline.py` (25), `tests/test_agent_online.py` (6, requires a real API key — see "Not covered" below), `tests/test_agent_tools.py` (21), `tests/test_cli_agent.py` (4), `tests/test_vlm_pipeline.py` (4).

## QA matrix: Assessment Metrics

| Metric | Weight | Covered by |
|---|---|---|
| Correctness & Model Performance | 25% | `tests/test_alert_engine.py`/`tests/test_context_memory.py`/`tests/test_pipeline.py` (exact alert/event assertions against `data/scenarios/{night_patrol,normal_day,dynamic,emergency}.json`); `tests/test_analyzer.py` + `scripts/compare_analyzers.py`'s text dimension (18 dev held-out entries, real precision/recall); `scripts/eval_blind.py` (for a blind file you provide separately) |
| Reasoning & Scalability | 25% | `scripts/benchmark.py` + `tests/test_benchmark.py`; `docs/ARCHITECTURE.md`'s Scalability Notes (now includes real measured numbers from `docs/BENCHMARKS.md`, and the documented-but-not-fixed out-of-order `FrameSource` gap, proven by `tests/test_scenario_robustness.py`'s `xfail(strict=True)` test) |
| Experimentation & Innovation | 30% | Part 9's `scripts/compare_analyzers.py` (BLIP vs. CLIP, tiles, ablation, post-hoc aggregation — see `docs/EXPERIMENTS.md`); Part 10's `scripts/benchmark.py` (batch size x WAL comparison) |
| Documentation & Code Quality | 20% | `docs/AI_USAGE.md` (every part's generated-vs-reviewed breakdown); real coverage number below; type hints + docstrings on every public function (CLAUDE.md's own rule, not separately tested) |

## Real coverage (measured, not fabricated)

Run with (requires `requirements-dev.txt`, see `README.md`):
```
pytest --cov=dsa --cov-report=term-missing -m "not slow"
```

Real output from this run:
```
Name                                Stmts   Miss  Cover   Missing
-----------------------------------------------------------------
src\dsa\__init__.py                     0      0   100%
src\dsa\agent\__init__.py               3      0   100%
src\dsa\agent\agent.py                 54      5    91%   56, 70-73, 93
src\dsa\agent\config.py                99     13    87%   77-78, 80, 98-99, 119-120, 132-133, 142-143, 177-178
src\dsa\agent\offline.py              273     19    93%   67, 98, 127-128, 193, 242, 249, 253, 260, 263-266, 271, 275, 315, 319, 356, 407
src\dsa\agent\online.py                85     19    78%   72, 78, 85-86, 92, 98, 106-118, 147
src\dsa\agent\tools.py                116     13    89%   38, 40, 42, 95-102, 118, 168
src\dsa\alerts\__init__.py              2      0   100%
src\dsa\alerts\engine.py              193      3    98%   55, 158, 198
src\dsa\analyzer\__init__.py            4      0   100%
src\dsa\analyzer\base.py                7      1    86%   20
src\dsa\analyzer\rule_analyzer.py     193      9    95%   76-77, 80-81, 83, 99-100, 105, 190
src\dsa\analyzer\vlm_analyzer.py      182     12    93%   56-57, 68-69, 71, 231-232, 246-251
src\dsa\cli.py                        203     15    93%   187, 193-204, 272-273, 281-282, 306-307, 344, 358, 364, 403
src\dsa\index\__init__.py               2      0   100%
src\dsa\index\frame_index.py          257     12    95%   246, 254, 285-286, 294-295, 639-640, 662-663, 688-689
src\dsa\memory\__init__.py              2      0   100%
src\dsa\memory\context.py             302      8    97%   90-91, 167, 237, 352, 387, 432, 451
src\dsa\models.py                      45      0   100%
src\dsa\pipeline.py                   135      6    96%   93, 137, 139, 141, 171, 182
src\dsa\simulator.py                   52      2    96%   48-49
src\dsa\video_source.py                70      5    93%   107-111, 122
-----------------------------------------------------------------
TOTAL                                2279    142    94%
372 passed, 1 skipped, 1 deselected, 1 xfailed
```

**94% total**, per-module breakdown above. The two lowest modules:
- `agent/online.py` (78%) — the real LangChain-Anthropic path, which needs
  a live API key (see "Not covered" below); its offline fallback
  (`agent/offline.py`, 93%) is what's actually exercised by default.
- `agent/config.py` (87%) — mostly malformed-config error branches that
  are each individually tested (see `tests/test_agent_tools.py`'s
  malformed-config tests) but a few rarer error paths (e.g. specific
  YAML-shape edge cases) aren't all independently hit.

## Not covered (honest, not hidden)

- **The online LangChain-Anthropic agent path** (`src/dsa/agent/online.py`,
  `tests/test_agent_online.py`) needs a real `ANTHROPIC_API_KEY` — these
  tests are skipped without one, by design (CLAUDE.md: offline by default).
- **The real BLIP/CLIP model path** (`src/dsa/analyzer/vlm_analyzer.py`'s
  `@pytest.mark.slow` test, and `scripts/compare_analyzers.py`'s/
  `scripts/benchmark.py`'s real-model dimensions) are skipped/not run by
  default without `requirements-vlm.txt` installed — see `docs/EXPERIMENTS.md`
  for the real measured numbers from an actual run on real video.
- **The out-of-order `FrameSource` gap** (`Pipeline`/`EntityTracker` have
  no monotonicity check on frame delivery order) is *documented and
  proven*, not fixed — `tests/test_scenario_robustness.py`'s
  `test_desired_out_of_order_frames_do_not_corrupt_visits_today_count` is
  an `xfail(strict=True)` asserting the desired (correct) behavior; it is
  expected to fail today. See `docs/ARCHITECTURE.md`'s Scalability Notes.
- **`query_by_object`'s case-insensitive label resolution defeats
  `idx_detections_label`** (`_resolve_label_clause` wraps both sides in
  `LOWER()`, which SQLite's planner can't use a plain column index for) --
  found via `scripts/benchmark.py`'s real `EXPLAIN QUERY PLAN` output
  (`SCAN detections`, not `SEARCH ... USING INDEX`). Not fixed in this
  part (would need a `COLLATE NOCASE` column or a functional index,
  changing `detections`' schema) — documented in `docs/ARCHITECTURE.md`'s
  Scalability Notes as a concrete, measured bottleneck, not a general
  caveat.
- **Screen-recording / voiceover deliverables and the PDF report**
  (`docs/Assignment.md`'s Submission Deliverables) are not code and are
  not something this test suite can verify at all.
- Windows-specific: `test_dsa_console_script_runs_end_to_end`
  (`tests/test_cli.py`) is skipped in this dev environment for a
  pre-existing, unrelated PATH reason (noted in earlier parts' AI_USAGE.md
  entries) — not a Part 10 finding.
