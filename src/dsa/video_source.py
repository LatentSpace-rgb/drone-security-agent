"""Reads real video via OpenCV and yields Frames, mirroring Simulator's
exact `frames() -> Iterator[Frame]` shape (Part 9) -- so Pipeline, and
everything downstream of it (Context Memory, AlertEngine, FrameIndex, the
agent), is unchanged regardless of whether frames came from scenario JSON
or a real clip. See docs/ARCHITECTURE.md's VLM Analyzer section.

`cv2` is imported lazily, only inside `frames()`'s default capture path --
importing this module, or constructing a `VideoFrameSource` with an
injected `capture_factory` (as every test here does), never requires
`opencv-python` to be installed.

Real video has no GPS/battery/zone telemetry stream. Every sampled frame
gets the SAME synthetic placeholder `Telemetry` (configurable location/
lat/lon/altitude/battery) -- a real, documented limitation (see
ARCHITECTURE.md), not a silently-assumed one: zone-based alert rules
(restricted-zone trespass, the night-window checks) are not meaningfully
testable against real video without a real per-segment zone mapping,
which is out of scope here.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from dsa.models import Frame, Telemetry, timestamp_to_seconds

_SECONDS_PER_DAY = 24 * 60 * 60


class VideoSourceError(Exception):
    """Raised on invalid VideoFrameSource usage -- a missing/unreadable
    video file, or `get_image()` called for a frame_id other than the
    one most recently yielded by `frames()` (see its docstring: only the
    current frame's image is ever buffered)."""


def _seconds_to_timestamp(total_seconds: float) -> str:
    total_seconds = int(total_seconds) % _SECONDS_PER_DAY
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class VideoFrameSource:
    """Samples a video file at `fps` frames per second, yielding one
    `Frame` per sample (synthetic telemetry, empty `description` -- a VLM
    analyzer fills that in). Mirrors `Simulator`'s constructor pattern:
    `capture_factory` is injectable exactly like `Simulator`'s `sleep`,
    so tests can supply a fake capture object and never need real `cv2`
    installed.

    **Buffering assumption, enforced, not just documented**: only the
    most-recently-yielded frame's raw image is buffered (`get_image()`
    raises `VideoSourceError` for any other `frame_id`). This holds
    exactly because `Pipeline`'s loop (and any other caller) consumes
    `frames()` one at a time, fully processing frame N -- including
    calling the Analyzer, which calls `get_image(N)` -- before asking the
    generator for frame N+1. Buffering the whole video would defeat the
    point of streaming large clips; buffering more than one frame "just
    in case" would hide a caller bug (asking for a stale image) instead
    of surfacing it.
    """

    def __init__(
        self,
        video_path: str | Path,
        fps: float = 1.0,
        max_frames: int | None = None,
        downscale: float | None = None,
        start_timestamp: str = "00:00:00",
        location: str = "Video Frame",
        lat: float = 0.0,
        lon: float = 0.0,
        altitude: float = 0.0,
        battery: float = 100.0,
        capture_factory: Callable[[str], Any] | None = None,
    ) -> None:
        if fps <= 0:
            raise VideoSourceError(f"fps must be positive, got {fps}")
        if downscale is not None and not (0 < downscale <= 1):
            raise VideoSourceError(f"downscale must be in (0, 1], got {downscale}")
        self._video_path = Path(video_path)
        self._fps = fps
        self._max_frames = max_frames
        self._downscale = downscale
        self._start_s = timestamp_to_seconds(start_timestamp)
        self._telemetry_kwargs = dict(location=location, lat=lat, lon=lon, altitude=altitude, battery=battery)
        self._capture_factory = capture_factory
        self._last_image: Any | None = None
        self._last_frame_id: int | None = None

    def _default_capture_factory(self, path: str) -> Any:
        import cv2

        return cv2.VideoCapture(path)

    def _open_capture(self) -> Any:
        factory = self._capture_factory or self._default_capture_factory
        if not self._video_path.exists() and self._capture_factory is None:
            raise VideoSourceError(f"video file not found: {self._video_path}")
        return factory(str(self._video_path))

    def _resize(self, image: Any) -> Any:
        if self._downscale is None:
            return image
        import cv2

        height, width = image.shape[:2]
        new_size = (max(1, int(width * self._downscale)), max(1, int(height * self._downscale)))
        return cv2.resize(image, new_size)

    def frames(self) -> Iterator[Frame]:
        """Samples the video at `fps`, yielding a `Frame` per sample (and
        buffering its raw image for `get_image()`) until the video ends
        or `max_frames` is reached.
        """
        cap = self._open_capture()
        try:
            source_fps = cap.get(_CAP_PROP_FPS)
            if not source_fps or source_fps <= 0:
                source_fps = self._fps  # a fake/odd capture may not report a real fps
            frame_interval = max(1, round(source_fps / self._fps))

            frame_id = 0
            source_frame_index = 0
            while self._max_frames is None or frame_id < self._max_frames:
                ok, image = cap.read()
                if not ok:
                    break
                if source_frame_index % frame_interval == 0:
                    frame_id += 1
                    image = self._resize(image)
                    self._last_image = image
                    self._last_frame_id = frame_id
                    elapsed = frame_id / self._fps
                    timestamp = _seconds_to_timestamp(self._start_s + elapsed)
                    yield Frame(
                        frame_id=frame_id,
                        timestamp=timestamp,
                        telemetry=Telemetry(timestamp=timestamp, **self._telemetry_kwargs),
                        description="",
                    )
                source_frame_index += 1
        finally:
            cap.release()

    def get_image(self, frame_id: int) -> Any:
        """The raw image for `frame_id` -- only ever the most recently
        yielded frame (see the class docstring). Raises `VideoSourceError`
        with a clear message for any other frame_id, including one never
        yielded at all.
        """
        if frame_id != self._last_frame_id:
            raise VideoSourceError(
                f"no buffered image for frame {frame_id} -- only frame "
                f"{self._last_frame_id} (the most recently yielded one) is available. "
                "VideoFrameSource only buffers one frame at a time; the caller must "
                "fetch each frame's image before advancing to the next."
            )
        return self._last_image


_CAP_PROP_FPS = 5  # cv2.CAP_PROP_FPS's real integer value; avoids importing cv2 just for this constant
