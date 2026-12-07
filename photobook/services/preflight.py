"""Print preflight checks (effective 300 DPI resolution, multiple-of-4 page count, quiet margins)."""

from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import QRectF

from ..models.album import AlbumProject
from .page_renderer import MM_PER_INCH, PageRenderer, compute_image_draw_rect


@dataclass(frozen=True)
class PhotoDpiIssue:
    page_index: int
    slot_index: int
    filename: str
    effective_dpi: float
    severity: str  # "error" (<200 DPI) or "warning" (200-299 DPI)


@dataclass
class PreflightReport:
    missing_placed: list[tuple[int, int, str]] = field(default_factory=list)
    dpi_issues: list[PhotoDpiIssue] = field(default_factory=list)
    page_count: int = 0
    pages_needed_for_multiple_of_4: int = 0
    margin_warnings: list[str] = field(default_factory=list)

    @property
    def has_issues(self) -> bool:
        return bool(
            self.missing_placed
            or self.dpi_issues
            or self.pages_needed_for_multiple_of_4 > 0
            or self.margin_warnings
        )


def compute_slot_effective_dpi(
    project: AlbumProject,
    page_index: int,
    slot_index: int,
    *,
    bleed_mm: float | None = None,
) -> float | None:
    """
    Compute exact effective print DPI for a placed photo accounting for page size,
    slot dimensions, crop aspect ratio, rotation, and crop zoom.
    """
    page = project.get_page_by_index(page_index)
    if page is None:
        return None
    if not (0 <= slot_index < len(page.slots)):
        return None
    slot = page.slots[slot_index]
    if not slot.photo_rel_path:
        return None
    photo = project.photo_by_path(slot.photo_rel_path)
    if photo is None:
        return None

    img_w, img_h = photo.display_dimensions
    if img_w <= 0 or img_h <= 0:
        return None

    fmt = project.book_format
    page_w_mm, page_h_mm = project.page_dimensions_mm(page_index)
    b = max(0.0, fmt.bleed_mm if bleed_mm is None else bleed_mm)
    trim_mm = QRectF(0.0, 0.0, page_w_mm, page_h_mm)
    bleed_rect = QRectF(-b, -b, page_w_mm + 2.0 * b, page_h_mm + 2.0 * b) if b > 0 else None
    layout = PageRenderer.compute_layout(project, page, page_index, trim_mm, bleed_rect=bleed_rect)
    if not (0 <= slot_index < len(layout.slots)):
        return None
    geom = layout.slots[slot_index]
    if geom.kind != "photo" or geom.photo_rect.width() <= 0.1 or geom.photo_rect.height() <= 0.1:
        return None

    draw_mm = compute_image_draw_rect(
        geom.photo_rect,
        float(img_w),
        float(img_h),
        zoom=slot.zoom,
        pan_x=slot.pan_x,
        pan_y=slot.pan_y,
    )
    if draw_mm.width() <= 0.1 or draw_mm.height() <= 0.1:
        return None

    dpi_x = img_w / (draw_mm.width() / MM_PER_INCH)
    dpi_y = img_h / (draw_mm.height() / MM_PER_INCH)
    return min(dpi_x, dpi_y)


def analyze_project_preflight(
    project: AlbumProject,
    *,
    recommended_dpi: int = 300,
    critical_dpi: int = 200,
    bleed_mm: float | None = None,
) -> PreflightReport:
    """Run print preflight checks across the entire project (covers, spine, and interior pages)."""
    report = PreflightReport(
        missing_placed=project.missing_placed_photos(),
        page_count=len(project.pages),
        pages_needed_for_multiple_of_4=(4 - (len(project.pages) % 4)) % 4 if project.pages else 4,
    )

    fmt = project.book_format
    if fmt.margin_top_mm < 5.0 or fmt.margin_bottom_mm < 5.0 or fmt.margin_outer_mm < 5.0:
        report.margin_warnings.append(
            "Top, bottom, and outer margins are recommended to be at least 5 mm (print quiet area)."
        )
    if fmt.margin_inner_mm < 10.0:
        report.margin_warnings.append(
            f"Inner binding margin is {fmt.margin_inner_mm:g} mm — 12–13 mm+ is recommended for bound books."
        )

    missing_keys = {(pg, sl) for pg, sl, _rel in report.missing_placed}
    for pg_idx, page in project.all_book_pages():
        for sl_idx, slot in enumerate(page.slots):
            if not slot.photo_rel_path or (pg_idx, sl_idx) in missing_keys:
                continue
            eff_dpi = compute_slot_effective_dpi(project, pg_idx, sl_idx, bleed_mm=bleed_mm)
            if eff_dpi is not None and eff_dpi < recommended_dpi:
                photo = project.photo_by_path(slot.photo_rel_path)
                fname = photo.filename if photo is not None else slot.photo_rel_path
                severity = "error" if eff_dpi < critical_dpi else "warning"
                report.dpi_issues.append(
                    PhotoDpiIssue(
                        page_index=pg_idx,
                        slot_index=sl_idx,
                        filename=fname,
                        effective_dpi=eff_dpi,
                        severity=severity,
                    )
                )

    return report
