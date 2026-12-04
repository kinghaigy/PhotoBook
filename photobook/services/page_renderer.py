"""Shared WYSIWYG page layout & painting engine used by both screen canvas and PDF export."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen, QPixmap

from ..models.album import AlbumProject, BookPage, SlotPlacement, format_dd_mm_yyyy
from ..models.book_format import BookFormat
from ..models.templates import compute_slot_rect, get_template
from .image_cache import ImageCache, apply_rotation_image, load_oriented_image

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0


@dataclass
class ComputedSlotGeometry:
    slot_index: int
    outer_rect: QRectF
    photo_rect: QRectF
    caption_rect: QRectF | None
    ages_rect: QRectF | None = None
    kind: str = "photo"  # "photo" or "text"
    valign: str = "center"  # "top", "center", or "bottom"


@dataclass
class ComputedPageLayout:
    page_rect: QRectF
    content_rect: QRectF
    title_rect: QRectF | None
    page_number_rect: QRectF | None
    slots: list[ComputedSlotGeometry]
    px_per_mm: float


def compute_image_draw_rect(
    photo_rect: QRectF,
    img_w: float,
    img_h: float,
    zoom: float = 1.0,
    pan_x: float = 0.0,
    pan_y: float = 0.0,
) -> QRectF:
    """Compute the unclipped image rect covering photo_rect with resolution-independent zoom/pan."""
    if img_w <= 0 or img_h <= 0 or photo_rect.width() <= 0 or photo_rect.height() <= 0:
        return QRectF(photo_rect)

    zoom = max(1.0, min(6.0, zoom))
    pan_x = max(-1.0, min(1.0, pan_x))
    pan_y = max(-1.0, min(1.0, pan_y))

    slot_aspect = photo_rect.width() / photo_rect.height()
    img_aspect = img_w / img_h

    if img_aspect > slot_aspect:
        base_h = photo_rect.height()
        base_w = base_h * img_aspect
    else:
        base_w = photo_rect.width()
        base_h = base_w / img_aspect

    draw_w = base_w * zoom
    draw_h = base_h * zoom

    slack_x = max(0.0, (draw_w - photo_rect.width()) * 0.5)
    slack_y = max(0.0, (draw_h - photo_rect.height()) * 0.5)

    cx = photo_rect.center().x() + pan_x * slack_x
    cy = photo_rect.center().y() + pan_y * slack_y

    return QRectF(cx - draw_w * 0.5, cy - draw_h * 0.5, draw_w, draw_h)


def resolve_slot_caption(project: AlbumProject, slot: SlotPlacement) -> str:
    if not slot.show_caption:
        return ""
    if slot.caption_override is not None:
        return slot.caption_override.strip()
    photo = project.photo_by_path(slot.photo_rel_path)
    if photo is None:
        return ""
    return photo.caption.strip()


def resolve_slot_ages_line(project: AlbumProject, slot: SlotPlacement) -> str:
    """Resolve optional date and family ages line: 'DD-MM-YYYY - <Name 1>: <Age>, <Name 2>: <Age>'."""
    if not slot.photo_rel_path:
        return ""
    if not slot.show_date and not slot.shown_people_ids:
        return ""
    photo = project.photo_by_path(slot.photo_rel_path)
    if photo is None:
        return ""
    date_part = format_dd_mm_yyyy(photo.effective_date) if slot.show_date else ""
    ages_part = project.format_people_ages_line(slot.shown_people_ids, photo.effective_date) if slot.shown_people_ids else ""
    if date_part and ages_part:
        return f"{date_part} - {ages_part}"
    return date_part or ages_part


def _blend_hex(fg_hex: str, bg_hex: str, ratio: float) -> QColor:
    fg = QColor(fg_hex)
    bg = QColor(bg_hex)
    if not fg.isValid():
        fg = QColor("#4A4A4A")
    if not bg.isValid():
        bg = QColor("#FFFFFF")
    inv = 1.0 - ratio
    return QColor(
        int(round(fg.red() * inv + bg.red() * ratio)),
        int(round(fg.green() * inv + bg.green() * ratio)),
        int(round(fg.blue() * inv + bg.blue() * ratio)),
    )


class PageRenderer:
    """Renders any BookPage identically to a screen canvas or high-DPI QPdfWriter."""

    @staticmethod
    def compute_layout(
        project: AlbumProject,
        page: BookPage,
        page_index: int,
        target_rect: QRectF,
    ) -> ComputedPageLayout:
        fmt: BookFormat = project.book_format
        px_per_mm_x = target_rect.width() / max(1.0, fmt.page_width_mm)
        px_per_mm_y = target_rect.height() / max(1.0, fmt.page_height_mm)
        px_per_mm = min(px_per_mm_x, px_per_mm_y)

        # Page 0 (page 1) is right-hand (inner margin left); page 1 (page 2) is left-hand (inner margin right)
        is_right_page = (page_index % 2) == 0
        left_mm = fmt.margin_inner_mm if is_right_page else fmt.margin_outer_mm
        right_mm = fmt.margin_outer_mm if is_right_page else fmt.margin_inner_mm
        top_mm = fmt.margin_top_mm
        bottom_mm = fmt.margin_bottom_mm

        x0 = target_rect.left() + left_mm * px_per_mm
        x1 = target_rect.right() - right_mm * px_per_mm
        y0 = target_rect.top() + top_mm * px_per_mm
        y1 = target_rect.bottom() - bottom_mm * px_per_mm

        title_rect: QRectF | None = None
        has_title = page.show_title and bool(page.title.strip())
        if has_title:
            title_h = fmt.title_space_mm * px_per_mm
            title_rect = QRectF(x0, y0, max(1.0, x1 - x0), title_h)
            y0 += title_h + max(1.5, fmt.photo_spacing_mm * 0.5) * px_per_mm

        page_number_rect: QRectF | None = None
        if fmt.show_page_numbers:
            pn_h = max(4.5, fmt.page_number_font_size_pt * (MM_PER_INCH / PT_PER_INCH) * 1.45) * px_per_mm
            pn_y = target_rect.bottom() - max(bottom_mm * 0.68, 4.5) * px_per_mm
            page_number_rect = QRectF(x0, pn_y, max(1.0, x1 - x0), pn_h)

        content_rect = QRectF(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))

        template = get_template(page.template_id)
        page.ensure_slot_count()
        gutter_px = fmt.photo_spacing_mm * px_per_mm
        caption_gap_px = 1.4 * px_per_mm
        caption_h_px = fmt.caption_space_mm * px_per_mm

        slots: list[ComputedSlotGeometry] = []
        ages_h_px = max(4.2, fmt.caption_font_size_pt * (MM_PER_INCH / PT_PER_INCH) * 1.45) * px_per_mm
        line_gap_px = 0.8 * px_per_mm
        for idx, spec in enumerate(template.slots):
            sx, sy, sw, sh = compute_slot_rect(
                content_rect.x(),
                content_rect.y(),
                content_rect.width(),
                content_rect.height(),
                spec,
                gutter_px,
                inset_fraction=template.inset_fraction,
            )
            outer = QRectF(sx, sy, sw, sh)
            if spec.kind == "text":
                slots.append(
                    ComputedSlotGeometry(
                        idx,
                        outer,
                        QRectF(outer),
                        None,
                        None,
                        kind="text",
                        valign=spec.valign,
                    )
                )
                continue

            slot = page.slots[idx]
            caption_text = resolve_slot_caption(project, slot)
            ages_text = resolve_slot_ages_line(project, slot)

            # Calculate required height below photo_rect for description (line 1) + ages (line 2)
            desc_h = (caption_h_px * 0.72 if ages_text else caption_h_px) if caption_text else 0.0
            ages_h = ages_h_px if ages_text else 0.0
            total_below = 0.0
            if desc_h > 0 and ages_h > 0:
                total_below = caption_gap_px + desc_h + line_gap_px + ages_h
            elif desc_h > 0:
                total_below = caption_gap_px + desc_h
            elif ages_h > 0:
                total_below = caption_gap_px + ages_h

            if total_below > 0.0 and sh > total_below + 8.0 * px_per_mm:
                photo_rect = QRectF(sx, sy, sw, sh - total_below)
                cur_y = photo_rect.bottom() + caption_gap_px
                caption_rect: QRectF | None = None
                ages_rect: QRectF | None = None
                if desc_h > 0:
                    caption_rect = QRectF(sx, cur_y, sw, desc_h)
                    cur_y += desc_h + line_gap_px
                if ages_h > 0:
                    ages_rect = QRectF(sx, cur_y, sw, ages_h)
            else:
                photo_rect = QRectF(outer)
                caption_rect = None
                ages_rect = None
            slots.append(
                ComputedSlotGeometry(
                    idx,
                    outer,
                    photo_rect,
                    caption_rect,
                    ages_rect,
                    kind="photo",
                    valign="top",
                )
            )

        return ComputedPageLayout(
            page_rect=QRectF(target_rect),
            content_rect=content_rect,
            title_rect=title_rect,
            page_number_rect=page_number_rect,
            slots=slots,
            px_per_mm=px_per_mm,
        )

    @staticmethod
    def _make_font(family: str, size_pt: float, px_per_mm: float, *, bold: bool = False, italic: bool = False) -> QFont:
        font = QFont(family)
        px_size = max(1.0, size_pt * (MM_PER_INCH / PT_PER_INCH) * px_per_mm)
        font.setPixelSize(max(1, int(round(px_size))))
        font.setBold(bold)
        font.setItalic(italic)
        return font

    @classmethod
    def render_page(
        cls,
        painter: QPainter,
        project: AlbumProject,
        page: BookPage,
        page_index: int,
        target_rect: QRectF,
        *,
        image_cache: ImageCache | None = None,
        print_mode: bool = False,
        interactive_hints: bool = False,
        selected_slot: int | None = None,
        drop_target_slot: int | None = None,
        crop_slot: int | None = None,
        accent_color: QColor | None = None,
        bleed_rect: QRectF | None = None,
    ) -> ComputedPageLayout:
        """Render a complete page into target_rect on painter."""
        fmt = project.book_format
        layout = cls.compute_layout(project, page, page_index, target_rect)
        px_per_mm = layout.px_per_mm

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 1. Page paper background (extends to bleed_rect in PDF export if bleed > 0)
        bg_hex = page.background_override or fmt.background_color
        bg_color = QColor(bg_hex)
        if not bg_color.isValid():
            bg_color = QColor("#FFFFFF")
        fill_rect = bleed_rect if bleed_rect is not None else target_rect
        painter.fillRect(fill_rect, bg_color)

        # 2. Page Title
        if layout.title_rect is not None and page.title.strip():
            title_font = cls._make_font(
                fmt.title_font_family,
                fmt.title_font_size_pt,
                px_per_mm,
                bold=fmt.title_bold,
            )
            painter.setFont(title_font)
            painter.setPen(QColor(fmt.title_color))
            align_map = {
                "left": Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "center": Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                "right": Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            }
            align = align_map.get(fmt.title_alignment, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            painter.drawText(layout.title_rect, align | Qt.TextFlag.TextSingleLine, page.title.strip())

        # 3. Photo & Story Text Slots + Captions
        hl = accent_color or QColor("#3DAEE9")
        for geom in layout.slots:
            slot = page.slots[geom.slot_index]
            if geom.kind == "text":
                cls._render_text_slot(
                    painter,
                    project,
                    page,
                    slot,
                    geom,
                    px_per_mm=px_per_mm,
                    interactive_hints=interactive_hints,
                    is_selected=(selected_slot == geom.slot_index),
                    accent_color=hl,
                )
            else:
                cls._render_slot(
                    painter,
                    project,
                    page,
                    slot,
                    geom,
                    px_per_mm=px_per_mm,
                    image_cache=image_cache,
                    print_mode=print_mode,
                    interactive_hints=interactive_hints,
                    is_selected=(selected_slot == geom.slot_index),
                    is_drop_target=(drop_target_slot == geom.slot_index),
                    is_crop_active=(crop_slot == geom.slot_index),
                    accent_color=hl,
                )

        # 4. Page Number
        if layout.page_number_rect is not None:
            pn_font = cls._make_font(fmt.caption_font_family, fmt.page_number_font_size_pt, px_per_mm)
            painter.setFont(pn_font)
            painter.setPen(QColor(fmt.page_number_color))
            is_right_page = (page_index % 2) == 0
            align = (
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                if is_right_page
                else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            painter.drawText(layout.page_number_rect, align, str(page_index + 1))

        painter.restore()
        return layout

    @classmethod
    def _render_text_slot(
        cls,
        painter: QPainter,
        project: AlbumProject,
        page: BookPage,
        slot: SlotPlacement,
        geom: ComputedSlotGeometry,
        *,
        px_per_mm: float,
        interactive_hints: bool,
        is_selected: bool,
        accent_color: QColor,
    ) -> None:
        fmt = project.book_format
        rect = geom.outer_rect
        heading = slot.text_heading.strip()
        body = slot.text_body.strip()
        has_content = bool(heading or body)

        if not has_content:
            if interactive_hints:
                painter.save()
                fill = QColor(accent_color)
                fill.setAlpha(24 if is_selected else 10)
                painter.fillRect(rect, fill)
                pen = QPen(accent_color if is_selected else QColor("#9AA0A6"), 2.0 if is_selected else 1.2, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawRect(rect)
                painter.setPen(QColor("#666B73"))
                hint_font = QFont(fmt.body_font_family)
                hint_font.setPixelSize(max(10, min(14, int(rect.height() * 0.08))))
                painter.setFont(hint_font)
                msg = (
                    "Chapter Title / Intro\nClick to add title & text"
                    if page.template_id == "chapter_title"
                    else "Story Text Area\nClick to write a heading & story"
                )
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
                painter.restore()
            return

        painter.save()
        pad = 2.5 * px_per_mm
        inner = rect.adjusted(pad, pad, -pad, -pad)
        if inner.width() <= 4 or inner.height() <= 4:
            painter.restore()
            return

        align_map = {
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
            "justify": Qt.AlignmentFlag.AlignJustify,
        }
        h_align = align_map.get(slot.text_align, Qt.AlignmentFlag.AlignHCenter)

        is_chapter = page.template_id == "chapter_title"
        heading_pt = (fmt.title_font_size_pt * 1.25) if is_chapter else (fmt.title_font_size_pt * 0.86)
        body_pt = slot.text_font_size_pt if slot.text_font_size_pt is not None else (
            fmt.body_font_size_pt * 1.1 if is_chapter else fmt.body_font_size_pt
        )

        heading_font = cls._make_font(fmt.title_font_family, heading_pt, px_per_mm, bold=fmt.title_bold)
        body_font = cls._make_font(fmt.body_font_family, body_pt, px_per_mm)
        heading_gap = 4.0 * px_per_mm

        h_metrics = QFontMetricsF(heading_font)
        b_metrics = QFontMetricsF(body_font)

        heading_h = (
            h_metrics.boundingRect(QRectF(0, 0, inner.width(), inner.height()), h_align | Qt.TextFlag.TextWordWrap, heading).height()
            if heading
            else 0.0
        )
        body_h = (
            b_metrics.boundingRect(QRectF(0, 0, inner.width(), inner.height()), h_align | Qt.TextFlag.TextWordWrap, body).height()
            if body
            else 0.0
        )
        total_h = heading_h + (heading_gap if (heading and body) else 0.0) + body_h

        valign = slot.text_valign or geom.valign
        cur_y = inner.top()
        if total_h < inner.height():
            if valign == "center":
                cur_y = inner.top() + (inner.height() - total_h) * 0.5
            elif valign == "bottom":
                cur_y = inner.bottom() - total_h

        painter.setClipRect(inner)
        if heading:
            painter.setFont(heading_font)
            painter.setPen(QColor(fmt.title_color))
            h_rect = QRectF(inner.left(), cur_y, inner.width(), max(1.0, inner.bottom() - cur_y))
            painter.drawText(h_rect, h_align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, heading)
            cur_y += heading_h + heading_gap

        if body and cur_y < inner.bottom():
            painter.setFont(body_font)
            painter.setPen(QColor(fmt.title_color if not is_chapter else fmt.caption_color))
            b_rect = QRectF(inner.left(), cur_y, inner.width(), max(1.0, inner.bottom() - cur_y))
            painter.drawText(b_rect, h_align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, body)

        painter.restore()

        if interactive_hints and is_selected:
            painter.save()
            pen = QPen(accent_color, 2.2, Qt.PenStyle.SolidLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(rect)
            painter.restore()

    @classmethod
    def _render_slot(
        cls,
        painter: QPainter,
        project: AlbumProject,
        page: BookPage,
        slot: SlotPlacement,
        geom: ComputedSlotGeometry,
        *,
        px_per_mm: float,
        image_cache: ImageCache | None,
        print_mode: bool,
        interactive_hints: bool,
        is_selected: bool,
        is_drop_target: bool,
        is_crop_active: bool,
        accent_color: QColor,
    ) -> None:
        photo_rect = geom.photo_rect
        fmt = project.book_format

        if slot.photo_rel_path:
            abs_path = project.resolve_photo_path(slot.photo_rel_path)
            photo_item = project.photo_by_path(slot.photo_rel_path)
            rot = photo_item.rotation if photo_item is not None else 0
            img_or_pm: QImage | QPixmap | None = None

            if print_mode:
                # High-resolution load tailored for print target (no blur, no excessive RAM)
                target_max = int(max(photo_rect.width(), photo_rect.height()) * max(1.0, slot.zoom) * 1.25)
                img = load_oriented_image(abs_path, max_dim=max(1200, min(target_max, 8000)))
                if not img.isNull():
                    img_or_pm = apply_rotation_image(img, rot)
            else:
                desired_dim = max(360, int(max(photo_rect.width(), photo_rect.height()) * max(1.0, slot.zoom) * 1.4))
                desired_dim = min(desired_dim, 1600)
                if image_cache is not None:
                    img_or_pm = image_cache.get_best_available(abs_path, desired_dim, rotation=rot)
                else:
                    img = load_oriented_image(abs_path, max_dim=desired_dim)
                    if not img.isNull():
                        img_or_pm = apply_rotation_image(img, rot)

            if img_or_pm is not None:
                img_w = float(img_or_pm.width())
                img_h = float(img_or_pm.height())
                draw_rect = compute_image_draw_rect(
                    photo_rect, img_w, img_h, zoom=slot.zoom, pan_x=slot.pan_x, pan_y=slot.pan_y
                )

                # If actively in Shift-crop mode, faintly show the overflow area outside the crop window
                if interactive_hints and is_crop_active:
                    painter.save()
                    painter.setOpacity(0.28)
                    if isinstance(img_or_pm, QPixmap):
                        painter.drawPixmap(draw_rect, img_or_pm, QRectF(0, 0, img_w, img_h))
                    else:
                        painter.drawImage(draw_rect, img_or_pm)
                    painter.restore()

                painter.save()
                painter.setClipRect(photo_rect)
                if isinstance(img_or_pm, QPixmap):
                    painter.drawPixmap(draw_rect, img_or_pm, QRectF(0, 0, img_w, img_h))
                else:
                    painter.drawImage(draw_rect, img_or_pm)
                painter.restore()

                # Draw crop resize handles & crop guide grid when in Shift-crop mode
                if interactive_hints and is_crop_active:
                    cls._draw_crop_overlay(painter, photo_rect, draw_rect, accent_color)
            else:
                # Loading or missing image placeholder
                is_missing = not abs_path.is_file()
                painter.save()
                painter.fillRect(photo_rect, QColor("#F5E9D8") if is_missing else QColor("#E4E6EA"))
                if is_missing:
                    warn_pen = QPen(QColor("#D9822B"), 1.5, Qt.PenStyle.DashLine)
                    warn_pen.setCosmetic(True)
                    painter.setPen(warn_pen)
                    painter.drawRect(photo_rect)
                painter.setPen(QColor("#9A5B13") if is_missing else QColor("#6E737D"))
                label = f"Missing photo\n{Path(slot.photo_rel_path).name}" if is_missing else "Loading…"
                font = cls._make_font(fmt.caption_font_family, 8.5, px_per_mm)
                painter.setFont(font)
                painter.drawText(photo_rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, label)
                painter.restore()
        elif interactive_hints:
            # Empty slot placeholder (shown only in editor, never in print PDF!)
            painter.save()
            fill = QColor(accent_color)
            fill.setAlpha(38 if is_drop_target else 14)
            painter.fillRect(photo_rect, fill)

            border = QColor(accent_color) if (is_drop_target or is_selected) else QColor("#9AA0A6")
            pen = QPen(border, 2.0 if is_drop_target else 1.2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(photo_rect)

            painter.setPen(QColor("#666B73") if not is_drop_target else accent_color)
            hint_font = QFont(fmt.caption_font_family)
            hint_font.setPixelSize(max(10, min(14, int(photo_rect.height() * 0.1))))
            painter.setFont(hint_font)
            msg = "Drop photo here" if is_drop_target else f"Photo {geom.slot_index + 1}\nDrop photo here"
            painter.drawText(photo_rect, Qt.AlignmentFlag.AlignCenter, msg)
            painter.restore()

        # Selection / drop highlight border in editor
        if interactive_hints and (is_drop_target or (is_selected and not is_crop_active)):
            painter.save()
            pen = QPen(accent_color, 3.0 if is_drop_target else 2.2, Qt.PenStyle.SolidLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(photo_rect)
            if is_drop_target and slot.photo_rel_path:
                overlay = QColor(accent_color)
                overlay.setAlpha(45)
                painter.fillRect(photo_rect, overlay)
            painter.restore()

        # Line 1: Photo Description / Caption
        if geom.caption_rect is not None:
            caption_text = resolve_slot_caption(project, slot)
            if caption_text:
                painter.save()
                cap_font = cls._make_font(
                    fmt.caption_font_family,
                    fmt.caption_font_size_pt,
                    px_per_mm,
                    italic=fmt.caption_italic,
                )
                painter.setFont(cap_font)
                painter.setPen(QColor(fmt.caption_color))
                metrics = QFontMetricsF(cap_font)
                fits_wrapped = (
                    metrics.boundingRect(geom.caption_rect, Qt.TextFlag.TextWordWrap, caption_text).height()
                    <= geom.caption_rect.height() * 1.15
                )
                if fits_wrapped and geom.ages_rect is None:
                    painter.drawText(
                        geom.caption_rect,
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                        caption_text,
                    )
                else:
                    elided = metrics.elidedText(
                        caption_text.replace("\n", " "),
                        Qt.TextElideMode.ElideRight,
                        geom.caption_rect.width(),
                    )
                    painter.drawText(
                        geom.caption_rect,
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                        elided,
                    )
                painter.restore()

        # Line 2: Slightly lighter Family Ages line (<Name 1>: <Age>, <Name 2>: <Age>)
        if geom.ages_rect is not None:
            ages_text = resolve_slot_ages_line(project, slot)
            if ages_text:
                painter.save()
                ages_font = cls._make_font(
                    fmt.caption_font_family,
                    max(6.5, fmt.caption_font_size_pt * 0.90),
                    px_per_mm,
                    italic=False,
                )
                painter.setFont(ages_font)
                bg_hex = page.background_override or fmt.background_color
                lighter_col = _blend_hex(fmt.caption_color, bg_hex, 0.34)
                painter.setPen(lighter_col)
                metrics = QFontMetricsF(ages_font)
                elided = metrics.elidedText(ages_text, Qt.TextElideMode.ElideRight, geom.ages_rect.width())
                painter.drawText(
                    geom.ages_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                    elided,
                )
                painter.restore()

    @staticmethod
    def _draw_crop_overlay(
        painter: QPainter,
        photo_rect: QRectF,
        draw_rect: QRectF,
        accent_color: QColor,
    ) -> None:
        """Draw rule-of-thirds crop guide on crop window and 8 resize handles on image bounds."""
        painter.save()

        # Rule-of-thirds subtle grid inside crop window
        grid_pen = QPen(QColor(255, 255, 255, 165), 1.0, Qt.PenStyle.SolidLine)
        grid_pen.setCosmetic(True)
        painter.setPen(grid_pen)
        for frac in (1.0 / 3.0, 2.0 / 3.0):
            x = photo_rect.left() + photo_rect.width() * frac
            y = photo_rect.top() + photo_rect.height() * frac
            painter.drawLine(QPointF(x, photo_rect.top()), QPointF(x, photo_rect.bottom()))
            painter.drawLine(QPointF(photo_rect.left(), y), QPointF(photo_rect.right(), y))

        # Crisp crop window frame
        crop_pen = QPen(accent_color, 2.4, Qt.PenStyle.SolidLine)
        crop_pen.setCosmetic(True)
        painter.setPen(crop_pen)
        painter.drawRect(photo_rect)

        # Dashed outline of full scaled image rect
        img_pen = QPen(QColor(255, 255, 255, 220), 1.4, Qt.PenStyle.DashLine)
        img_pen.setCosmetic(True)
        painter.setPen(img_pen)
        painter.drawRect(draw_rect)

        # Resize handles on the 4 corners and 4 mid-edges of draw_rect
        handle_r = 5.5
        handle_points = [
            draw_rect.topLeft(),
            draw_rect.topRight(),
            draw_rect.bottomLeft(),
            draw_rect.bottomRight(),
            QPointF(draw_rect.center().x(), draw_rect.top()),
            QPointF(draw_rect.center().x(), draw_rect.bottom()),
            QPointF(draw_rect.left(), draw_rect.center().y()),
            QPointF(draw_rect.right(), draw_rect.center().y()),
        ]
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QPen(accent_color, 1.8))
        for pt in handle_points:
            painter.drawRect(QRectF(pt.x() - handle_r, pt.y() - handle_r, handle_r * 2, handle_r * 2))

        painter.restore()
