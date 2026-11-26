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


def _cache_key(
    image: Any,
    model_name: str,
    max_new_tokens: int,
    prompt: str,
    crop: tuple[float, float, float, float] | None = None,
    tiles: tuple[int, int] | None = None,
    tile_index: int | None = None,
) -> str:
    """sha256(image bytes + model_name + max_new_tokens + prompt + crop +
    tiles + tile_index) -- changing any model/generation/preprocessing
    setting invalidates the cache, not just a different image. `image` is
    always the full, untransformed frame -- crop/tiles/tile_index are
    hashed as their own values (not the sliced bytes), so the key can be
    computed without actually slicing the image, and each tile of a
    tiled image gets its own, independently cacheable entry.
    """
    hasher = hashlib.sha256()
    hasher.update(image.tobytes())
    hasher.update(model_name.encode("utf-8"))
    hasher.update(str(max_new_tokens).encode("utf-8"))
    hasher.update((prompt or "").encode("utf-8"))
    hasher.update(repr(crop).encode("utf-8"))
    hasher.update(repr(tiles).encode("utf-8"))
    hasher.update(repr(tile_index).encode("utf-8"))
    return hasher.hexdigest()


def _validate_crop(crop: tuple[float, float, float, float] | None) -> None:
    if crop is None:
        return
    x0, y0, x1, y1 = crop
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise VLMAnalyzerError(f"crop must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1, got {crop}")


def _apply_crop(image: Any, crop: tuple[float, float, float, float] | None) -> Any:
    """Crops `image` to the (x0, y0, x1, y1) rectangle, given as fractions
    of width/height -- plain array slicing, no cv2 needed. Returns `image`
    unchanged if `crop` is None."""
    if crop is None:
        return image
    x0, y0, x1, y1 = crop
    height, width = image.shape[:2]
    px0, py0 = int(x0 * width), int(y0 * height)
    px1, py1 = int(x1 * width), int(y1 * height)
    return image[py0:py1, px0:px1]


def _validate_tiles(tiles: tuple[int, int] | None) -> None:
    if tiles is None:
        return
    rows, cols = tiles
    if rows < 1 or cols < 1:
        raise VLMAnalyzerError(f"tiles must be (rows, cols) with both >= 1, got {tiles}")


