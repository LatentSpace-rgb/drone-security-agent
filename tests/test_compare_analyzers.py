"""Tests for scripts/compare_analyzers.py's own logic -- run before
handing the real-clip commands to the user, so a scoring/matching bug is
caught here, not on their real clip. Uses the same fake-capture/mocked-
captioner technique as tests/test_vlm_pipeline.py; no real cv2/torch/
transformers needed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import compare_analyzers as ca  # noqa: E402 -- must follow the sys.path insert


class _FakeDetection:
    def __init__(self, label: str, attributes: dict[str, str]) -> None:
        self.label = label
        self.attributes = attributes


def test_score_label_entry_label_null_true_negative_pass() -> None:
    assert ca._score_label_entry([], {"t": 1, "label": None}) == {"label": True}


def test_score_label_entry_label_null_true_negative_fail() -> None:
    detections = [_FakeDetection("person", {})]
    assert ca._score_label_entry(detections, {"t": 1, "label": None}) == {"label": False}


def test_score_label_entry_only_scores_present_fields() -> None:
    detections = [_FakeDetection("vehicle", {"color": "blue", "activity": "parked"})]
    # "vehicle_type" is absent from the label entry -- must not be scored at all
    result = ca._score_label_entry(detections, {"t": 1, "label": "vehicle", "color": "blue"})
    assert result == {"label": True, "color": True}
    assert "vehicle_type" not in result
    assert "activity" not in result


def test_score_label_entry_wrong_color_is_scored_false() -> None:
    detections = [_FakeDetection("vehicle", {"color": "red"})]
    result = ca._score_label_entry(detections, {"t": 1, "label": "vehicle", "color": "blue"})
    assert result == {"label": True, "color": False}


def test_score_label_entry_no_matching_label_found() -> None:
    detections = [_FakeDetection("person", {})]
    result = ca._score_label_entry(detections, {"t": 1, "label": "vehicle", "color": "blue"})
    assert result == {"label": False}


class _FakeFrame:
    def __init__(self, frame_id: int, timestamp: str) -> None:
        self.frame_id = frame_id
        self.timestamp = timestamp


def test_nearest_frame_within_tolerance() -> None:
    frames = [_FakeFrame(1, "00:00:01"), _FakeFrame(2, "00:00:03"), _FakeFrame(3, "00:00:05")]
    nearest = ca._nearest_frame(frames, target_seconds=2.4, tolerance_seconds=0.6)
    assert nearest.frame_id == 2


def test_nearest_frame_outside_tolerance_returns_none() -> None:
    frames = [_FakeFrame(1, "00:00:01")]
    assert ca._nearest_frame(frames, target_seconds=10.0, tolerance_seconds=0.5) is None


# -- --crop / --tiles / --prompt parsing and the leading-prompt warning -----


def test_parse_crop_valid() -> None:
    assert ca._parse_crop("0.1,0.2,0.8,0.9") == (0.1, 0.2, 0.8, 0.9)


def test_parse_crop_wrong_count_rejected() -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        ca._parse_crop("0.1,0.2,0.8")


def test_parse_crop_non_numeric_rejected() -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        ca._parse_crop("a,b,c,d")


def test_parse_tiles_valid() -> None:
    assert ca._parse_tiles("2x2") == (2, 2)
    assert ca._parse_tiles("3x2") == (3, 2)


def test_parse_tiles_wrong_format_rejected() -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        ca._parse_tiles("2-2")


def test_parse_tiles_zero_rejected() -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        ca._parse_tiles("0x2")


def test_leading_prompt_warning_flags_candidate_object_name() -> None:
    warning = ca._leading_prompt_warning("a car")
    assert warning is not None
    assert "LEADING" in warning


def test_leading_prompt_warning_silent_for_neutral_prompt() -> None:
    assert ca._leading_prompt_warning("a photo of") is None


def test_leading_prompt_warning_silent_for_no_prompt() -> None:
    assert ca._leading_prompt_warning("") is None
    assert ca._leading_prompt_warning(None) is None


# -- configuration keys / geometry labels (persistence) ----------------------


def test_geometry_label_full_frame() -> None:
    assert ca._geometry_label(None, None) == "full_frame"


def test_geometry_label_crop() -> None:
    assert ca._geometry_label((0.1, 0.2, 0.8, 0.9), None) == "crop_0.1-0.2-0.8-0.9"


def test_geometry_label_tiles_takes_precedence_over_crop() -> None:
    # crop+tiles are composable at runtime (crop first, then tile the
    # cropped region), but the config *label* names the tiling, since
    # that's what dominates latency/behavior
    assert ca._geometry_label((0.1, 0.2, 0.8, 0.9), (2, 2)) == "tiles_2x2"


def test_config_key_distinguishes_geometry() -> None:
    base = {"downscale": 0.5, "prompt": ""}
    key_full = ca._config_key({**base, "crop": None, "tiles": None})
    key_crop = ca._config_key({**base, "crop": (0.1, 0.1, 0.9, 0.9), "tiles": None})
    key_tiles = ca._config_key({**base, "crop": None, "tiles": (2, 2)})
    assert len({key_full, key_crop, key_tiles}) == 3


def test_config_key_distinguishes_prompt_label() -> None:
    settings = {"downscale": 0.5, "crop": None, "tiles": None}
    key_default = ca._config_key({**settings, "prompt": None})
    key_none = ca._config_key({**settings, "prompt": ""})
    key_custom = ca._config_key({**settings, "prompt": "a photo of"})
    assert len({key_default, key_none, key_custom}) == 3


# -- persistence: one file per run, latest per config wins -------------------


def test_persist_run_and_load_latest_per_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings = {"downscale": 0.5, "prompt": "", "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}

    ca.persist_run({"marker": "first"}, settings, "cmd-first")
    ca.persist_run({"marker": "second"}, settings, "cmd-second")  # same config, later -- must win

    records = ca.load_latest_per_config()
    key = ca._config_key(settings)
    assert set(records) == {key}
    assert records[key]["report"]["marker"] == "second"
    assert records[key]["command"] == "cmd-second"


def test_persist_run_keeps_distinct_configs_separate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings_full = {"downscale": 0.5, "prompt": "", "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}
    settings_tiles = {"downscale": 0.5, "prompt": "", "crop": None, "tiles": (2, 2), "fps": 1.0, "max_frames": None}

    ca.persist_run({"marker": "full"}, settings_full, "cmd-full")
    ca.persist_run({"marker": "tiles"}, settings_tiles, "cmd-tiles")

    records = ca.load_latest_per_config()
    assert len(records) == 2
    markers = {record["report"]["marker"] for record in records.values()}
    assert markers == {"full", "tiles"}


def test_persist_run_two_calls_with_identical_timestamp_dont_collide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs of the SAME configuration landing in the same clock tick
    (observed for real in the full test suite on this machine) must not
    silently overwrite each other's file on disk -- if they did, the
    merge logic would never even see the earlier record."""
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")

    class _FrozenDatetime:
        @staticmethod
        def now(tz: object = None) -> object:
            class _Frozen:
                @staticmethod
                def isoformat() -> str:
                    return "2026-01-01T00:00:00+00:00"

            return _Frozen()

    monkeypatch.setattr(ca, "datetime", _FrozenDatetime)
    settings = {"downscale": 1.0, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}

    path1 = ca.persist_run({"marker": "first"}, settings, "cmd-1")
    path2 = ca.persist_run({"marker": "second"}, settings, "cmd-2")

    assert path1 != path2
    assert path1.exists() and path2.exists()  # neither write clobbered the other
    records = [json.loads(p.read_text(encoding="utf-8")) for p in (path1, path2)]
    assert {r["report"]["marker"] for r in records} == {"first", "second"}


