# Submission checklist (Part 12)

Every deliverable from `docs/Assignment.md`'s "Submission Deliverables"
section, mapped to where it actually is in this repo — plus the steps
only you can do, each with exact commands where one applies.

## Deliverables mapped to the repo

| Deliverable (`docs/Assignment.md`) | Where it is |
|---|---|
| Private GitHub Repo — code, VLM scripts, LangChain agent code, test scripts | `src/dsa/` (code), `src/dsa/analyzer/vlm_analyzer.py` + `scripts/compare_analyzers.py`/`scripts/benchmark.py` (VLM/harness scripts), `src/dsa/agent/` (LangChain agent code), `tests/` (test scripts) |
| Private Repo — add `assignments@flytbase.com` as a contributor | **Manual step — see below** |
| `README.md` with setup/run instructions, design decisions, AI tool impact | `README.md` (all three sections present) |
| Design artifacts (flowcharts/architecture diagrams) | `docs/diagrams/*.mmd` + `*.svg` (5 diagrams), embedded in `docs/ARCHITECTURE.md` |
| Testing documentation | `docs/TESTING.md` (QA matrix + real coverage number) |
| Videos — screen recordings with required voiceover | **Manual step — see below.** Script: `docs/DEMO_SCRIPT.md` |
| PDF Report | **Manual step — see below.** Draft: `docs/REPORT.md` |

## Manual steps only you can do

1. **Add `assignments@flytbase.com` as a contributor** to the private
   GitHub repo (`https://github.com/LatentSpace-rgb/drone-security-agent`,
   confirmed from `git remote -v`) — GitHub → repo → Settings →
   Collaborators and teams → Add people → enter the email → Write (or
   whatever access level the assignment implies — it doesn't specify a
   level, so "Write" is a reasonable default for a reviewer who needs to
   clone/run the code, not just read it).
2. **Record the demo video** per `docs/DEMO_SCRIPT.md` — shot-by-shot
   commands, real expected output, voiceover notes, a recording
   checklist, and a fallback plan if something is slow on camera.
3. **Write the PDF report in your own words** from `docs/REPORT.md` — it
   is a draft for you to rewrite, not meant to be submitted verbatim
   (every number in it already cites its source file, so rewriting
   shouldn't require re-deriving anything).
4. **A final read-through of `README.md`** — everything in it was
   generated from real command output as of Part 11/12, but a last human
   pass before submission is worth doing regardless (e.g. confirm the
   repo URL/contributor step above is actually done before a reviewer
   opens it).
5. **Optional: the real-API-key test of the online agent path.** The
   online path (`src/dsa/agent/online.py`, LangChain + `ChatAnthropic`)
   has never been run against a real Anthropic account in this
   environment — everything about it is structurally verified against
   the installed library version and a scripted fake model, not a real
   call. If you want to actually verify it end to end:

   **Set the key in the current PowerShell session only — never in a
   file, never committed:**
   ```powershell
   $env:ANTHROPIC_API_KEY = "sk-ant-..."
   ```
   This only lasts for the current terminal session (closing the window
   clears it) — that's deliberate. Do not put it in `.env`, a config
   file, or anywhere git could ever pick it up.

   Then run (no `--offline` flag, so it takes the online path):
   ```powershell
   dsa ask --db out/demo.db "What happened last night?"
   dsa ask --db out/demo.db "Is there anything suspicious I should know about?"
   ```
   **What to look for**:
   - A real, fluent Claude-generated answer (not the terse, templated
     offline-style phrasing) — confirms the online path actually ran,
     not a silent fallback to offline.
   - If `build_online_agent` fails for any reason (bad key, network,
     a dependency issue), `Agent` falls back to offline silently except
     for a `warnings.warn(...)` — watch stderr for that warning; its
     presence means you're still looking at the offline answer, not a
     real online one.
   - To specifically exercise the grounding check
     (`src/dsa/agent/online.py`'s `_check_grounding`), try a question
     that invites over-citing, e.g. `dsa ask --db out/demo.db "What
     happened at 14:00:00?"` (a timestamp with no real data) — if the
     model cites a timestamp/frame_id that wasn't actually in the tool
     results, the answer will end with a visible
     `[WARNING: this answer may cite a frame id or timestamp that was
     not actually present in this turn's tool results -- verify
     independently.]` suffix. Seeing that suffix (when it should fire)
     or not seeing it (when nothing was fabricated) are both useful,
     real signals about whether the check is actually engaging.
   - When you're done, close the terminal window (or run
     `Remove-Item Env:\ANTHROPIC_API_KEY`) so the key doesn't linger in
     that session longer than needed.

   `scripts/preflight.py` separately runs `git grep -l "sk-ant-"` to
   confirm no key has ever been committed — run it again after this
   step as a final check, not just before.

## Where/how to actually submit

`docs/Assignment.md` does **not** specify a separate submission form,
link, email address to send anything to, or deadline — the only
submission mechanism it states is the GitHub-contributor step above
(§1, "Add `assignments@flytbase.com` as a contributor"). If you were
given a submission form/deadline through some other channel (an email,
a job posting, a recruiting platform) that isn't in
`docs/Assignment.md` itself, that information isn't in this repo and
isn't something this checklist can confirm — treat the contributor
step above as the final, repo-side action, and check whatever other
channel gave you this assignment for anything beyond that.
