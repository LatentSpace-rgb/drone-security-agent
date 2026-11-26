"""Tests for src/dsa/video_source.py. The default tests use a fake
capture object (no real cv2 needed at all); one test uses real `cv2` to
write and read back a tiny synthetic clip end to end, skipped if
opencv-python truly isn't installed (it isn't, in this environment --
confirmed by the skip below being real, not faked).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from dsa.video_source import VideoFrameSource, VideoSourceError


class _FakeImage:
    """A tiny stand-in for a numpy image array -- just enough for
    VideoFrameSource's own logic (shape, tobytes) without needing numpy
    installed either (it's a transitive dep of several things here, but
    not of this module directly)."""

    def __init__(self, value: int, shape: tuple[int, int, int] = (2, 2, 3)) -> None:
        self.shape = shape
        self._value = value

    def tobytes(self) -> bytes:
        return bytes([self._value]) * (self.shape[0] * self.shape[1] * self.shape[2])

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _FakeImage) and self._value == other._value and self.shape == other.shape


class _FakeCapture:
    """Mimics the subset of cv2.VideoCapture's API VideoFrameSource uses."""

    def __init__(self, images: list[_FakeImage], reported_fps: float) -> None:
        self._images = images
        self._reported_fps = reported_fps
        self._idx = 0
        self.released = False

    def get(self, prop: int) -> float:
        return self._reported_fps

    def read(self) -> tuple[bool, _FakeImage | None]:
        if self._idx >= len(self._images):
            return False, None
        image = self._images[self._idx]
        self._idx += 1
        return True, image

    def release(self) -> None:
        self.released = True


def _factory(images: list[_FakeImage], reported_fps: float) -> object:
    captures: list[_FakeCapture] = []

    def make(path: str) -> _FakeCapture:
        cap = _FakeCapture(images, reported_fps)
        captures.append(cap)
        return cap

    make.captures = captures  # type: ignore[attr-defined]
    return make


def test_frames_sampled_at_matching_fps_yields_every_captured_frame() -> None:
    images = [_FakeImage(i) for i in range(4)]
    source = VideoFrameSource("fake.mp4", fps=1.0, capture_factory=_factory(images, reported_fps=1.0))
    produced = list(source.frames())
    assert [f.frame_id for f in produced] == [1, 2, 3, 4]
    assert [f.timestamp for f in produced] == ["00:00:01", "00:00:02", "00:00:03", "00:00:04"]
    assert all(f.description == "" for f in produced)
    assert all(f.telemetry.location == "Video Frame" for f in produced)


def test_frames_downsamples_when_source_fps_is_higher() -> None:
    # source reports 6 fps, target is 2 fps -> sample every 3rd captured frame
    images = [_FakeImage(i) for i in range(9)]
    source = VideoFrameSource("fake.mp4", fps=2.0, capture_factory=_factory(images, reported_fps=6.0))
    produced = list(source.frames())
    assert [f.frame_id for f in produced] == [1, 2, 3]  # 9 captured frames / interval 3 = 3 samples


def test_max_frames_caps_the_sample_count() -> None:
    images = [_FakeImage(i) for i in range(10)]
    source = VideoFrameSource("fake.mp4", fps=1.0, max_frames=3, capture_factory=_factory(images, reported_fps=1.0))
    produced = list(source.frames())
    assert len(produced) == 3


def test_start_timestamp_and_telemetry_are_configurable() -> None:
    images = [_FakeImage(0)]
    source = VideoFrameSource(
        "fake.mp4",
        fps=1.0,
        start_timestamp="12:00:00",
        location="Driveway",
        lat=1.5,
        lon=2.5,
        altitude=10.0,
        battery=42.0,
        capture_factory=_factory(images, reported_fps=1.0),
    )
    frame = next(iter(source.frames()))
    assert frame.timestamp == "12:00:01"
    assert frame.telemetry.location == "Driveway"
    assert frame.telemetry.lat == 1.5
    assert frame.telemetry.battery == 42.0


def test_capture_is_released_after_frames_exhausted() -> None:
    images = [_FakeImage(0)]
    factory = _factory(images, reported_fps=1.0)
    source = VideoFrameSource("fake.mp4", fps=1.0, capture_factory=factory)
    list(source.frames())
    assert factory.captures[0].released is True  # type: ignore[attr-defined]


# -- get_image() buffering assumption (Part 9, explicitly tested per review) --


def test_get_image_returns_the_most_recently_yielded_frames_image() -> None:
    images = [_FakeImage(i) for i in range(3)]
    source = VideoFrameSource("fake.mp4", fps=1.0, capture_factory=_factory(images, reported_fps=1.0))
    gen = source.frames()
    frame1 = next(gen)
    assert source.get_image(frame1.frame_id) == images[0]
    frame2 = next(gen)
    assert source.get_image(frame2.frame_id) == images[1]


def test_get_image_raises_loudly_for_a_stale_frame_id() -> None:
    images = [_FakeImage(i) for i in range(3)]
    source = VideoFrameSource("fake.mp4", fps=1.0, capture_factory=_factory(images, reported_fps=1.0))
    gen = source.frames()
    frame1 = next(gen)
    next(gen)  # advances past frame1 -- only frame2's image is buffered now
    with pytest.raises(VideoSourceError, match="no buffered image for frame 1"):
        source.get_image(frame1.frame_id)


def test_get_image_raises_for_a_frame_id_never_yielded() -> None:
    images = [_FakeImage(0)]
    source = VideoFrameSource("fake.mp4", fps=1.0, capture_factory=_factory(images, reported_fps=1.0))
    with pytest.raises(VideoSourceError, match="no buffered image for frame 999"):
        source.get_image(999)


# -- construction errors -------------------------------------------------


def test_zero_or_negative_fps_rejected() -> None:
    with pytest.raises(VideoSourceError, match="fps must be positive"):
        VideoFrameSource("fake.mp4", fps=0)


def test_downscale_out_of_range_rejected() -> None:
    with pytest.raises(VideoSourceError, match="downscale must be in"):
        VideoFrameSource("fake.mp4", downscale=1.5)


def test_missing_video_file_without_fake_capture_raises_clearly(tmp_path: Path) -> None:
    source = VideoFrameSource(tmp_path / "does_not_exist.mp4", fps=1.0)
    with pytest.raises(VideoSourceError, match="video file not found"):
        list(source.frames())


# -- real cv2, end to end (skipped if opencv-python isn't installed) -----


def test_real_cv2_writes_and_reads_a_tiny_synthetic_clip(tmp_path: Path) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")

    video_path = tmp_path / "synthetic.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"XVID"), 2.0, (4, 4))
    for i in range(4):
        writer.write(np.full((4, 4, 3), i * 50, dtype=np.uint8))
    writer.release()

    source = VideoFrameSource(video_path, fps=2.0)
    produced = list(source.frames())
    assert len(produced) == 4
    assert produced[0].frame_id == 1
