"""Asynchronous background folder scanner so opening large photo folders never locks the UI."""

from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from ..models.album import (
    SUPPORTED_IMAGE_EXTENSIONS,
    PhotoItem,
    compute_file_fingerprint,
    copy_photo_into_project_folder,
    extract_image_metadata,
)


class FolderScannerWorker(QThread):
    """Scans a project folder in a background thread, emitting progress and incremental photo batches."""

    phase_changed = pyqtSignal(str)
    progress = pyqtSignal(int, int, str)  # (done, total, current_filename)
    batch_ready = pyqtSignal(list)  # list[PhotoItem]
    scan_finished = pyqtSignal(int)  # total_added

    def __init__(
        self,
        root_dir: Path,
        existing_rel_paths: set[str],
        *,
        recursive: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._root_dir = Path(root_dir)
        self._existing = set(existing_rel_paths)
        self._recursive = recursive
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if not self._root_dir.exists() or self._cancelled:
            self.scan_finished.emit(0)
            return

        self.phase_changed.emit("Discovering photos in folder…")
        iterator = self._root_dir.rglob("*") if self._recursive else self._root_dir.glob("*")
        candidates: list[tuple[str, Path]] = []
        for path in iterator:
            if self._cancelled:
                self.scan_finished.emit(0)
                return
            try:
                if not path.is_file():
                    continue
                rel = path.relative_to(self._root_dir)
            except Exception:
                continue
            if any(part.startswith(".") for part in rel.parts):
                continue
            if path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                rel_posix = rel.as_posix()
                if rel_posix not in self._existing:
                    candidates.append((rel_posix, path))

        candidates.sort(key=lambda pair: pair[0].lower())
        total = len(candidates)
        if total == 0:
            self.scan_finished.emit(0)
            return

        added = 0
        batch: list[PhotoItem] = []
        last_emit = time.monotonic()

        for idx, (rel_posix, abs_path) in enumerate(candidates, start=1):
            if self._cancelled:
                break
            taken_at, width, height = extract_image_metadata(abs_path)
            file_size, quick_hash = compute_file_fingerprint(abs_path)
            batch.append(
                PhotoItem(
                    rel_path=rel_posix,
                    taken_at=taken_at,
                    width=width,
                    height=height,
                    file_size=file_size,
                    quick_hash=quick_hash,
                )
            )
            added += 1
            self.progress.emit(idx, total, abs_path.name)

            now = time.monotonic()
            if len(batch) >= 16 or (now - last_emit) >= 0.15:
                self.batch_ready.emit(batch)
                batch = []
                last_emit = now

        if batch and not self._cancelled:
            self.batch_ready.emit(batch)

        self.scan_finished.emit(added)


class ExternalImportWorker(QThread):
    """
    Imports external image files/folders asynchronously without locking the UI.
    - When copy_to_dir is None (Solo mode): links files in place via absolute paths.
    - When copy_to_dir is set (Collaborative mode): safely copies images into copy_to_dir and uses relative paths.
    """

    phase_changed = pyqtSignal(str)
    progress = pyqtSignal(int, int, str)  # (done, total, filename)
    batch_ready = pyqtSignal(list)  # list[PhotoItem]
    import_finished = pyqtSignal(int, list)  # (newly_added_count, ordered_keys_for_drop)

    def __init__(
        self,
        paths: list[Path],
        existing_keys: set[str],
        *,
        copy_to_dir: Path | None = None,
        recursive: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._paths = [Path(p) for p in paths]
        self._existing = set(existing_keys)
        self._copy_to_dir = Path(copy_to_dir).resolve() if copy_to_dir is not None else None
        self._recursive = recursive
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        self.phase_changed.emit(
            "Collecting photos to copy…" if self._copy_to_dir is not None else "Collecting dropped photos…"
        )
        expanded: list[Path] = []
        seen_src: set[Path] = set()

        for raw in self._paths:
            if self._cancelled:
                self.import_finished.emit(0, [])
                return
            if raw.is_dir():
                iterator = raw.rglob("*") if self._recursive else raw.glob("*")
                for child in iterator:
                    if self._cancelled:
                        self.import_finished.emit(0, [])
                        return
                    try:
                        if not child.is_file():
                            continue
                        rel_parts = child.relative_to(raw).parts
                    except Exception:
                        continue
                    if any(part.startswith(".") for part in rel_parts):
                        continue
                    if child.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                        resolved = child.resolve()
                        if resolved not in seen_src:
                            seen_src.add(resolved)
                            expanded.append(resolved)
            elif raw.is_file() and raw.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                resolved = raw.resolve()
                if resolved not in seen_src:
                    seen_src.add(resolved)
                    expanded.append(resolved)

        total = len(expanded)
        if total == 0:
            self.import_finished.emit(0, [])
            return

        added = 0
        all_keys: list[str] = []
        seen_keys: set[str] = set()
        batch: list[PhotoItem] = []
        last_emit = time.monotonic()

        for idx, src_path in enumerate(expanded, start=1):
            if self._cancelled:
                break

            if self._copy_to_dir is not None:
                dest_path = copy_photo_into_project_folder(src_path, self._copy_to_dir)
                key = dest_path.relative_to(self._copy_to_dir).as_posix()
                target_path = dest_path
            else:
                key = src_path.as_posix()
                target_path = src_path

            if key not in seen_keys:
                seen_keys.add(key)
                all_keys.append(key)

            self.progress.emit(idx, total, target_path.name)

            if key in self._existing:
                continue

            taken_at, width, height = extract_image_metadata(target_path)
            file_size, quick_hash = compute_file_fingerprint(target_path)
            batch.append(
                PhotoItem(
                    rel_path=key,
                    taken_at=taken_at,
                    width=width,
                    height=height,
                    file_size=file_size,
                    quick_hash=quick_hash,
                )
            )
            self._existing.add(key)
            added += 1

            now = time.monotonic()
            if len(batch) >= 16 or (now - last_emit) >= 0.15:
                self.batch_ready.emit(batch)
                batch = []
                last_emit = now

        if batch and not self._cancelled:
            self.batch_ready.emit(batch)

        self.import_finished.emit(added, all_keys)
