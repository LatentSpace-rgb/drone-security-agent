# Indexing Notes

How `src/dsa/index/frame_index.py` uses SQLite's FTS5, why it's not a
vector database yet, and when that should change.

## FTS5 in this project

FTS5 is SQLite's built-in full-text search extension: it tokenizes text
into an inverted index (token → which rows contain it) and ranks matches
with `bm25()`. It ships with the Python `sqlite3` module on this machine —
confirmed directly (SQLite 3.45.1, `CREATE VIRTUAL TABLE ... USING
fts5(...)` and a `MATCH` query both work with no extra install).

`frames_fts` here is a **standalone** FTS5 table, not an "external
content" table mirroring `frames.description`. Its indexed `content` per
frame is description **plus** every one of that frame's detections'
`label`, `color`, `make`, `model`, `vehicle_type`, `activity`, `identity`,
and `zone` — see `_build_fts_content`. That's deliberate: it's what makes
`search_text("truck")` find the blue Ford F150 frames even though the raw
text only ever says "F150", never "truck" — `vehicle_type` is derived by
the Analyzer (`config/vocab.yaml`'s `model_types` table) and folded into
the searchable text at write time, not left for FTS5 to infer. Because
`FrameIndex` is the sole writer, the FTS row is just inserted alongside
the `frames`/`detections` rows in the same call — no sync triggers needed.

The table uses `tokenize = 'porter unicode61'`: `unicode61` splits text
into tokens on Unicode word boundaries, and the Porter stemmer folds
"trucks"/"truck", "parking"/"park", etc. together, so near-miss word forms
still match without needing every inflection spelled out in `vocab.yaml`.

**Result order (Part 7 correction):** `search_text` orders its results by
`frames.timestamp`, not by FTS5's `bm25()` relevance ranking, even though
FTS5 computes bm25 internally regardless. This project's queries are
"which frames mention X" (an investigative, chronological read), not "find
the single best-matching frame," so every query method —
`query_by_time`/`query_by_object`/`search_text` — now returns results in
the same time order. An earlier version of `search_text` ordered by
`bm25(frames_fts)`, which could return e.g. frames 30, 31, 46, 32 instead
of 30, 31, 32, 46 for a multi-frame match — confusing for a CLI query
result a person is reading top to bottom.

### `search_text` query handling

The raw query string is **not** passed to FTS5 as-is. It's split on
whitespace, each word is individually wrapped in `"..."` (doubling any
internal `"`), and the quoted words are joined with spaces before being
bound as the `MATCH` parameter. Two consequences:

- FTS5's own query-language characters inside a word (`"`, `*`,
  `AND`/`OR`/`NOT`, `-`, parens, ...) are matched as **literal text**,
  never parsed as operators — so arbitrary user input can never produce a
  malformed or unexpectedly-scoped FTS5 query.
- Multiple words are still implicitly ANDed (FTS5's default between two
  adjacent terms), so a two-word query like `blue truck` requires both
  words present — just not as an exact contiguous phrase, and not as an
  opportunity to inject `OR`/`NOT` logic via the input text.

The tradeoff: this version has no way for a caller to deliberately use
FTS5's phrase/prefix/boolean syntax — every query is literal-word-AND.
That's an intentional scope choice for this part, not a limitation that
needs fixing yet.

## Why not a vector database (yet)

Three reasons, all from the constraints this project already has:

1. **Offline by default.** A real embedding path means a model
   (local or API) in the loop; FTS5 needs nothing beyond SQLite, which is
   already a dependency.
2. **The data is small.** One drone, one property, one simulated day is
   tens to ~100 frames (`night_patrol.json` is 62). That's not a scale
   where approximate nearest-neighbor search earns its complexity over an
   indexed SQL table scan.
3. **The actual queries are literal.** The Feature Spec's requirement is
   "frame-by-frame index, queryable by time or object" — exact object
   names and time ranges, which keyword search answers deterministically.
   Nothing in scope today needs semantic/paraphrase matching.

This is the same point as Weakness #2 in `docs/ARCHITECTURE.md`'s
self-critique, just acted on rather than only noted.

## When I'd switch to embeddings

- **Semantic/paraphrase queries**: "anything suspicious near the back of
  the property" with no literal "restricted"/"loitering" in the text or
  vocab — FTS5 can't bridge that gap, an embedding model can.
- **Scale beyond one drone's day**: a multi-drone fleet or months of
  retained history, where bm25 ranking over exact terms stops being
  precise enough and query volume/latency starts to matter.
- **Synonym growth outpacing hand-maintained vocab**: if `vocab.yaml`'s
  synonym tables need constant expansion to keep up with how people
  phrase the same event, that's the signal embeddings would generalize
  better than another hand-written synonym list.

## One database per run

`frames.id` (= `Frame.frame_id`) is a plain `INTEGER PRIMARY KEY`, and the
Simulator (`dsa.simulator.Simulator`) assigns `frame_id` sequentially
(1..N) **per scenario file** — so `night_patrol.json` and
`normal_day.json` each start their own frame_ids at 1. Loading two
different runs into the *same* `FrameIndex` will collide on `id`. Use one
database (one file, or one `:memory:` instance) per simulation run until a
later part adds a run/namespace column; don't merge scenarios into one
index today.
