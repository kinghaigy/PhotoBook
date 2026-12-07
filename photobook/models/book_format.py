"""Book format settings (page size, fonts, margins, spacing, styling) with JSON persistence."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .page_sizes import format_dimensions

FORMAT_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ColorPalettePreset:
    """Named 5-color print-friendly background palette."""

    name: str
    colors: tuple[str, str, str, str, str]


COLOR_PALETTE_PRESETS: tuple[ColorPalettePreset, ...] = (
    ColorPalettePreset(
        "Coastal & Linen",
        ("#F5EFE6", "#D8CFC2", "#9BB2B8", "#466373", "#1E3242"),
    ),
    ColorPalettePreset(
        "Botanical Sage",
        ("#F4F5F0", "#D6E0D3", "#92A88D", "#4F6B52", "#23362B"),
    ),
    ColorPalettePreset(
        "Terracotta & Earth",
        ("#F7EFE7", "#E4CBB8", "#C88A6B", "#8C4E3B", "#3D2922"),
    ),
    ColorPalettePreset(
        "Nordic Minimal",
        ("#F5F6F8", "#DFE3E8", "#A7B0BC", "#525C68", "#22272E"),
    ),
    ColorPalettePreset(
        "Heirloom Warmth",
        ("#FAF6EE", "#E8DCC8", "#C5AD8C", "#7D634A", "#382A1E"),
    ),
    ColorPalettePreset(
        "Sunset & Rose",
        ("#FBF2F0", "#ECC8C0", "#D48E82", "#8B4B55", "#321F28"),
    ),
    ColorPalettePreset(
        "Classic Editorial",
        ("#F3F1EC", "#D5D1C8", "#8F8B82", "#3E4A59", "#1B1D21"),
    ),
    ColorPalettePreset(
        "Mediterranean Summer",
        ("#FBF7EE", "#F1D6A0", "#7BA7BC", "#2C5D7C", "#1B3447"),
    ),
    ColorPalettePreset(
        "Autumn Harvest",
        ("#F6F0E6", "#DFB87F", "#B5683E", "#5D6B4B", "#3B2820"),
    ),
    ColorPalettePreset(
        "Pastel Nursery",
        ("#FBF7F4", "#E7DFD5", "#D4E2DC", "#D8E2EE", "#EAD7D7"),
    ),
)

DEFAULT_PALETTE_NAME = COLOR_PALETTE_PRESETS[0].name
DEFAULT_PALETTE_COLORS: tuple[str, ...] = COLOR_PALETTE_PRESETS[0].colors


def relative_luminance_hex(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0] for a #RRGGBB hex color."""
    s = (hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return 1.0
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
    except ValueError:
        return 1.0

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def is_dark_hex_color(hex_color: str) -> bool:
    """Return True when light ink has stronger WCAG contrast than dark ink on hex_color."""
    # Contrast ratio with white (#FFF, L=1) vs charcoal (#1E1E1E, L~0.013):
    # crossover occurs near L ≈ 0.18; slight bias toward crisp white on saturated mid-dark tones (L < 0.24).
    return relative_luminance_hex(hex_color) < 0.24


def normalize_palette_colors(colors: list[str] | tuple[str, ...] | None) -> list[str]:
    """Return a clean list of exactly 5 uppercase #RRGGBB hex colors."""
    result: list[str] = []
    if colors:
        for raw in colors:
            s = str(raw).strip()
            if not s.startswith("#"):
                s = "#" + s
            if len(s) == 7:
                try:
                    int(s[1:], 16)
                    result.append(s.upper())
                except ValueError:
                    pass
            if len(result) == 5:
                break
    for fallback in DEFAULT_PALETTE_COLORS:
        if len(result) >= 5:
            break
        result.append(fallback)
    return result[:5]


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

    # Active 5-color page background palette (offered as 1-click swatches in Book Layout)
    palette_name: str = DEFAULT_PALETTE_NAME
    palette_colors: list[str] = field(default_factory=lambda: list(DEFAULT_PALETTE_COLORS))

    # Print bleed (mm)
    bleed_mm: float = 0.0

    def dimensions_label(self) -> str:
        return format_dimensions(self.page_width_mm, self.page_height_mm)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["palette_colors"] = normalize_palette_colors(self.palette_colors)
        data["schema_version"] = FORMAT_SCHEMA_VERSION
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BookFormat:
        valid_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        if "palette_colors" in filtered:
            filtered["palette_colors"] = normalize_palette_colors(filtered["palette_colors"])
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
