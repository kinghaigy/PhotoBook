"""Single-piece wrap Cover + Spine renderer and print-ready Cover PDF exporter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt
from PyQt6.QtGui import QColor, QFont, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from ..models.album import (
    PAGE_IDX_BACK_COVER,
    PAGE_IDX_FRONT_COVER,
    PAGE_IDX_SPINE,
    SUPPORTED_IMAGE_EXTENSIONS,
    AlbumProject,
    BookCoverSpec,
)
from .image_cache import ImageCache, apply_rotation_image, load_oriented_image
from .page_renderer import MM_PER_INCH, PT_PER_INCH, PageRenderer, compute_image_draw_rect
from .pdf_exporter import patch_pdf_page_boxes

COVER_LAYOUT_STYLES: tuple[tuple[str, str], ...] = (
    ("framed", "Framed Photo + Title"),
    ("full_bleed", "Full-Bleed Photo + Title Band"),
    ("minimal_text", "Minimal Typography Only"),
    ("photo_only", "Full-Bleed Photo Only"),
)


@dataclass
class ComputedCoverLayout:
    sheet_rect: QRectF
    trim_rect: QRectF
    back_rect: QRectF
    spine_rect: QRectF
    front_rect: QRectF
    back_safe: QRectF
    front_safe: QRectF
    front_photo_rect: QRectF | None
    back_photo_rect: QRectF | None
    hinge_px: float
    px_per_mm: float


class CoverRenderer:
    """Renders a single-piece wrap Cover Spread (Back Cover | Spine | Front Cover)."""

    @staticmethod
    def _make_font(family: str, size_pt: float, px_per_mm: float, *, bold: bool = False, italic: bool = False) -> QFont:
        font = QFont(family)
        px = max(1.0, size_pt * (MM_PER_INCH / PT_PER_INCH) * px_per_mm)
        font.setPixelSize(max(1, int(round(px))))
        font.setBold(bold)
        font.setItalic(italic)
        return font

    @staticmethod
    def compute_cover_layout(
        project: AlbumProject,
        cover: BookCoverSpec,
        sheet_rect: QRectF,
    ) -> ComputedCoverLayout:
        fmt = project.book_format
        sheet_w_mm, sheet_h_mm = cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        px_per_mm = min(sheet_rect.width() / max(1.0, sheet_w_mm), sheet_rect.height() / max(1.0, sheet_h_mm))

        bleed_px = cover.bleed_mm * px_per_mm
        hinge_px = cover.hinge_mm * px_per_mm
        safe_px = cover.safe_margin_mm * px_per_mm
        page_w_px = fmt.page_width_mm * px_per_mm
        page_h_px = fmt.page_height_mm * px_per_mm
        spine_w_px = max(0.0, cover.spine_width_mm) * px_per_mm

        trim_rect = QRectF(
            sheet_rect.left() + bleed_px,
            sheet_rect.top() + bleed_px,
            2.0 * page_w_px + spine_w_px,
            page_h_px,
        )
        back_rect = QRectF(trim_rect.left(), trim_rect.top(), page_w_px, page_h_px)
        spine_rect = QRectF(back_rect.right(), trim_rect.top(), spine_w_px, page_h_px)
        front_rect = QRectF(spine_rect.right(), trim_rect.top(), page_w_px, page_h_px)
        back_safe = back_rect.adjusted(safe_px, safe_px, -(safe_px + hinge_px), -safe_px)
        front_safe = front_rect.adjusted(safe_px + hinge_px, safe_px, -safe_px, -safe_px)

        style = cover.effective_layout_style
        front_title = cover.front_title.strip()
        front_sub = cover.front_subtitle.strip()

        if style == "minimal_text":
            front_photo_rect: QRectF | None = None
        elif style in ("full_bleed", "photo_only"):
            front_photo_rect = QRectF(
                front_rect.left(),
                sheet_rect.top(),
                sheet_rect.right() - front_rect.left(),
                sheet_rect.height(),
            )
        else:
            top_pad = 26.0 * px_per_mm if front_title else 8.0 * px_per_mm
            bot_pad = 18.0 * px_per_mm if front_sub else 8.0 * px_per_mm
            front_photo_rect = front_safe.adjusted(6.0 * px_per_mm, top_pad, -6.0 * px_per_mm, -bot_pad)

        back_text = cover.back_text.strip()
        bh = back_safe.height() * (0.48 if back_text else 0.52)
        bw = min(back_safe.width() * 0.72, bh * 1.35)
        bx = back_safe.center().x() - bw * 0.5
        by = back_safe.top() + back_safe.height() * (0.14 if back_text else 0.22)
        back_photo_rect = QRectF(bx, by, bw, bh) if (bw > 4 and bh > 4) else None

        return ComputedCoverLayout(
            sheet_rect=QRectF(sheet_rect),
            trim_rect=trim_rect,
            back_rect=back_rect,
            spine_rect=spine_rect,
            front_rect=front_rect,
            back_safe=back_safe,
            front_safe=front_safe,
            front_photo_rect=front_photo_rect,
            back_photo_rect=back_photo_rect,
            hinge_px=hinge_px,
            px_per_mm=px_per_mm,
        )

    @classmethod
    def render_cover(
        cls,
        painter: QPainter,
        project: AlbumProject,
        cover: BookCoverSpec,
        sheet_rect: QRectF,
        *,
        image_cache: ImageCache | None = None,
        print_mode: bool = False,
        show_guides: bool = False,
        interactive_hints: bool = False,
        selected_zone: str | None = None,  # "front" or "back"
        drop_zone: str | None = None,  # "front" or "back"
        accent_color: QColor | None = None,
    ) -> ComputedCoverLayout:
        """Render full cover wrap (including bleed) into sheet_rect."""
        fmt = project.book_format
        layout = cls.compute_cover_layout(project, cover, sheet_rect)
        px_per_mm = layout.px_per_mm
        safe_px = cover.safe_margin_mm * px_per_mm
        style = cover.effective_layout_style
        hl = accent_color or QColor("#3DAEE9")

        bg_col = QColor(cover.background_color)
        if not bg_col.isValid():
            bg_col = QColor("#FFFFFF")
        fg_col = QColor(cover.text_color)
        if not fg_col.isValid():
            fg_col = QColor("#1F2328")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 1. Background across the entire wrap/bleed sheet
        painter.fillRect(sheet_rect, bg_col)

        # 2. Front cover photo (or drop hint in interactive editor)
        front_safe = layout.front_safe
        front_title = cover.front_title.strip()
        front_sub = cover.front_subtitle.strip()
        if layout.front_photo_rect is not None and layout.front_photo_rect.width() > 4 and layout.front_photo_rect.height() > 4:
            if cover.front_photo_rel_path:
                cls._draw_cover_photo(
                    painter,
                    project,
                    cover.front_photo_rel_path,
                    layout.front_photo_rect,
                    zoom=cover.front_zoom,
                    pan_x=cover.front_pan_x,
                    pan_y=cover.front_pan_y,
                    image_cache=image_cache,
                    print_mode=print_mode,
                )
            elif interactive_hints:
                cls._draw_empty_drop_zone(
                    painter,
                    layout.front_photo_rect,
                    "Front Cover Photo\nDrop photo from tray",
                    hl,
                    is_selected=(selected_zone == "front"),
                    is_drop=(drop_zone == "front"),
                )

        # Front title & subtitle (hidden for "photo_only")
        if style != "photo_only" and (front_title or front_sub):
            title_font = cls._make_font(fmt.title_font_family, max(20.0, fmt.title_font_size_pt * 1.45), px_per_mm, bold=True)
            sub_font = cls._make_font(fmt.body_font_family, max(11.0, fmt.body_font_size_pt * 1.1), px_per_mm)
            if style == "full_bleed" and cover.front_photo_rel_path:
                band_h = (28.0 if front_sub else 18.0) * px_per_mm
                band_rect = QRectF(front_safe.left(), front_safe.top() + front_safe.height() * 0.12, front_safe.width(), band_h)
                band_bg = QColor(bg_col)
                band_bg.setAlpha(215)
                painter.fillRect(band_rect, band_bg)
                title_rect = QRectF(
                    band_rect.left() + 4 * px_per_mm,
                    band_rect.top() + 2 * px_per_mm,
                    band_rect.width() - 8 * px_per_mm,
                    band_h * (0.62 if front_sub else 0.9),
                )
                sub_rect = QRectF(
                    band_rect.left() + 4 * px_per_mm,
                    title_rect.bottom(),
                    band_rect.width() - 8 * px_per_mm,
                    band_h * 0.34,
                )
            elif style == "framed" and (cover.front_photo_rel_path or interactive_hints):
                title_rect = QRectF(front_safe.left(), front_safe.top() + 2 * px_per_mm, front_safe.width(), 22.0 * px_per_mm)
                sub_rect = QRectF(front_safe.left(), front_safe.bottom() - 16.0 * px_per_mm, front_safe.width(), 14.0 * px_per_mm)
            else:
                mid_y = front_safe.center().y()
                title_rect = QRectF(front_safe.left(), mid_y - 20.0 * px_per_mm, front_safe.width(), 22.0 * px_per_mm)
                sub_rect = QRectF(front_safe.left(), mid_y + 4.0 * px_per_mm, front_safe.width(), 16.0 * px_per_mm)

            painter.setPen(fg_col)
            if front_title:
                painter.setFont(title_font)
                painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, front_title)
            if front_sub:
                painter.setFont(sub_font)
                painter.drawText(sub_rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, front_sub)

        # 3. Spine text (rotated 90° clockwise, top-to-bottom per print convention)
        spine_text = cover.spine_text.strip()
        if spine_text and cover.spine_width_mm >= 4.0:
            painter.save()
            max_pt = min(14.0, max(6.5, cover.spine_width_mm * 0.52 * (PT_PER_INCH / MM_PER_INCH)))
            spine_font = cls._make_font(fmt.title_font_family, max_pt, px_per_mm, bold=True)
            painter.setFont(spine_font)
            painter.setPen(fg_col)
            painter.translate(layout.spine_rect.center())
            painter.rotate(90.0)
            rot_rect = QRectF(
                -(layout.spine_rect.height() * 0.5 - safe_px),
                -(layout.spine_rect.width() * 0.5),
                max(10.0, layout.spine_rect.height() - 2.0 * safe_px),
                layout.spine_rect.width(),
            )
            painter.drawText(rot_rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine, spine_text)
            painter.restore()

        # 4. Back cover photo & blurb
        back_safe = layout.back_safe
        back_text = cover.back_text.strip()
        if layout.back_photo_rect is not None:
            if cover.back_photo_rel_path:
                cls._draw_cover_photo(
                    painter,
                    project,
                    cover.back_photo_rel_path,
                    layout.back_photo_rect,
                    zoom=cover.back_zoom,
                    pan_x=cover.back_pan_x,
                    pan_y=cover.back_pan_y,
                    image_cache=image_cache,
                    print_mode=print_mode,
                )
            elif interactive_hints and drop_zone == "back":
                cls._draw_empty_drop_zone(
                    painter,
                    layout.back_photo_rect,
                    "Back Cover Photo\nDrop photo here",
                    hl,
                    is_selected=(selected_zone == "back"),
                    is_drop=True,
                )

        if back_text:
            blurb_font = cls._make_font(fmt.body_font_family, fmt.body_font_size_pt, px_per_mm)
            painter.setFont(blurb_font)
            painter.setPen(fg_col)
            if cover.back_photo_rel_path:
                blurb_rect = QRectF(
                    back_safe.left() + 8 * px_per_mm,
                    back_safe.top() + back_safe.height() * 0.66,
                    back_safe.width() - 16 * px_per_mm,
                    back_safe.height() * 0.28,
                )
            else:
                blurb_rect = back_safe.adjusted(10 * px_per_mm, 14 * px_per_mm, -10 * px_per_mm, -14 * px_per_mm)
            painter.drawText(blurb_rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, back_text)

        # Selection / drop highlight on filled front/back cover photos
        if interactive_hints:
            for zname, zrect, has_pic in (
                ("front", layout.front_photo_rect, bool(cover.front_photo_rel_path)),
                ("back", layout.back_photo_rect, bool(cover.back_photo_rel_path)),
            ):
                if zrect is not None and has_pic and (selected_zone == zname or drop_zone == zname):
                    pen = QPen(hl, 3.0 if drop_zone == zname else 2.2)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(zrect)
                    if drop_zone == zname:
                        ov = QColor(hl)
                        ov.setAlpha(45)
                        painter.fillRect(zrect, ov)

        # 5. Non-printing Cover Print Guides (preview only)
        if show_guides and not print_mode:
            cls._draw_cover_guides(painter, cover, layout)

        painter.restore()
        return layout

    @staticmethod
    def _draw_empty_drop_zone(
        painter: QPainter,
        rect: QRectF,
        label: str,
        accent: QColor,
        *,
        is_selected: bool,
        is_drop: bool,
    ) -> None:
        painter.save()
        fill = QColor(accent)
        fill.setAlpha(42 if is_drop else 16)
        painter.fillRect(rect, fill)
        pen = QPen(accent if (is_drop or is_selected) else QColor("#9AA0A6"), 2.0 if is_drop else 1.2, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(rect)
        painter.setPen(accent if is_drop else QColor("#7B828D"))
        f = QFont()
        f.setPixelSize(max(10, min(13, int(rect.height() * 0.08))))
        painter.setFont(f)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    @staticmethod
    def _draw_cover_photo(
        painter: QPainter,
        project: AlbumProject,
        rel_path: str,
        target: QRectF,
        *,
        zoom: float = 1.0,
        pan_x: float = 0.0,
        pan_y: float = 0.0,
        image_cache: ImageCache | None,
        print_mode: bool,
    ) -> None:
        abs_path = project.resolve_photo_path(rel_path)
        photo = project.photo_by_path(rel_path)
        rot = photo.rotation if photo is not None else 0
        if print_mode:
            max_dim = max(1200, min(int(max(target.width(), target.height()) * max(1.0, zoom) * 1.25), 8000))
            img = load_oriented_image(abs_path, max_dim=max_dim)
            img_or_pm = apply_rotation_image(img, rot) if not img.isNull() else None
        else:
            desired = max(400, min(1400, int(max(target.width(), target.height()) * max(1.0, zoom) * 1.4)))
            if image_cache is not None:
                img_or_pm = image_cache.get_best_available(abs_path, desired, rotation=rot)
            else:
                img = load_oriented_image(abs_path, max_dim=desired)
                img_or_pm = apply_rotation_image(img, rot) if not img.isNull() else None
        if img_or_pm is None:
            return
        draw_rect = compute_image_draw_rect(
            target, float(img_or_pm.width()), float(img_or_pm.height()), zoom=zoom, pan_x=pan_x, pan_y=pan_y
        )
        painter.save()
        painter.setClipRect(target)
        if hasattr(img_or_pm, "toImage"):
            painter.drawPixmap(draw_rect, img_or_pm, QRectF(0, 0, img_or_pm.width(), img_or_pm.height()))
        else:
            painter.drawImage(draw_rect, img_or_pm)
        painter.restore()

    @staticmethod
    def _draw_cover_guides(
        painter: QPainter,
        cover: BookCoverSpec,
        layout: ComputedCoverLayout,
    ) -> None:
        painter.save()
        sheet_rect = layout.sheet_rect
        trim_rect = layout.trim_rect
        back_rect = layout.back_rect
        spine_rect = layout.spine_rect
        front_rect = layout.front_rect

        bleed_pen = QPen(QColor(215, 55, 95, 210), 1.3, Qt.PenStyle.DashLine)
        bleed_pen.setCosmetic(True)
        painter.setPen(bleed_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(sheet_rect)

        trim_pen = QPen(QColor(35, 35, 35, 190), 1.1, Qt.PenStyle.SolidLine)
        trim_pen.setCosmetic(True)
        painter.setPen(trim_pen)
        painter.drawRect(trim_rect)

        spine_pen = QPen(QColor(210, 125, 25, 220), 1.3, Qt.PenStyle.DashLine)
        spine_pen.setCosmetic(True)
        painter.setPen(spine_pen)
        painter.drawLine(QPointF(spine_rect.left(), sheet_rect.top()), QPointF(spine_rect.left(), sheet_rect.bottom()))
        painter.drawLine(QPointF(spine_rect.right(), sheet_rect.top()), QPointF(spine_rect.right(), sheet_rect.bottom()))

        if layout.hinge_px > 0.5:
            hinge_fill = QColor(210, 125, 25, 34)
            painter.fillRect(QRectF(spine_rect.left() - layout.hinge_px, trim_rect.top(), layout.hinge_px, trim_rect.height()), hinge_fill)
            painter.fillRect(QRectF(spine_rect.right(), trim_rect.top(), layout.hinge_px, trim_rect.height()), hinge_fill)

        safe_pen = QPen(QColor(25, 145, 210, 210), 1.1, Qt.PenStyle.DotLine)
        safe_pen.setCosmetic(True)
        painter.setPen(safe_pen)
        painter.drawRect(layout.back_safe)
        painter.drawRect(layout.front_safe)

        lbl_font = QFont()
        lbl_font.setPixelSize(10)
        lbl_font.setBold(True)
        painter.setFont(lbl_font)
        painter.setPen(QColor(180, 40, 75))
        painter.drawText(
            QRectF(sheet_rect.left() + 4, sheet_rect.top() + 2, 220, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"{'Wrap ' if cover.is_hardcover else ''}Bleed: {cover.bleed_mm:g} mm",
        )
        painter.setPen(QColor(95, 102, 114))
        painter.drawText(QRectF(back_rect.left(), trim_rect.top() + 3, back_rect.width(), 14), Qt.AlignmentFlag.AlignCenter, "BACK COVER")
        painter.drawText(QRectF(front_rect.left(), trim_rect.top() + 3, front_rect.width(), 14), Qt.AlignmentFlag.AlignCenter, "FRONT COVER")
        painter.restore()


def export_cover_pdf(project: AlbumProject, output_path: Path, *, dpi: int = 300) -> Path:
    """Export a print-ready single-piece Cover + Spine wrap PDF with exact TrimBox and BleedBox."""
    out_path = Path(output_path).resolve()
    if out_path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS or out_path.suffix.lower() != ".pdf":
        raise ValueError(f"Refusing to export cover PDF to non-PDF path: {out_path}")
    if project.project_file is not None and out_path == project.project_file.resolve():
        raise ValueError(f"Refusing to overwrite project file: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    fmt = project.book_format
    cover = project.cover
    trim_w_mm, trim_h_mm = cover.trim_size_mm(fmt.page_width_mm, fmt.page_height_mm)
    sheet_w_mm, sheet_h_mm = cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)

    writer = QPdfWriter(str(out_path))
    writer.setTitle(f"{project.name} — Cover")
    writer.setCreator("Photobook")
    writer.setResolution(max(72, int(dpi)))

    page_size = QPageSize(QSizeF(sheet_w_mm, sheet_h_mm), QPageSize.Unit.Millimeter)
    page_layout = QPageLayout(
        page_size,
        QPageLayout.Orientation.Portrait,
        QMarginsF(0.0, 0.0, 0.0, 0.0),
        QPageLayout.Unit.Millimeter,
    )
    writer.setPageLayout(page_layout)

    px_per_mm = dpi / MM_PER_INCH
    sheet_rect = QRectF(0.0, 0.0, sheet_w_mm * px_per_mm, sheet_h_mm * px_per_mm)

    painter = QPainter()
    if not painter.begin(writer):
        raise RuntimeError(f"Could not open PDF writer for {out_path}")
    try:
        CoverRenderer.render_cover(
            painter,
            project,
            cover,
            sheet_rect,
            image_cache=None,
            print_mode=True,
            show_guides=False,
        )
    finally:
        painter.end()

    patch_pdf_page_boxes(
        out_path,
        trim_w_mm=trim_w_mm,
        trim_h_mm=trim_h_mm,
        bleed_mm=cover.bleed_mm,
        crop_margin_mm=0.0,
    )
    return out_path


def export_combined_cover_wrap_pdf(
    project: AlbumProject,
    output_path: Path,
    *,
    dpi: int = 300,
    bleed_mm: float | None = None,
) -> Path:
    """Export the unified Back Cover | Spine | Front Cover pages together as a single wrap PDF."""
    out_path = Path(output_path).resolve()
    if out_path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS or out_path.suffix.lower() != ".pdf":
        raise ValueError(f"Refusing to export cover PDF to non-PDF path: {out_path}")
    if project.project_file is not None and out_path == project.project_file.resolve():
        raise ValueError(f"Refusing to overwrite project file: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    fmt = project.book_format
    cover = project.cover
    b_mm = max(0.0, cover.bleed_mm if bleed_mm is None else bleed_mm)
    spine_w_mm = max(3.0, cover.spine_width_mm)
    trim_w_mm = 2.0 * fmt.page_width_mm + spine_w_mm
    trim_h_mm = fmt.page_height_mm
    sheet_w_mm = trim_w_mm + 2.0 * b_mm
    sheet_h_mm = trim_h_mm + 2.0 * b_mm

    writer = QPdfWriter(str(out_path))
    writer.setTitle(f"{project.name} — Cover Wrap")
    writer.setCreator("Photobook")
    writer.setResolution(max(72, int(dpi)))

    page_size = QPageSize(QSizeF(sheet_w_mm, sheet_h_mm), QPageSize.Unit.Millimeter)
    page_layout = QPageLayout(
        page_size,
        QPageLayout.Orientation.Portrait,
        QMarginsF(0.0, 0.0, 0.0, 0.0),
        QPageLayout.Unit.Millimeter,
    )
    writer.setPageLayout(page_layout)

    px_per_mm = dpi / MM_PER_INCH
    b_px = b_mm * px_per_mm
    pw_px = fmt.page_width_mm * px_per_mm
    ph_px = fmt.page_height_mm * px_per_mm
    sw_px = spine_w_mm * px_per_mm
    sheet_h_px = sheet_h_mm * px_per_mm

    back_trim = QRectF(b_px, b_px, pw_px, ph_px)
    spine_trim = QRectF(back_trim.right(), b_px, sw_px, ph_px)
    front_trim = QRectF(spine_trim.right(), b_px, pw_px, ph_px)

    back_bleed = QRectF(0.0, 0.0, b_px + pw_px, sheet_h_px)
    spine_bleed = QRectF(spine_trim.left(), 0.0, sw_px, sheet_h_px)
    front_bleed = QRectF(front_trim.left(), 0.0, pw_px + b_px, sheet_h_px)

    painter = QPainter()
    if not painter.begin(writer):
        raise RuntimeError(f"Could not open PDF writer for {out_path}")
    try:
        for idx, page_obj, t_rect, bl_rect in (
            (PAGE_IDX_BACK_COVER, project.back_cover_page, back_trim, back_bleed),
            (PAGE_IDX_SPINE, project.spine_page, spine_trim, spine_bleed),
            (PAGE_IDX_FRONT_COVER, project.front_cover_page, front_trim, front_bleed),
        ):
            painter.save()
            painter.setClipRect(bl_rect)
            PageRenderer.render_page(
                painter,
                project,
                page_obj,
                idx,
                t_rect,
                image_cache=None,
                print_mode=True,
                interactive_hints=False,
                bleed_rect=bl_rect,
            )
            painter.restore()
    finally:
        painter.end()

    patch_pdf_page_boxes(
        out_path,
        trim_w_mm=trim_w_mm,
        trim_h_mm=trim_h_mm,
        bleed_mm=b_mm,
        crop_margin_mm=0.0,
    )
    return out_path
