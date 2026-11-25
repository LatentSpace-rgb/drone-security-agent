# CLAUDE.md — rules for this repo

These rules govern all future work in `drone-security-agent`, for Claude and
any other AI assistant working in this repo.

1. **Build ONE part at a time.** Do not start the next part until the
   current one is reviewed/accepted. After each part, write pytest tests for
   it, run them, and show the actual output to the user.
2. **Never claim something works without running it.** If you haven't
   executed it (tests, script, CLI) and seen the output, say so explicitly —
   don't assert success.
3. **Keep modules small, typed, and documented.** Use pydantic models for
   data structures, type hints everywhere, and a short docstring on every
   module/class/function explaining purpose (not restating the signature).
4. **Offline by default.** Every part must run without any API key or
   network call unless that part is explicitly marked optional/online (e.g.
   anything requiring `langchain-anthropic` live calls, or the VLM extras in
   `requirements-vlm.txt`). Default code paths and default tests must pass
   with no credentials configured.
5. **Maintain `docs/AI_USAGE.md`.** After each part, append an entry: what
   was generated, and what the human should review or customize before
   trusting it.

## Requirements source
- Read docs/ASSIGNMENT.md before starting each part. At the end of each part, state which 
  requirement(s) and assessment metrics it satisfies.

## Project decisions (do not change without asking)
- Language: Python 3.11. Storage: SQLite + FTS5. Models: pydantic.
- Analyzer interface is pluggable: rule/text-based by default, optional BLIP VLM.
- Agent: LangChain, with an offline deterministic fallback when ANTHROPIC_API_KEY is unset.
- All core features and tests must run offline.

## Workflow rules
- Order per part: plan → my approval → code + tests → run pytest → AI_USAGE.md entry → wait for my confirmation.
- Work on one part at a time; stop and wait for my confirmation before the next part.
- Before coding each part, give a short plan (files, interfaces, test cases) and wait for approval.
- Run pytest after each part and paste the real output. If something fails, report it honestly instead of hiding it.
- Do not commit unless I say so. Suggested commit message: "part N: <name>".
- Don't add dependencies without telling me why.

## Code standards
- Type hints and docstrings on public functions; config (rules, vocab, thresholds) in files under config/, not hardcoded.
- Timestamps use a single format (HH:MM:SS within a simulated day) everywhere.
- Tests live in tests/ mirroring the src layout, and cover edge cases, not just happy paths.

## Docs and AI usage
- After each part, append to docs/AI_USAGE.md: what you generated, and what I should review or customize.
- Keep docs/ in sync (ARCHITECTURE, TESTING) when behavior changes.
- Never include the original assignment text or any confidential document in the repo.