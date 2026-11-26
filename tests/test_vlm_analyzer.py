"""Tests for src/dsa/analyzer/vlm_analyzer.py. The default tests mock the
captioner entirely -- `_generate_raw_caption` is replaced per-test, so no
real model download or torch/transformers/PIL import ever happens. One
test marked `slow` attempts a real BLIP model load + caption, skipped via
`pytest.importorskip` unless VLM deps are actually installed (they
aren't, in this environment -- confirmed by the real skip below, not a
faked one).
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dsa.analyzer.vlm_analyzer import (
    DEFAULT_VLM_CONFIG_PATH,
    VLMAnalyzer,
    VLMAnalyzerError,
    _apply_crop,
    _cache_key,
    clean_caption,
    load_vlm_config,
)
from dsa.models import Frame, Telemetry


class _FakeImage:
    """A tiny stand-in for a numpy image array -- just needs `.tobytes()`
    for the cache key; doesn't need numpy installed."""

    def __init__(self, value: int) -> None:
        self.value = value

    def tobytes(self) -> bytes:
        return bytes([self.value]) * 12


class _FakeFrameSource:
    def __init__(self, images: dict[int, _FakeImage]) -> None:
        self._images = images

    def get_image(self, frame_id: int) -> _FakeImage:
        return self._images[frame_id]


def _frame(frame_id: int, timestamp: str = "12:00:00", location: str = "Garage") -> Frame:
    telemetry = Telemetry(timestamp=timestamp, location=location, lat=0.0, lon=0.0, altitude=0.0, battery=100.0)
    return Frame(frame_id=frame_id, timestamp=timestamp, telemetry=telemetry, description="")


def _mocked_analyzer(
    tmp_path: Path, images: dict[int, _FakeImage], raw_captions: dict[int, str] | None = None, **kwargs: object
) -> tuple[VLMAnalyzer, list[int]]:
    """A VLMAnalyzer whose model call is replaced with a scripted stand-in
    that records each call (to prove caching avoids repeat calls)."""
    calls: list[int] = []
    analyzer = VLMAnalyzer(_FakeFrameSource(images), cache_dir=tmp_path / "cache", **kwargs)

    def fake_generate(image: _FakeImage) -> str:
        calls.append(image.value)
        if raw_captions and image.value in raw_captions:
            return raw_captions[image.value]
        return f"a caption for image {image.value}"

    analyzer._generate_raw_caption = fake_generate  # type: ignore[method-assign]
    return analyzer, calls


def test_construction_needs_no_vlm_deps(tmp_path: Path) -> None:
    VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache")  # must not raise / import torch


# -- prompt: None (config default) vs "" (--no-prompt) are distinct ---------


def test_prompt_none_uses_config_default(tmp_path: Path) -> None:
    analyzer = VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache")
    assert analyzer._prompt == load_vlm_config().prompt


def test_prompt_empty_string_forces_unconditional(tmp_path: Path) -> None:
    analyzer = VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache", prompt="")
    assert analyzer._prompt == ""  # distinct from None -- not silently replaced by the config default


