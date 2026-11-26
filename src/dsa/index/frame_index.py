"""SQLite + FTS5 frame index: the searchable store of frames and their
detections (see docs/ARCHITECTURE.md and docs/INDEXING_NOTES.md).

`frame_id` is the `frames` table's primary key and is expected to be
unique *within one database* — the Simulator (see dsa.simulator) assigns
frame_ids sequentially per scenario file, so two different runs both
start at 1. This index is meant to hold one simulation run per database;
see INDEXING_NOTES.md.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Iterator

from dsa.models import Alert, Detection, Event, Frame, Telemetry

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS frames (
    id          INTEGER PRIMARY KEY,
    timestamp   TEXT NOT NULL,
    location    TEXT,
    lat         REAL,
    lon         REAL,
    altitude    REAL,
    battery     REAL,
    description TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_frames_timestamp ON frames(timestamp);

CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
    content, tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS detections (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    frame_id     INTEGER NOT NULL REFERENCES frames(id),
    timestamp    TEXT NOT NULL,
    label        TEXT NOT NULL,
    color        TEXT,
    make         TEXT,
    model        TEXT,
    vehicle_type TEXT,
    activity     TEXT,
    identity     TEXT,
    zone         TEXT
);
CREATE INDEX IF NOT EXISTS idx_detections_timestamp ON detections(timestamp);
CREATE INDEX IF NOT EXISTS idx_detections_label ON detections(label);

-- Filled by Context Memory (Part 6, src/dsa/memory/context.py).
-- zones_visited/last_activity are additive beyond the Part 1 design (see
-- docs/ARCHITECTURE.md), the same precedent as detections.identity/
-- vehicle_type added in Part 3/4.
CREATE TABLE IF NOT EXISTS entities (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    label            TEXT NOT NULL,
    color            TEXT,
    make             TEXT,
    model            TEXT,
    vehicle_type     TEXT,            -- Part 7: display fallback (e.g. "white van") when make/model are unknown
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 0,
    zones_visited    TEXT,            -- comma-joined zone names
    last_activity    TEXT             -- last known vehicle_activities value, drives visit continuation
);

CREATE TABLE IF NOT EXISTS entity_visits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id  INTEGER NOT NULL REFERENCES entities(id),
    start_ts   TEXT NOT NULL,
    end_ts     TEXT
);

-- Part 7: EntityTracker's bounded episode digest + per-zone episode
-- counts (see docs/ARCHITECTURE.md's Context Memory section), snapshotted
-- alongside entities/entity_visits so `EntityTracker.restore_from()` --
-- the only way `dsa summary` sees Context Memory state -- doesn't lose
-- episodes already evicted from live memory by the time of the snapshot.
CREATE TABLE IF NOT EXISTS episode_digest (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    zone        TEXT NOT NULL,
    start_ts    TEXT NOT NULL,
    end_ts      TEXT NOT NULL,
    activity    TEXT
);

CREATE TABLE IF NOT EXISTS episode_zone_counts (
    zone   TEXT PRIMARY KEY,
    count  INTEGER NOT NULL
);

-- Context Memory's bounded recent-alerts buffer (EntityTracker.
-- record_alerts/_recent_alerts), snapshotted alongside entities/
-- entity_visits so a restored tracker keeps its recent alert history too.
-- This is NOT the durable, append-only "alerts" store described in
-- docs/ARCHITECTURE.md's Storage Schema (that table isn't built yet) --
-- it's a small, bounded buffer, full-replaced on every snapshot.
--
-- Part 10: entity_id is deliberately NOT a foreign key to entities(id)
-- (a real FK was tried originally and removed after scripts/benchmark.py
-- surfaced a real bug at realistic frame counts: EntityTracker.snapshot_to
-- writes entities and recent_alerts as two SEPARATE transactions, in that
-- order; on the run's *second* snapshot cycle, save_entities_snapshot's
-- DELETE FROM entities fails with a FOREIGN KEY constraint violation
-- against recent_alerts rows still referencing a vehicle entity_id from
-- the FIRST snapshot cycle, since save_alerts_snapshot hasn't replaced
-- them yet. Night_patrol.json/normal_day.json never triggered this --
-- both are short enough that snapshot_to only ever ran once per test, at
-- final close. Same reasoning as events/alerts below, just missed here
-- originally.
CREATE TABLE IF NOT EXISTS recent_alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp  TEXT NOT NULL,
    severity   TEXT NOT NULL,
    rule       TEXT NOT NULL,
    message    TEXT NOT NULL,
    frame_id   INTEGER NOT NULL,
    entity_id  INTEGER
);

-- Part 7: durable, append-only logs -- unlike recent_alerts above (a
-- bounded, full-replaced Context Memory buffer), these grow with the run
-- and are never replaced, only appended to (Pipeline.frames()).
--
-- entity_id is NOT a foreign key to entities(id) here either, for the
-- same reason now documented on recent_alerts above: entities is a
-- periodic, full-replace Context Memory snapshot (EntityTracker.
-- snapshot_to, every snapshot_every frames), while events/alerts are
-- appended every chunk -- an entity_id can legitimately be referenced
-- here well before the next snapshot ever writes that entity's row, so
-- a real FK would spuriously fail. It's still the same
-- TrackedEntity.entity_id value, just not enforced by SQLite.
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp  TEXT NOT NULL,
    entity_id  INTEGER,
    frame_id   INTEGER REFERENCES frames(id),
    message    TEXT NOT NULL,
    context    TEXT             -- JSON-serialized dict[str, str], or NULL
);
CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);

-- Column is "rule_triggered" (matching the schema docs/ARCHITECTURE.md
-- documented back in Part 1) even though the Alert model's field is
-- named `rule` -- mapped between the two in _insert_alerts/_row_to_alert.
CREATE TABLE IF NOT EXISTS alerts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp      TEXT NOT NULL,
    frame_id       INTEGER NOT NULL REFERENCES frames(id),
    entity_id      INTEGER,
    rule_triggered TEXT NOT NULL,
    severity       TEXT NOT NULL,
    message        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_timestamp ON alerts(timestamp);
"""

