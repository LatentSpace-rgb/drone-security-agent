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


def test_run_real_clip_dimension_end_to_end_with_fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [_FakeImage(0), _FakeImage(1)]

    def fake_factory(path: str) -> _FakeCapture:
        return _FakeCapture(images)

    from dsa.analyzer import vlm_analyzer as vlm_module
    from dsa.video_source import VideoFrameSource

    original_init = VideoFrameSource.__init__

    def patched_init(self, video_path, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["capture_factory"] = fake_factory
        original_init(self, video_path, **kwargs)

    monkeypatch.setattr(VideoFrameSource, "__init__", patched_init)

    captions = {
        0: "Blue Ford F150 pulls into the garage.",
        1: "Unfamiliar vehicle idling near main gate after hours.",
    }
    monkeypatch.setattr(
        vlm_module.VLMAnalyzer, "_generate_raw_caption", lambda self, image: captions[image.value]
    )

    labels_path = tmp_path / "labels.json"
    labels_path.write_text(
        '{"video": "fake.mp4", "labels": ['
        '{"t": 1, "label": "vehicle", "color": "blue", "vehicle_type": "truck"},'
        '{"t": 2, "label": "vehicle", "activity": "idling"},'
        '{"t": 99, "label": null}'  # no frame sampled that far out -> "no frame" failure example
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
    assert report["field_accuracy"]["label"] == 1.0
    assert report["field_accuracy"]["color"] == 1.0
    assert report["field_accuracy"]["vehicle_type"] == 1.0
    assert report["field_accuracy"]["activity"] == 1.0
    assert len(report["blip_latencies"]) == 2  # both frames were real (non-cached) calls
    assert any("no sampled frame" in f for f in report["failures"])  # the t=99 entry