def test_generate_raw_caption_branches_on_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real (non-mocked) _generate_raw_caption must call the BLIP
    processor WITH the prompt text when conditional, and WITHOUT any text
    argument at all when unconditional -- not an empty-string text arg,
    which is a different BLIP processor code path."""
    np = pytest.importorskip("numpy")
    image = np.zeros((4, 4, 3), dtype="uint8")

    class _Inputs(dict):
        def to(self, device: str) -> "_Inputs":
            return self

    class _FakeProcessor:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def __call__(self, pil_image, *text, return_tensors=None):  # noqa: ANN001
            self.calls.append(text)
            return _Inputs()

        def decode(self, token_ids, skip_special_tokens=True):  # noqa: ANN001
            return "a caption"

    class _FakeModel:
        def generate(self, **kwargs: object) -> list[str]:
            return ["token0"]

    for prompt, expected_calls in [("a photo of", [("a photo of",)]), ("", [()])]:
        analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", prompt=prompt)
        monkeypatch.setattr(analyzer, "_load_model", lambda: None)
        fake_processor = _FakeProcessor()
        analyzer._processor = fake_processor
        analyzer._model = _FakeModel()
        analyzer._generate_raw_caption(image)
        assert fake_processor.calls == expected_calls


# -- crop ---------------------------------------------------------------------


def test_apply_crop_slices_by_fraction() -> None:
    np = pytest.importorskip("numpy")
    image = np.arange(100).reshape(10, 10, 1).astype("uint8")
    cropped = _apply_crop(image, (0.0, 0.0, 0.5, 0.5))
    assert cropped.shape[:2] == (5, 5)


def test_apply_crop_none_returns_unchanged() -> None:
    image = _FakeImage(1)
    assert _apply_crop(image, None) is image


def test_invalid_crop_rejected(tmp_path: Path) -> None:
    with pytest.raises(VLMAnalyzerError, match="crop must satisfy"):
        VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache", crop=(0.5, 0.0, 0.2, 1.0))


def test_crop_is_applied_before_generation(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((10, 10, 3), dtype="uint8")
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", crop=(0.0, 0.0, 0.5, 0.5))
    received_shapes = []
    analyzer._generate_raw_caption = lambda img: (received_shapes.append(img.shape), "caption")[1]  # type: ignore[method-assign]
    analyzer.caption(image)
    assert received_shapes == [(5, 5, 3)]


def test_cache_key_differs_by_crop() -> None:
    image = _FakeImage(9)
    key_no_crop = _cache_key(image, "model", 10, "prompt", None)
    key_with_crop = _cache_key(image, "model", 10, "prompt", (0.0, 0.0, 0.5, 0.5))
    assert key_no_crop != key_with_crop


# -- preload() (separates model-load time from inference latency) ----------


def test_preload_calls_load_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache")
    calls: list[int] = []
    monkeypatch.setattr(analyzer, "_load_model", lambda: calls.append(1))
    analyzer.preload()
    assert calls == [1]


# -- tiles ----------------------------------------------------------------


def test_invalid_tiles_rejected(tmp_path: Path) -> None:
    with pytest.raises(VLMAnalyzerError, match="tiles must be"):
        VLMAnalyzer(_FakeFrameSource({}), cache_dir=tmp_path / "cache", tiles=(0, 2))


def test_tiles_captions_each_tile_and_joins_descriptions(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((4, 4, 3), dtype="uint8")
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", tiles=(2, 2))
    seen_shapes: list[tuple[int, ...]] = []

    def fake_generate(img):  # noqa: ANN001
        seen_shapes.append(img.shape)
        return f"tile {len(seen_shapes)}"

    analyzer._generate_raw_caption = fake_generate  # type: ignore[method-assign]
    raw, cleaned = analyzer.caption_raw_and_cleaned(image)

    assert len(seen_shapes) == 4  # 2x2 -> 4 tiles, each captioned
    assert all(shape[:2] == (2, 2) for shape in seen_shapes)
    assert raw == "tile 1 tile 2 tile 3 tile 4"
    assert cleaned == raw  # no junk prefixes here, cleaning is a no-op


def test_tiles_each_tile_cached_independently(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((4, 4, 3), dtype="uint8")
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", tiles=(2, 1))
    calls: list[int] = []

    def fake_generate(img):  # noqa: ANN001
        calls.append(1)
        return f"tile {len(calls)}"

    analyzer._generate_raw_caption = fake_generate  # type: ignore[method-assign]
    analyzer.caption_raw_and_cleaned(image)
    assert len(calls) == 2  # 2 tiles, both real calls the first time

    analyzer.caption_raw_and_cleaned(image)
    assert len(calls) == 2  # second call: both tiles were cache hits


def test_is_fully_cached_tiles(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((4, 4, 3), dtype="uint8")
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", tiles=(2, 1))
    analyzer._generate_raw_caption = lambda img: "a tile caption"  # type: ignore[method-assign]

    assert analyzer.is_fully_cached(image) is False
    analyzer.caption_raw_and_cleaned(image)
    assert analyzer.is_fully_cached(image) is True


def test_is_fully_cached_whole_frame(tmp_path: Path) -> None:
    image = _FakeImage(3)
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache")
    analyzer._generate_raw_caption = lambda img: "a caption"  # type: ignore[method-assign]

    assert analyzer.is_fully_cached(image) is False
    analyzer.caption(image)
    assert analyzer.is_fully_cached(image) is True


def test_cache_key_differs_by_tiles_and_tile_index() -> None:
    image = _FakeImage(9)
    key_no_tiles = _cache_key(image, "model", 10, "prompt")
    key_tiles_2x2_idx0 = _cache_key(image, "model", 10, "prompt", None, (2, 2), 0)
    key_tiles_2x2_idx1 = _cache_key(image, "model", 10, "prompt", None, (2, 2), 1)
    key_tiles_3x2_idx0 = _cache_key(image, "model", 10, "prompt", None, (3, 2), 0)
    assert len({key_no_tiles, key_tiles_2x2_idx0, key_tiles_2x2_idx1, key_tiles_3x2_idx0}) == 4


def test_analyze_with_tiles_joins_into_rule_extractable_description(tmp_path: Path) -> None:
    """End to end: tiled captions join into one description that the
    existing rule extraction still parses correctly -- "VLM = captioner,
    rules = structured extraction" holds even when tiled."""
    np = pytest.importorskip("numpy")
    image = np.zeros((4, 4, 3), dtype="uint8")
    analyzer = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=tmp_path / "cache", tiles=(1, 2))
    tile_captions = ["Front yard quiet, no activity.", "Blue Ford F150 pulls into the garage."]
    calls = iter(tile_captions)
    analyzer._generate_raw_caption = lambda img: next(calls)  # type: ignore[method-assign]

    frame = _frame(1, timestamp="12:00:00", location="Garage")
    detections = analyzer.analyze(frame)
    assert frame.description == "Front yard quiet, no activity. Blue Ford F150 pulls into the garage."
    assert any(d.label == "vehicle" and d.attributes.get("make") == "Ford" for d in detections)


