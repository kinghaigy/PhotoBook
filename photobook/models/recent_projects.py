"""Persistence for the recent photobook projects list shown on startup."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .album import AlbumProject
from .book_format import user_config_dir


@dataclass
class RecentProjectEntry:
    path: str
    name: str
    page_size_label: str = ""
    photo_count: int = 0
    page_count: int = 0
    last_opened: str = ""
    storage_mode: str = "relative"

    @property
    def storage_mode_label(self) -> str:
        return "This PC Only" if self.storage_mode == "absolute" else "Portable"

    @property
    def exists(self) -> bool:
        return Path(self.path).is_file()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecentProjectEntry:
        return cls(
            path=str(data.get("path", "")),
            name=str(data.get("name", "Untitled Photobook")),
            page_size_label=str(data.get("page_size_label", "")),
            photo_count=int(data.get("photo_count", 0)),
            page_count=int(data.get("page_count", 0)),
            last_opened=str(data.get("last_opened", "")),
            storage_mode=str(data.get("storage_mode", "relative")),
        )


class RecentProjectsStore:
    """Stores recent PhotoBook.json paths in ~/.config/photobook/recent.json."""

    MAX_ITEMS = 15

    def __init__(self, store_path: Path | None = None) -> None:
        self.store_path = store_path or (user_config_dir() / "recent.json")

    def list_entries(self) -> list[RecentProjectEntry]:
        if not self.store_path.is_file():
            return []
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            entries = [RecentProjectEntry.from_dict(item) for item in raw if isinstance(item, dict)]
            return [e for e in entries if e.path]
        except Exception:
            return []

    def _save_entries(self, entries: list[RecentProjectEntry]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps([e.to_dict() for e in entries[: self.MAX_ITEMS]], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.store_path)

    def record_project(self, project: AlbumProject) -> None:
        if project.project_file is None:
            return
        resolved = str(project.project_file.resolve())
        entries = [e for e in self.list_entries() if e.path != resolved]
        entries.insert(
            0,
            RecentProjectEntry(
                path=resolved,
                name=project.name,
                page_size_label=project.book_format.dimensions_label(),
                photo_count=len(project.photos),
                page_count=len(project.pages),
                last_opened=datetime.now().replace(microsecond=0).isoformat(),
                storage_mode=project.storage_mode,
            ),
        )
        self._save_entries(entries)

    def remove(self, path: str) -> None:
        entries = [e for e in self.list_entries() if e.path != path]
        self._save_entries(entries)
