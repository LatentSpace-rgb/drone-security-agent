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

Optional dev/QA tooling (coverage reporting, `scripts/benchmark.py`'s
memory measurement — not needed to run the agent itself):

```
pip install -r requirements-dev.txt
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

With coverage (requires `requirements-dev.txt`, see above):

```
pytest --cov=dsa --cov-report=term-missing
```

## CLI

```
dsa run data/scenarios/night_patrol.json --db out/run.db
dsa query --db out/run.db --vehicle-type truck
dsa alerts --db out/run.db --severity critical
dsa summary --db out/run.db
```

`dsa run` always writes a fresh database — it refuses if `--db` already
exists, unless you pass `--overwrite` (which deletes the existing file
first). `--speed` is **simulated seconds per real second**: `0` (the
default) replays as fast as possible with no pacing delay; `--speed 1`
replays in real time; `--speed 600` replays a ~24-hour scenario like
`night_patrol.json` in about 2.5 real minutes (86400s of simulated time /
600 = 144s). See `dsa <command> --help` for the full set of flags.

## Development rules

See `CLAUDE.md` for the rules governing how this repo is built (one part at a
time, tests after every part, offline-by-default, etc).