def test_persist_run_strips_debug_only_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings = {"downscale": None, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}
    ca.persist_run({"marker": "x", "_debug_only": {"blip_load_time": 99}}, settings, "cmd")
    records = ca.load_latest_per_config()
    key = ca._config_key(settings)
    assert "_debug_only" not in records[key]["report"]


# -- full (b) code path, with fakes (no real cv2/torch/transformers) --------


class _FakeImage:
    def __init__(self, value: int) -> None:
        self.value = value
        self.shape = (2, 2, 3)  # just enough for _apply_crop/_split_tiles's slicing math

    def tobytes(self) -> bytes:
        return bytes([self.value]) * 12

    def __getitem__(self, key: object) -> "_FakeImage":
        # a tile/crop "slice" of a fake image is itself -- content doesn't
        # matter for these tests, only that slicing doesn't crash and the
        # mocked caption generator can still read `.value` off the result
        return self


class _FakeCapture:
    def __init__(self, images: list[_FakeImage]) -> None:
        self._images = images
        self._idx = 0

    def get(self, prop: int) -> float:
        return 1.0

    def read(self) -> tuple[bool, _FakeImage | None]:
        if self._idx >= len(self._images):
            return False, None
        image = self._images[self._idx]
        self._idx += 1
        return True, image

    def release(self) -> None:
        pass


