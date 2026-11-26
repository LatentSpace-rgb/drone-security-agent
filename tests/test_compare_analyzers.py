"""Tests for scripts/compare_analyzers.py's own logic -- run before
handing the real-clip commands to the user, so a scoring/matching bug is
caught here, not on their real clip. Uses the same fake-capture/mocked-
captioner technique as tests/test_vlm_pipeline.py; no real cv2/torch/
transformers needed.
"""
from __future__ import annotations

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


# -- --crop / --prompt parsing and the leading-prompt warning ---------------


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


def test_leading_prompt_warning_flags_candidate_object_name() -> None:
    warning = ca._leading_prompt_warning("a car")
    assert warning is not None
    assert "LEADING" in warning


def test_leading_prompt_warning_silent_for_neutral_prompt() -> None:
    assert ca._leading_prompt_warning("a photo of") is None


def test_leading_prompt_warning_silent_for_no_prompt() -> None:
    assert ca._leading_prompt_warning("") is None
    assert ca._leading_prompt_warning(None) is None


# -- full (b) code path, with fakes (no real cv2/torch/transformers) --------


class _FakeImage:
    def __init__(self, value: int) -> None:
        self.value = value

    def tobytes(self) -> bytes:
        return bytes([self.value]) * 12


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
    assert len(report["blip_latencies"]) == 2  # both frames were real (non-cached) calls

    # coverage, not failures: the t=99 entry has no nearby sampled frame
    assert std["coverage"] == {"matched": 2, "total": 3, "unmatched": [{"t": 99, "label": None}]}
    assert std["failures"] == []  # a coverage gap must never be reported as a scoring failure

    # warm-up: model load + first inference measured separately, never
    # mixed into the per-frame latency list above
    assert report["blip_load_time"] >= 0
    assert report["blip_warmup_time"] >= 0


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


# -- ablation: downscale {0.5, 1.0} x prompt {default, none} ----------------


def test_run_ablation_covers_all_four_combinations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0)]
    captions = {0: "Blue Ford F150 pulls into the garage."}
    _patch_video_and_captions(monkeypatch, images, captions)

    labels_path = tmp_path / "labels.json"
    labels_path.write_text('{"video": "fake.mp4", "labels": [{"t": 1, "label": "vehicle", "color": "blue"}]}', encoding="utf-8")

    rows = ca.run_ablation(
        video_path=Path("fake.mp4"), labels_path=labels_path, fps=1.0, max_frames=None, cache_dir=tmp_path / "cache", crop=None
    )

    assert [(r["downscale"], r["prompt_label"]) for r in rows] == [
        (0.5, "default"),
        (0.5, "none"),
        (1.0, "default"),
        (1.0, "none"),
    ]
    assert all(r["label_accuracy"] == 1.0 for r in rows)