# Detection attribute keys stored as their own detections columns.
_DETECTION_ATTR_COLUMNS = ("color", "make", "model", "vehicle_type", "activity", "identity")


class FrameIndexError(Exception):
    """Raised on invalid FrameIndex usage (e.g. a duplicate frame_id)."""


def _build_fts_content(frame: Frame, detections: list[Detection]) -> str:
    """Text indexed by FTS5 for one frame: its description plus every
    detection's label/attributes/zone, so e.g. "truck" finds a frame whose
    raw text only says "F150" (vehicle_type is Analyzer-derived, not
    literal text — see config/vocab.yaml's model_types).
    """
    parts = [frame.description]
    for detection in detections:
        parts.append(detection.label)
        for column in _DETECTION_ATTR_COLUMNS:
            value = detection.attributes.get(column)
            if value:
                parts.append(value)
        if detection.zone:
            parts.append(detection.zone)
    return " ".join(parts)


def _resolve_label_clause(label: str) -> tuple[str, list[object]]:
    """Resolve a `query_by_object(label=...)` term against detections.label,
    vehicle_type, make, AND model (case-insensitive) in one place, so
    "truck" matches a detection whose literal `label` column is "vehicle"
    but whose Analyzer-derived `vehicle_type` is "truck" (or whose `make`/
    `model` is literally "truck") -- not just an exact `label` column
    match. Parameterized; never string-formatted into SQL.
    """
    clause = (
        "(LOWER(detections.label) = LOWER(?) OR LOWER(detections.vehicle_type) = LOWER(?) "
        "OR LOWER(detections.make) = LOWER(?) OR LOWER(detections.model) = LOWER(?))"
    )
    return clause, [label, label, label, label]


