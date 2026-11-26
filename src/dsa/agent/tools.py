"""Agent tools (Part 8): thin, bounded wrappers over FrameIndex/
EntityTracker/AlertEngine. No raw SQL ever reaches an LLM -- every
function here takes typed keyword args and calls an existing
parameterized method (FrameIndex.query_by_object/search_text/get_alerts/
count_by_label, EntityTracker.restore_from). Every result is capped at
`max_results` and reports {"count", "truncated"} so a caller (the offline
formatter, or the LLM on the online path) always knows whether it's
seeing a partial result and must say so.
"""
from __future__ import annotations

from dsa.index.frame_index import FrameIndex
from dsa.memory.context import EntityTracker, TrackedEntity

_ROW_FIELDS = ("color", "make", "model", "vehicle_type", "activity", "identity")


def _detection_rows_for_frame(index: FrameIndex, frame) -> list[dict[str, object]]:
    rows = []
    for d in index.get_detections(frame.frame_id):
        row: dict[str, object] = {
            "frame_id": frame.frame_id,
            "timestamp": frame.timestamp,
            "zone": d.zone,
            "label": d.label,
        }
        for field in _ROW_FIELDS:
            row[field] = d.attributes.get(field)
        rows.append(row)
    return rows


def _matches_filters(row: dict[str, object], label: str | None, activities: list[str] | None, zone: str | None) -> bool:
    if label is not None:
        label_lower = label.lower()
        candidates = (row.get("label"), row.get("vehicle_type"), row.get("make"), row.get("model"))
        if not any(c is not None and str(c).lower() == label_lower for c in candidates):
            return False
    if activities is not None and row.get("activity") not in activities:
        return False
    if zone is not None and row.get("zone") != zone:
        return False
    return True


def _resolve_entity_for_row(entities: list[TrackedEntity], row: dict[str, object]) -> int | None:
    if row.get("label") != "vehicle":
        return None
    for e in entities:
        if e.standalone:
            continue
        if e.color == row.get("color") and e.make == row.get("make") and e.model == row.get("model"):
            return e.entity_id
    return None


def _wrapping_windows(start: str | None, end: str | None) -> list[tuple[str | None, str | None]]:
    """A single (start, end) window, unless it day-wraps (start > end,
    e.g. "last night" = 22:00:00..05:00:00), in which case two windows
    that together cover it: [start, 23:59:59] and [00:00:00, end].
    """
    if start is not None and end is not None and start > end:
        return [(start, "23:59:59"), ("00:00:00", end)]
    return [(start, end)]


