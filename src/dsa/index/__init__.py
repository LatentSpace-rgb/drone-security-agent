"""Index package: SQLite + FTS5 storage for frames and detections."""
from dsa.index.frame_index import FrameIndex, FrameIndexError

__all__ = ["FrameIndex", "FrameIndexError"]
