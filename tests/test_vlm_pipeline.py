"""Integration test (Part 9): VideoFrameSource + VLMAnalyzer, both fully
faked/mocked (no real cv2, no real torch/transformers, no network),
flowing through the real `Pipeline` into FrameIndex/AlertEngine, then
answered by a real `dsa ask` -- proving "downstream pipeline/alerts/
index/agent are unchanged" end to end, not just asserted.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from dsa import cli
from dsa.analyzer.vlm_analyzer import VLMAnalyzer
from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline
from dsa.video_source import VideoFrameSource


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


def _factory(images: list[_FakeImage]) -> object:
    def make(path: str) -> _FakeCapture:
        return _FakeCapture(images)

    return make


# Both sentences are real, already-proven RuleBasedAnalyzer unit-test
# cases (Part 3) -- reused here so the expected detections are known-good,
# not guessed.
_CAPTIONS = {
    0: "Blue Ford F150 pulls into the garage.",
    1: "Unfamiliar vehicle idling near main gate after hours.",
}


@pytest.fixture
def video_db(tmp_path: Path) -> Path:
    images = [_FakeImage(0), _FakeImage(1)]
    video_source = VideoFrameSource("fake.mp4", fps=1.0, start_timestamp="23:00:00", capture_factory=_factory(images))
    vlm = VLMAnalyzer(video_source, cache_dir=tmp_path / "cache")
    vlm._generate_raw_caption = lambda image: _CAPTIONS[image.value]  # type: ignore[method-assign]

    db_path = tmp_path / "run.db"
    pipeline = Pipeline(frame_source=video_source, db_path=db_path, analyzer=vlm, log_path=tmp_path / "events.log")
    stats = pipeline.run()
    assert stats.frames_processed == 2
    assert stats.alerts_raised == 1  # unknown_vehicle_after_hours, from the 2nd caption
    return db_path


def test_video_frames_and_detections_persisted_correctly(video_db: Path) -> None:
    index = FrameIndex(video_db)
    try:
        frame1 = index.get_frame(1)
        assert frame1.timestamp == "23:00:01"
        assert frame1.description == "Blue Ford F150 pulls into the garage."
        detections1 = index.get_detections(1)
        assert detections1[0].label == "vehicle"
        assert detections1[0].attributes["make"] == "Ford"
        assert detections1[0].attributes["vehicle_type"] == "truck"

        frame2 = index.get_frame(2)
        assert frame2.timestamp == "23:00:02"
        detections2 = index.get_detections(2)
        assert detections2[0].attributes["identity"] == "unknown"
        assert detections2[0].attributes["activity"] == "idling"
    finally:
        index.close()


def test_video_alert_persisted_correctly(video_db: Path) -> None:
    index = FrameIndex(video_db)
    try:
        alerts = index.get_alerts()
        assert len(alerts) == 1
        assert alerts[0].rule == "unknown_vehicle_after_hours"
        assert alerts[0].frame_id == 2
    finally:
        index.close()


def test_dsa_ask_answers_correctly_from_video_derived_data(
    video_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["ask", "--db", str(video_db), "--offline", "show all truck events"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "23:00:01" in out
    assert "frame 1" in out
    assert "Blue Ford F150" in out


def test_dsa_alerts_shows_the_video_derived_alert(video_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["alerts", "--db", str(video_db)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "unknown_vehicle_after_hours" in out
    assert "23:00:02" in out