def query_events(
    index: FrameIndex,
    start: str | None = None,
    end: str | None = None,
    label: str | None = None,
    activity: str | list[str] | None = None,
    zone: str | None = None,
    text: str | None = None,
    max_results: int = 20,
) -> dict[str, object]:
    """Sighted detections (frames + their matched detections), optionally
    filtered by time range/label/activity(ies)/zone, or by free-text
    search. `label` resolves semantically (label/vehicle_type/make/model,
    case-insensitive -- same rule as FrameIndex's own `_resolve_label_clause`).
    `activity` may be a single value or a list (e.g. the "suspicious
    activities" set); day-wrapping time windows (start > end) are
    automatically split into two sub-queries and merged.

    Each result row also carries `entity_id` when it could be resolved to
    a persistent (identifiable) vehicle identity via Context Memory, and
    `None` otherwise (persons, and vehicles with no identifying
    attribute, have no stable cross-sighting identity -- see
    docs/ARCHITECTURE.md). Returns
    {"count": int, "truncated": bool, "results": [row, ...][:max_results]}.
    """
    activities = [activity] if isinstance(activity, str) else activity
    rows: list[dict[str, object]] = []
    if text:
        for frame in index.search_text(text):
            if start is not None and frame.timestamp < start:
                continue
            if end is not None and frame.timestamp > end:
                continue
            for row in _detection_rows_for_frame(index, frame):
                if _matches_filters(row, label, activities, zone):
                    rows.append(row)
    else:
        for sub_start, sub_end in _wrapping_windows(start, end):
            sub_activities = activities if activities is not None else [None]
            for act in sub_activities:
                frames = index.query_by_object(label=label, activity=act, zone=zone, start=sub_start, end=sub_end)
                for frame in frames:
                    for row in _detection_rows_for_frame(index, frame):
                        if _matches_filters(row, label, activities, zone):
                            rows.append(row)

    seen: set[tuple[object, ...]] = set()
    deduped: list[dict[str, object]] = []
    for row in rows:
        key = (row["frame_id"], row["zone"], row["label"], row.get("color"), row.get("make"), row.get("model"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    deduped.sort(key=lambda r: (r["timestamp"], r["frame_id"]))

    entities = EntityTracker.restore_from(index).all_entities()
    for row in deduped:
        row["entity_id"] = _resolve_entity_for_row(entities, row)

    return {
        "count": len(deduped),
        "truncated": len(deduped) > max_results,
        "results": deduped[:max_results],
    }


def count_by_label(index: FrameIndex) -> dict[str, object]:
    """Detection counts per label (FrameIndex.count_by_label())."""
    return {"counts": index.count_by_label()}


def get_alerts(
    index: FrameIndex,
    severity: str | None = None,
    start: str | None = None,
    end: str | None = None,
    max_results: int = 20,
) -> dict[str, object]:
    """Durable alerts (FrameIndex.get_alerts()), day-wrap-aware like
    query_events. Returns {"count", "truncated", "results": [{timestamp,
    severity, rule, message, frame_id, entity_id}, ...][:max_results]}.
    """
    rows: list[dict[str, object]] = []
    for sub_start, sub_end in _wrapping_windows(start, end):
        for alert in index.get_alerts(severity=severity, start=sub_start, end=sub_end):
            rows.append(
                {
                    "timestamp": alert.timestamp,
                    "severity": alert.severity,
                    "rule": alert.rule,
                    "message": alert.message,
                    "frame_id": alert.frame_id,
                    "entity_id": alert.entity_id,
                }
            )
    seen: set[tuple[object, ...]] = set()
    deduped: list[dict[str, object]] = []
    for row in rows:
        key = (row["timestamp"], row["rule"], row["frame_id"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    deduped.sort(key=lambda r: (r["timestamp"], r["frame_id"]))
    return {
        "count": len(deduped),
        "truncated": len(deduped) > max_results,
        "results": deduped[:max_results],
    }


def _entity_description(e: TrackedEntity) -> str:
    return e.description()


def get_entity_history(index: FrameIndex, entity: int | str, max_results: int = 20) -> dict[str, object]:
    """Resolves `entity` (an int entity_id, or a description string like
    "the truck"/"blue ford f150", matched case-insensitively against
    description()/label/vehicle_type) via Context Memory, then -- for a
    persistent (identifiable) vehicle only -- re-queries FrameIndex for
    its full per-sighting activity timeline (what answers "when did it
    leave?": scan `sightings` for memory.yaml's leaving_activity value).
    A standalone (person/unidentified-vehicle) episode has no stable
    identity to re-query by, so its `sightings` is always empty -- that
    is a real, documented scope limit, not a bug: the caller must say so
    rather than claim a full history. Returns {"found": False} if
    nothing resolves.
    """
    tracker = EntityTracker.restore_from(index)
    found: TrackedEntity | None = None
    if isinstance(entity, int):
        found = tracker.get_entity(entity)
    else:
        term = str(entity).lower()
        for e in tracker.all_entities():
            if term in e.description().lower() or term == e.label or term == (e.vehicle_type or "").lower():
                found = e
                break

    if found is None:
        return {"found": False}

    sightings: list[dict[str, object]] = []
    if not found.standalone:
        frames = index.query_by_object(color=found.color, make=found.make, model=found.model)
        for frame in frames:
            for d in index.get_detections(frame.frame_id):
                if (
                    d.attributes.get("color") == found.color
                    and d.attributes.get("make") == found.make
                    and d.attributes.get("model") == found.model
                ):
                    sightings.append(
                        {
                            "frame_id": frame.frame_id,
                            "timestamp": frame.timestamp,
                            "zone": d.zone,
                            "activity": d.attributes.get("activity"),
                        }
                    )
        sightings.sort(key=lambda s: (s["timestamp"], s["frame_id"]))

    return {
        "found": True,
        "entity_id": found.entity_id,
        "description": _entity_description(found),
        "label": found.label,
        "standalone": found.standalone,
        "zones_visited": sorted(found.zones_visited),
        "visit_count": found.visit_count,
        "first_seen": found.first_seen,
        "last_seen": found.last_seen,
        "last_activity": found.last_activity,
        "truncated": len(sightings) > max_results,
        "sightings": sightings[:max_results],
    }


def summarize_day(index: FrameIndex) -> dict[str, object]:
    """Structured, already-bounded day summary (Context Memory's own
    bounded digest/live-episode windows, plus the full durable alerts
    table and detection counts). The offline formatter turns this into
    one deterministic paragraph; the online path hands this SAME dict to
    the LLM as a tool result and asks it to write the paragraph -- both
    paths grounded in identical facts, never independently sourced.
    """
    tracker = EntityTracker.restore_from(index)
    vehicles = [
        {
            "description": e.description(),
            "visit_count": e.visit_count,
            "zones_visited": sorted(e.zones_visited),
            "first_seen": e.first_seen,
            "last_seen": e.last_seen,
        }
        for e in tracker.all_entities()
        if not e.standalone
    ]
    episodes_live = [
        {
            "description": e.description(),
            "zone": ", ".join(sorted(e.zones_visited)) or "-",
            "start_ts": e.first_seen,
            "end_ts": e.last_seen,
            "activity": e.last_activity,
        }
        for e in tracker.all_entities()
        if e.standalone
    ]
    episode_digest = [
        {"description": d.description, "zone": d.zone, "start_ts": d.start_ts, "end_ts": d.end_ts, "activity": d.activity}
        for d in tracker.episode_digest()
    ]
    alerts = get_alerts(index, max_results=10_000)["results"]
    return {
        "vehicles": vehicles,
        "episodes_live": episodes_live,
        "episode_digest": episode_digest,
        "zone_counts": tracker.episode_zone_counts(),
        "alerts": alerts,
        "detection_counts": index.count_by_label(),
    }