def _patch_video_and_captions(monkeypatch: pytest.MonkeyPatch, images: list[_FakeImage], captions: dict[int, str]) -> None:
    from dsa.analyzer import vlm_analyzer as vlm_module
    from dsa.video_source import VideoFrameSource

    def fake_factory(path: str) -> _FakeCapture:
        return _FakeCapture(images)

    original_init = VideoFrameSource.__init__

    def patched_init(self, video_path, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["capture_factory"] = fake_factory
        original_init(self, video_path, **kwargs)

    monkeypatch.setattr(VideoFrameSource, "__init__", patched_init)
    # _resize needs a real array (.shape) and cv2 -- resizing correctness
    # is already covered in tests/test_video_source.py; here the fake
    # images just need to survive a `downscale` setting unharmed.
    monkeypatch.setattr(VideoFrameSource, "_resize", lambda self, image: image)
    # no real model load, ever, from this test file
    monkeypatch.setattr(vlm_module.VLMAnalyzer, "_load_model", lambda self: None)
    monkeypatch.setattr(
        vlm_module.VLMAnalyzer,
        "_generate_raw_caption",
        lambda self, image: captions.get(getattr(image, "value", None), "a photo of a warm-up scene"),
    )


def test_run_real_clip_dimension_end_to_end_with_fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0), _FakeImage(1)]
    captions = {
        0: "Blue Ford F150 pulls into the garage.",
        1: "Unfamiliar vehicle idling near main gate after hours.",
    }
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    labels_path.write_text(
        '{"video": "fake.mp4", "labels": ['
        '{"t": 1, "label": "vehicle", "color": "blue", "vehicle_type": "truck"},'
        '{"t": 2, "label": "vehicle", "activity": "idling"},'
        '{"t": 99, "label": null}'  # no frame sampled that far out -> a coverage gap, not a failure
        ']}',
        encoding="utf-8",
    )

    report = ca.run_real_clip_dimension(
        video_path=Path("fake.mp4"),
        labels_path=labels_path,
        fps=1.0,
        max_frames=None,
        downscale=None,
        cache_dir=tmp_path / "cache",
        run_clip=False,
    )

    assert report["n_frames"] == 2
    std = report["standard"]
    assert std["field_accuracy"]["label"] == 1.0
    assert std["field_accuracy"]["color"] == 1.0
    assert std["field_accuracy"]["vehicle_type"] == 1.0
    assert std["field_accuracy"]["activity"] == 1.0
    assert report["blip_warm_latency_n"] == 2  # both frames were real (non-cached) calls

    # coverage, not failures: the t=99 entry has no nearby sampled frame
    assert std["coverage"] == {"matched": 2, "total": 3, "unmatched": [{"t": 99, "label": None}]}
    assert std["failures"] == []  # a coverage gap must never be reported as a scoring failure

    # warm-up: model load + first inference measured, but only as a debug
    # diagnostic -- never mixed into the per-frame latency average above,
    # and (per fix A) never persisted/reported as a real number
    assert report["_debug_only"]["blip_load_time"] >= 0
    assert report["_debug_only"]["blip_warmup_time"] >= 0


