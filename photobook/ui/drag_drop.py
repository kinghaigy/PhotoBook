"""Wayland-safe external file & folder drag-and-drop helpers for Qt6 / KDE Plasma."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from PyQt6.QtCore import QMimeData, Qt, QUrl

from ..models.album import SUPPORTED_IMAGE_EXTENSIONS

# Internal Photobook MIME types (handled by canvas/tray/pages, not external file import)
INTERNAL_MIME_TYPES = frozenset(
    {
        "application/x-photobook-photo",
        "application/x-photobook-slot",
        "application/x-photobook-page-row",
    }
)

# Advertised MIME types indicating an external file/folder drag from Dolphin, portals, or other apps
EXTERNAL_FILE_MIME_TYPES = frozenset(
    {
        "text/uri-list",
        "x-special/gnome-copied-files",
        "application/x-kde-urilist",
        "application/vnd.portal.filetransfer",
    }
)


@dataclass
class DroppedPathsResult:
    """Result of parsing dropped external QMimeData during dropEvent."""

    valid_paths: list[Path] = field(default_factory=list)
    non_local_urls: list[str] = field(default_factory=list)
    unsupported_files: list[str] = field(default_factory=list)
    inaccessible_paths: list[str] = field(default_factory=list)

    def feedback_message(self) -> str:
        if self.non_local_urls:
            sample = self.non_local_urls[0]
            scheme = sample.split(":", 1)[0] if ":" in sample else "remote"
            return (
                f"Cannot directly import remote '{scheme}://' items — "
                "mount the folder locally or use 'Add Photos…' / 'Add Folder…'."
            )
        if self.inaccessible_paths:
            return f"Could not access dropped path on disk: {self.inaccessible_paths[0]}"
        if self.unsupported_files:
            return "No supported image files found in dropped selection."
        return "No files were received from the drop."


def has_external_file_mime(mime_data: QMimeData | None) -> bool:
    """
    Check whether QMimeData advertises external files WITHOUT fetching payload data.

    On Wayland (KDE Plasma 6 / Qt 6), calling mime_data.urls() or mime_data.data() inside
    dragEnterEvent / dragMoveEvent can return empty or stall the Wayland data offer pipe
    before drop. Checking only advertised formats() avoids premature rejection.
    """
    if mime_data is None:
        return False
    formats = set(mime_data.formats())
    if formats & INTERNAL_MIME_TYPES:
        return False
    return bool(formats & EXTERNAL_FILE_MIME_TYPES)


def accept_external_drop_event(event) -> None:
    """
    Accept an external drag/drop event using CopyAction when possible.

    Photobook never moves or deletes original files, so preferring CopyAction prevents
    Dolphin from treating the drop as a Move and avoids Wayland IgnoreAction rejections.
    """
    possible = event.possibleActions()
    if possible & Qt.DropAction.CopyAction:
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
    elif possible & Qt.DropAction.LinkAction:
        event.setDropAction(Qt.DropAction.LinkAction)
        event.accept()
    else:
        event.acceptProposedAction()


def _url_to_local_path(url: QUrl) -> tuple[Path | None, str | None]:
    """Convert a QUrl to a local Path if possible, else return (None, remote_url_str)."""
    if not url.isValid():
        return (None, None)
    if url.isLocalFile():
        local = url.toLocalFile()
        return (Path(local), None) if local else (None, None)

    scheme = url.scheme().lower()
    if scheme == "file":
        # Handles file://hostname/path or percent-encoded paths where isLocalFile() was False
        raw_path = unquote(url.path())
        if raw_path:
            return (Path(raw_path), None)
        return (None, None)

    if scheme == "desktop":
        # KDE Plasma desktop:/ virtual KIO URL
        rel = unquote(url.path()).lstrip("/")
        return (Path.home() / "Desktop" / rel, None)

    if scheme == "":
        raw = url.toString().strip()
        if raw.startswith("/"):
            return (Path(raw), None)
        return (None, None)

    return (None, url.toString())


def _parse_uri_list_bytes(raw_bytes: bytes, *, skip_gnome_action: bool = False) -> list[QUrl]:
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if skip_gnome_action and lines and lines[0].lower() in ("copy", "cut"):
        lines = lines[1:]
    urls: list[QUrl] = []
    for line in lines:
        if line.startswith("#"):
            continue
        if line.startswith("/"):
            urls.append(QUrl.fromLocalFile(line))
        else:
            urls.append(QUrl(line))
    return urls


def extract_dropped_paths(mime_data: QMimeData | None) -> DroppedPathsResult:
    """
    Extract valid local image files and folders from QMimeData during dropEvent.

    Uses multiple fallbacks (urls(), raw text/uri-list, x-special/gnome-copied-files,
    application/x-kde-urilist, and text/plain) to handle KDE/Wayland/portal quirks cleanly.
    """
    res = DroppedPathsResult()
    if mime_data is None:
        return res

    candidates: list[QUrl] = []
    if mime_data.hasUrls():
        candidates.extend(mime_data.urls())

    if not candidates and mime_data.hasFormat("text/uri-list"):
        candidates.extend(_parse_uri_list_bytes(bytes(mime_data.data("text/uri-list"))))

    if not candidates and mime_data.hasFormat("application/x-kde-urilist"):
        candidates.extend(_parse_uri_list_bytes(bytes(mime_data.data("application/x-kde-urilist"))))

    if not candidates and mime_data.hasFormat("x-special/gnome-copied-files"):
        candidates.extend(
            _parse_uri_list_bytes(bytes(mime_data.data("x-special/gnome-copied-files")), skip_gnome_action=True)
        )

    if not candidates and mime_data.hasText():
        text = mime_data.text().strip()
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith(("file://", "desktop:/")):
                candidates.append(QUrl(s))
            elif s.startswith("/"):
                candidates.append(QUrl.fromLocalFile(s))

    seen_paths: set[str] = set()
    for url in candidates:
        local_path, remote = _url_to_local_path(url)
        if remote is not None:
            if remote not in res.non_local_urls:
                res.non_local_urls.append(remote)
            continue
        if local_path is None:
            continue

        key = str(local_path)
        if key in seen_paths:
            continue
        seen_paths.add(key)

        try:
            if local_path.is_dir():
                res.valid_paths.append(local_path)
            elif local_path.is_file():
                if local_path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                    res.valid_paths.append(local_path)
                else:
                    res.unsupported_files.append(local_path.name)
            else:
                res.inaccessible_paths.append(key)
        except OSError:
            res.inaccessible_paths.append(key)

    return res


def extract_dropped_image_paths(mime_data: QMimeData | None) -> list[Path]:
    """Convenience wrapper returning only valid local image files and directories."""
    return extract_dropped_paths(mime_data).valid_paths
