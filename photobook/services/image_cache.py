"""Asynchronous thumbnail & preview image cache with EXIF auto-orientation."""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
import time

from PyQt6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader, QPixmap, QTransform

_DIM_BUCKETS: tuple[int, ...] = (256, 384, 640, 1024, 1600)


def bucket_dim(desired_dim: int) -> int:
    """Quantize requested preview dimensions into clean cache buckets to avoid resize decode storms."""
    for b in _DIM_BUCKETS:
        if desired_dim <= b:
            return b
    return _DIM_BUCKETS[-1]


def apply_rotation_image(img: QImage, rotation: int) -> QImage:
    """Return non-destructively rotated QImage (0, 90, 180, 270 deg clockwise)."""
    rot = int(rotation) % 360
    if rot == 0 or img.isNull():
        return img
    return img.transformed(QTransform().rotate(rot), Qt.TransformationMode.SmoothTransformation)


def apply_rotation_pixmap(pm: QPixmap, rotation: int) -> QPixmap:
    """Return non-destructively rotated QPixmap (0, 90, 180, 270 deg clockwise)."""
    rot = int(rotation) % 360
    if rot == 0 or pm.isNull():
        return pm
    return pm.transformed(QTransform().rotate(rot), Qt.TransformationMode.SmoothTransformation)