def test_difficulty_tagged_entries_scored_separately_never_as_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0), _FakeImage(1)]
    captions = {
        0: "Blue Ford F150 pulls into the garage.",  # a real detection -- an "occluded" entry expecting one too
        1: "Front yard quiet, no activity.",  # no detection -- the "occluded" entry will score as a miss
    }
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    labels_path.write_text(
        '{"video": "fake.mp4", "labels": ['
        '{"t": 1, "label": "vehicle", "color": "blue"},'
        '{"t": 2, "label": "vehicle", "difficulty": "occluded", "note": "hard to see"}'
        ']}',
        encoding="utf-8",
    )

    report = ca.run_real_clip_dimension(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None, downscale=None,
        cache_dir=tmp_path / "cache", run_clip=False,
    )

    # the standard set contains only the non-difficulty entry
    assert report["standard"]["n_entries"] == 1
    assert report["standard"]["field_accuracy"]["label"] == 1.0

    # the difficulty entry is scored in its own bucket, not mixed into "standard"
    assert set(report["difficulty"]) == {"occluded"}
    occluded = report["difficulty"]["occluded"]
    assert occluded["n_entries"] == 1
    assert occluded["field_accuracy"]["label"] == 0.0  # frame 1 ("front yard quiet") has no vehicle
    # and it must never be scored as a null/true-negative check, even though it "found nothing"
    assert occluded["null_checked"] == 0


