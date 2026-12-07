"""Shared WYSIWYG page layout & painting engine used by both screen canvas and PDF export."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextCursor,
    QTextDocument,
    QTextOption,
)

from ..models.album import (
    PAGE_IDX_BACK_COVER,
    PAGE_IDX_FRONT_COVER,
    PAGE_IDX_SPINE,
    AlbumProject,
    BookPage,
    SlotPlacement,
    format_dd_mm_yyyy,
)
from ..models.book_format import BookFormat, is_dark_hex_color
from ..models.rich_text import has_inline_markup, rich_text_to_html, rich_text_to_plain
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
    overlay_caption: bool = False


@dataclass
class ComputedPageLayout:
    page_rect: QRectF
    content_rect: QRectF
    title_rect: QRectF | None
    page_number_rect: QRectF | None
    slots: list[ComputedSlotGeometry]
    px_per_mm: float
    no_padding: bool = False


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
        raw = slot.caption_override.strip()
        return raw if rich_text_to_plain(raw).strip() else ""
    photo = project.photo_by_path(slot.photo_rel_path)
    if photo is None:
        return ""
    raw = photo.caption.strip()
    return raw if rich_text_to_plain(raw).strip() else ""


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
    def effective_ink_is_light(fmt: BookFormat, page: BookPage) -> bool:
        """Return True when light ink should be used on this page (respects Auto WCAG contrast or Dark/Light override)."""
        mode = getattr(page, "text_color_mode", "auto")
        if mode == "light":
            return True
        if mode == "dark":
            return False
        bg_hex = page.background_override or fmt.background_color
        return is_dark_hex_color(bg_hex)

    @classmethod
    def resolve_page_ink_colors(
        cls,
        fmt: BookFormat,
        page: BookPage,
    ) -> tuple[QColor, QColor, QColor, QColor, QColor]:
        """Return (title_col, caption_col, ages_col, page_num_col, hint_col) adapted for page BG contrast."""
        bg_hex = page.background_override or fmt.background_color
        use_light = cls.effective_ink_is_light(fmt, page)
        if use_light:
            title_c = QColor("#F6F7F9")
            cap_c = QColor("#E4E8EE")
            ages_c = _blend_hex("#E4E8EE", bg_hex, 0.28)
            pn_c = QColor("#C6CED9")
            hint_c = QColor("#B4BDC9")
            return (title_c, cap_c, ages_c, pn_c, hint_c)

        # Dark ink: honor custom book format colors when they are dark, else fall back to crisp dark charcoal
        title_c = QColor(fmt.title_color)
        if not title_c.isValid() or not is_dark_hex_color(title_c.name()):
            title_c = QColor("#1E1E1E")
        cap_c = QColor(fmt.caption_color)
        if not cap_c.isValid() or not is_dark_hex_color(cap_c.name()):
            cap_c = QColor("#4A4A4A")
        ages_c = _blend_hex(cap_c.name(), bg_hex, 0.32)
        pn_c = QColor(fmt.page_number_color)
        if not pn_c.isValid() or pn_c.lightness() > 175:
            pn_c = QColor("#666B73")
        hint_c = QColor("#666B73")
        return (title_c, cap_c, ages_c, pn_c, hint_c)

    @staticmethod
    def compute_layout(
        project: AlbumProject,
        page: BookPage,
        page_index: int,
        target_rect: QRectF,
        *,
        bleed_rect: QRectF | None = None,
    ) -> ComputedPageLayout:
        fmt: BookFormat = project.book_format
        page_w_mm, page_h_mm = project.page_dimensions_mm(page_index)
        px_per_mm_x = target_rect.width() / max(1.0, page_w_mm)
        px_per_mm_y = target_rect.height() / max(1.0, page_h_mm)
        px_per_mm = min(px_per_mm_x, px_per_mm_y)

        is_spine = page_index == PAGE_IDX_SPINE
        if is_spine:
            left_mm = min(1.8, page_w_mm * 0.14)
            right_mm = left_mm
            top_mm = min(10.0, page_h_mm * 0.05)
            bottom_mm = top_mm
        else:
            # Front Cover & odd pages (0, 2, ...) have spine on left; Back Cover & even pages (1, 3, ...) on right
            if page_index == PAGE_IDX_FRONT_COVER:
                is_right_page = True
            elif page_index == PAGE_IDX_BACK_COVER:
                is_right_page = False
            else:
                is_right_page = (page_index % 2) == 0
            left_mm = fmt.margin_inner_mm if is_right_page else fmt.margin_outer_mm
            right_mm = fmt.margin_outer_mm if is_right_page else fmt.margin_inner_mm
            top_mm = fmt.margin_top_mm
            bottom_mm = fmt.margin_bottom_mm

        x0 = target_rect.left() + left_mm * px_per_mm
        x1 = target_rect.right() - right_mm * px_per_mm
        y0 = target_rect.top() + top_mm * px_per_mm
        y1 = target_rect.bottom() - bottom_mm * px_per_mm

        template = get_template(page.template_id)
        page.ensure_slot_count()

        is_no_padding = bool(page.no_padding or template.full_bleed)
        if is_no_padding:
            # Zero-padding full-bleed layout: internal seams divide target_rect equally while
            # outer edges extend seamlessly into bleed_rect (PDF export & live bleed preview).
            fb_rect = QRectF(bleed_rect) if bleed_rect is not None else QRectF(target_rect)
            eps = 1e-4
            slots: list[ComputedSlotGeometry] = []
            for idx, spec in enumerate(template.slots):
                if spec.kind == "text":
                    # Keep text slots safely inside trimmed page with quiet margins
                    t_left = target_rect.left() + (max(6.0, left_mm * 0.5) * px_per_mm if spec.x0 <= eps else spec.x0 * target_rect.width() + 4.0 * px_per_mm)
                    t_right = target_rect.right() - (max(6.0, right_mm * 0.5) * px_per_mm if spec.x1 >= 1.0 - eps else (1.0 - spec.x1) * target_rect.width() + 4.0 * px_per_mm)
                    t_top = target_rect.top() + (max(6.0, top_mm * 0.5) * px_per_mm if spec.y0 <= eps else spec.y0 * target_rect.height() + 4.0 * px_per_mm)
                    t_bot = target_rect.bottom() - (max(6.0, bottom_mm * 0.5) * px_per_mm if spec.y1 >= 1.0 - eps else (1.0 - spec.y1) * target_rect.height() + 4.0 * px_per_mm)
                    outer = QRectF(t_left, t_top, max(1.0, t_right - t_left), max(1.0, t_bot - t_top))
                    slots.append(
                        ComputedSlotGeometry(
                            idx,
                            outer,
                            QRectF(outer),
                            None,
                            None,
                            kind="text",
                            valign=spec.valign,
                            overlay_caption=False,
                        )
                    )
                else:
                    sx0 = fb_rect.left() if spec.x0 <= eps else (target_rect.left() + spec.x0 * target_rect.width())
                    sx1 = fb_rect.right() if spec.x1 >= 1.0 - eps else (target_rect.left() + spec.x1 * target_rect.width())
                    sy0 = fb_rect.top() if spec.y0 <= eps else (target_rect.top() + spec.y0 * target_rect.height())
                    sy1 = fb_rect.bottom() if spec.y1 >= 1.0 - eps else (target_rect.top() + spec.y1 * target_rect.height())
                    outer = QRectF(sx0, sy0, max(1.0, sx1 - sx0), max(1.0, sy1 - sy0))
                    slots.append(
                        ComputedSlotGeometry(
                            idx,
                            outer,
                            QRectF(outer),
                            None,
                            None,
                            kind="photo",
                            valign="top",
                            overlay_caption=True,
                        )
                    )

            title_rect: QRectF | None = None
            if not template.full_bleed and page.show_title and page.title.strip() and not is_spine:
                safe_l = target_rect.left() + (13.0 if is_right_page else 6.5) * px_per_mm
                safe_r = target_rect.right() - (6.5 if is_right_page else 13.0) * px_per_mm
                title_h = fmt.title_space_mm * px_per_mm
                title_rect = QRectF(safe_l, target_rect.top() + 6.5 * px_per_mm, max(1.0, safe_r - safe_l), title_h)

            page_number_rect: QRectF | None = None
            if fmt.show_page_numbers and page.show_page_number and page_index >= 0:
                pn_h_mm = max(5.2, fmt.page_number_font_size_pt * (MM_PER_INCH / PT_PER_INCH) * 1.65)
                pn_bottom_gap_mm = 6.5
                pn_h = pn_h_mm * px_per_mm
                pn_y = target_rect.bottom() - (pn_bottom_gap_mm + pn_h_mm) * px_per_mm
                safe_l = target_rect.left() + (13.0 if is_right_page else 6.5) * px_per_mm
                safe_r = target_rect.right() - (6.5 if is_right_page else 13.0) * px_per_mm
                page_number_rect = QRectF(safe_l, pn_y, max(1.0, safe_r - safe_l), pn_h)

            return ComputedPageLayout(
                page_rect=QRectF(target_rect),
                content_rect=QRectF(fb_rect),
                title_rect=title_rect,
                page_number_rect=page_number_rect,
                slots=slots,
                px_per_mm=px_per_mm,
                no_padding=True,
            )

        title_rect: QRectF | None = None
        has_title = page.show_title and bool(page.title.strip())
        if has_title:
            title_h = fmt.title_space_mm * px_per_mm
            title_rect = QRectF(x0, y0, max(1.0, x1 - x0), title_h)
            y0 += title_h + max(1.5, fmt.photo_spacing_mm * 0.5) * px_per_mm

        page_number_rect: QRectF | None = None
        if fmt.show_page_numbers and page.show_page_number and page_index >= 0:
            pn_h_mm = max(4.5, fmt.page_number_font_size_pt * (MM_PER_INCH / PT_PER_INCH) * 1.45)
            # Keep page numbers strictly inside the >= 5 mm bottom quiet area
            pn_bottom_gap_mm = max(5.5, bottom_mm * 0.35)
            pn_h = pn_h_mm * px_per_mm
            pn_y = target_rect.bottom() - (pn_bottom_gap_mm + pn_h_mm) * px_per_mm
            page_number_rect = QRectF(x0, pn_y, max(1.0, x1 - x0), pn_h)

        content_rect = QRectF(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))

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

    @staticmethod
    def _build_rich_document(
        text: str,
        font: QFont,
        color: QColor,
        width: float,
        alignment: Qt.AlignmentFlag,
        paint_device,
        *,
        single_line: bool = False,
    ) -> QTextDocument:
        doc = QTextDocument()
        doc.setDocumentMargin(0.0)
        if paint_device is not None:
            doc.documentLayout().setPaintDevice(paint_device)
        doc.setDefaultFont(font)
        opt = QTextOption()
        opt.setAlignment(alignment)
        opt.setWrapMode(QTextOption.WrapMode.NoWrap if single_line else QTextOption.WrapMode.WordWrap)
        doc.setDefaultTextOption(opt)
        body_html = rich_text_to_html(text, single_line=single_line)
        doc.setHtml(f'<div style="color:{color.name()};">{body_html}</div>')
        doc.setTextWidth(-1.0 if single_line else max(1.0, width))
        return doc

    @staticmethod
    def _elide_rich_document(doc: QTextDocument, max_width: float) -> None:
        """Trim trailing characters and append '…' while preserving B/I/U formatting."""
        if doc.idealWidth() <= max_width or max_width <= 4.0:
            return
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        plain_len = len(doc.toPlainText())
        if plain_len == 0:
            return
        # Binary-search / step trim from end
        low, high = 0, plain_len
        while low < high:
            mid = (low + high + 1) // 2
            probe = doc.clone()
            probe.documentLayout().setPaintDevice(doc.documentLayout().paintDevice())
            c = QTextCursor(probe)
            c.setPosition(mid)
            c.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            c.insertText("…")
            if probe.idealWidth() <= max_width:
                low = mid
            else:
                high = mid - 1
        cursor.setPosition(low)
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText("…")

    @staticmethod
    def _draw_rich_document(
        painter: QPainter,
        doc: QTextDocument,
        rect: QRectF,
        color: QColor,
        *,
        vcenter: bool = False,
    ) -> None:
        painter.save()
        painter.setClipRect(rect)
        y = rect.top()
        if vcenter:
            doc_h = doc.size().height()
            if doc_h < rect.height():
                y = rect.top() + (rect.height() - doc_h) * 0.5
        painter.translate(rect.left(), y)
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.palette.setColor(QPalette.ColorRole.Text, color)
        ctx.clip = QRectF(0.0, 0.0, rect.width(), max(1.0, rect.height() - (y - rect.top())))
        doc.documentLayout().draw(painter, ctx)
        painter.restore()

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
        show_print_guides: bool = False,
    ) -> ComputedPageLayout:
        """Render a complete page into target_rect on painter."""
        fmt = project.book_format
        layout = cls.compute_layout(project, page, page_index, target_rect, bleed_rect=bleed_rect)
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

        # 2. Page Title (for standard padded pages; no-padding pages draw title as an overlay after photos)
        title_col, cap_col, _ages_col, pn_col, hint_col = cls.resolve_page_ink_colors(fmt, page)
        if not layout.no_padding and layout.title_rect is not None and page.title.strip():
            title_font = cls._make_font(
                fmt.title_font_family,
                fmt.title_font_size_pt,
                px_per_mm,
                bold=fmt.title_bold,
            )
            painter.setFont(title_font)
            painter.setPen(title_col)
            align_map = {
                "left": Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "center": Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                "right": Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            }
            align = align_map.get(fmt.title_alignment, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            painter.drawText(layout.title_rect, align | Qt.TextFlag.TextSingleLine, page.title.strip())

        # 3. Photo & Story Text Slots + Captions (or clean Blank Page hint in editor only)
        hl = accent_color or QColor("#3DAEE9")
        if not layout.slots and interactive_hints and page.template_id == "blank_page":
            painter.save()
            painter.setPen(hint_col)
            hint_font = QFont(fmt.body_font_family)
            hint_font.setPixelSize(max(10, min(14, int(target_rect.height() * 0.032))))
            painter.setFont(hint_font)
            painter.drawText(
                layout.content_rect,
                Qt.AlignmentFlag.AlignCenter,
                "Blank Page\n(Intentionally blank — unnumbered in print PDF)",
            )
            painter.restore()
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
                    is_spine=(page_index == PAGE_IDX_SPINE),
                )
            else:
                cls._render_slot(
                    painter,
                    project,
                    page,
                    page_index,
                    layout,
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

        # 3b. Overlay Page Title (when No-Padding is enabled AND Page Title is explicitly turned on)
        if layout.no_padding and layout.title_rect is not None and page.title.strip():
            cls._draw_overlay_title_box(painter, fmt, page, layout.title_rect, px_per_mm)

        # 4. Page Number
        if layout.page_number_rect is not None:
            pn_font = cls._make_font(fmt.caption_font_family, fmt.page_number_font_size_pt, px_per_mm)
            is_right_page = (page_index % 2) == 0
            pn_text = str(page_index + 1)
            if layout.no_padding:
                cls._draw_overlay_page_number_badge(
                    painter, page, layout.page_number_rect, pn_font, pn_text, is_right_page, px_per_mm
                )
            else:
                painter.setFont(pn_font)
                painter.setPen(pn_col)
                align = (
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    if is_right_page
                    else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
                painter.drawText(layout.page_number_rect, align, pn_text)

        # 5. Optional non-printing Print Guides overlay (Bleed, Trim, Safe Zone / Quiet Area)
        if show_print_guides and not print_mode:
            cls._draw_print_guides(painter, project, page_index, target_rect, px_per_mm)

        painter.restore()
        return layout

    @staticmethod
    def _draw_print_guides(
        painter: QPainter,
        project: AlbumProject,
        page_index: int,
        trim_rect: QRectF,
        px_per_mm: float,
    ) -> None:
        """Draw non-printing Bleed, Trim, and Quiet Area (Safe Zone) guides for print preflight."""
        fmt = project.book_format
        is_spine = page_index == PAGE_IDX_SPINE
        painter.save()
        guide_font = QFont(fmt.caption_font_family)
        guide_font.setPixelSize(max(9, min(11, int(round(3.0 * px_per_mm)))))
        painter.setFont(guide_font)

        # Bleed boundary (red/magenta dashed outside trim when bleed > 0)
        if fmt.bleed_mm > 0.0:
            b_px = fmt.bleed_mm * px_per_mm
            b_rect = trim_rect.adjusted(-b_px, -b_px, b_px, b_px)
            bleed_pen = QPen(QColor(215, 55, 95, 195), 1.2, Qt.PenStyle.DashLine)
            bleed_pen.setCosmetic(True)
            painter.setPen(bleed_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(b_rect)
            if not is_spine or b_rect.width() >= 48:
                painter.drawText(
                    QRectF(b_rect.left() + 4, b_rect.top() - 14, 140, 14),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"Bleed ({fmt.bleed_mm:g} mm)",
                )

        # Trim edge (crisp dark hairline)
        trim_pen = QPen(QColor(40, 40, 40, 160), 1.0, Qt.PenStyle.SolidLine)
        trim_pen.setCosmetic(True)
        painter.setPen(trim_pen)
        painter.drawRect(trim_rect)

        if is_spine:
            spine_w_mm, _ = project.page_dimensions_mm(page_index)
            safe_side = min(2.0, spine_w_mm * 0.16) * px_per_mm
            safe_tb = 5.0 * px_per_mm
            safe_rect = trim_rect.adjusted(safe_side, safe_tb, -safe_side, -safe_tb)
            if safe_rect.width() > 4 and safe_rect.height() > 10:
                safe_pen = QPen(QColor(25, 145, 210, 200), 1.2, Qt.PenStyle.DotLine)
                safe_pen.setCosmetic(True)
                painter.setPen(safe_pen)
                painter.drawRect(safe_rect)
            painter.restore()
            return

        # Quiet area / Safe Zone (cyan dashed: 5 mm outer/top/bottom, 12 mm inner binding gutter)
        if page_index == PAGE_IDX_FRONT_COVER:
            is_right_page = True
        elif page_index == PAGE_IDX_BACK_COVER:
            is_right_page = False
        else:
            is_right_page = (page_index % 2) == 0
        safe_outer = 5.0 * px_per_mm
        safe_inner = 12.0 * px_per_mm
        left_s = safe_inner if is_right_page else safe_outer
        right_s = safe_outer if is_right_page else safe_inner
        safe_rect = trim_rect.adjusted(left_s, safe_outer, -right_s, -safe_outer)
        if safe_rect.width() > 10 and safe_rect.height() > 10:
            safe_pen = QPen(QColor(25, 145, 210, 200), 1.2, Qt.PenStyle.DotLine)
            safe_pen.setCosmetic(True)
            painter.setPen(safe_pen)
            painter.drawRect(safe_rect)
            painter.drawText(
                QRectF(safe_rect.left() + 4, safe_rect.top() + 2, 180, 14),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "Safe Zone (5 mm / 12 mm spine)",
            )

        # Subtle spine edge indicator
        spine_x = trim_rect.left() if is_right_page else trim_rect.right()
        spine_pen = QPen(QColor(180, 120, 30, 175), 2.0, Qt.PenStyle.SolidLine)
        spine_pen.setCosmetic(True)
        painter.setPen(spine_pen)
        painter.drawLine(QPointF(spine_x, trim_rect.top()), QPointF(spine_x, trim_rect.bottom()))

        painter.restore()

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
        is_spine: bool = False,
    ) -> None:
        fmt = project.book_format
        rect = geom.outer_rect
        heading = slot.text_heading.strip()
        body = slot.text_body.strip()
        has_body = bool(rich_text_to_plain(body).strip())
        has_content = bool(heading or has_body)

        title_col, cap_col, _ages_col, _pn_col, hint_col = cls.resolve_page_ink_colors(fmt, page)
        if is_spine:
            painter.save()
            painter.setClipRect(rect)
            if not has_content:
                if interactive_hints:
                    fill = QColor(accent_color)
                    fill.setAlpha(24 if is_selected else 10)
                    painter.fillRect(rect, fill)
                    pen = QPen(
                        accent_color if is_selected else QColor("#9AA0A6"),
                        2.0 if is_selected else 1.2,
                        Qt.PenStyle.DashLine,
                    )
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawRect(rect)
                    painter.translate(rect.center())
                    painter.rotate(90.0)
                    painter.setPen(hint_col)
                    hint_font = QFont(fmt.body_font_family)
                    hint_font.setPixelSize(max(9, min(13, int(rect.width() * 0.55))))
                    painter.setFont(hint_font)
                    painter.drawText(
                        QRectF(-rect.height() * 0.48, -rect.width() * 0.5, rect.height() * 0.96, rect.width()),
                        Qt.AlignmentFlag.AlignCenter,
                        "Spine Text — click to edit",
                    )
                painter.restore()
                return

            # Render spine text rotated 90° clockwise (reading top-to-bottom along the vertical spine)
            painter.translate(rect.center())
            painter.rotate(90.0)
            spine_len = max(8.0, rect.height() - 4.0 * px_per_mm)
            spine_thick = max(4.0, rect.width())
            plain_body = rich_text_to_plain(body).strip()
            combined = f"{heading}  •  {plain_body}" if (heading and plain_body) else (heading or plain_body)
            # Fit cleanly within the physical spine thickness (~60% of spine width)
            spine_w_mm = project.page_dimensions_mm(PAGE_IDX_SPINE)[0]
            max_pt = max(6.5, min(fmt.title_font_size_pt * 0.85, spine_w_mm * 1.45))
            user_pt = slot.text_font_size_pt if slot.text_font_size_pt is not None else max_pt
            pt = min(max_pt, max(6.0, user_pt))
            s_font = cls._make_font(fmt.title_font_family, pt, px_per_mm, bold=fmt.title_bold)
            fm = QFontMetricsF(s_font)
            while pt > 6.0 and (fm.horizontalAdvance(combined) > spine_len * 0.96 or fm.height() > spine_thick * 0.86):
                pt -= 0.5
                s_font = cls._make_font(fmt.title_font_family, pt, px_per_mm, bold=fmt.title_bold)
                fm = QFontMetricsF(s_font)
            painter.setFont(s_font)
            painter.setPen(title_col)
            align_map = {
                "left": Qt.AlignmentFlag.AlignLeft,
                "center": Qt.AlignmentFlag.AlignHCenter,
                "right": Qt.AlignmentFlag.AlignRight,
            }
            h_align = align_map.get(slot.text_align, Qt.AlignmentFlag.AlignHCenter)
            painter.drawText(
                QRectF(-spine_len * 0.5, -spine_thick * 0.5, spine_len, spine_thick),
                h_align | Qt.AlignmentFlag.AlignVCenter,
                combined,
            )
            if interactive_hints and is_selected:
                painter.rotate(-90.0)
                painter.translate(-rect.center())
                pen = QPen(accent_color, 2.0)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect)
            painter.restore()
            return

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
                painter.setPen(hint_col)
                hint_font = QFont(fmt.body_font_family)
                hint_font.setPixelSize(max(10, min(14, int(rect.height() * 0.08))))
                painter.setFont(hint_font)
                msg = (
                    "Book Title Page\nClick to add book title & subtitle"
                    if page.template_id == "title_page"
                    else (
                        "Chapter Title / Intro\nClick to add title & text"
                        if page.template_id == "chapter_title"
                        else "Story Text Area\nClick to write a heading & story"
                    )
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

        is_title_page = page.template_id == "title_page"
        is_chapter = page.template_id == "chapter_title"
        if is_title_page:
            heading_pt = fmt.title_font_size_pt * 1.55
            body_pt = slot.text_font_size_pt if slot.text_font_size_pt is not None else fmt.body_font_size_pt * 1.15
        elif is_chapter:
            heading_pt = fmt.title_font_size_pt * 1.25
            body_pt = slot.text_font_size_pt if slot.text_font_size_pt is not None else fmt.body_font_size_pt * 1.1
        else:
            heading_pt = fmt.title_font_size_pt * 0.86
            body_pt = slot.text_font_size_pt if slot.text_font_size_pt is not None else fmt.body_font_size_pt

        heading_font = cls._make_font(fmt.title_font_family, heading_pt, px_per_mm, bold=fmt.title_bold)
        body_font = cls._make_font(fmt.body_font_family, body_pt, px_per_mm)
        body_color = cap_col if (is_chapter or is_title_page) else title_col
        heading_gap = (7.5 if is_title_page else 4.0) * px_per_mm

        h_metrics = QFontMetricsF(heading_font)

        heading_h = (
            h_metrics.boundingRect(QRectF(0, 0, inner.width(), inner.height()), h_align | Qt.TextFlag.TextWordWrap, heading).height()
            if heading
            else 0.0
        )
        body_doc = (
            cls._build_rich_document(body, body_font, body_color, inner.width(), h_align, painter.device())
            if has_body
            else None
        )
        body_h = body_doc.size().height() if body_doc is not None else 0.0
        total_h = heading_h + (heading_gap if (heading and has_body) else 0.0) + body_h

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
            painter.setPen(title_col)
            h_rect = QRectF(inner.left(), cur_y, inner.width(), max(1.0, inner.bottom() - cur_y))
            painter.drawText(h_rect, h_align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, heading)
            if is_title_page and has_body:
                rule_y = cur_y + heading_h + heading_gap * 0.45
                rule_w = min(inner.width() * 0.32, 42.0 * px_per_mm)
                rule_x = inner.center().x() - rule_w * 0.5
                rule_pen = QPen(cap_col, max(0.8, 0.35 * px_per_mm))
                painter.setPen(rule_pen)
                painter.drawLine(QPointF(rule_x, rule_y), QPointF(rule_x + rule_w, rule_y))
            cur_y += heading_h + heading_gap

        if body_doc is not None and cur_y < inner.bottom():
            b_rect = QRectF(inner.left(), cur_y, inner.width(), max(1.0, inner.bottom() - cur_y))
            cls._draw_rich_document(painter, body_doc, b_rect, body_color, vcenter=False)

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
        page_index: int,
        layout: ComputedPageLayout,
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

        # Overlay rectangular dark/light caption box inside lower-left corner on No-Padding pages
        if geom.overlay_caption and slot.photo_rel_path:
            caption_text = resolve_slot_caption(project, slot)
            ages_text = resolve_slot_ages_line(project, slot)
            if caption_text or ages_text:
                cls._draw_overlay_caption_box(
                    painter,
                    project,
                    page,
                    page_index,
                    layout,
                    slot,
                    photo_rect,
                    caption_text,
                    ages_text,
                    px_per_mm,
                )

        # Line 1: Photo Description / Caption (supports Bold, Italic, Underline)
        _t_col, cap_color, ages_color, _pn_c, _hint_c = cls.resolve_page_ink_colors(fmt, page)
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
                if has_inline_markup(caption_text):
                    wrapped_doc = cls._build_rich_document(
                        caption_text,
                        cap_font,
                        cap_color,
                        geom.caption_rect.width(),
                        Qt.AlignmentFlag.AlignLeft,
                        painter.device(),
                        single_line=False,
                    )
                    fits_wrapped = wrapped_doc.size().height() <= geom.caption_rect.height() * 1.15
                    if fits_wrapped and geom.ages_rect is None:
                        cls._draw_rich_document(painter, wrapped_doc, geom.caption_rect, cap_color, vcenter=False)
                    else:
                        line_doc = cls._build_rich_document(
                            caption_text,
                            cap_font,
                            cap_color,
                            -1.0,
                            Qt.AlignmentFlag.AlignLeft,
                            painter.device(),
                            single_line=True,
                        )
                        cls._elide_rich_document(line_doc, geom.caption_rect.width())
                        cls._draw_rich_document(painter, line_doc, geom.caption_rect, cap_color, vcenter=True)
                else:
                    painter.setFont(cap_font)
                    painter.setPen(cap_color)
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
                painter.setPen(ages_color)
                metrics = QFontMetricsF(ages_font)
                elided = metrics.elidedText(ages_text, Qt.TextElideMode.ElideRight, geom.ages_rect.width())
                painter.drawText(
                    geom.ages_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                    elided,
                )
                painter.restore()

    @staticmethod
    def _overlay_box_palette(style: str) -> tuple[QColor, QColor, QColor, QColor]:
        """Return (fill, border, primary_text, secondary_text) for 'dark' or 'light' overlay boxes."""
        if style == "light":
            return (
                QColor(255, 255, 255, 238),
                QColor(20, 24, 30, 48),
                QColor("#1B1E23"),
                QColor("#4E5560"),
            )
        return (
            QColor(18, 20, 24, 224),
            QColor(255, 255, 255, 42),
            QColor("#FFFFFF"),
            QColor("#D4DCE5"),
        )

    @classmethod
    def _draw_overlay_caption_box(
        cls,
        painter: QPainter,
        project: AlbumProject,
        page: BookPage,
        page_index: int,
        layout: ComputedPageLayout,
        slot: SlotPlacement,
        photo_rect: QRectF,
        caption_text: str,
        ages_text: str,
        px_per_mm: float,
    ) -> None:
        """Draw a crisp rectangular dark/light caption box inside the lower-left corner of a no-padding photo."""
        fmt = project.book_format
        page_rect = layout.page_rect
        vis = photo_rect.intersected(page_rect)
        if vis.width() < 12.0 * px_per_mm or vis.height() < 10.0 * px_per_mm:
            return

        if page_index == PAGE_IDX_FRONT_COVER:
            is_right_page = True
        elif page_index == PAGE_IDX_BACK_COVER:
            is_right_page = False
        else:
            is_right_page = (page_index % 2) == 0

        touches_left = vis.left() <= page_rect.left() + 1.0 * px_per_mm
        touches_bottom = vis.bottom() >= page_rect.bottom() - 1.0 * px_per_mm

        # Keep overlay caption safely inside print quiet area when touching a page edge
        left_inset = (13.0 if is_right_page else 6.5) * px_per_mm if touches_left else 3.2 * px_per_mm
        bottom_inset = 6.5 * px_per_mm if touches_bottom else 3.2 * px_per_mm

        # Avoid colliding with bottom-left page number badge on left-hand pages if Page # is enabled
        if (
            layout.page_number_rect is not None
            and not is_right_page
            and touches_left
            and touches_bottom
        ):
            bottom_inset += layout.page_number_rect.height() + 3.0 * px_per_mm

        pad_x = 3.2 * px_per_mm
        pad_y = 2.0 * px_per_mm
        line_gap = 0.9 * px_per_mm
        max_box_w = max(20.0 * px_per_mm, min(vis.width() - left_inset - 3.5 * px_per_mm, vis.width() * 0.86))
        max_text_w = max(12.0 * px_per_mm, max_box_w - 2.0 * pad_x)

        style = page.effective_caption_box_style(slot)
        fill_col, border_col, primary_col, secondary_col = cls._overlay_box_palette(style)

        cap_font = cls._make_font(
            fmt.caption_font_family,
            fmt.caption_font_size_pt,
            px_per_mm,
            italic=fmt.caption_italic,
        )
        ages_font = cls._make_font(
            fmt.caption_font_family,
            max(6.5, fmt.caption_font_size_pt * 0.90),
            px_per_mm,
            italic=False,
        )

        cap_doc: QTextDocument | None = None
        cap_w = 0.0
        cap_h = 0.0
        if caption_text:
            if has_inline_markup(caption_text):
                cap_doc = cls._build_rich_document(
                    caption_text,
                    cap_font,
                    primary_col,
                    max_text_w,
                    Qt.AlignmentFlag.AlignLeft,
                    painter.device(),
                    single_line=False,
                )
                cap_w = min(max_text_w, max(1.0, cap_doc.idealWidth()))
                cap_doc.setTextWidth(cap_w + 1.0)
                cap_h = cap_doc.size().height()
            else:
                fm = QFontMetricsF(cap_font)
                br = fm.boundingRect(
                    QRectF(0.0, 0.0, max_text_w, vis.height() * 0.45),
                    Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                    caption_text,
                )
                cap_w = min(max_text_w, br.width() + 2.0)
                cap_h = br.height()

        ages_w = 0.0
        ages_h = 0.0
        ages_elided = ""
        if ages_text:
            afm = QFontMetricsF(ages_font)
            ages_elided = afm.elidedText(ages_text, Qt.TextElideMode.ElideRight, max_text_w)
            ages_w = min(max_text_w, afm.horizontalAdvance(ages_elided) + 2.0)
            ages_h = afm.height()

        inner_w = max(cap_w, ages_w)
        inner_h = cap_h + (line_gap if (cap_h > 0 and ages_h > 0) else 0.0) + ages_h
        if inner_w <= 1.0 or inner_h <= 1.0:
            return

        box_w = min(max_box_w, inner_w + 2.0 * pad_x)
        box_h = min(vis.height() * 0.48, inner_h + 2.0 * pad_y)
        box_x = vis.left() + left_inset
        box_y = vis.bottom() - bottom_inset - box_h
        if box_y < vis.top() + 2.0 * px_per_mm:
            box_y = vis.top() + 2.0 * px_per_mm
        box_rect = QRectF(box_x, box_y, box_w, box_h)

        painter.save()
        painter.setClipRect(vis)
        painter.fillRect(box_rect, fill_col)
        b_pen = QPen(border_col, 1.0)
        b_pen.setCosmetic(True)
        painter.setPen(b_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box_rect)

        cur_y = box_rect.top() + pad_y
        text_x = box_rect.left() + pad_x
        avail_w = max(4.0, box_rect.width() - 2.0 * pad_x)

        if caption_text and cap_h > 0:
            c_rect = QRectF(text_x, cur_y, avail_w, min(cap_h + 2.0, box_rect.bottom() - pad_y - cur_y))
            if cap_doc is not None:
                cls._draw_rich_document(painter, cap_doc, c_rect, primary_col, vcenter=False)
            else:
                painter.setFont(cap_font)
                painter.setPen(primary_col)
                painter.drawText(
                    c_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                    caption_text,
                )
            cur_y += cap_h + line_gap

        if ages_elided and cur_y < box_rect.bottom() - pad_y:
            a_rect = QRectF(text_x, cur_y, avail_w, max(1.0, box_rect.bottom() - pad_y - cur_y))
            painter.setFont(ages_font)
            painter.setPen(secondary_col)
            painter.drawText(
                a_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                ages_elided,
            )
        painter.restore()

    @classmethod
    def _draw_overlay_page_number_badge(
        cls,
        painter: QPainter,
        page: BookPage,
        pn_rect: QRectF,
        pn_font: QFont,
        pn_text: str,
        is_right_page: bool,
        px_per_mm: float,
    ) -> None:
        """Render a crisp dark/light rectangular page-number badge on No-Padding pages when Page # is enabled."""
        fill_col, border_col, primary_col, _sec = cls._overlay_box_palette(page.effective_caption_box_style())
        fm = QFontMetricsF(pn_font)
        pad_x = 2.8 * px_per_mm
        badge_w = max(7.5 * px_per_mm, fm.horizontalAdvance(pn_text) + 2.0 * pad_x)
        badge_h = pn_rect.height()
        badge_x = (pn_rect.right() - badge_w) if is_right_page else pn_rect.left()
        badge_rect = QRectF(badge_x, pn_rect.top(), badge_w, badge_h)

        painter.save()
        painter.fillRect(badge_rect, fill_col)
        b_pen = QPen(border_col, 1.0)
        b_pen.setCosmetic(True)
        painter.setPen(b_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(badge_rect)
        painter.setFont(pn_font)
        painter.setPen(primary_col)
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, pn_text)
        painter.restore()

    @classmethod
    def _draw_overlay_title_box(
        cls,
        painter: QPainter,
        fmt: BookFormat,
        page: BookPage,
        title_rect: QRectF,
        px_per_mm: float,
    ) -> None:
        """Render an optional Page Title inside a matching dark/light rectangular overlay box on No-Padding pages."""
        title_txt = page.title.strip()
        if not title_txt:
            return
        fill_col, border_col, primary_col, _sec = cls._overlay_box_palette(page.effective_caption_box_style())
        title_font = cls._make_font(
            fmt.title_font_family,
            fmt.title_font_size_pt,
            px_per_mm,
            bold=fmt.title_bold,
        )
        fm = QFontMetricsF(title_font)
        pad_x = 4.0 * px_per_mm
        pad_y = 1.6 * px_per_mm
        box_w = min(title_rect.width(), fm.horizontalAdvance(title_txt) + 2.0 * pad_x)
        box_h = min(title_rect.height(), fm.height() + 2.0 * pad_y)
        if fmt.title_alignment == "center":
            bx = title_rect.center().x() - box_w * 0.5
        elif fmt.title_alignment == "right":
            bx = title_rect.right() - box_w
        else:
            bx = title_rect.left()
        box_rect = QRectF(bx, title_rect.top(), box_w, box_h)

        painter.save()
        painter.fillRect(box_rect, fill_col)
        b_pen = QPen(border_col, 1.0)
        b_pen.setCosmetic(True)
        painter.setPen(b_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box_rect)
        painter.setFont(title_font)
        painter.setPen(primary_col)
        painter.drawText(
            box_rect.adjusted(pad_x * 0.5, 0, -pad_x * 0.5, 0),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
            fm.elidedText(title_txt, Qt.TextElideMode.ElideRight, max(8.0, box_w - pad_x)),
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