def _escape_fts5_query(query: str) -> str:
    """Quote each word of `query` individually (doubling internal `"`),
    so FTS5 query-syntax characters in user input (", *, AND, OR, NOT, -,
    parens, ...) are always matched as literal text. Separately-quoted
    terms are implicitly ANDed by FTS5, so multi-word input still
    requires every word to be present — just not as operators.
    """
    words = query.split()
    return " ".join('"' + w.replace('"', '""') + '"' for w in words)


class FrameIndex:
    """SQLite-backed frame/detections store with FTS5 text search."""

    def __init__(self, db_path: str | Path = ":memory:", wal: bool = False) -> None:
        # check_same_thread=False (Part 8): LangGraph's tool-calling node
        # (src/dsa/agent/online.py) runs each tool call -- even a single
        # synchronous one -- via a ThreadPoolExecutor worker thread, not
        # the thread that constructed this FrameIndex. SQLite's C library
        # (as compiled into Python's sqlite3 module on this platform)
        # defaults to "serialized" threading mode, which is safe for the
        # same connection to be used from different threads as long as
        # calls aren't literally concurrent -- true here, since each
        # Agent.ask() call runs its tool call(s) to completion before
        # returning. This does NOT make the connection safe for genuinely
        # concurrent multi-threaded writers; nothing in this project does
        # that (Pipeline's own usage is single-threaded throughout).
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if wal:
            # opt-in only (Part 10 benchmark) -- default stays today's
            # rollback-journal mode, unchanged, per project convention of
            # not silently changing an existing default. WAL mode is
            # persisted on the db file itself (via `-wal`/`-shm` sidecars),
            # not per-connection.
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def __enter__(self) -> FrameIndex:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    # -- writes -----------------------------------------------------------

    def add_frame(self, frame: Frame, detections: list[Detection]) -> None:
        """Insert one frame and its detections. See `add_frames_batch` for
        the atomic multi-frame version."""
        self.add_frames_batch([(frame, detections)])

    def add_frames_batch(self, items: list[tuple[Frame, list[Detection]]]) -> None:
        """Insert several (frame, detections) pairs in one transaction.
        If any item fails (e.g. a duplicate frame_id), nothing from this
        call is inserted — see tests/test_frame_index.py for the atomicity
        test.
        """
        try:
            with self._conn:
                for frame, detections in items:
                    self._insert_frame(frame, detections)
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def add_events_batch(self, events: list[Event]) -> None:
        """Append several Events to the durable `events` table, in one
        transaction (all-or-nothing, same pattern as `add_frames_batch`)."""
        try:
            with self._conn:
                self._insert_events(events)
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def add_alerts_batch(self, alerts: list[Alert]) -> None:
        """Append several Alerts to the durable `alerts` table, in one
        transaction (all-or-nothing, same pattern as `add_frames_batch`)."""
        try:
            with self._conn:
                self._insert_alerts(alerts)
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    @contextmanager
    def transaction(self) -> Iterator["_FrameIndexBatch"]:
        """Insert frames/events/alerts for one chunk atomically: everything
        written via the yielded handle commits together in a single
        `COMMIT`, or none of it does (any `sqlite3.Error` rolls the whole
        chunk back and is re-raised as `FrameIndexError`).

        This exists because Pipeline flushes all three tables per chunk —
        if that happened as three separate transactions (one per table), a
        failure partway through could commit frames without their events/
        alerts. With this, `max_frame_id()` is always a safe resume
        watermark: a frame only appears at all once its whole chunk (and
        that chunk's events/alerts) has committed.
        """
        try:
            with self._conn:
                yield _FrameIndexBatch(self)
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def _insert_events(self, events: list[Event]) -> None:
        for event in events:
            context_json = json.dumps(event.context) if event.context is not None else None
            self._conn.execute(
                "INSERT INTO events (timestamp, entity_id, frame_id, message, context) "
                "VALUES (?, ?, ?, ?, ?)",
                (event.timestamp, event.entity_id, event.frame_id, event.message, context_json),
            )

    def _insert_alerts(self, alerts: list[Alert]) -> None:
        for alert in alerts:
            self._conn.execute(
                "INSERT INTO alerts (timestamp, frame_id, entity_id, rule_triggered, severity, message) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (alert.timestamp, alert.frame_id, alert.entity_id, alert.rule, alert.severity, alert.message),
            )

    def _insert_frame(self, frame: Frame, detections: list[Detection]) -> None:
        t = frame.telemetry
        self._conn.execute(
            "INSERT INTO frames (id, timestamp, location, lat, lon, altitude, battery, description) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (frame.frame_id, frame.timestamp, t.location, t.lat, t.lon, t.altitude, t.battery, frame.description),
        )
        self._conn.execute(
            "INSERT INTO frames_fts (rowid, content) VALUES (?, ?)",
            (frame.frame_id, _build_fts_content(frame, detections)),
        )
        for detection in detections:
            attrs = detection.attributes
            self._conn.execute(
                "INSERT INTO detections "
                "(frame_id, timestamp, label, color, make, model, vehicle_type, activity, identity, zone) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    frame.frame_id,
                    frame.timestamp,
                    detection.label,
                    attrs.get("color"),
                    attrs.get("make"),
                    attrs.get("model"),
                    attrs.get("vehicle_type"),
                    attrs.get("activity"),
                    attrs.get("identity"),
                    detection.zone,
                ),
            )

    # -- reads --------------------------------------------------------------

    def get_frame(self, frame_id: int) -> Frame | None:
        row = self._conn.execute("SELECT * FROM frames WHERE id = ?", (frame_id,)).fetchone()
        return self._row_to_frame(row) if row else None

    def get_detections(self, frame_id: int) -> list[Detection]:
        rows = self._conn.execute(
            "SELECT * FROM detections WHERE frame_id = ? ORDER BY id", (frame_id,)
        ).fetchall()
        return [self._row_to_detection(row) for row in rows]

    @staticmethod
    def _build_query_by_time_sql(start: str, end: str) -> tuple[str, list[object]]:
        return (
            "SELECT * FROM frames WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp",
            [start, end],
        )

    def query_by_time(self, start: str, end: str) -> list[Frame]:
        """Frames with `start <= timestamp <= end` (inclusive both ends)."""
        sql, params = self._build_query_by_time_sql(start, end)
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_frame(row) for row in rows]

    def explain_query_by_time(self, start: str, end: str) -> list[str]:
        """`EXPLAIN QUERY PLAN` for the *exact* SQL `query_by_time` runs
        (same builder, so this can never drift from the real query) --
        used by scripts/benchmark.py and tests/test_frame_index.py to prove
        `idx_frames_timestamp` is actually used, not a full table scan."""
        sql, params = self._build_query_by_time_sql(start, end)
        return self._explain(sql, params)

    @staticmethod
    def _build_query_by_object_sql(
        label: str | None = None,
        color: str | None = None,
        make: str | None = None,
        model: str | None = None,
        vehicle_type: str | None = None,
        activity: str | None = None,
        zone: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if label is not None:
            clause, label_params = _resolve_label_clause(label)
            clauses.append(clause)
            params.extend(label_params)
        for column, value in (
            ("color", color),
            ("make", make),
            ("model", model),
            ("vehicle_type", vehicle_type),
            ("activity", activity),
            ("zone", zone),
        ):
            if value is not None:
                clauses.append(f"detections.{column} = ?")
                params.append(value)
        if start is not None:
            clauses.append("frames.timestamp >= ?")
            params.append(start)
        if end is not None:
            clauses.append("frames.timestamp <= ?")
            params.append(end)

        where = " AND ".join(clauses) if clauses else "1=1"
        sql = (
            "SELECT DISTINCT frames.* FROM frames "
            "JOIN detections ON detections.frame_id = frames.id "
            f"WHERE {where} ORDER BY frames.timestamp"
        )
        return sql, params

    def query_by_object(
        self,
        label: str | None = None,
        color: str | None = None,
        make: str | None = None,
        model: str | None = None,
        vehicle_type: str | None = None,
        activity: str | None = None,
        zone: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> list[Frame]:
        """Frames with at least one detection matching all given filters
        (all optional, AND-combined), optionally within [start, end].

        `label` is resolved semantically (see `_resolve_label_clause`):
        it matches the literal `label` column, `vehicle_type`, `make`, OR
        `model` -- so `label="truck"` finds a vehicle detection whose
        `vehicle_type` is "truck" even though its `label` column is
        "vehicle". The other filters remain plain equality.
        """
        sql, params = self._build_query_by_object_sql(
            label, color, make, model, vehicle_type, activity, zone, start, end
        )
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_frame(row) for row in rows]

    def explain_query_by_object(
        self,
        label: str | None = None,
        color: str | None = None,
        make: str | None = None,
        model: str | None = None,
        vehicle_type: str | None = None,
        activity: str | None = None,
        zone: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> list[str]:
        """`EXPLAIN QUERY PLAN` for the *exact* SQL `query_by_object` runs
        for these same filters (same builder -- see `explain_query_by_time`'s
        docstring for why this matters)."""
        sql, params = self._build_query_by_object_sql(
            label, color, make, model, vehicle_type, activity, zone, start, end
        )
        return self._explain(sql, params)

    @staticmethod
    def _build_search_text_sql(query: str) -> tuple[str, list[object]] | None:
        escaped = _escape_fts5_query(query)
        if not escaped:
            return None
        return (
            "SELECT frames.* FROM frames_fts "
            "JOIN frames ON frames.id = frames_fts.rowid "
            "WHERE frames_fts MATCH ? "
            "ORDER BY frames.timestamp",
            [escaped],
        )

    def search_text(self, query: str) -> list[Frame]:
        """Full-text search over each frame's description + detection
        fields (see `_build_fts_content`). Results are ordered
        chronologically (`frames.timestamp`), the same as every other
        query method here, not by FTS5's bm25 relevance ranking -- this
        project's queries are "which frames mention X," not "which frame
        is the single best match," so a consistent time order across
        `query_by_time`/`query_by_object`/`search_text` matters more than
        relevance ranking. See `_escape_fts5_query` and INDEXING_NOTES.md
        for how special characters in `query` are handled safely.
        """
        built = self._build_search_text_sql(query)
        if built is None:
            return []
        sql, params = built
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_frame(row) for row in rows]

    def explain_search_text(self, query: str) -> list[str]:
        """`EXPLAIN QUERY PLAN` for the *exact* SQL `search_text` runs for
        this query (same builder -- see `explain_query_by_time`'s docstring
        for why this matters). Returns `[]` for an empty/whitespace-only
        query, matching `search_text`'s own short-circuit."""
        built = self._build_search_text_sql(query)
        if built is None:
            return []
        sql, params = built
        return self._explain(sql, params)

    def _explain(self, sql: str, params: list[object]) -> list[str]:
        """`EXPLAIN QUERY PLAN <sql>` -- one formatted string per plan row,
        e.g. "SEARCH frames USING INDEX idx_frames_timestamp (...)" or
        "SCAN frames" (a full table scan). Shared by all three `explain_*`
        methods above."""
        rows = self._conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        return [row["detail"] for row in rows]

    def count_by_label(self) -> dict[str, int]:
        rows = self._conn.execute("SELECT label, COUNT(*) AS n FROM detections GROUP BY label").fetchall()
        return {row["label"]: row["n"] for row in rows}

    def max_frame_id(self) -> int | None:
        """Highest frame id currently persisted, or `None` if empty. Safe to
        use as a Pipeline resume watermark exactly because `transaction()`
        commits a chunk's frames/events/alerts together (see its docstring).
        """
        row = self._conn.execute("SELECT MAX(id) AS m FROM frames").fetchone()
        return row["m"] if row is not None and row["m"] is not None else None

    def get_events(
        self,
        start: str | None = None,
        end: str | None = None,
        entity_id: int | None = None,
    ) -> list[Event]:
        """Durable `events` rows matching the given optional filters (all
        AND-combined), ordered by insertion (`id`)."""
        clauses: list[str] = []
        params: list[object] = []
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(start)
        if end is not None:
            clauses.append("timestamp <= ?")
            params.append(end)
        if entity_id is not None:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        where = " AND ".join(clauses) if clauses else "1=1"
        rows = self._conn.execute(f"SELECT * FROM events WHERE {where} ORDER BY id", params).fetchall()
        return [self._row_to_event(row) for row in rows]

    def get_alerts(
        self,
        severity: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> list[Alert]:
        """Durable `alerts` rows matching the given optional filters (all
        AND-combined), ordered by insertion (`id`)."""
        clauses: list[str] = []
        params: list[object] = []
        if severity is not None:
            clauses.append("severity = ?")
            params.append(severity)
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(start)
        if end is not None:
            clauses.append("timestamp <= ?")
            params.append(end)
        where = " AND ".join(clauses) if clauses else "1=1"
        rows = self._conn.execute(f"SELECT * FROM alerts WHERE {where} ORDER BY id", params).fetchall()
        return [self._row_to_alert(row) for row in rows]

    # -- entities/entity_visits snapshot (Context Memory, Part 6) ---------

    def save_entities_snapshot(
        self, entities: list[dict[str, object]], visits: list[dict[str, object]]
    ) -> None:
        """Replace `entities`/`entity_visits` with the given snapshot rows,
        in one transaction. This is a full-replace snapshot (matching the
        in-RAM + periodic-snapshot persistence model in
        docs/ARCHITECTURE.md), not an incremental append. `id`s are
        inserted explicitly so a restored tracker's entity_id matches the
        id it was snapshotted with -- see EntityTracker.snapshot_to/
        restore_from in src/dsa/memory/context.py.
        """
        try:
            with self._conn:
                self._conn.execute("DELETE FROM entity_visits")
                self._conn.execute("DELETE FROM entities")
                for e in entities:
                    self._conn.execute(
                        "INSERT INTO entities "
                        "(id, label, color, make, model, vehicle_type, first_seen, last_seen, "
                        "occurrence_count, zones_visited, last_activity) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            e["id"],
                            e["label"],
                            e.get("color"),
                            e.get("make"),
                            e.get("model"),
                            e.get("vehicle_type"),
                            e["first_seen"],
                            e["last_seen"],
                            e["occurrence_count"],
                            e.get("zones_visited"),
                            e.get("last_activity"),
                        ),
                    )
                for v in visits:
                    self._conn.execute(
                        "INSERT INTO entity_visits (id, entity_id, start_ts, end_ts) VALUES (?, ?, ?, ?)",
                        (v["id"], v["entity_id"], v["start_ts"], v.get("end_ts")),
                    )
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def load_entities_snapshot(self) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        """Read back the full `entities`/`entity_visits` snapshot, each row
        as a plain dict keyed by column name (ordered by id)."""
        entity_rows = self._conn.execute("SELECT * FROM entities ORDER BY id").fetchall()
        visit_rows = self._conn.execute("SELECT * FROM entity_visits ORDER BY id").fetchall()
        return [dict(row) for row in entity_rows], [dict(row) for row in visit_rows]

    def save_alerts_snapshot(self, alerts: list[dict[str, object]]) -> None:
        """Replace `recent_alerts` with the given snapshot rows (full
        replace, one transaction) -- see EntityTracker.snapshot_to."""
        try:
            with self._conn:
                self._conn.execute("DELETE FROM recent_alerts")
                for a in alerts:
                    self._conn.execute(
                        "INSERT INTO recent_alerts "
                        "(id, timestamp, severity, rule, message, frame_id, entity_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (a["id"], a["timestamp"], a["severity"], a["rule"], a["message"], a["frame_id"], a.get("entity_id")),
                    )
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def load_alerts_snapshot(self) -> list[dict[str, object]]:
        """Read back the `recent_alerts` snapshot, ordered by id (insertion order)."""
        rows = self._conn.execute("SELECT * FROM recent_alerts ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def save_episode_digest_snapshot(self, entries: list[dict[str, object]], zone_counts: dict[str, int]) -> None:
        """Replace `episode_digest`/`episode_zone_counts` with the given
        snapshot (full-replace, one transaction) -- see
        EntityTracker.snapshot_to."""
        try:
            with self._conn:
                self._conn.execute("DELETE FROM episode_digest")
                for e in entries:
                    self._conn.execute(
                        "INSERT INTO episode_digest (id, description, zone, start_ts, end_ts, activity) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (e["id"], e["description"], e["zone"], e["start_ts"], e["end_ts"], e.get("activity")),
                    )
                self._conn.execute("DELETE FROM episode_zone_counts")
                for zone, count in zone_counts.items():
                    self._conn.execute(
                        "INSERT INTO episode_zone_counts (zone, count) VALUES (?, ?)", (zone, count)
                    )
        except sqlite3.Error as exc:
            raise FrameIndexError(str(exc)) from exc

    def load_episode_digest_snapshot(self) -> tuple[list[dict[str, object]], dict[str, int]]:
        """Read back the `episode_digest`/`episode_zone_counts` snapshot."""
        entries = [dict(row) for row in self._conn.execute("SELECT * FROM episode_digest ORDER BY id").fetchall()]
        counts = {row["zone"]: row["count"] for row in self._conn.execute("SELECT * FROM episode_zone_counts").fetchall()}
        return entries, counts

    # -- row <-> model conversion --------------------------------------------

    @staticmethod
    def _row_to_frame(row: sqlite3.Row) -> Frame:
        telemetry = Telemetry(
            timestamp=row["timestamp"],
            location=row["location"],
            lat=row["lat"],
            lon=row["lon"],
            altitude=row["altitude"],
            battery=row["battery"],
        )
        return Frame(
            frame_id=row["id"],
            timestamp=row["timestamp"],
            telemetry=telemetry,
            description=row["description"],
        )

    @staticmethod
    def _row_to_detection(row: sqlite3.Row) -> Detection:
        attributes: dict[str, str] = {}
        for column in _DETECTION_ATTR_COLUMNS:
            value = row[column]
            if value is not None:
                attributes[column] = value
        return Detection(label=row["label"], attributes=attributes, zone=row["zone"])

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        context = json.loads(row["context"]) if row["context"] is not None else None
        return Event(
            timestamp=row["timestamp"],
            frame_id=row["frame_id"],
            message=row["message"],
            entity_id=row["entity_id"],
            context=context,
        )

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> Alert:
        return Alert(
            timestamp=row["timestamp"],
            severity=row["severity"],
            rule=row["rule_triggered"],
            message=row["message"],
            frame_id=row["frame_id"],
            entity_id=row["entity_id"],
        )


class _FrameIndexBatch:
    """Handle yielded by `FrameIndex.transaction()`. Inserts without its
    own commit, so several calls share the one outer transaction."""

    def __init__(self, index: FrameIndex) -> None:
        self._index = index

    def add_frames(self, items: list[tuple[Frame, list[Detection]]]) -> None:
        for frame, detections in items:
            self._index._insert_frame(frame, detections)

    def add_events(self, events: list[Event]) -> None:
        self._index._insert_events(events)

    def add_alerts(self, alerts: list[Alert]) -> None:
        self._index._insert_alerts(alerts)