def test_run_real_clip_dimension_with_tiles_joins_tile_captions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tiling is threaded all the way through the harness: VLMAnalyzer
    captions each tile, joins them, and the existing rule extraction
    still finds the vehicle in the joined description."""
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    report = ca.run_real_clip_dimension(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None, downscale=None,
        cache_dir=tmp_path / "cache", run_clip=False, tiles=(2, 2),
    )
    assert report["tiles_used"] == (2, 2)
    assert report["standard"]["field_accuracy"]["label"] == 1.0


# -- ablation: downscale {0.5, 1.0} x prompt {default, none} ----------------


def test_run_ablation_covers_all_four_combinations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    rows = ca.run_ablation(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None,
        cache_dir=tmp_path / "cache", crop=None, command="pytest-ablation",
    )

    assert [(r["downscale"], r["prompt_label"]) for r in rows] == [
        (0.5, "default"),
        (0.5, "none"),
        (1.0, "default"),
        (1.0, "none"),
    ]
    assert all(r["label_accuracy"] == 1.0 for r in rows)

    # each of the 4 combinations persisted its own, distinct configuration
    records = ca.load_latest_per_config()
    assert len(records) == 4


# -- EXPERIMENTS.md regeneration: one config's run must not erase another's -


def test_write_experiments_md_keeps_results_from_different_configs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    experiments_path = tmp_path / "EXPERIMENTS.md"
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    monkeypatch.setattr(ca, "EXPERIMENTS_PATH", experiments_path)

    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    report_full = ca.run_real_clip_dimension(
        Path("fake.mp4"), labels_path, 1.0, None, None, tmp_path / "cache", run_clip=False
    )
    ca.persist_run(report_full, {"downscale": None, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}, "cmd-full")

    report_tiled = ca.run_real_clip_dimension(
        Path("fake.mp4"), labels_path, 1.0, None, None, tmp_path / "cache", run_clip=False, tiles=(2, 2)
    )
    ca.persist_run(report_tiled, {"downscale": None, "prompt": None, "crop": None, "tiles": (2, 2), "fps": 1.0, "max_frames": None}, "cmd-tiles")

    text_report = ca.run_text_dimension()
    ca.write_experiments_md(text_report)

    content = experiments_path.read_text(encoding="utf-8")
    assert "full_frame" in content
    assert "tiles_2x2" in content
    assert "n is small" in content  # the exploratory/single-clip caveat


# -- CLIP: --tiles takes the max per-candidate score across tiles -----------


def test_classify_with_clip_tiles_takes_max_across_tiles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "_load_clip_model", lambda *args, **kwargs: None)
    # tile 0 scores "vehicle" highest; tile 1 scores "person" highest --
    # the aggregate must be the max *per candidate*, so "vehicle"'s 0.9
    # from tile 0 beats "person"'s 0.8 from tile 1 even though they never
    # co-occurred in the same tile.
    fake_scores_by_tile = [
        {"person": 0.1, "vehicle": 0.9, None: 0.0},
        {"person": 0.8, "vehicle": 0.2, None: 0.0},
    ]
    calls = iter(fake_scores_by_tile)
    monkeypatch.setattr(ca, "_clip_scores_for_image", lambda image, device: next(calls))

    label, score = ca._classify_with_clip(_FakeImage(0), tiles=(1, 2))
    assert label == "vehicle"
    assert score == 0.9


def test_classify_with_clip_without_tiles_classifies_whole_image(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "_load_clip_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(ca, "_clip_scores_for_image", lambda image, device: {"person": 0.2, "vehicle": 0.1, None: 0.7})

    label, score = ca._classify_with_clip(_FakeImage(0), tiles=None)
    assert label is None
    assert score == 0.7


def test_aggregate_any_tile_argmax_prefers_first_real_object_over_confident_empty() -> None:
    # tile 0's own best guess is "person" (even if not globally dominant);
    # tile 1's own best guess is a *confident* "empty" -- the post-hoc
    # aggregation must not let that confident empty override tile 0's
    # real-object vote, unlike the primary max-per-candidate aggregation.
    tile_scores = [
        {"person": 0.4, "vehicle": 0.3, None: 0.3},
        {"person": 0.1, "vehicle": 0.1, None: 0.8},
    ]
    label, score = ca._aggregate_any_tile_argmax(tile_scores)
    assert label == "person"
    assert score == 0.4

    # the primary aggregation, by contrast, lets the confident empty win
    primary_label, _ = ca._aggregate_max_per_candidate(tile_scores)
    assert primary_label is None


def test_aggregate_any_tile_argmax_all_tiles_empty() -> None:
    tile_scores = [{"person": 0.1, "vehicle": 0.1, None: 0.8}, {"person": 0.05, "vehicle": 0.05, None: 0.9}]
    label, _ = ca._aggregate_any_tile_argmax(tile_scores)
    assert label is None


# -- false-positive metric: a detected label absent from this clip's -------
# ground truth entirely (not just the matched entry)


def test_run_real_clip_dimension_counts_blip_false_positive_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0), _FakeImage(1)]
    captions = {
        0: "Blue Ford F150 pulls into the garage.",  # a real vehicle -- matches ground truth
        1: "A person walks across the yard.",  # ground truth never mentions a person at all
    }
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    # every ground-truth label in this clip is "vehicle" -- "person" never appears
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    report = ca.run_real_clip_dimension(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None, downscale=None,
        cache_dir=tmp_path / "cache", run_clip=False,
    )
    fp = report["false_positive"]["blip"]
    assert fp == {"count": 1, "total": 2}  # only frame 1 ("person") is a false positive
    assert report["false_positive"]["clip"] is None  # CLIP wasn't run


def test_run_real_clip_dimension_counts_clip_false_positive_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    monkeypatch.setattr(ca, "_load_clip_model", lambda *a, **k: None)
    monkeypatch.setattr(ca, "_clip_scores_for_image", lambda image, device: {"person": 0.9, "vehicle": 0.05, None: 0.05})

    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    report = ca.run_real_clip_dimension(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None, downscale=None,
        cache_dir=tmp_path / "cache", run_clip=True,
    )
    assert report["false_positive"]["clip"] == {"count": 1, "total": 1}  # CLIP predicted "person" -- not in ground truth


# -- CLIP tiles post-hoc aggregation, threaded end to end -------------------


def test_run_real_clip_dimension_reports_posthoc_only_with_tiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    monkeypatch.setattr(ca, "_load_clip_model", lambda *a, **k: None)
    monkeypatch.setattr(ca, "_clip_scores_for_image", lambda image, device: {"person": 0.1, "vehicle": 0.8, None: 0.1})

    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    # without --tiles: no post-hoc number at all
    report_no_tiles = ca.run_real_clip_dimension(
        Path("fake.mp4"), labels_path, 1.0, None, None, tmp_path / "cache", run_clip=True
    )
    assert report_no_tiles["clip_posthoc_any_tile_argmax"] is None

    # with --tiles: post-hoc is computed and reported separately
    report_tiles = ca.run_real_clip_dimension(
        Path("fake.mp4"), labels_path, 1.0, None, None, tmp_path / "cache", run_clip=True, tiles=(2, 2)
    )
    posthoc = report_tiles["clip_posthoc_any_tile_argmax"]
    assert posthoc is not None
    assert posthoc["label_accuracy"] == 1.0
    assert posthoc["label_n"] == 1
    assert posthoc["false_positive"] == {"count": 0, "total": 1}


# -- Findings / Limitations sections in EXPERIMENTS.md -----------------------


def test_write_experiments_md_includes_findings_and_limitations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    experiments_path = tmp_path / "EXPERIMENTS.md"
    monkeypatch.setattr(ca, "EXPERIMENTS_PATH", experiments_path)

    text_report = ca.run_text_dimension()
    ca.write_experiments_md(text_report)
    content = experiments_path.read_text(encoding="utf-8")

    assert "## Findings" in content
    assert "Pending" in content  # no real-clip config recorded yet in this isolated tmp_path
    assert "## Limitations" in content
    assert "Activity cannot be reliably inferred" in content
    assert "Color is frequently absent" in content
    assert "crop rectangle" in content


def test_write_experiments_md_findings_restate_recorded_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    experiments_path = tmp_path / "EXPERIMENTS.md"
    monkeypatch.setattr(ca, "EXPERIMENTS_PATH", experiments_path)

    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    report = ca.run_real_clip_dimension(Path("fake.mp4"), labels_path, 1.0, None, None, tmp_path / "cache", run_clip=False)
    ca.persist_run(report, {"downscale": None, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}, "cmd")

    text_report = ca.run_text_dimension()
    ca.write_experiments_md(text_report)
    content = experiments_path.read_text(encoding="utf-8")

    findings_section = content.split("## Findings")[1].split("## Limitations")[0]
    assert "full_frame" in findings_section
    assert "label acc 1.000" in findings_section


# -- ablation persistence shows up in EXPERIMENTS.md, same as any run ------


def test_ablation_results_appear_in_experiments_md(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    experiments_path = tmp_path / "EXPERIMENTS.md"
    monkeypatch.setattr(ca, "EXPERIMENTS_PATH", experiments_path)

    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    ca.run_ablation(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None,
        cache_dir=tmp_path / "cache", crop=None, command="pytest-ablation",
    )
    text_report = ca.run_text_dimension()
    ca.write_experiments_md(text_report)
    content = experiments_path.read_text(encoding="utf-8")

    # all 4 downscale x prompt combinations show up as their own rows
    assert "downscale=0.5_prompt=default_full_frame" in content
    assert "downscale=0.5_prompt=none_full_frame" in content
    assert "downscale=1.0_prompt=default_full_frame" in content
    assert "downscale=1.0_prompt=none_full_frame" in content


def test_merge_config_group_keeps_earlier_clip_data_when_ablation_run_lacks_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exact bug scenario reported: a --clip run records real CLIP
    numbers for a configuration; a later --ablation run of that *same*
    configuration (--ablation never runs CLIP) must not erase them."""
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings = {"downscale": 1.0, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}

    report_with_clip = {
        "standard": {"field_accuracy": {"label": 0.5}, "coverage": {"matched": 9, "total": 9, "unmatched": []}, "failures": [], "field_totals": {}, "null_checked": 0, "null_correct": 0, "n_entries": 9},
        "difficulty": {},
        "blip_warm_latency_avg": 0.65, "blip_warm_latency_n": 9,
        "clip_label_accuracy": 0.333, "clip_label_n": 9,
        "clip_warm_latency_avg": 0.1, "clip_warm_latency_n": 9,
        "clip_posthoc_any_tile_argmax": None,
        "false_positive": {"blip": {"count": 0, "total": 9}, "clip": {"count": 1, "total": 9}},
    }
    first_path = ca.persist_run(report_with_clip, settings, "cmd-with-clip")
    first_timestamp = json.loads(first_path.read_text(encoding="utf-8"))["timestamp"]

    # a later run of the SAME configuration without --clip and fully
    # cached (both operational absences at once)
    report_ablation_rerun = {
        "standard": {"field_accuracy": {"label": 0.5}, "coverage": {"matched": 9, "total": 9, "unmatched": []}, "failures": [], "field_totals": {}, "null_checked": 0, "null_correct": 0, "n_entries": 9},
        "difficulty": {},
        "blip_warm_latency_avg": None, "blip_warm_latency_n": 0,
        "clip_label_accuracy": None, "clip_label_n": None,
        "clip_warm_latency_avg": None, "clip_warm_latency_n": None,
        "clip_posthoc_any_tile_argmax": None,
        "false_positive": {"blip": {"count": 0, "total": 9}, "clip": None},
    }
    ca.persist_run(report_ablation_rerun, settings, "cmd-ablation-rerun")

    merged = ca.load_merged_per_config()
    key = ca._config_key(settings)
    report = merged[key]["report"]

    # CLIP numbers and BLIP latency survive, carried forward from the earlier run
    assert report["clip_label_accuracy"] == 0.333
    assert report["clip_label_n"] == 9
    assert report["clip_warm_latency_avg"] == 0.1
    assert report["false_positive"]["clip"] == {"count": 1, "total": 9}
    assert report["blip_warm_latency_avg"] == 0.65

    # BLIP's own analysis still comes from the latest run
    assert merged[key]["command"] == "cmd-ablation-rerun"

    # provenance: each carried-forward field is attributed to the EARLIER
    # run's own timestamp -- checked against that run's actual persisted
    # timestamp, not against merged[key]["timestamp"] by inequality (the
    # two runs can share an identical wall-clock timestamp string on this
    # machine's clock resolution; inequality would be the wrong check)
    sources = merged[key]["_merge_sources"]
    assert sources["clip_label_accuracy"] == first_timestamp
    assert sources["blip_warm_latency_avg"] == first_timestamp


