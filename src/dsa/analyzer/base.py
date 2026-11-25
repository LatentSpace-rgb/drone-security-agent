"""Abstract Analyzer interface: text/frame in, structured Detections out."""
from __future__ import annotations

from abc import ABC, abstractmethod

from dsa.models import Detection, Frame


class Analyzer(ABC):
    """Turns a Frame into zero or more Detections.

    Implementations are swappable behind this interface (see
    docs/ARCHITECTURE.md) — the default is rule/text-based; an optional
    later part may add a VLM-based implementation for real video frames.
    """

    @abstractmethod
    def analyze(self, frame: Frame) -> list[Detection]:
        """Return the Detections found in `frame`, or `[]` if none."""
        raise NotImplementedError