def load_oriented_image(path: Path, max_dim: int | None = None) -> QImage:
    """Load an image using Qt's QImageReader with EXIF auto-transform and optional scaling."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if max_dim is not None and max_dim > 0:
        orig_size = reader.size()
        if orig_size.isValid() and (orig_size.width() > max_dim or orig_size.height() > max_dim):
            scaled = orig_size.scaled(
                QSize(max_dim, max_dim),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            reader.setScaledSize(scaled)
    img = reader.read()
    if not img.isNull() and max_dim is not None and max_dim > 0:
        if img.width() > max_dim or img.height() > max_dim:
            img = img.scaled(
                max_dim,
                max_dim,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
    return img


class _ImageLoadSignals(QObject):
    finished = pyqtSignal(str, int, QImage)


class _ImageLoadTask(QRunnable):
    def __init__(self, path_str: str, max_dim: int, signals: _ImageLoadSignals) -> None:
        super().__init__()
        self.path_str = path_str
        self.max_dim = max_dim
        self.signals = signals

    def run(self) -> None:
        img = load_oriented_image(Path(self.path_str), self.max_dim)
        self.signals.finished.emit(self.path_str, self.max_dim, img)


class ImageCache(QObject):
    """LRU QPixmap cache with background thread-pool decoding for responsive UI."""

    image_loaded = pyqtSignal(str, int)  # (abs_path_str, max_dim)
    queue_changed = pyqtSignal(int, int)  # (completed_in_burst, total_in_burst)

    def __init__(self, max_entries: int = 400, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._max_entries = max_entries
        self._cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._rotated_cache: OrderedDict[tuple[str, int, int], QPixmap] = OrderedDict()
        self._pending: set[tuple[str, int]] = set()
        self._exists_cache: dict[str, tuple[bool, float]] = {}
        self._burst_total = 0
        self._burst_done = 0
        self._queue_notify_scheduled = False
        self._loaded_notify_scheduled = False
        self._last_loaded: tuple[str, int] = ("", 0)
        # Dedicated thread pool capped slightly below CPU count so GUI stays silky smooth
        self._pool = QThreadPool(self)
        cpu = os.cpu_count() or 4
        self._pool.setMaxThreadCount(max(2, min(4, cpu - 1)))
        self._signals = _ImageLoadSignals()
        self._signals.finished.connect(self._on_loaded)

    def _schedule_queue_notify(self) -> None:
        """Emit queue_changed asynchronously so paintEvent callers never mutate layout mid-paint."""
        if not self._queue_notify_scheduled:
            self._queue_notify_scheduled = True
            QTimer.singleShot(0, self._emit_queue_changed)

    def _emit_queue_changed(self) -> None:
        self._queue_notify_scheduled = False
        self.queue_changed.emit(self._burst_done, self._burst_total)

    def clear(self) -> None:
        self._cache.clear()
        self._rotated_cache.clear()
        self._pending.clear()
        self._exists_cache.clear()
        self._burst_total = 0
        self._burst_done = 0
        self._schedule_queue_notify()

    def is_file_cached(self, path: Path, ttl_seconds: float = 5.0) -> bool:
        """Fast TTL-cached file-existence check so paint() never stalls on repeated stat() syscalls."""
        path_str = str(path)
        now = time.monotonic()
        cached = self._exists_cache.get(path_str)
        if cached is not None and (now - cached[1]) < ttl_seconds:
            return cached[0]
        exists = path.is_file()
        self._exists_cache[path_str] = (exists, now)
        if len(self._exists_cache) > 4000:
            self._exists_cache.clear()
        return exists

    def pending_count(self) -> int:
        return len(self._pending)

    def _rotate_cached(self, path_str: str, dim: int, pm: QPixmap, rotation: int) -> QPixmap:
        rot = int(rotation) % 360
        if rot == 0:
            return pm
        rkey = (path_str, dim, rot)
        if rkey in self._rotated_cache:
            self._rotated_cache.move_to_end(rkey)
            return self._rotated_cache[rkey]
        rotated = apply_rotation_pixmap(pm, rot)
        self._rotated_cache[rkey] = rotated
        self._rotated_cache.move_to_end(rkey)
        while len(self._rotated_cache) > self._max_entries:
            self._rotated_cache.popitem(last=False)
        return rotated

    def get_pixmap(self, path: Path, max_dim: int = 360, *, sync: bool = False, rotation: int = 0) -> QPixmap | None:
        """Return cached QPixmap (optionally rotated) or schedule async load (unless sync=True)."""
        max_dim = bucket_dim(max_dim)
        path_str = str(path)
        key = (path_str, max_dim)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._rotate_cached(path_str, max_dim, self._cache[key], rotation)

        if key in self._pending:
            return None

        if not self.is_file_cached(path):
            return None

        if sync:
            img = load_oriented_image(path, max_dim)
            if img.isNull():
                return None
            pm = QPixmap.fromImage(img)
            self._store(key, pm)
            return self._rotate_cached(path_str, max_dim, pm, rotation)

        self._pending.add(key)
        self._burst_total += 1
        self._schedule_queue_notify()
        task = _ImageLoadTask(path_str, max_dim, self._signals)
        self._pool.start(task)
        return None

    def get_best_available(self, path: Path, desired_dim: int, *, rotation: int = 0) -> QPixmap | None:
        """Return exact cached size or a smaller/larger cached fallback while desired loads."""
        desired_dim = bucket_dim(desired_dim)
        exact = self.get_pixmap(path, desired_dim, sync=False, rotation=rotation)
        if exact is not None:
            return exact
        path_str = str(path)
        best: tuple[int, QPixmap] | None = None
        for (p, dim), pm in self._cache.items():
            if p == path_str:
                if best is None or abs(dim - desired_dim) < abs(best[0] - desired_dim):
                    best = (dim, pm)
        if best is not None:
            return self._rotate_cached(path_str, best[0], best[1], rotation)
        return None

    def _store(self, key: tuple[str, int], pm: QPixmap) -> None:
        self._cache[key] = pm
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)

    def _emit_image_loaded(self) -> None:
        self._loaded_notify_scheduled = False
        self.image_loaded.emit(self._last_loaded[0], self._last_loaded[1])

    def _on_loaded(self, path_str: str, max_dim: int, img: QImage) -> None:
        key = (path_str, max_dim)
        was_pending = key in self._pending
        self._pending.discard(key)
        if not img.isNull():
            pm = QPixmap.fromImage(img)
            self._store(key, pm)
            self._exists_cache[path_str] = (True, time.monotonic())
        if was_pending:
            self._burst_done += 1
            if not self._pending:
                self._burst_done = 0
                self._burst_total = 0
            self._schedule_queue_notify()
        # Coalesce rapid bursts of decoded thumbnails (~60 fps) to prevent repaint storms on resize/maximize
        self._last_loaded = (path_str, max_dim)
        if not self._loaded_notify_scheduled:
            self._loaded_notify_scheduled = True
            QTimer.singleShot(16, self._emit_image_loaded)
