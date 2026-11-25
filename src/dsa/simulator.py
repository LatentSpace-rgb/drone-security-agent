"""Loads scenario JSON files and yields Frames in time order.

Scenario files are the offline "sensor feed" for the rest of the pipeline
(see data/scenarios/*.json and docs/ARCHITECTURE.md for the schema they
feed into).
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dsa.models import Frame, Telemetry, timestamp_to_seconds


class ScenarioError(Exception):
    """Raised when a scenario file is malformed or fails validation."""


class Simulator:
    """Loads a scenario file and yields its frames in timestamp order.

    `speed` controls playback: 0 yields frames with no delay (tests/CI),
    while a positive value paces yields using `sleep` so that one
    simulated second of gap takes `1 / speed` real seconds between
    frames. `sleep` is injectable so tests can assert on requested delays
    instead of depending on wall-clock time.
    """

    def __init__(
        self,
        scenario_path: Path,
        speed: float = 0.0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.scenario_path = Path(scenario_path)
        self.speed = speed
        self._sleep = sleep if sleep is not None else time.sleep
        self._frames, self.expected = self._load()

    def _load(self) -> tuple[list[Frame], dict[int, Any]]:
        try:
            raw_text = self.scenario_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ScenarioError(f"{self.scenario_path}: cannot read file ({exc})") from exc

        try:
            raw = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ScenarioError(f"{self.scenario_path}: invalid JSON ({exc})") from exc

        raw_frames = raw.get("frames") if isinstance(raw, dict) else None
        if not isinstance(raw_frames, list):
            raise ScenarioError(f"{self.scenario_path}: missing/invalid 'frames' list")

        # Stable sort by timestamp first, then assign frame_id in that
        # order, so frame_id always reflects time order regardless of how
        # the scenario file happened to list frames.
        try:
            raw_frames_sorted = sorted(
                raw_frames, key=lambda f: timestamp_to_seconds(f["timestamp"])
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise ScenarioError(
                f"{self.scenario_path}: a frame has a missing/invalid "
                f"'timestamp' ({exc})"
            ) from exc

        frames: list[Frame] = []
        expected: dict[int, Any] = {}
        for index, raw_frame in enumerate(raw_frames_sorted):
            frame_id = index + 1
            try:
                telemetry = Telemetry(
                    timestamp=raw_frame["timestamp"],
                    location=raw_frame["location"],
                    lat=raw_frame["lat"],
                    lon=raw_frame["lon"],
                    altitude=raw_frame["altitude"],
                    battery=raw_frame["battery"],
                )
                frame = Frame(
                    frame_id=frame_id,
                    timestamp=raw_frame["timestamp"],
                    telemetry=telemetry,
                    description=raw_frame["description"],
                )
            except (KeyError, ValidationError) as exc:
                raise ScenarioError(
                    f"{self.scenario_path}: invalid frame at index {index} "
                    f"(frame_id={frame_id}): {exc}"
                ) from exc
            frames.append(frame)
            expected[frame_id] = raw_frame.get("expected")
        return frames, expected

    def frames(self) -> Iterator[Frame]:
        """Yield frames in timestamp order, pacing per `speed` if set."""
        previous_ts: int | None = None
        for frame in self._frames:
            current_ts = timestamp_to_seconds(frame.timestamp)
            if self.speed > 0 and previous_ts is not None:
                delta = max(current_ts - previous_ts, 0)
                self._sleep(delta / self.speed)
            yield frame
            previous_ts = current_ts
