"""Book format settings (page size, fonts, margins, spacing, styling) with JSON persistence."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .page_sizes import format_dimensions

FORMAT_SCHEMA_VERSION = 1


def user_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "photobook"


def user_formats_dir(*, create: bool = True) -> Path:
    d = user_config_dir() / "formats"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class BookFormat:
    """Reusable photobook styling and page geometry settings."""

    name: str = "Modern Minimal"
    page_width_mm: float = 297.0
    page_height_mm: float = 210.0

    # Page margins in millimeters
    margin_top_mm: float = 14.0
    margin_bottom_mm: float = 14.0
    margin_inner_mm: float = 18.0
    margin_outer_mm: float = 14.0

    # Gutter between photo slots in millimeters
    photo_spacing_mm: float = 5.0

    # Page title typography
    title_font_family: str = "Noto Sans"
    title_font_size_pt: float = 18.0
    title_bold: bool = True
    title_alignment: str = "left"  # "left", "center", "right"
    title_space_mm: float = 12.0

    # Photo caption typography
    caption_font_family: str = "Noto Sans"
    caption_font_size_pt: float = 9.0
    caption_italic: bool = False
    caption_space_mm: float = 8.0

    # Story / body text typography (for Story & Chapter Title pages)
    body_font_family: str = "Noto Sans"
    body_font_size_pt: float = 11.5

    # Page numbering
    show_page_numbers: bool = True
    page_number_font_size_pt: float = 8.5

    # Colors (hex strings for predictable print output regardless of UI dark mode)
    background_color: str = "#FFFFFF"
    title_color: str = "#1E1E1E"
    caption_color: str = "#4A4A4A"
    page_number_color: str = "#7A7A7A"

    # Print bleed (mm)
    bleed_mm: float = 0.0

    def dimensions_label(self) -> str:
        return format_dimensions(self.page_width_mm, self.page_height_mm)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = FORMAT_SCHEMA_VERSION
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BookFormat:
        valid_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)

    def clone(self) -> BookFormat:
        return BookFormat.from_dict(self.to_dict())


def builtin_formats() -> list[BookFormat]:
    return [
        BookFormat(
            name="Modern Minimal (A4 Landscape)",
            page_width_mm=297.0,
            page_height_mm=210.0,
            margin_top_mm=14.0,
            margin_bottom_mm=14.0,
            margin_inner_mm=18.0,
            margin_outer_mm=14.0,
            photo_spacing_mm=5.0,
            title_font_family="Noto Sans",
            title_font_size_pt=18.0,
            title_bold=True,
            title_alignment="left",
            title_space_mm=12.0,
            caption_font_family="Noto Sans",
            caption_font_size_pt=9.0,
            caption_italic=False,
            caption_space_mm=8.0,
            show_page_numbers=True,
            background_color="#FFFFFF",
        ),
        BookFormat(
            name='Classic Yearbook (10×10" Square)',
            page_width_mm=254.0,
            page_height_mm=254.0,
            margin_top_mm=15.0,
            margin_bottom_mm=15.0,
            margin_inner_mm=19.0,
            margin_outer_mm=15.0,
            photo_spacing_mm=5.5,
            title_font_family="Noto Serif",
            title_font_size_pt=20.0,
            title_bold=True,
            title_alignment="center",
            title_space_mm=14.0,
            caption_font_family="Noto Serif",
            caption_font_size_pt=9.5,
            caption_italic=True,
            caption_space_mm=8.5,
            show_page_numbers=True,
            background_color="#FDFBF7",
            title_color="#24201C",
            caption_color="#524B42",
        ),
        BookFormat(
            name='Fine Art Gallery (12×12" Square)',
            page_width_mm=304.8,
            page_height_mm=304.8,
            margin_top_mm=24.0,
            margin_bottom_mm=24.0,
            margin_inner_mm=26.0,
            margin_outer_mm=24.0,
            photo_spacing_mm=8.0,
            title_font_family="Noto Sans",
            title_font_size_pt=16.0,
            title_bold=False,
            title_alignment="center",
            title_space_mm=14.0,
            caption_font_family="Noto Sans",
            caption_font_size_pt=8.5,
            caption_italic=False,
            caption_space_mm=9.0,
            show_page_numbers=False,
            background_color="#FFFFFF",
            title_color="#222222",
            caption_color="#666666",
        ),
        BookFormat(
            name='Compact Family (8×8" Square)',
            page_width_mm=203.2,
            page_height_mm=203.2,
            margin_top_mm=10.0,
            margin_bottom_mm=11.0,
            margin_inner_mm=14.0,
            margin_outer_mm=10.0,
            photo_spacing_mm=4.0,
            title_font_family="Noto Sans",
            title_font_size_pt=15.0,
            title_bold=True,
            title_alignment="left",
            title_space_mm=10.0,
            caption_font_family="Noto Sans",
            caption_font_size_pt=8.0,
            caption_italic=False,
            caption_space_mm=7.0,
            show_page_numbers=True,
            background_color="#FFFFFF",
        ),
    ]


def save_format_file(fmt: BookFormat, path: Path) -> Path:
    path = Path(path).resolve()
    if path.suffix.lower() != ".json":
        raise ValueError(f"Refusing to overwrite non-JSON file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(fmt.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_format_file(path: Path) -> BookFormat:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return BookFormat.from_dict(data)


def list_saved_formats(formats_dir: Path | None = None) -> list[tuple[Path, BookFormat]]:
    directory = formats_dir or user_formats_dir(create=False)
    if not directory.exists():
        return []
    results: list[tuple[Path, BookFormat]] = []
    for p in sorted(directory.glob("*.json")):
        try:
            results.append((p, load_format_file(p)))
        except Exception:
            continue
    return results
