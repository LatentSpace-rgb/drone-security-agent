# drone-security-agent

A drone security agent, built incrementally, one part at a time.

## Setup

```
py -3.11 -m venv .venv
.venv\Scripts\activate          # PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .                # editable install, so `import dsa` resolves from src/
```

Optional vision/ML extras (only needed for parts that say so):

```
pip install -r requirements-vlm.txt
```

## Layout

- `src/dsa/` — the `dsa` package (all feature code lives here)
- `tests/` — pytest tests, mirrors `src/dsa/` structure
- `data/scenarios/` — sample/test scenario data
- `docs/` — design notes, including `AI_USAGE.md`
- `scripts/` — standalone helper scripts

## Running tests

```
pytest
```

## Development rules

See `CLAUDE.md` for the rules governing how this repo is built (one part at a
time, tests after every part, offline-by-default, etc).