# -- caching ---------------------------------------------------------------


def test_caption_calls_model_once_then_caches(tmp_path: Path) -> None:
    image = _FakeImage(7)
    analyzer, calls = _mocked_analyzer(tmp_path, {1: image})
    first = analyzer.caption(image)
    second = analyzer.caption(image)
    assert first == second == "a caption for image 7"
    assert calls == [7]  # only one real call -- the second was a cache hit


def test_cache_key_includes_model_settings_not_just_image(tmp_path: Path) -> None:
    """Part 9 review request: cache key = sha256(image bytes + model_name
    + max_new_tokens + prompt) -- changing a setting must miss the cache
    even for the exact same image, not silently reuse a stale caption."""
    image = _FakeImage(3)
    cache_dir = tmp_path / "cache"
    calls: list[str] = []

    a1 = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=cache_dir, max_new_tokens=10)
    a1._generate_raw_caption = lambda img: (calls.append("a1"), "caption with 10 tokens")[1]  # type: ignore[method-assign]
    a1.caption(image)

    a2 = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=cache_dir, max_new_tokens=99)
    a2._generate_raw_caption = lambda img: (calls.append("a2"), "caption with 99 tokens")[1]  # type: ignore[method-assign]
    result = a2.caption(image)

    assert result == "caption with 99 tokens"
    assert calls == ["a1", "a2"]  # a2 did not reuse a1's entry


def test_caption_cache_persists_to_disk_across_instances(tmp_path: Path) -> None:
    image = _FakeImage(5)
    cache_dir = tmp_path / "cache"
    calls: list[int] = []

    a1 = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=cache_dir)
    a1._generate_raw_caption = lambda img: (calls.append(1), "first run caption")[1]  # type: ignore[method-assign]
    a1.caption(image)

    a2 = VLMAnalyzer(_FakeFrameSource({1: image}), cache_dir=cache_dir)  # fresh instance, same cache_dir
    a2._generate_raw_caption = lambda img: (calls.append(2), "should never be called")[1]  # type: ignore[method-assign]
    result = a2.caption(image)

    assert result == "first run caption"
    assert calls == [1]  # a2's (mocked) model was never actually called


# -- BLIP-base junk-prefix cleaning (Part 9 review request) -----------------