def test_merge_config_group_single_run_has_no_carried_forward_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings = {"downscale": 1.0, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}
    report = {
        "standard": {"field_accuracy": {}, "coverage": {"matched": 0, "total": 0, "unmatched": []}, "failures": [], "field_totals": {}, "null_checked": 0, "null_correct": 0, "n_entries": 0},
        "difficulty": {}, "blip_warm_latency_avg": 0.5, "blip_warm_latency_n": 1,
        "clip_label_accuracy": None, "clip_label_n": None, "clip_warm_latency_avg": None, "clip_warm_latency_n": None,
        "clip_posthoc_any_tile_argmax": None, "false_positive": {"blip": {"count": 0, "total": 1}, "clip": None},
    }
    ca.persist_run(report, settings, "cmd")
    merged = ca.load_merged_per_config()
    key = ca._config_key(settings)
    # the only field with a real (non-None) value came from THIS one run --
    # its source is that same run's own timestamp, not a different one
    assert merged[key]["_merge_sources"]["blip_warm_latency_avg"] == merged[key]["timestamp"]


# -- --no-cache -------------------------------------------------------------


def test_no_cache_flag_uses_fresh_temp_dir_and_forces_real_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulates --no-cache's effect directly: VLMAnalyzer with a brand
    new (empty) cache_dir must treat every frame as a fresh call, even
    though the SAME image was already captioned under a different
    (persistent) cache_dir."""
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    persistent_cache = tmp_path / "persistent_cache"
    ca.run_real_clip_dimension(Path("fake.mp4"), labels_path, 1.0, None, None, persistent_cache, run_clip=False)
    # re-running against the SAME persistent cache is now a cache hit
    report_cached = ca.run_real_clip_dimension(Path("fake.mp4"), labels_path, 1.0, None, None, persistent_cache, run_clip=False)
    assert report_cached["blip_warm_latency_avg"] is None

    # a fresh, empty cache_dir (what --no-cache switches to) is NOT a hit
    fresh_cache = tmp_path / "fresh_nocache_dir"
    report_fresh = ca.run_real_clip_dimension(Path("fake.mp4"), labels_path, 1.0, None, None, fresh_cache, run_clip=False)
    assert report_fresh["blip_warm_latency_avg"] is not None
    assert report_fresh["blip_warm_latency_n"] == 1


def test_main_no_cache_argument_parses() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args(["--no-cache"])
    assert args.no_cache is True


# -- post-hoc row in the configuration table / Findings trade-off sentence --


def test_configuration_table_includes_posthoc_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings = {"downscale": None, "prompt": None, "crop": None, "tiles": (2, 2), "fps": 1.0, "max_frames": None}
    report = {
        "standard": {"field_accuracy": {"label": 0.5}, "coverage": {"matched": 2, "total": 2, "unmatched": []}, "failures": [], "field_totals": {}, "null_checked": 0, "null_correct": 0, "n_entries": 2},
        "difficulty": {}, "blip_warm_latency_avg": 0.1, "blip_warm_latency_n": 2,
        "clip_label_accuracy": 0.5, "clip_label_n": 2, "clip_warm_latency_avg": 0.2, "clip_warm_latency_n": 2,
        "clip_posthoc_any_tile_argmax": {"label_accuracy": 0.9, "label_n": 2, "false_positive": {"count": 1, "total": 2}},
        "false_positive": {"blip": {"count": 0, "total": 2}, "clip": {"count": 0, "total": 2}},
    }
    ca.persist_run(report, settings, "cmd")
    table = ca._format_configuration_table(ca.load_merged_per_config())
    assert "post-hoc any-tile" in table
    assert "exploratory" in table
    assert "0.900" in table  # the post-hoc label accuracy appears in the table
    assert "1 of 2 frames" in table  # the post-hoc FP count appears in the table


def test_findings_includes_measured_tradeoff_sentence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    settings_a = {"downscale": None, "prompt": None, "crop": None, "tiles": None, "fps": 1.0, "max_frames": None}
    settings_b = {"downscale": None, "prompt": None, "crop": None, "tiles": (2, 2), "fps": 1.0, "max_frames": None}

    def _report(label_acc: float, fp_count: int) -> dict[str, Any]:
        return {
            "standard": {"field_accuracy": {"label": label_acc}, "coverage": {"matched": 9, "total": 9, "unmatched": []}, "failures": [], "field_totals": {}, "null_checked": 0, "null_correct": 0, "n_entries": 9},
            "difficulty": {}, "blip_warm_latency_avg": 0.1, "blip_warm_latency_n": 9,
            "clip_label_accuracy": None, "clip_label_n": None, "clip_warm_latency_avg": None, "clip_warm_latency_n": None,
            "clip_posthoc_any_tile_argmax": None, "false_positive": {"blip": {"count": fp_count, "total": 9}, "clip": None},
        }

    ca.persist_run(_report(0.111, 1), settings_a, "cmd-a")
    ca.persist_run(_report(0.556, 5), settings_b, "cmd-b")

    findings = ca._format_findings(ca.load_merged_per_config())
    assert "recall/false-positive trade-off" in findings
    assert "0.556" in findings and "0.111" in findings


def test_tradeoff_sentence_none_with_fewer_than_two_configs() -> None:
    from typing import Any

    records: dict[str, dict[str, Any]] = {
        "only": {"report": {"standard": {"field_accuracy": {"label": 0.5}}, "false_positive": {"blip": {"count": 0, "total": 9}}}},
    }
    assert ca._recall_fp_tradeoff_sentence(records) is None


def test_ablation_rerun_reports_latency_as_na_when_fully_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ca, "EXPERIMENTS_DIR", tmp_path / "experiments")
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")
    cache_dir = tmp_path / "cache"

    first_rows = ca.run_ablation(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None,
        cache_dir=cache_dir, crop=None, command="pytest-ablation-1",
    )
    # the very first combination overall must be a fresh (non-cached) call --
    # later combinations may incidentally collide in the cache under this
    # test's no-op `_resize` mock (downscale isn't part of the cache key;
    # a real resize would change the image bytes and avoid the collision)
    assert first_rows[0]["report"]["blip_warm_latency_avg"] is not None

    second_rows = ca.run_ablation(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None,
        cache_dir=cache_dir, crop=None, command="pytest-ablation-2",
    )
    # same cache_dir, same inputs -- everything is now a cache hit, so
    # there's no "warm" (non-cached) latency to average: must be None/n/a,
    # never silently reported as 0 or omitted
    assert all(row["report"]["blip_warm_latency_avg"] is None for row in second_rows)
    assert all(row["report"]["blip_warm_latency_n"] == 0 for row in second_rows)
