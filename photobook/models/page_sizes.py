"""Common photobook print page sizes with metric and imperial dimensions."""

from __future__ import annotations

from dataclasses import dataclass

MM_PER_INCH = 25.4


def mm_to_inches(mm: float) -> float:
    return mm / MM_PER_INCH


def inches_to_mm(inches: float) -> float:
    return inches * MM_PER_INCH


def format_dimensions(width_mm: float, height_mm: float) -> str:
    """Return a clean human-readable string showing both metric and imperial dimensions."""
    w_in = mm_to_inches(width_mm)
    h_in = mm_to_inches(height_mm)
    return f"{width_mm:.0f} × {height_mm:.0f} mm ({w_in:.1f} × {h_in:.1f} in)"


@dataclass(frozen=True)
class PageSizePreset:
    id: str
    name: str
    width_mm: float
    height_mm: float
    orientation: str  # "Square", "Landscape", "Portrait"

    @property
    def width_in(self) -> float:
        return mm_to_inches(self.width_mm)

    @property
    def height_in(self) -> float:
        return mm_to_inches(self.height_mm)

    @property
    def display_label(self) -> str:
        return f"{self.name} — {format_dimensions(self.width_mm, self.height_mm)}"


COMMON_PAGE_SIZES: tuple[PageSizePreset, ...] = (
    PageSizePreset("square_8x8", '8×8" Square', 203.2, 203.2, "Square"),
    PageSizePreset("square_10x10", '10×10" Square', 254.0, 254.0, "Square"),
    PageSizePreset("square_12x12", '12×12" Square', 304.8, 304.8, "Square"),
    PageSizePreset("a4_landscape", "A4 Landscape", 297.0, 210.0, "Landscape"),
    PageSizePreset("a4_portrait", "A4 Portrait", 210.0, 297.0, "Portrait"),
    PageSizePreset("letter_landscape", '11×8.5" US Letter Landscape', 279.4, 215.9, "Landscape"),
    PageSizePreset("letter_portrait", '8.5×11" US Letter Portrait', 215.9, 279.4, "Portrait"),
    PageSizePreset("landscape_10x8", '10×8" Landscape', 254.0, 203.2, "Landscape"),
    PageSizePreset("portrait_8x10", '8×10" Portrait', 203.2, 254.0, "Portrait"),
    PageSizePreset("large_14x11", '14×11" Large Landscape', 355.6, 279.4, "Landscape"),
    PageSizePreset("a5_landscape", "A5 Landscape", 210.0, 148.0, "Landscape"),
    PageSizePreset("a5_portrait", "A5 Portrait", 148.0, 210.0, "Portrait"),
)


def find_matching_size_preset(width_mm: float, height_mm: float, tolerance_mm: float = 0.8) -> PageSizePreset | None:
    for preset in COMMON_PAGE_SIZES:
        if abs(preset.width_mm - width_mm) <= tolerance_mm and abs(preset.height_mm - height_mm) <= tolerance_mm:
            return preset
    return None
