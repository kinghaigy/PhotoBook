"""Smart Broken Path Fixer: folder-prefix inference and fingerprint/EXIF background matching."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from ..models.album import (
    SUPPORTED_IMAGE_EXTENSIONS,
    AlbumProject,
    PhotoItem,
    compute_file_fingerprint,
    extract_image_metadata,
)


@dataclass
class PathMatchProposal:
    """Proposed relink match for a single missing PhotoItem."""

    old_rel_path: str
    candidates: list[Path] = field(default_factory=list)
    confidence: str = "unresolved"  # "exact", "meta", "prefix", "filename", "ambiguous", "manual", "unresolved"
    reason: str = ""

    @property
    def best_path(self) -> Path | None:
        return self.candidates[0] if self.candidates else None

    @property
    def is_resolved(self) -> bool:
        return len(self.candidates) >= 1 and self.confidence != "ambiguous"

    @property
    def badge_label(self) -> str:
        return {
            "exact": "100% Exact Match",
            "meta": "95% Name + Metadata",
            "prefix": "95% Moved Folder",
            "filename": "80% Unique Name",
            "manual": "Manual",
            "ambiguous": f"Choose ({len(self.candidates)} matches)",
            "unresolved": "Not found",
        }.get(self.confidence, self.confidence)


def group_missing_by_folder(
    project: AlbumProject,
    missing_items: list[PhotoItem],
) -> list[tuple[str, list[PhotoItem]]]:
    """Group missing PhotoItems by their resolved missing parent directory (largest group first)."""
    groups: dict[str, list[PhotoItem]] = {}
    for item in missing_items:
        parent = str(project.resolve_photo_path(item.rel_path).parent)
        groups.setdefault(parent, []).append(item)
    return sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))


def infer_prefix_mapping(old_abs_path: Path, new_abs_path: Path) -> tuple[Path, Path] | None:
    """
    Compare an old missing path and its newly located path from the right to infer
    the moved/renamed ancestor directory pair (old_prefix, new_prefix).
    """
    old_parts = old_abs_path.parts
    new_parts = new_abs_path.resolve().parts
    if not old_parts or not new_parts:
        return None
    # Require matching basename (case-insensitive) to infer folder-prefix move
    if old_parts[-1].lower() != new_parts[-1].lower():
        return None

    shared = 1
    max_shared = min(len(old_parts), len(new_parts)) - 1
    while shared < max_shared:
        if old_parts[-(shared + 1)].lower() == new_parts[-(shared + 1)].lower():
            shared += 1
        else:
            break

    old_prefix_parts = old_parts[:-shared]
    new_prefix_parts = new_parts[:-shared]
    if not old_prefix_parts or not new_prefix_parts:
        return None
    old_prefix = Path(*old_prefix_parts)
    new_prefix = Path(*new_prefix_parts)
    if old_prefix == new_prefix:
        return None
    return (old_prefix, new_prefix)


def find_prefix_relinks(
    project: AlbumProject,
    missing_items: list[PhotoItem],
    old_prefix: Path,
    new_prefix: Path,
) -> dict[str, Path]:
    """Apply an inferred (old_prefix -> new_prefix) substitution across all missing photos."""
    matches: dict[str, Path] = {}
    for item in missing_items:
        old_abs = project.resolve_photo_path(item.rel_path)
        try:
            tail = old_abs.relative_to(old_prefix)
        except ValueError:
            continue
        candidate = (new_prefix / tail).resolve()
        if candidate.is_file():
            matches[item.rel_path] = candidate
    return matches


def find_folder_relinks(
    project: AlbumProject,
    missing_items: list[PhotoItem],
    old_folder: Path,
    new_folder: Path,
) -> dict[str, Path]:
    """Relink missing photos from old_folder (and its subfolders) inside new_folder."""
    matches = find_prefix_relinks(project, missing_items, old_folder, new_folder)
    # Fallback: check direct basename inside new_folder if subfolders were flattened
    for item in missing_items:
        if item.rel_path in matches:
            continue
        old_abs = project.resolve_photo_path(item.rel_path)
        try:
            old_abs.relative_to(old_folder)
        except ValueError:
            continue
        direct = (new_folder / old_abs.name).resolve()
        if direct.is_file():
            matches[item.rel_path] = direct
    return matches


def scan_and_match_missing(
    project: AlbumProject,
    missing_items: list[PhotoItem],
    search_root: Path,
    *,
    progress_cb=None,
    cancel_check=None,
) -> dict[str, PathMatchProposal]:
    """
    Scan search_root recursively (read-only) and match missing photos using:
      1) Exact file_size + quick_hash fingerprint (even if renamed!)
      2) Filename + file_size or EXIF date/dimensions
      3) Unique filename match
      4) Ambiguous filename candidates for manual selection
    """
    search_root = Path(search_root).resolve()
    by_name: dict[str, list[tuple[Path, int]]] = {}
    by_size: dict[int, list[Path]] = {}

    wanted_sizes = {item.file_size for item in missing_items if item.file_size > 0}
    wanted_names = {Path(item.rel_path).name.lower() for item in missing_items}

    scanned = 0
    for dirpath, dirnames, filenames in os.walk(search_root):
        if cancel_check and cancel_check():
            return {}
        # Skip hidden directories (.git, .photobook, etc.)
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        if progress_cb and scanned % 250 == 0:
            progress_cb(scanned, 0, dirpath)
        for fname in filenames:
            if fname.startswith("."):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_IMAGE_EXTENSIONS:
                continue
            scanned += 1
            full_path = Path(dirpath) / fname
            try:
                fsize = full_path.stat().st_size
            except OSError:
                continue

            low_name = fname.lower()
            if low_name in wanted_names:
                by_name.setdefault(low_name, []).append((full_path, fsize))
            if fsize in wanted_sizes:
                by_size.setdefault(fsize, []).append(full_path)

    # Cache quick hashes lazily only for candidate files matching a wanted size
    hash_cache: dict[Path, str] = {}

    def get_hash(p: Path) -> str:
        if p not in hash_cache:
            _, qh = compute_file_fingerprint(p)
            hash_cache[p] = qh
        return hash_cache[p]

    results: dict[str, PathMatchProposal] = {}
    matched_count = 0

    for item in missing_items:
        if cancel_check and cancel_check():
            return {}
        old_key = item.rel_path
        low_name = Path(old_key).name.lower()

        # Tier 1: Exact fingerprint (size + quick_hash) — finds moved AND renamed files!
        if item.file_size > 0 and item.quick_hash:
            same_size_paths = by_size.get(item.file_size, [])
            exact_hits = [p for p in same_size_paths if get_hash(p) == item.quick_hash]
            if exact_hits:
                # Prefer matching filename if multiple identical copies exist
                exact_hits.sort(key=lambda p: (0 if p.name.lower() == low_name else 1, str(p).lower()))
                matched_count += 1
                results[old_key] = PathMatchProposal(
                    old_rel_path=old_key,
                    candidates=exact_hits,
                    confidence="exact",
                    reason="Matched exact file content fingerprint",
                )
                continue

        # Tier 2: Same filename + same file_size or same EXIF date & dimensions
        name_hits = by_name.get(low_name, [])
        if name_hits:
            if item.file_size > 0:
                size_filtered = [p for p, sz in name_hits if sz == item.file_size]
                if len(size_filtered) == 1:
                    matched_count += 1
                    results[old_key] = PathMatchProposal(
                        old_rel_path=old_key,
                        candidates=size_filtered,
                        confidence="meta",
                        reason="Matched filename and exact file size",
                    )
                    continue
                if len(size_filtered) > 1:
                    results[old_key] = PathMatchProposal(
                        old_rel_path=old_key,
                        candidates=size_filtered,
                        confidence="ambiguous",
                        reason=f"{len(size_filtered)} files match filename and size",
                    )
                    continue

            if len(name_hits) == 1:
                cand_path = name_hits[0][0]
                # Check EXIF date + dimensions if available to upgrade confidence
                conf = "filename"
                reason = "Matched unique filename in search folder"
                if item.taken_at and item.width > 0 and item.height > 0:
                    c_taken, c_w, c_h = extract_image_metadata(cand_path)
                    if c_taken[:10] == item.taken_at[:10] and c_w == item.width and c_h == item.height:
                        conf = "meta"
                        reason = "Matched filename, EXIF date, and dimensions"
                matched_count += 1
                results[old_key] = PathMatchProposal(
                    old_rel_path=old_key,
                    candidates=[cand_path],
                    confidence=conf,
                    reason=reason,
                )
                continue

            # Multiple files with same filename — try disambiguating via EXIF date + dimensions
            if item.taken_at and item.width > 0 and item.height > 0:
                meta_hits: list[Path] = []
                for cand_path, _sz in name_hits:
                    c_taken, c_w, c_h = extract_image_metadata(cand_path)
                    if c_taken[:10] == item.taken_at[:10] and c_w == item.width and c_h == item.height:
                        meta_hits.append(cand_path)
                if len(meta_hits) == 1:
                    matched_count += 1
                    results[old_key] = PathMatchProposal(
                        old_rel_path=old_key,
                        candidates=meta_hits,
                        confidence="meta",
                        reason="Disambiguated via EXIF date and dimensions",
                    )
                    continue
                if len(meta_hits) > 1:
                    results[old_key] = PathMatchProposal(
                        old_rel_path=old_key,
                        candidates=meta_hits,
                        confidence="ambiguous",
                        reason=f"{len(meta_hits)} identical copies found",
                    )
                    continue

            results[old_key] = PathMatchProposal(
                old_rel_path=old_key,
                candidates=[p for p, _sz in name_hits],
                confidence="ambiguous",
                reason=f"{len(name_hits)} files share this filename",
            )
            continue

        results[old_key] = PathMatchProposal(
            old_rel_path=old_key,
            candidates=[],
            confidence="unresolved",
            reason="Not found in scanned folder",
        )

    if progress_cb:
        progress_cb(scanned, matched_count, str(search_root))
    return results


class PathScanWorker(QThread):
    """Background worker executing smart path matching without freezing the dialog."""

    progress = pyqtSignal(int, int, str)  # (files_scanned, matched_count, current_dir)
    scan_finished = pyqtSignal(dict)  # dict[old_rel_path, PathMatchProposal]

    def __init__(
        self,
        project: AlbumProject,
        missing_items: list[PhotoItem],
        search_root: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._project = project
        self._missing = list(missing_items)
        self._search_root = Path(search_root)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        results = scan_and_match_missing(
            self._project,
            self._missing,
            self._search_root,
            progress_cb=lambda s, m, d: self.progress.emit(s, m, d),
            cancel_check=lambda: self._cancelled,
        )
        self.scan_finished.emit(results)
