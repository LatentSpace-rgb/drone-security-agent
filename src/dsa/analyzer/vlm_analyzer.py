"""Optional BLIP-based VLM analyzer (Part 9): captions a real video
frame's image, then hands that caption to a real `RuleBasedAnalyzer` for
the actual label/color/activity/zone extraction -- "VLM = captioner,
rules = structured extraction," not a second, independent parser.
Implements the same `Analyzer` interface as the default rule-based path
(`analyze(frame) -> list[Detection]`), so it's a drop-in swap behind
`Pipeline` with nothing downstream changed.

`torch`/`transformers` (requirements-vlm.txt) are imported lazily, only
inside `_load_model()` -- importing this module, or constructing a
`VLMAnalyzer` and never calling `.caption()`/`.analyze()`, never requires
those packages to be installed. All default tests use a mocked captioner
and never trigger `_load_model()` at all.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from dsa.analyzer.base import Analyzer
from dsa.analyzer.rule_analyzer import RuleBasedAnalyzer
from dsa.models import Detection, Frame

DEFAULT_VLM_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "vlm.yaml"

# Known junk-token artifacts of Salesforce/blip-image-captioning-base's
# *unconditional* captioning mode (e.g. a caption literally starting
# "arafed man standing..."). Conditional captioning (VLMAnalyzer's
# `prompt`) already measurably reduces this; cleaning is a second,
# independent defense regardless of prompting.
_JUNK_PREFIXES = ("arafed", "araffe", "arafe", "arafied")


class VLMAnalyzerError(Exception):
    """Raised when config/vlm.yaml is malformed, or VLMAnalyzer is misused."""


class _VlmConfig:
    def __init__(self, raw: dict[str, Any], path: Path) -> None:
        try:
            self.model_name: str = str(raw["model_name"])
            self.device: str = str(raw["device"])
            self.prompt: str = str(raw["prompt"])
            self.max_new_tokens: int = int(raw["max_new_tokens"])
            self.cache_dir: str = str(raw["cache_dir"])
            self.default_fps: float = float(raw["default_fps"])
            self.default_max_frames: int = int(raw["default_max_frames"])
            self.default_downscale: float = float(raw["default_downscale"])
        except KeyError as exc:
            raise VLMAnalyzerError(f"{path}: missing required key {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise VLMAnalyzerError(f"{path}: invalid value ({exc})") from exc


def load_vlm_config(path: Path | None = None) -> _VlmConfig:
    path = path or DEFAULT_VLM_CONFIG_PATH
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VLMAnalyzerError(f"{path}: cannot read file ({exc})") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise VLMAnalyzerError(f"{path}: invalid YAML ({exc})") from exc
    if not isinstance(raw, dict):
        raise VLMAnalyzerError(f"{path}: top-level YAML must be a mapping")
    return _VlmConfig(raw, path)


def clean_caption(raw: str) -> str:
    """Strips a known BLIP-base junk-token prefix (see `_JUNK_PREFIXES`)
    from the start of a raw caption, re-adding a leading article if the
    remainder doesn't already have one (the junk token itself was
    grammatically standing in for one, e.g. "arafed man standing..." ->
    "a man standing..."). Never returns an empty string -- falls back to
    the original text if stripping would leave nothing.
    """
    cleaned = raw.strip()
    lowered = cleaned.lower()
    for junk in _JUNK_PREFIXES:
        if lowered.startswith(junk):
            remainder = cleaned[len(junk) :].strip()
            if remainder and not re.match(r"^(a|an|the)\b", remainder, flags=re.IGNORECASE):
                remainder = f"a {remainder}"
            cleaned = remainder
            break
    return cleaned or raw.strip()


def _cache_key(image: Any, model_name: str, max_new_tokens: int, prompt: str) -> str:
    """sha256(image bytes + model_name + max_new_tokens + prompt) --
    changing any of the model/generation settings invalidates the cache,
    not just a different image."""
    hasher = hashlib.sha256()
    hasher.update(image.tobytes())
    hasher.update(model_name.encode("utf-8"))
    hasher.update(str(max_new_tokens).encode("utf-8"))
    hasher.update(prompt.encode("utf-8"))
    return hasher.hexdigest()


class VLMAnalyzer(Analyzer):
    """Captions a video frame's image (BLIP, disk-cached) and delegates
    the caption to a real `RuleBasedAnalyzer` for structured extraction.

    `frame_source` must expose `get_image(frame_id) -> image` (see
    `dsa.video_source.VideoFrameSource`) -- `analyze(frame)` fetches
    `frame.frame_id`'s image from it. This only works correctly if the
    caller (e.g. `Pipeline`) consumes the frame source one frame at a
    time, analyzing each before advancing -- the exact assumption
    `VideoFrameSource.get_image()` itself enforces.
    """

    def __init__(
        self,
        frame_source: Any,
        cache_dir: str | Path | None = None,
        model_name: str | None = None,
        device: str | None = None,
        prompt: str | None = None,
        max_new_tokens: int | None = None,
        rule_analyzer: RuleBasedAnalyzer | None = None,
        config_path: Path | None = None,
    ) -> None:
        cfg = load_vlm_config(config_path)
        self._frame_source = frame_source
        self._model_name = model_name or cfg.model_name
        self._device = device or cfg.device
        self._prompt = prompt if prompt is not None else cfg.prompt
        self._max_new_tokens = max_new_tokens or cfg.max_new_tokens
        self._rule_analyzer = rule_analyzer or RuleBasedAnalyzer()
        self._cache_path = Path(cache_dir or cfg.cache_dir) / "captions_cache.json"
        self._cache = self._load_cache()
        self._processor: Any = None
        self._model: Any = None

    def _load_cache(self) -> dict[str, dict[str, str]]:
        if not self._cache_path.exists():
            return {}
        try:
            return json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_cache(self) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(json.dumps(self._cache), encoding="utf-8")

    def _load_model(self) -> None:
        if self._model is not None:
            return
        from transformers import BlipForConditionalGeneration, BlipProcessor  # lazy: requirements-vlm.txt

        self._processor = BlipProcessor.from_pretrained(self._model_name)
        self._model = BlipForConditionalGeneration.from_pretrained(self._model_name).to(self._device)

    def _generate_raw_caption(self, image: Any) -> str:
        from PIL import Image  # lazy: requirements-vlm.txt (pulled in by transformers/opencv)

        self._load_model()
        pil_image = Image.fromarray(image).convert("RGB")
        inputs = self._processor(pil_image, self._prompt, return_tensors="pt").to(self._device)
        out = self._model.generate(**inputs, max_new_tokens=self._max_new_tokens)
        return self._processor.decode(out[0], skip_special_tokens=True)

    def caption_raw_and_cleaned(self, image: Any) -> tuple[str, str]:
        """(raw, cleaned) captions for `image` -- a disk-cache hit skips
        the model entirely. `cleaned` is what `.caption()`/`.analyze()`
        actually use; `raw` exists for diagnosing caption/vocab mismatches
        (see scripts/compare_analyzers.py's failure examples)."""
        key = _cache_key(image, self._model_name, self._max_new_tokens, self._prompt)
        cached = self._cache.get(key)
        if cached is not None:
            return cached["raw"], cached["cleaned"]
        raw = self._generate_raw_caption(image)
        cleaned = clean_caption(raw)
        self._cache[key] = {"raw": raw, "cleaned": cleaned}
        self._save_cache()
        return raw, cleaned

    def caption(self, image: Any) -> str:
        """The cleaned caption for `image` (see `caption_raw_and_cleaned`)."""
        _, cleaned = self.caption_raw_and_cleaned(image)
        return cleaned

    def caption_batch(self, images: list[Any]) -> list[str]:
        """Captions several images, loading the model at most once --
        for the experiment harness's throughput measurement.
        `analyze()`/`.caption()` stay single-image so the live
        frame-by-frame Pipeline loop is unaffected; this is purely an
        extra capability for batched offline use."""
        return [self.caption(image) for image in images]

    def analyze(self, frame: Frame) -> list[Detection]:
        """Captions `frame`'s image and sets it as `frame.description` --
        mutated **in place** on the same object, not a copy, and
        deliberately so: `Pipeline` holds this exact `Frame` instance and
        persists it to `FrameIndex` right after calling `analyze()`, so a
        copy's caption would never reach storage (a real bug caught by
        this module's own Pipeline-integration test -- see
        tests/test_vlm_pipeline.py). `Frame` is an ordinary (non-frozen)
        pydantic model, so this is a supported mutation, not a hack.
        """
        image = self._frame_source.get_image(frame.frame_id)
        frame.description = self.caption(image)
        return self._rule_analyzer.analyze(frame)
