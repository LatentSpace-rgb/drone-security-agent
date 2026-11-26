"""SQLite + FTS5 frame index: the searchable store of frames and their
detections (see docs/ARCHITECTURE.md and docs/INDEXING_NOTES.md).

`frame_id` is the `frames` table's primary key and is expected to be
unique *within one database* — the Simulator (see dsa.simulator) assigns
frame_ids sequentially per scenario file, so two different runs both
start at 1. This index is meant to hold one simulation run per database;
see INDEXING_NOTES.md.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import TracebackType

from dsa.models import Detection, Frame, Telemetry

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

-- Context Memory's bounded recent-alerts buffer (EntityTracker.
-- record_alerts/_recent_alerts), snapshotted alongside entities/
-- entity_visits so a restored tracker keeps its recent alert history too.
-- This is NOT the durable, append-only "alerts" store described in
-- docs/ARCHITECTURE.md's Storage Schema (that table isn't built yet) --
-- it's a small, bounded buffer, full-replaced on every snapshot.
CREATE TABLE IF NOT EXISTS recent_alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp  TEXT NOT NULL,
    severity   TEXT NOT NULL,
    rule       TEXT NOT NULL,
    message    TEXT NOT NULL,
    frame_id   INTEGER NOT NULL,
    entity_id  INTEGER REFERENCES entities(id)
);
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

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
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

    def query_by_time(self, start: str, end: str) -> list[Frame]:
        """Frames with `start <= timestamp <= end` (inclusive both ends)."""
        rows = self._conn.execute(
            "SELECT * FROM frames WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp",
            (start, end),
        ).fetchall()
        return [self._row_to_frame(row) for row in rows]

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
        (all optional, AND-combined), optionally within [start, end]."""
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (
            ("label", label),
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
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_frame(row) for row in rows]

    def search_text(self, query: str) -> list[Frame]:
        """Full-text search over each frame's description + detection
        fields (see `_build_fts_content`), ranked by bm25. See
        `_escape_fts5_query` and INDEXING_NOTES.md for how special
        characters in `query` are handled safely.
        """
        escaped = _escape_fts5_query(query)
        if not escaped:
            return []
        rows = self._conn.execute(
            "SELECT frames.* FROM frames_fts "
            "JOIN frames ON frames.id = frames_fts.rowid "
            "WHERE frames_fts MATCH ? "
            "ORDER BY bm25(frames_fts)",
            (escaped,),
        ).fetchall()
        return [self._row_to_frame(row) for row in rows]

    def count_by_label(self) -> dict[str, int]:
        rows = self._conn.execute("SELECT label, COUNT(*) AS n FROM detections GROUP BY label").fetchall()
        return {row["label"]: row["n"] for row in rows}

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
                        "(id, label, color, make, model, first_seen, last_seen, "
                        "occurrence_count, zones_visited, last_activity) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            e["id"],
                            e["label"],
                            e.get("color"),
                            e.get("make"),
                            e.get("model"),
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