def test_clean_caption_strips_known_junk_prefix() -> None:
    assert clean_caption("arafed man standing near a gate") == "a man standing near a gate"
    assert clean_caption("a normal caption with no junk") == "a normal caption with no junk"


def test_clean_caption_never_returns_empty() -> None:
    assert clean_caption("arafed") == "arafed"  # stripping would leave nothing -- fall back to the original


def test_caption_raw_and_cleaned_both_available(tmp_path: Path) -> None:
    image = _FakeImage(1)
    analyzer, _ = _mocked_analyzer(tmp_path, {1: image}, raw_captions={1: "arafed truck parked outside"})
    raw, cleaned = analyzer.caption_raw_and_cleaned(image)
    assert raw == "arafed truck parked outside"
    assert cleaned == "a truck parked outside"
    assert analyzer.caption(image) == cleaned  # .caption() uses the cleaned version


# -- batching ---------------------------------------------------------------


def test_caption_batch_captions_each_image(tmp_path: Path) -> None:
    images = {1: _FakeImage(1), 2: _FakeImage(2)}
    analyzer, calls = _mocked_analyzer(tmp_path, images)
    results = analyzer.caption_batch([images[1], images[2]])
    assert results == ["a caption for image 1", "a caption for image 2"]
    assert calls == [1, 2]


# -- analyze(): caption becomes description, then real rule extraction -----


def test_analyze_delegates_cleaned_caption_to_rule_analyzer(tmp_path: Path) -> None:
    image = _FakeImage(30)
    analyzer, _ = _mocked_analyzer(
        tmp_path, {30: image}, raw_captions={30: "Blue Ford F150 pulls into the garage."}
    )
    frame = _frame(30, timestamp="12:00:00", location="Garage")
    detections = analyzer.analyze(frame)
    assert len(detections) == 1
    assert detections[0].label == "vehicle"
    assert detections[0].attributes["color"] == "blue"
    assert detections[0].attributes["make"] == "Ford"
    assert detections[0].attributes["model"] == "F150"
    assert detections[0].zone == "Garage"
    # the SAME frame object must carry the caption afterward -- Pipeline
    # persists this exact instance, not a copy (see tests/test_vlm_pipeline.py
    # for the real bug this caught: a copy's caption never reached storage)
    assert frame.description == "Blue Ford F150 pulls into the garage."


def test_analyze_cleans_a_junk_prefixed_caption_before_rule_extraction(tmp_path: Path) -> None:
    """A caption's junk prefix must not corrupt the rule-based extraction
    -- "arafed person standing near main gate" must still extract a
    person, same as it would without the artifact."""
    image = _FakeImage(2)
    analyzer, _ = _mocked_analyzer(
        tmp_path, {2: image}, raw_captions={2: "arafed person standing near main gate"}
    )
    frame = _frame(2, timestamp="00:01:00", location="Main Gate")
    detections = analyzer.analyze(frame)
    assert len(detections) == 1
    assert detections[0].label == "person"


# -- config -------------------------------------------------------------------


def test_default_vlm_config_loads() -> None:
    cfg = load_vlm_config()
    assert cfg.model_name == "Salesforce/blip-image-captioning-base"
    assert cfg.device == "cpu"


def test_malformed_vlm_config_missing_key_raises(tmp_path: Path) -> None:
    raw = yaml.safe_load(DEFAULT_VLM_CONFIG_PATH.read_text(encoding="utf-8"))
    del raw["model_name"]
    cfg_path = tmp_path / "vlm.yaml"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(VLMAnalyzerError, match="missing required key"):
        load_vlm_config(cfg_path)


def test_missing_vlm_config_file_raises() -> None:
    with pytest.raises(VLMAnalyzerError, match="cannot read file"):
        load_vlm_config(Path("does_not_exist.yaml"))


# -- real model, gated on VLM deps actually being installed -----------------


@pytest.mark.slow
def test_real_blip_model_captions_a_real_image(tmp_path: Path) -> None:
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    np = pytest.importorskip("numpy")

    image = np.zeros((64, 64, 3), dtype=np.uint8)
    source = _FakeFrameSource({1: image})
    analyzer = VLMAnalyzer(source, cache_dir=tmp_path / "cache")
    caption = analyzer.caption(image)
    assert isinstance(caption, str) and caption
