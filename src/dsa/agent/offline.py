"""Offline deterministic agent (Part 8): rule-based intent routing and
answer formatting over src/dsa/agent/tools.py, with no network and no
LangChain import at all -- this is the default, fully-tested path
(CLAUDE.md: offline-by-default). Every answer is built only from fields
the tools actually returned; an empty/not-found tool result always
produces an explicit "no matching ... found" answer, never a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from dsa.agent import tools
from dsa.agent.config import (
    AgentConfig,
    IntentsConfig,
    VocabTerms,
    load_alert_categories,
    load_leaving_activity,
    load_night_window,
)
from dsa.index.frame_index import FrameIndex
from dsa.memory.context import EntityTracker, TrackedEntity

_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
_BETWEEN_RE = re.compile(r"\bbetween\s+(\d{1,2}:\d{2}(?::\d{2})?)\s+and\s+(\d{1,2}:\d{2}(?::\d{2})?)\b")
_AT_RE = re.compile(r"\bat\s+(\d{1,2}:\d{2}(?::\d{2})?)\b")

# Words that don't carry object-noun meaning, for _attempted_label()'s
# "what did they probably mean?" heuristic below.
_STOPWORDS = frozenset(
    {
        "show", "all", "the", "a", "an", "me", "any", "of", "in", "at", "on", "is",
        "are", "there", "do", "we", "have", "has", "find", "list", "event", "events",
        "and", "or", "to", "for", "with",
    }
)


@dataclass
class RoutedAnswer:
    """One answer: the text, which tools were called (for transparency/
    testing), and whether the answer is "grounded" (cites only data that
    actually came back from a tool, or explicitly says nothing matched).
    """

    answer: str
    tool_calls: list[str] = field(default_factory=list)
    grounded: bool = True


@dataclass
class ConversationState:
    """Bounded multi-turn state: which entities the last query resolved
    to (for "it"/"that" follow-ups), and a capped (question, answer)
    history -- never raw tool output, so a long session can't grow
    unbounded.
    """

    last_entity_ids: list[int] = field(default_factory=list)
    last_query_had_unresolved_persons: bool = False
    history: list[tuple[str, str]] = field(default_factory=list)

    def record(self, question: str, answer: str, max_turns: int) -> None:
        self.history.append((question, answer))
        if len(self.history) > max_turns:
            del self.history[: len(self.history) - max_turns]


def _normalize_time(raw: str) -> str:
    m = _TIME_RE.match(raw)
    assert m is not None
    hour, minute, second = m.group(1), m.group(2), m.group(3) or "00"
    return f"{int(hour):02d}:{minute}:{second}"


def _extract_time_window(question_lower: str, intents_cfg: IntentsConfig, night_window: tuple[str, str]) -> tuple[str, str] | None:
    """Try, in order: "between X and Y", "at HH:MM" (a single point), then
    the fixed phrase table (config/agent_intents.yaml's time_phrases,
    where "last night"/"at night" pull the actual boundary from
    config/alert_rules.yaml's night_window rather than a second
    hardcoded definition of "night"). Returns None if no time phrase is
    recognized -- the caller then applies no time filter at all.
    """
    m = _BETWEEN_RE.search(question_lower)
    if m:
        return _normalize_time(m.group(1)), _normalize_time(m.group(2))

    m = _AT_RE.search(question_lower)
    if m:
        t = _normalize_time(m.group(1))
        return t, t

    for phrase, spec in intents_cfg.time_phrases.items():
        if phrase in question_lower:
            if spec.get("use_night_window"):
                return night_window
            return str(spec["start"]), str(spec["end"])

    return None


def _activity_synonym_map(vocab: VocabTerms) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for table in (vocab.person_activities, vocab.vehicle_activities):
        for canonical, synonyms in table.items():
            mapping[canonical] = canonical
            for syn in synonyms:
                mapping[syn] = canonical
    return mapping


def _word_in(term: str, text: str) -> bool:
    return re.search(r"\b" + re.escape(term.lower()) + r"\b", text) is not None


def _extract_slots(question_lower: str, vocab: VocabTerms) -> dict[str, str | None]:
    label: str | None = None
    for term in (*vocab.vehicle_keywords, *vocab.person_keywords, *vocab.makes_models):
        if _word_in(term, question_lower):
            label = term
            break

    zone: str | None = None
    for z in vocab.zone_names:
        if z.lower() in question_lower:
            zone = z
            break

    activity: str | None = None
    for term, canonical in _activity_synonym_map(vocab).items():
        if _word_in(term, question_lower):
            activity = canonical
            break

    severity: str | None = None
    for s in ("critical", "warning", "info"):
        if _word_in(s, question_lower):
            severity = s
            break

    return {"label": label, "zone": zone, "activity": activity, "severity": severity}


def _has_pronoun(question_lower: str, intents_cfg: IntentsConfig) -> bool:
    return any(_word_in(p, question_lower) for p in intents_cfg.pronouns)


def _classify_intent(question_lower: str, intents_cfg: IntentsConfig) -> str:
    for intent, phrases in intents_cfg.intents.items():
        if any(phrase in question_lower for phrase in phrases):
            return intent
    return "fallback"


_FALLBACK_TEXT = (
    "I'm not sure how to answer that. Try asking about alerts, a specific "
    "vehicle or person, a time range (e.g. \"last night\"), or a day summary."
)


def _describe_row(r: dict[str, object]) -> str:
    """Reuses TrackedEntity.description() itself (not a reimplementation
    of its fallback chain) so a row described here reads identically to
    how the same entity is described everywhere else (the pipeline's own
    event log, summary_text(), the digest). A prior version re-derived
    the same logic independently and got it wrong (printed "White
    delivering" instead of "White van delivering" for the 12:45 van,
    since it checked "any part present" instead of "make or model
    present" before falling back to vehicle_type) -- reusing the one real
    implementation instead of a second copy is the actual fix.
    """
    probe = TrackedEntity(
        entity_id=0,
        label=str(r["label"]),
        color=r.get("color"),
        make=r.get("make"),
        model=r.get("model"),
        vehicle_type=r.get("vehicle_type"),
    )
    return probe.description()


def _collapse_ranges(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Merges consecutive rows (by frame_id) that share the same
    description/activity/zone into one range entry -- the four separate
    00:01:00/00:02:00/00:03:00/00:04:00 loitering sightings become one
    "frames 2-5" range instead of four near-identical lines. `rows` is
    expected pre-sorted by (timestamp, frame_id), as every tool already
    returns it.
    """
    if not rows:
        return []
    groups: list[dict[str, object]] = []
    current = dict(rows[0])
    current["_start_frame"] = current["_end_frame"] = rows[0]["frame_id"]
    current["_start_ts"] = current["_end_ts"] = rows[0]["timestamp"]
    for row in rows[1:]:
        same_group = (
            _describe_row(row) == _describe_row(current)
            and row.get("activity") == current.get("activity")
            and row.get("zone") == current.get("zone")
            and row["frame_id"] == current["_end_frame"] + 1
        )
        if same_group:
            current["_end_frame"] = row["frame_id"]
            current["_end_ts"] = row["timestamp"]
        else:
            groups.append(current)
            current = dict(row)
            current["_start_frame"] = current["_end_frame"] = row["frame_id"]
            current["_start_ts"] = current["_end_ts"] = row["timestamp"]
    groups.append(current)
    return groups


def _format_event_rows(rows: list[dict[str, object]]) -> list[str]:
    """One human-readable, range-collapsed line per group of rows --
    shared by _format_events and the windowed "suspicious activity"
    formatter so both read consistently."""
    lines = []
    for g in _collapse_ranges(rows):
        desc = _describe_row(g)
        activity = g.get("activity") or "observed"
        if g["_start_frame"] == g["_end_frame"]:
            lines.append(f"{desc} {activity} at {g['zone']}, {g['_start_ts']} (frame {g['_start_frame']})")
        else:
            lines.append(
                f"{desc} {activity} at {g['zone']} {g['_start_ts']}-{g['_end_ts']}, "
                f"frames {g['_start_frame']}-{g['_end_frame']}"
            )
    return lines


def _format_events(result: dict[str, object]) -> str:
    rows = result["results"]
    if not rows:
        return "No matching events were found."
    parts = _format_event_rows(rows)
    prefix = f"Found {result['count']} matching event(s)"
    if result["truncated"]:
        prefix += f" (showing the first {len(rows)})"
    return prefix + ": " + "; ".join(parts) + "."


def _format_alerts(result: dict[str, object]) -> str:
    rows = result["results"]
    if not rows:
        return "No matching alerts were found."
    parts = [f"[{a['severity'].upper()}] {a['message']} ({a['timestamp']}, frame {a['frame_id']})" for a in rows]
    prefix = f"Found {result['count']} alert(s)"
    if result["truncated"]:
        prefix += f" (showing the first {len(rows)})"
    return prefix + ": " + "; ".join(parts) + "."


def _format_count(result: dict[str, object], label: str | None) -> str:
    counts: dict[str, int] = result["counts"]  # type: ignore[assignment]
    if not counts:
        return "No detections were recorded."
    if label and label in counts:
        return f"There are {counts[label]} '{label}' detection(s) recorded."
    if label:
        return f"No '{label}' detections were recorded (recorded labels: {', '.join(counts)})."
    parts = [f"{n} '{lbl}'" for lbl, n in counts.items()]
    return "Detection counts: " + ", ".join(parts) + "."


def _format_entity_history(result: dict[str, object], wants_leaving: bool, leaving_activity: str) -> str:
    if not result["found"]:
        return "I couldn't find that entity."
    desc = result["description"]
    if wants_leaving:
        if result["label"] != "vehicle" or result["standalone"]:
            return (
                f"{desc} has no 'leaving' time on record -- persons and unidentified "
                f"vehicles aren't tracked with a stable identity across sightings, "
                f"so I can't re-trace their movements. Last seen {result['last_activity'] or 'doing something unrecorded'} "
                f"at {result['last_seen']}."
            )
        leaving = next((s for s in reversed(result["sightings"]) if s.get("activity") == leaving_activity), None)
        if leaving:
            return f"{desc} left {leaving['zone']} at {leaving['timestamp']} (frame {leaving['frame_id']})."
        return (
            f"No recorded '{leaving_activity}' sighting for {desc}; last seen "
            f"{result['last_activity'] or 'unknown activity'} at {result['last_seen']}."
        )
    zones = ", ".join(result["zones_visited"]) or "-"
    return (
        f"{desc}: {result['visit_count']} visit(s) to {zones}, first seen {result['first_seen']}, "
        f"last seen {result['last_seen']} ({result['last_activity'] or 'unknown activity'})."
    )


def _split_by_category(alerts: list[dict[str, object]], categories: dict[str, str]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """(security, system) -- categories.get(rule, "security") defaults an
    unrecognized rule to "security" rather than silently hiding it."""
    security = [a for a in alerts if categories.get(str(a["rule"]), "security") != "system"]
    system = [a for a in alerts if categories.get(str(a["rule"]), "security") == "system"]
    return security, system


def _format_alert_rows(alerts: list[dict[str, object]]) -> list[str]:
    return [f"[{a['severity'].upper()}] {a['message']} ({a['timestamp']}, frame {a['frame_id']})" for a in alerts]


def _format_windowed_suspicious_activity(
    start: str, end: str, alerts: dict[str, object], events: dict[str, object], categories: dict[str, str]
) -> str:
    security, system = _split_by_category(alerts["results"], categories)
    parts = [f"Between {start} and {end}:"]
    if security:
        parts.append(f"{len(security)} security alert(s) were raised: " + "; ".join(_format_alert_rows(security)) + ".")
    else:
        parts.append("No security alerts were raised.")
    if events["results"]:
        parts.append("Notable activity: " + "; ".join(_format_event_rows(events["results"])) + ".")
    else:
        parts.append("No other suspicious activity was observed in that window.")
    if system:
        parts.append("System: " + "; ".join(_format_alert_rows(system)) + ".")
    return " ".join(parts)


def format_day_summary(result: dict[str, object], categories: dict[str, str]) -> str:
    """Builds the one-paragraph "video summary" from summarize_day()'s
    structured dict -- used by both `dsa summarize` and the offline
    "summary" intent with no time window. Security alerts and system
    (drone-health, e.g. battery) alerts are reported in separate
    sentences, never mixed into one undifferentiated list."""
    parts: list[str] = []
    vehicles = result["vehicles"]
    if vehicles:
        v_parts = [f"{v['description']} ({v['visit_count']} visit(s) to {', '.join(v['zones_visited']) or '-'})" for v in vehicles]
        parts.append("Vehicles observed: " + "; ".join(v_parts) + ".")

    episodes = result["episode_digest"] + result["episodes_live"]
    if episodes:
        e_parts = []
        for e in episodes:
            activity = f"{e['activity']} " if e.get("activity") else ""
            e_parts.append(f"{e['description']} {activity}in {e['zone']} from {e['start_ts']} to {e['end_ts']}")
        parts.append("Notable episodes: " + "; ".join(e_parts) + ".")

    security, system = _split_by_category(result["alerts"], categories)
    if security:
        shown = security[:5]
        suffix = " and more" if len(security) > len(shown) else ""
        parts.append(
            f"{len(security)} security alert(s) were raised, including: "
            + "; ".join(f"[{a['severity'].upper()}] {a['message']} ({a['timestamp']})" for a in shown)
            + suffix
            + "."
        )
    else:
        parts.append("No security alerts were raised.")
    if system:
        parts.append(
            "System: " + "; ".join(f"[{a['severity'].upper()}] {a['message']} ({a['timestamp']})" for a in system) + "."
        )

    return " ".join(parts) if parts else "No activity was recorded for this run."


def _attempted_label(question_lower: str) -> str | None:
    """A content word that looks like it was meant to be an object/label
    (e.g. "helicopter" in "show the helicopter events"), for an honest
    "I don't recognize that object" answer when no vocab term matched at
    all -- distinct from genuine gibberish, which still gets the generic
    fallback (see answer_offline's "fallback" branch, checked first).
    """
    words = re.findall(r"[a-z]+", question_lower)
    candidates = [w for w in words if w not in _STOPWORDS]
    return candidates[0] if candidates else None


def _format_unrecognized_object(question_lower: str, vocab: VocabTerms) -> str:
    attempted = _attempted_label(question_lower)
    if attempted:
        known = sorted(set(vocab.vehicle_keywords) | set(vocab.person_keywords))
        return f"No {attempted} events found; I don't recognize that object. Known objects: {', '.join(known)}."
    return "No filter recognized for that question -- which object, zone, or time range did you mean?"


def _resolve_label_to_entity_ids(index: FrameIndex, label: str) -> list[int]:
    label_lower = label.lower()
    ids: list[int] = []
    for e in EntityTracker.restore_from(index).all_entities():
        if e.standalone:
            continue
        if label_lower in e.description().lower() or label_lower == (e.vehicle_type or "").lower() or label_lower == e.label:
            ids.append(e.entity_id)
    return ids


def answer_offline(
    question: str,
    index: FrameIndex,
    state: ConversationState,
    agent_cfg: AgentConfig,
    intents_cfg: IntentsConfig,
    vocab: VocabTerms,
) -> RoutedAnswer:
    """The whole offline routing + formatting pipeline for one question."""
    q = question.strip()
    if not q:
        return RoutedAnswer(answer=_FALLBACK_TEXT, tool_calls=[], grounded=True)

    lower = q.lower()
    night_window = load_night_window()
    leaving_activity = load_leaving_activity()
    categories = load_alert_categories()
    slots = _extract_slots(lower, vocab)
    time_window = _extract_time_window(lower, intents_cfg, night_window)
    intent = _classify_intent(lower, intents_cfg)
    pronoun = _has_pronoun(lower, intents_cfg)

    if pronoun and not slots["label"]:
        intent = "history"

    if intent == "summary":
        if time_window:
            start, end = time_window
            alerts = tools.get_alerts(index, start=start, end=end, max_results=agent_cfg.max_tool_results)
            events = tools.query_events(
                index, start=start, end=end, activity=intents_cfg.suspicious_activities, max_results=agent_cfg.max_tool_results
            )
            return RoutedAnswer(
                answer=_format_windowed_suspicious_activity(start, end, alerts, events, categories),
                tool_calls=["get_alerts", "query_events"],
            )
        result = tools.summarize_day(index)
        return RoutedAnswer(answer=format_day_summary(result, categories), tool_calls=["summarize_day"])

    if intent == "alerts":
        start, end = time_window if time_window else (None, None)
        result = tools.get_alerts(index, severity=slots["severity"], start=start, end=end, max_results=agent_cfg.max_tool_results)
        return RoutedAnswer(answer=_format_alerts(result), tool_calls=["get_alerts"])

    if intent == "count":
        result = tools.count_by_label(index)
        return RoutedAnswer(answer=_format_count(result, slots["label"]), tool_calls=["count_by_label"])

    if intent == "history":
        wants_leaving = _word_in("leave", lower) or _word_in("left", lower)
        entity_ids: list[int] = []
        if slots["label"] and not pronoun:
            entity_ids = _resolve_label_to_entity_ids(index, slots["label"])
        elif pronoun:
            entity_ids = list(state.last_entity_ids)

        if not entity_ids:
            if pronoun and state.last_query_had_unresolved_persons:
                return RoutedAnswer(
                    answer=(
                        "The last matching results included persons or unidentified vehicles, which "
                        "have no stable identity across sightings -- I can't resolve 'it' to a specific "
                        "entity I can re-trace."
                    ),
                    tool_calls=[],
                )
            return RoutedAnswer(answer="I don't know which entity you mean -- try naming it directly.", tool_calls=[])

        if len(entity_ids) == 1:
            result = tools.get_entity_history(index, entity_ids[0], max_results=agent_cfg.max_tool_results)
            return RoutedAnswer(
                answer=_format_entity_history(result, wants_leaving, leaving_activity),
                tool_calls=["get_entity_history"],
            )

        answers = []
        for eid in entity_ids:
            result = tools.get_entity_history(index, eid, max_results=agent_cfg.max_tool_results)
            answers.append(_format_entity_history(result, wants_leaving, leaving_activity))
        return RoutedAnswer(
            answer=f"Multiple entities matched your last query ({len(entity_ids)}): " + " ".join(answers),
            tool_calls=["get_entity_history"] * len(entity_ids),
        )

    has_any_slot = any((slots["label"], slots["zone"], slots["activity"], time_window))

    # "fallback" intent with no recognized slot/time-window at all means
    # nothing in the question was understood -- say so without calling
    # any tool (there's nothing meaningful to query for).
    if intent == "fallback" and not has_any_slot:
        return RoutedAnswer(answer=_FALLBACK_TEXT, tool_calls=[])

    # An explicit "events"-style question ("show ...") with NO recognized
    # slot at all must not fall through to an unfiltered query_events
    # call, which would just dump every detection in the index -- say so
    # honestly instead, distinguishing a genuinely unrecognized object
    # word ("helicopter") from a plain "show events" with nothing named
    # at all (see _format_unrecognized_object).
    if intent == "events" and not has_any_slot:
        return RoutedAnswer(answer=_format_unrecognized_object(lower, vocab), tool_calls=[])

    # default: "events" intent with a real slot, or "fallback" that still
    # named something concrete (e.g. "where's the truck?" has no "show"/
    # "list"/"events" keyword but does have a label slot) -- query for it.
    start, end = time_window if time_window else (None, None)
    result = tools.query_events(
        index,
        start=start,
        end=end,
        label=slots["label"],
        activity=slots["activity"],
        zone=slots["zone"],
        max_results=agent_cfg.max_tool_results,
    )
    resolved_ids = sorted({r["entity_id"] for r in result["results"] if r.get("entity_id") is not None})
    state.last_entity_ids = resolved_ids
    state.last_query_had_unresolved_persons = any(r.get("entity_id") is None for r in result["results"])
    return RoutedAnswer(answer=_format_events(result), tool_calls=["query_events"])
