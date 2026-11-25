"""Rule-based Analyzer: parses Frame.description text into Detections.

Pure keyword/substring matching against config/vocab.yaml — no ML, fully
offline. It labels observed activity (e.g. "loitering") from language
alone; whether a given occurrence is alert-worthy (time of day, duration,
zone policy) is explicitly the Alert Engine's job in a later part, not
this one — see docs/ARCHITECTURE.md.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from dsa.analyzer.base import Analyzer
from dsa.models import Detection, Frame

DEFAULT_VOCAB_PATH = Path(__file__).resolve().parents[3] / "config" / "vocab.yaml"

_SENTENCE_OR_CONNECTOR_RE = re.compile(r"\s*(?:\.|!|\?|;|,| while | and )\s*", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z]+")


class AnalyzerConfigError(Exception):
    """Raised when config/vocab.yaml is missing or malformed."""


@dataclass
class _Vocab:
    person_keywords: list[str]
    vehicle_keywords: list[str]
    colors: list[str]
    makes_models: list[dict[str, str]]
    model_types: dict[str, str]
    identity_unknown_keywords: list[str]
    absence_phrases: list[str]
    person_activities: dict[str, list[str]]
    vehicle_activities: dict[str, list[str]]
    zone_names: list[str]
    zone_categories: dict[str, list[str]]
    split_prepositions: list[str]

    @property
    def vehicle_label_words(self) -> list[str]:
        words = list(self.vehicle_keywords)
        for pair in self.makes_models:
            words.append(pair["make"])
            words.append(pair["model"])
        return words

    @property
    def flat_fuzzy_vocab(self) -> list[str]:
        words: set[str] = set()
        words.update(w.lower() for w in self.person_keywords)
        words.update(w.lower() for w in self.vehicle_keywords)
        words.update(w.lower() for w in self.identity_unknown_keywords)
        for table in (self.person_activities, self.vehicle_activities):
            for phrases in table.values():
                for phrase in phrases:
                    if " " not in phrase:
                        words.add(phrase.lower())
        for pair in self.makes_models:
            words.add(pair["make"].lower())
            words.add(pair["model"].lower())
        for zone in self.zone_names:
            words.update(zone.lower().split())
        return sorted(words)


def _load_vocab(path: Path) -> _Vocab:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AnalyzerConfigError(f"{path}: cannot read file ({exc})") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise AnalyzerConfigError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise AnalyzerConfigError(f"{path}: top-level YAML must be a mapping")
    try:
        return _Vocab(
            person_keywords=raw["person_keywords"],
            vehicle_keywords=raw["vehicle_keywords"],
            colors=raw["colors"],
            makes_models=raw["makes_models"],
            model_types=raw["model_types"],
            identity_unknown_keywords=raw["identity_unknown_keywords"],
            absence_phrases=raw["absence_phrases"],
            person_activities=raw["person_activities"],
            vehicle_activities=raw["vehicle_activities"],
            zone_names=raw["zone_names"],
            zone_categories=raw["zone_categories"],
            split_prepositions=raw["split_prepositions"],
        )
    except KeyError as exc:
        raise AnalyzerConfigError(f"{path}: missing required key {exc}") from exc


def _zone_in_category(zone: str | None, category: str, vocab: _Vocab) -> bool:
    if zone is None:
        return False
    return zone in vocab.zone_categories.get(category, [])


@dataclass
class _OpenEntity:
    """Accumulates attributes for one entity across its merged segments."""

    label: str
    zone: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)

    def to_detection(self, fallback_zone: str, vocab: _Vocab) -> Detection:
        zone = self.zone or fallback_zone
        attributes = dict(self.attributes)
        if self.label == "person" and _zone_in_category(zone, "restricted", vocab):
            attributes["activity"] = "trespassing"
        return Detection(label=self.label, attributes=attributes, zone=zone)


def _word_boundary(phrase: str) -> re.Pattern[str]:
    return re.compile(r"\b" + re.escape(phrase.lower()) + r"\b")


class RuleBasedAnalyzer(Analyzer):
    """Default, offline Analyzer: keyword/substring matching against vocab.yaml."""

    def __init__(self, vocab_path: Path | None = None) -> None:
        self._vocab = _load_vocab(vocab_path or DEFAULT_VOCAB_PATH)

    def analyze(self, frame: Frame) -> list[Detection]:
        normalized = self._fuzzy_normalize(frame.description)
        coarse_segments = [s for s in _SENTENCE_OR_CONNECTOR_RE.split(normalized) if s.strip()]
        segments: list[str] = []
        for coarse in coarse_segments:
            segments.extend(self._split_dual_label(coarse))

        detections: list[Detection] = []
        open_entity: _OpenEntity | None = None
        for segment in segments:
            if self._is_absence(segment):
                continue
            label = self._detect_label(segment)
            if label is None:
                if open_entity is not None:
                    self._merge(open_entity, segment)
                continue
            if open_entity is None or open_entity.label != label:
                if open_entity is not None:
                    detections.append(open_entity.to_detection(frame.telemetry.location, self._vocab))
                open_entity = _OpenEntity(label=label)
            self._merge(open_entity, segment)

        if open_entity is not None:
            detections.append(open_entity.to_detection(frame.telemetry.location, self._vocab))
        return detections

    # -- segmentation --------------------------------------------------

    def _split_dual_label(self, segment: str) -> list[str]:
        """Split one segment that names two different-labeled entities
        with no sentence/connector between them (e.g. "...waving at a
        white delivery truck"), cutting at the nearest preposition before
        the second entity so its modifiers stay with it.
        """
        lower = segment.lower()
        triggers = self._find_label_triggers(lower)
        if len(triggers) < 2:
            return [segment]
        first_label = triggers[0][1]
        split_at = next((idx for idx, label in triggers[1:] if label != first_label), None)
        if split_at is None:
            return [segment]

        cut = split_at
        search_region = lower[:split_at]
        best_end = -1
        for prep in self._vocab.split_prepositions:
            for m in _word_boundary(prep).finditer(search_region):
                best_end = max(best_end, m.end())
        if best_end != -1:
            cut = best_end

        part1, part2 = segment[:cut].strip(), segment[cut:].strip()
        if not part1 or not part2:
            return [segment]
        return [part1] + self._split_dual_label(part2)

    def _find_label_triggers(self, lower_text: str) -> list[tuple[int, str]]:
        triggers: list[tuple[int, str]] = []
        for word in self._vocab.person_keywords:
            for m in _word_boundary(word).finditer(lower_text):
                triggers.append((m.start(), "person"))
        for word in self._vocab.vehicle_label_words:
            for m in _word_boundary(word).finditer(lower_text):
                triggers.append((m.start(), "vehicle"))
        triggers.sort(key=lambda t: t[0])
        return triggers

    # -- per-segment classification -------------------------------------

    def _is_absence(self, segment: str) -> bool:
        lower = segment.lower()
        return any(_word_boundary(phrase).search(lower) for phrase in self._vocab.absence_phrases)

    def _detect_label(self, segment: str) -> str | None:
        lower = segment.lower()
        if any(_word_boundary(w).search(lower) for w in self._vocab.person_keywords):
            return "person"
        if any(_word_boundary(w).search(lower) for w in self._vocab.vehicle_label_words):
            return "vehicle"
        return None

    def _merge(self, entity: _OpenEntity, segment: str) -> None:
        lower = segment.lower()

        for zone in self._vocab.zone_names:
            if _word_boundary(zone).search(lower):
                entity.zone = zone
                break

        if any(_word_boundary(w).search(lower) for w in self._vocab.identity_unknown_keywords):
            entity.attributes["identity"] = "unknown"

        if entity.label == "vehicle":
            for color in self._vocab.colors:
                if _word_boundary(color).search(lower):
                    entity.attributes["color"] = color
                    break
            for pair in self._vocab.makes_models:
                if _word_boundary(pair["make"]).search(lower):
                    entity.attributes["make"] = pair["make"]
                if _word_boundary(pair["model"]).search(lower):
                    entity.attributes["model"] = pair["model"]
            for surface_form, vehicle_type in self._vocab.model_types.items():
                if _word_boundary(surface_form).search(lower):
                    entity.attributes["vehicle_type"] = vehicle_type
                    break
            activity = self._match_activity(lower, self._vocab.vehicle_activities)
        else:
            activity = self._match_activity(lower, self._vocab.person_activities)

        if activity is not None:
            entity.attributes["activity"] = activity

    @staticmethod
    def _match_activity(lower_text: str, table: dict[str, list[str]]) -> str | None:
        for activity, phrases in table.items():
            for phrase in phrases:
                if _word_boundary(phrase).search(lower_text):
                    return activity
        return None

    # -- typo tolerance (difflib, stdlib) -------------------------------

    def _fuzzy_normalize(self, text: str, cutoff: float = 0.9, min_word_len: int = 5) -> str:
        # Short words need a length floor and a high cutoff: difflib's
        # ratio is unreliable on short strings ("an"~"van" and "for"~"ford"
        # both score 0.8+ despite being unrelated words), and even at
        # length 7 a real word can collide with a real vocab word
        # ("talking"~"walking" scores ~0.857). 0.9 clears the three typos
        # this analyzer is meant to tolerate (~0.91-0.96) while rejecting
        # both of those false corrections.
        flat_vocab = self._vocab.flat_fuzzy_vocab

        def replace(m: re.Match[str]) -> str:
            word = m.group(0)
            lower = word.lower()
            if lower in flat_vocab or len(lower) < min_word_len:
                return word
            close = difflib.get_close_matches(lower, flat_vocab, n=1, cutoff=cutoff)
            return close[0] if close else word

        return _WORD_RE.sub(replace, text)