def _split_tiles(image: Any, tiles: tuple[int, int]) -> list[Any]:
    """Splits `image` into `rows x cols` tiles (row-major order: row 0's
    tiles left to right, then row 1's, ...), plain array slicing. The
    last row/column absorbs any remainder pixels that don't divide evenly.
    """
    rows, cols = tiles
    height, width = image.shape[:2]
    row_h = height // rows
    col_w = width // cols
    pieces = []
    for r in range(rows):
        y0 = r * row_h
        y1 = height if r == rows - 1 else y0 + row_h
        for c in range(cols):
            x0 = c * col_w
            x1 = width if c == cols - 1 else x0 + col_w
            pieces.append(image[y0:y1, x0:x1])
    return pieces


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
        crop: tuple[float, float, float, float] | None = None,
        tiles: tuple[int, int] | None = None,
        max_new_tokens: int | None = None,
        rule_analyzer: RuleBasedAnalyzer | None = None,
        config_path: Path | None = None,
    ) -> None:
        """`prompt`: `None` uses config/vlm.yaml's default conditional
        prompt; `""` (empty string) explicitly requests *unconditional*
        captioning (no prompt at all) -- these are deliberately different,
        not the same "falsy" case, so `--no-prompt` can be distinguished
        from "didn't say." `crop`: `(x0, y0, x1, y1)` as fractions of
        width/height, applied before captioning; `None` means no crop.
        `tiles`: `(rows, cols)` -- splits the (cropped) image into a grid,
        captions each tile separately (each independently disk-cached),
        and joins the tile captions into one combined description for the
        existing rule extraction. `None` means no tiling (one caption for
        the whole frame, as before). `prompt`/`crop`/`tiles` are all part
        of the disk-cache key.
        """
        _validate_crop(crop)
        _validate_tiles(tiles)
        cfg = load_vlm_config(config_path)
        self._frame_source = frame_source
        self._model_name = model_name or cfg.model_name
        self._device = device or cfg.device
        self._prompt = prompt if prompt is not None else cfg.prompt
        self._crop = crop
        self._tiles = tiles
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

    def preload(self) -> None:
        """Loads the BLIP model/processor now, so a caller (e.g. the
        experiment harness) can measure model load time separately from
        per-frame inference latency, which a first-call-includes-load-time
        average would otherwise badly skew."""
        self._load_model()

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
        if self._prompt:
            inputs = self._processor(pil_image, self._prompt, return_tensors="pt").to(self._device)
        else:
            # unconditional captioning: BLIP's processor API takes no text
            # argument at all here, not an empty string
            inputs = self._processor(pil_image, return_tensors="pt").to(self._device)
        out = self._model.generate(**inputs, max_new_tokens=self._max_new_tokens)
        return self._processor.decode(out[0], skip_special_tokens=True)

    def _tile_pieces(self, image: Any) -> list[Any]:
        return _split_tiles(_apply_crop(image, self._crop), self._tiles)  # type: ignore[arg-type]

    def is_fully_cached(self, image: Any) -> bool:
        """True if `caption_raw_and_cleaned(image)` would be a full cache
        hit under the current prompt/crop/tiles settings -- no real model
        call needed at all. Used by the experiment harness to exclude a
        frame's latency from "warm" averages only when it's genuinely a
        fresh call, without duplicating this module's cache-key logic.
        """
        if self._tiles is None:
            key = _cache_key(image, self._model_name, self._max_new_tokens, self._prompt, self._crop, None, None)
            return key in self._cache
        pieces = self._tile_pieces(image)
        return all(
            _cache_key(image, self._model_name, self._max_new_tokens, self._prompt, self._crop, self._tiles, idx)
            in self._cache
            for idx in range(len(pieces))
        )

    def caption_raw_and_cleaned(self, image: Any) -> tuple[str, str]:
        """(raw, cleaned) captions for `image` -- a disk-cache hit skips
        the model entirely. `cleaned` is what `.caption()`/`.analyze()`
        actually use; `raw` exists for diagnosing caption/vocab mismatches
        (see scripts/compare_analyzers.py's failure examples). The cache
        key is computed from the full, untransformed image plus the crop/
        tiles settings themselves (see `_cache_key`); cropping/tiling is
        applied only once a key misses, right before actually calling the
        model. With `tiles` set, each tile is captioned (and cached)
        separately and the tiles' captions are joined with a space into
        one combined raw/cleaned description for the existing rule
        extraction -- "join tile captions into one description," not a
        structural change to how detections are produced downstream.
        """
        if self._tiles is None:
            key = _cache_key(image, self._model_name, self._max_new_tokens, self._prompt, self._crop, None, None)
            cached = self._cache.get(key)
            if cached is not None:
                return cached["raw"], cached["cleaned"]
            raw = self._generate_raw_caption(_apply_crop(image, self._crop))
            cleaned = clean_caption(raw)
            self._cache[key] = {"raw": raw, "cleaned": cleaned}
            self._save_cache()
            return raw, cleaned

        raws: list[str] = []
        cleaneds: list[str] = []
        for idx, piece in enumerate(self._tile_pieces(image)):
            key = _cache_key(image, self._model_name, self._max_new_tokens, self._prompt, self._crop, self._tiles, idx)
            cached = self._cache.get(key)
            if cached is not None:
                raw, cleaned = cached["raw"], cached["cleaned"]
            else:
                raw = self._generate_raw_caption(piece)
                cleaned = clean_caption(raw)
                self._cache[key] = {"raw": raw, "cleaned": cleaned}
                self._save_cache()
            raws.append(raw)
            cleaneds.append(cleaned)
        return " ".join(raws), " ".join(cleaneds)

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
