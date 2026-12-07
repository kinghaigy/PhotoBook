"""Interactive WYSIWYG photobook page canvas: drop photos, drag-to-swap, Shift-drag crop & resize handles."""

from __future__ import annotations

import math

from pathlib import Path

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QLinearGradient, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..models.album import (
    PAGE_IDX_BACK_COVER,
    PAGE_IDX_FRONT_COVER,
    PAGE_IDX_SPINE,
    SUPPORTED_IMAGE_EXTENSIONS,
    AlbumProject,
    BookPage,
    SlotPlacement,
    format_dd_mm_yyyy,
)
from ..models.templates import get_template
from ..services.image_cache import ImageCache
from ..services.page_renderer import ComputedPageLayout, PageRenderer, compute_image_draw_rect
from .drag_drop import accept_external_drop_event, extract_dropped_paths, has_external_file_mime
from .photo_tray import MIME_PHOTO_REL_PATH, MIME_SLOT_SWAP
from .theme import blend_colors, is_dark_palette


class _PeopleHoverPopup(QFrame):
    """Compact floating popup anchored inside a hovered photo slot for rotation, caption, date & family ages."""

    rotate_requested = pyqtSignal(int, int)  # (slot_idx, delta_deg)
    caption_toggled = pyqtSignal(int, bool)  # (slot_idx, checked)
    date_toggled = pyqtSignal(int, bool)  # (slot_idx, checked)
    person_toggled = pyqtSignal(int, str, bool)  # (slot_idx, person_id, checked)
    pointer_entered = pyqtSignal()
    pointer_left = pyqtSignal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self._slot_idx: int = -1
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(8, 6, 8, 6)
        self._layout.setSpacing(3)
        self.hide()

    def enterEvent(self, event) -> None:
        self.pointer_entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.pointer_left.emit()
        super().leaveEvent(event)

    def slot_index(self) -> int:
        return self._slot_idx

    def populate(
        self,
        project: AlbumProject,
        slot_idx: int,
        slot: SlotPlacement,
    ) -> bool:
        """Populate rotate buttons and optional date/family age checkboxes."""
        self._slot_idx = slot_idx
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not slot.photo_rel_path:
            return False

        # Compact rotate buttons row (↺ / ↻)
        rot_row_w = QWidget(self)
        rot_row = QHBoxLayout(rot_row_w)
        rot_row.setContentsMargins(0, 0, 0, 2)
        rot_row.setSpacing(4)

        rot_lbl = QLabel("Rotate:", rot_row_w)
        rot_lbl.setObjectName("MutedLabel")
        rot_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
        rot_row.addWidget(rot_lbl)
        rot_row.addStretch()

        ccw_btn = QPushButton("↺", rot_row_w)
        ccw_btn.setToolTip("Rotate 90° counter-clockwise")
        ccw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        ccw_btn.setFixedSize(26, 22)
        ccw_btn.clicked.connect(lambda _c=False, s_idx=slot_idx: self.rotate_requested.emit(s_idx, -90))
        rot_row.addWidget(ccw_btn)

        cw_btn = QPushButton("↻", rot_row_w)
        cw_btn.setToolTip("Rotate 90° clockwise (R)")
        cw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cw_btn.setFixedSize(26, 22)
        cw_btn.clicked.connect(lambda _c=False, s_idx=slot_idx: self.rotate_requested.emit(s_idx, 90))
        rot_row.addWidget(cw_btn)

        self._layout.addWidget(rot_row_w)
        rot_row_w.show()
        rot_lbl.show()
        ccw_btn.show()
        cw_btn.show()

        photo = project.photo_by_path(slot.photo_rel_path)
        photo_date = photo.effective_date if photo is not None else ""
        date_str = format_dd_mm_yyyy(photo_date)

        hdr = QLabel("Show under photo:", self)
        hdr.setObjectName("MutedLabel")
        hdr.setStyleSheet("font-size: 11px; font-weight: 600;")
        self._layout.addWidget(hdr)
        hdr.show()

        cap_chk = QCheckBox("Image caption", self)
        cap_chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cap_chk.setStyleSheet("font-size: 11px;")
        cap_chk.setChecked(slot.show_caption)
        cap_chk.toggled.connect(
            lambda checked, s_idx=slot_idx: self.caption_toggled.emit(s_idx, checked)
        )
        self._layout.addWidget(cap_chk)
        cap_chk.show()

        if date_str:
            date_chk = QCheckBox(f"Date ({date_str})", self)
            date_chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            date_chk.setStyleSheet("font-size: 11px;")
            date_chk.setChecked(slot.show_date)
            date_chk.toggled.connect(
                lambda checked, s_idx=slot_idx: self.date_toggled.emit(s_idx, checked)
            )
            self._layout.addWidget(date_chk)
            date_chk.show()

        shown = set(slot.shown_people_ids)
        for person in project.people:
            age_str = person.age_on(photo_date) if photo_date else None
            label = f"{person.name} ({age_str})" if age_str else f"{person.name} (not yet born)"
            chk = QCheckBox(label, self)
            chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chk.setStyleSheet("font-size: 11px;")
            chk.setChecked(person.id in shown)
            if age_str is None:
                chk.setEnabled(False)
            chk.toggled.connect(
                lambda checked, s_idx=slot_idx, pid=person.id: self.person_toggled.emit(s_idx, pid, checked)
            )
            self._layout.addWidget(chk)
            chk.show()

        self._layout.invalidate()
        self._layout.activate()
        hint = self._layout.sizeHint()
        self.resize(max(hint.width(), 130), max(hint.height(), 36))
        return True


class PageCanvas(QWidget):
    """Interactive page editor with drag/drop placement, slot swapping, Shift-drag crop, and hover age popup."""

    slot_selected = pyqtSignal(int)  # -1 when no slot selected
    text_slot_activated = pyqtSignal(int)  # double-clicked a text slot
    page_modified = pyqtSignal()
    crop_mode_changed = pyqtSignal(int)  # active crop slot index or -1
    manage_people_requested = pyqtSignal()
    external_files_dropped_on_slot = pyqtSignal(int, list)  # (slot_idx, list[Path])
    drop_feedback = pyqtSignal(str)
    collaborative_drop_notice = pyqtSignal()

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._project: AlbumProject | None = None
        self._page_index: int = 0

        self._layout: ComputedPageLayout | None = None
        self._selected_slot: int = -1
        self._drop_target_slot: int = -1
        self._crop_slot: int = -1
        self._show_print_guides: bool = True

        # Pointer interaction state
        self._press_pos: QPointF | None = None
        self._press_slot: int = -1
        self._drag_mode: str | None = None  # "pan", "resize", "swap_pending"
        self._resize_handle: str | None = None  # "tl", "tr", "bl", "br", "t", "b", "l", "r"
        self._start_zoom: float = 1.0
        self._start_pan_x: float = 0.0
        self._start_pan_y: float = 0.0
        self._start_draw_rect: QRectF | None = None
        self._crop_dirty: bool = False

        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 260)

        # Floating hover popup for rotating photo and toggling date & family ages
        self._hover_slot: int = -1
        self._people_popup = _PeopleHoverPopup(self)
        self._people_popup.rotate_requested.connect(self.rotate_slot_photo)
        self._people_popup.caption_toggled.connect(self._on_popup_caption_toggled)
        self._people_popup.date_toggled.connect(self._on_popup_date_toggled)
        self._people_popup.person_toggled.connect(self._on_popup_person_toggled)
        self._people_popup.pointer_entered.connect(self._hide_popup_timer_stop)
        self._people_popup.pointer_left.connect(self._hide_popup_timer_start)
        self._hide_popup_timer = QTimer(self)
        self._hide_popup_timer.setSingleShot(True)
        self._hide_popup_timer.setInterval(260)
        self._hide_popup_timer.timeout.connect(self._maybe_hide_people_popup)

    def _hide_popup_timer_stop(self) -> None:
        self._hide_popup_timer.stop()

    def _hide_popup_timer_start(self) -> None:
        self._hide_popup_timer.start()

    def set_show_print_guides(self, show: bool) -> None:
        if self._show_print_guides != show:
            self._show_print_guides = show
            self.update()

    def set_page(self, project: AlbumProject | None, page_index: int) -> None:
        self._project = project
        self._page_index = page_index
        self._selected_slot = -1
        self._drop_target_slot = -1
        self._hide_people_popup()
        self._set_crop_slot(-1)
        self.update()
        self.slot_selected.emit(-1)

    def _slot_kind(self, slot_idx: int) -> str:
        page = self.current_page()
        if page is None:
            return "photo"
        tmpl = get_template(page.template_id)
        if 0 <= slot_idx < len(tmpl.slots):
            return tmpl.slots[slot_idx].kind
        return "photo"

    def _hide_people_popup(self) -> None:
        self._hide_popup_timer.stop()
        self._hover_slot = -1
        self._people_popup.hide()

    def _maybe_hide_people_popup(self) -> None:
        if not self._people_popup.underMouse():
            self._hover_slot = -1
            self._people_popup.hide()

    def _show_people_popup_for_slot(self, slot_idx: int) -> None:
        page = self.current_page()
        if (
            self._project is None
            or page is None
            or self._layout is None
            or not (0 <= slot_idx < len(page.slots))
            or self._slot_kind(slot_idx) != "photo"
            or not page.slots[slot_idx].photo_rel_path
        ):
            self._hide_people_popup()
            return

        self._hide_popup_timer.stop()
        if self._hover_slot != slot_idx or not self._people_popup.isVisible():
            self._hover_slot = slot_idx
            has_content = self._people_popup.populate(self._project, slot_idx, page.slots[slot_idx])
            if not has_content:
                self._hide_people_popup()
                return
            geom = self._layout.slots[slot_idx]
            pr = geom.photo_rect
            pw = self._people_popup.width()
            ph = self._people_popup.height()
            px = int(min(self.width() - pw - 6, max(6, pr.right() - pw - 8)))
            py = int(min(self.height() - ph - 6, max(6, pr.top() + 8)))
            self._people_popup.move(px, py)
            self._people_popup.show()
            self._people_popup.raise_()

    def rotate_slot_photo(self, slot_idx: int, delta_deg: int = 90) -> bool:
        """Non-destructively rotate the photo placed in slot_idx (stored in PhotoItem metadata)."""
        page = self.current_page()
        if self._project is None or page is None or not (0 <= slot_idx < len(page.slots)):
            return False
        slot = page.slots[slot_idx]
        if not slot.photo_rel_path:
            return False
        photo = self._project.photo_by_path(slot.photo_rel_path)
        if photo is None:
            return False
        photo.rotate(delta_deg)
        self.update()
        self.page_modified.emit()
        return True

    def rotate_active_photo(self, delta_deg: int = 90) -> bool:
        """Rotate the selected photo slot (or hovered photo slot if none selected)."""
        page = self.current_page()
        if page is None:
            return False
        if 0 <= self._selected_slot < len(page.slots) and page.slots[self._selected_slot].photo_rel_path:
            return self.rotate_slot_photo(self._selected_slot, delta_deg)
        if 0 <= self._hover_slot < len(page.slots) and page.slots[self._hover_slot].photo_rel_path:
            return self.rotate_slot_photo(self._hover_slot, delta_deg)
        return False

    def _on_popup_caption_toggled(self, slot_idx: int, checked: bool) -> None:
        page = self.current_page()
        if page is None or not (0 <= slot_idx < len(page.slots)):
            return
        page.slots[slot_idx].show_caption = checked
        self.update()
        self.page_modified.emit()

    def _on_popup_date_toggled(self, slot_idx: int, checked: bool) -> None:
        page = self.current_page()
        if page is None or not (0 <= slot_idx < len(page.slots)):
            return
        page.slots[slot_idx].show_date = checked
        self.update()
        self.page_modified.emit()

    def _on_popup_person_toggled(self, slot_idx: int, person_id: str, checked: bool) -> None:
        page = self.current_page()
        if page is None or not (0 <= slot_idx < len(page.slots)):
            return
        slot = page.slots[slot_idx]
        if checked:
            if person_id not in slot.shown_people_ids:
                slot.shown_people_ids.append(person_id)
        else:
            slot.shown_people_ids = [pid for pid in slot.shown_people_ids if pid != person_id]
        self.update()
        self.page_modified.emit()

    def _on_popup_manage_people(self) -> None:
        self._hide_people_popup()
        self.manage_people_requested.emit()

    def leaveEvent(self, event) -> None:
        self._hide_popup_timer.start()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:
        self._hide_people_popup()
        super().resizeEvent(event)

    def current_page(self) -> BookPage | None:
        if self._project is None:
            return None
        return self._project.get_page_by_index(self._page_index)

    def selected_slot_index(self) -> int:
        return self._selected_slot

    def crop_slot_index(self) -> int:
        return self._crop_slot

    def select_slot(self, slot_idx: int) -> None:
        page = self.current_page()
        if page is None or not (0 <= slot_idx < len(page.slots)):
            self._selected_slot = -1
            self._set_crop_slot(-1)
        else:
            self._selected_slot = slot_idx
            if self._crop_slot != slot_idx:
                self._set_crop_slot(-1)
        self.update()
        self.slot_selected.emit(self._selected_slot)

    def set_crop_mode(self, slot_idx: int) -> None:
        page = self.current_page()
        if (
            page is not None
            and 0 <= slot_idx < len(page.slots)
            and self._slot_kind(slot_idx) == "photo"
            and page.slots[slot_idx].photo_rel_path
        ):
            self._hide_people_popup()
            self._selected_slot = slot_idx
            self._set_crop_slot(slot_idx)
            self.slot_selected.emit(slot_idx)
        else:
            self._set_crop_slot(-1)
        self.update()

    def _set_crop_slot(self, slot_idx: int) -> None:
        if self._crop_slot != slot_idx:
            self._crop_slot = slot_idx
            self.crop_mode_changed.emit(slot_idx)

    def _compute_page_target_rect(self) -> QRectF:
        if self._project is None:
            return QRectF()
        page_w_mm, page_h_mm = self._project.page_dimensions_mm(self._page_index)
        pad = 32.0
        avail_w = max(40.0, self.width() - 2.0 * pad)
        avail_h = max(40.0, self.height() - 2.0 * pad)
        page_aspect = page_w_mm / max(1.0, page_h_mm)
        avail_aspect = avail_w / avail_h

        if page_aspect > avail_aspect:
            w = avail_w
            h = w / page_aspect
        else:
            h = avail_h
            w = h * page_aspect

        # Ensure narrow spines remain comfortably clickable/editable on screen
        if self._page_index == PAGE_IDX_SPINE and w < 36.0:
            w = min(avail_w, max(w, 36.0))

        x = (self.width() - w) * 0.5
        y = (self.height() - h) * 0.5
        return QRectF(x, y, w, h)

    def _slot_at(self, pos: QPointF) -> int:
        if self._layout is None:
            return -1
        for geom in self._layout.slots:
            if geom.outer_rect.contains(pos):
                return geom.slot_index
        return -1

    def _slot_image_size(self, slot: SlotPlacement) -> tuple[float, float]:
        if self._project is None or not slot.photo_rel_path:
            return (0.0, 0.0)
        photo = self._project.photo_by_path(slot.photo_rel_path)
        rot = photo.rotation if photo is not None else 0
        abs_path = self._project.resolve_photo_path(slot.photo_rel_path)
        pm = self._cache.get_best_available(abs_path, 1000, rotation=rot)
        if pm is not None and not pm.isNull():
            return (float(pm.width()), float(pm.height()))
        if photo and photo.width > 0 and photo.height > 0:
            w, h = photo.display_dimensions
            return (float(w), float(h))
        return (1000.0, 750.0)

    def _crop_draw_rect(self, slot_idx: int) -> tuple[QRectF, QRectF] | None:
        page = self.current_page()
        if page is None or self._layout is None or not (0 <= slot_idx < len(self._layout.slots)):
            return None
        slot = page.slots[slot_idx]
        if not slot.photo_rel_path:
            return None
        photo_rect = self._layout.slots[slot_idx].photo_rect
        img_w, img_h = self._slot_image_size(slot)
        draw_rect = compute_image_draw_rect(photo_rect, img_w, img_h, slot.zoom, slot.pan_x, slot.pan_y)
        return (photo_rect, draw_rect)

    def _resize_handle_at(self, pos: QPointF, slot_idx: int) -> str | None:
        rects = self._crop_draw_rect(slot_idx)
        if rects is None:
            return None
        _, dr = rects
        handles = {
            "tl": dr.topLeft(),
            "tr": dr.topRight(),
            "bl": dr.bottomLeft(),
            "br": dr.bottomRight(),
            "t": QPointF(dr.center().x(), dr.top()),
            "b": QPointF(dr.center().x(), dr.bottom()),
            "l": QPointF(dr.left(), dr.center().y()),
            "r": QPointF(dr.right(), dr.center().y()),
        }
        hit_r = 10.0
        for name, pt in handles.items():
            if math.hypot(pos.x() - pt.x(), pos.y() - pt.y()) <= hit_r:
                return name
        return None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pal = self.palette()
        dark = is_dark_palette(pal)
        desk_bg = blend_colors(pal.color(QPalette.ColorRole.Window), QColor("#000000"), 0.22 if dark else 0.08)
        painter.fillRect(self.rect(), desk_bg)

        page = self.current_page()
        if self._project is None or page is None:
            painter.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No page selected")
            painter.end()
            return

        target = self._compute_page_target_rect()
        fmt = self._project.book_format
        tmpl = get_template(page.template_id)
        bleed_rect: QRectF | None = None
        if (page.no_padding or tmpl.full_bleed) and self._show_print_guides and fmt.bleed_mm > 0.0:
            page_w_mm, _page_h_mm = self._project.page_dimensions_mm(self._page_index)
            b_px = fmt.bleed_mm * (target.width() / max(1.0, page_w_mm))
            bleed_rect = target.adjusted(-b_px, -b_px, b_px, b_px)

        # Soft drop shadow behind page paper (or bleed sheet when previewing full-bleed extension)
        shadow_base = bleed_rect if bleed_rect is not None else target
        for i in range(4, 0, -1):
            shadow_col = QColor(0, 0, 0, 14 if not dark else 28)
            painter.fillRect(shadow_base.adjusted(-i + 2, -i + 3, i + 2, i + 4), shadow_col)

        self._layout = PageRenderer.render_page(
            painter,
            self._project,
            page,
            self._page_index,
            target,
            image_cache=self._cache,
            print_mode=False,
            interactive_hints=True,
            selected_slot=(self._selected_slot if self._selected_slot >= 0 else None),
            drop_target_slot=(self._drop_target_slot if self._drop_target_slot >= 0 else None),
            crop_slot=(self._crop_slot if self._crop_slot >= 0 else None),
            accent_color=pal.color(QPalette.ColorRole.Highlight),
            bleed_rect=bleed_rect,
            show_print_guides=self._show_print_guides,
        )

        # Subtle crop mode banner at top of canvas when Shift-crop is active
        if self._crop_slot >= 0:
            banner = QRectF(target.left(), max(4.0, target.top() - 24.0), target.width(), 20.0)
            painter.setPen(pal.color(QPalette.ColorRole.WindowText))
            slot = page.slots[self._crop_slot]
            painter.drawText(
                banner,
                Qt.AlignmentFlag.AlignCenter,
                f"Crop Mode (Zoom {int(round(slot.zoom * 100))}%) — Drag to pan, drag handles to resize, Esc or click outside to finish",
            )

        painter.end()

    # ---- Mouse interactions: Select, Drag-to-Swap, Shift-Click-Drag Pan & Resize Handles ----

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.position())
            return

        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        page = self.current_page()
        if page is None:
            return

        pos = event.position()
        shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        # 1. Check if clicking a resize handle of the active crop slot
        if self._crop_slot >= 0:
            handle = self._resize_handle_at(pos, self._crop_slot)
            if handle is not None:
                slot = page.slots[self._crop_slot]
                rects = self._crop_draw_rect(self._crop_slot)
                self._drag_mode = "resize"
                self._resize_handle = handle
                self._press_pos = pos
                self._press_slot = self._crop_slot
                self._start_zoom = slot.zoom
                self._start_pan_x = slot.pan_x
                self._start_pan_y = slot.pan_y
                self._start_draw_rect = rects[1] if rects else None
                self._crop_dirty = False
                return

        slot_idx = self._slot_at(pos)
        if slot_idx < 0:
            # Clicked outside any slot: exit crop mode
            self._set_crop_slot(-1)
            self._selected_slot = -1
            self.slot_selected.emit(-1)
            self.update()
            return

        self._selected_slot = slot_idx
        self.slot_selected.emit(slot_idx)
        slot = page.slots[slot_idx]

        # Text slots only need selection (no photo drag/swap or crop)
        if self._slot_kind(slot_idx) == "text":
            self._hide_people_popup()
            self._set_crop_slot(-1)
            self.update()
            return

        if not slot.photo_rel_path:
            self._set_crop_slot(-1)
            self.update()
            return

        # 2. Shift-click on a photo OR clicking inside an already active crop slot -> Pan & expose resize handles!
        if shift_held or self._crop_slot == slot_idx:
            self._hide_people_popup()
            self._set_crop_slot(slot_idx)
            self._drag_mode = "pan"
            self._press_pos = pos
            self._press_slot = slot_idx
            self._start_zoom = slot.zoom
            self._start_pan_x = slot.pan_x
            self._start_pan_y = slot.pan_y
            self._crop_dirty = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            return

        # 3. Normal click-drag on a filled photo slot -> prepare slot swap drag
        self._set_crop_slot(-1)
        self._drag_mode = "swap_pending"
        self._press_pos = pos
        self._press_slot = slot_idx
        self.update()

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        page = self.current_page()

        if self._drag_mode == "pan" and page is not None and self._press_pos is not None:
            slot = page.slots[self._press_slot]
            rects = self._crop_draw_rect(self._press_slot)
            if rects is not None:
                photo_rect, draw_rect = rects
                slack_x = (draw_rect.width() - photo_rect.width()) * 0.5
                slack_y = (draw_rect.height() - photo_rect.height()) * 0.5
                dx = pos.x() - self._press_pos.x()
                dy = pos.y() - self._press_pos.y()
                if slack_x > 0.5:
                    slot.pan_x = self._start_pan_x + dx / slack_x
                if slack_y > 0.5:
                    slot.pan_y = self._start_pan_y + dy / slack_y
                slot.clamp()
                self._crop_dirty = True
                self.update()
            return

        if self._drag_mode == "resize" and page is not None and self._press_pos is not None and self._start_draw_rect is not None:
            slot = page.slots[self._press_slot]
            center = self._start_draw_rect.center()
            start_dist = max(10.0, math.hypot(self._press_pos.x() - center.x(), self._press_pos.y() - center.y()))
            cur_dist = max(4.0, math.hypot(pos.x() - center.x(), pos.y() - center.y()))
            scale_factor = cur_dist / start_dist
            slot.zoom = self._start_zoom * scale_factor
            slot.clamp()
            self._crop_dirty = True
            self.update()
            return

        if (
            self._drag_mode == "swap_pending"
            and self._press_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and math.hypot(pos.x() - self._press_pos.x(), pos.y() - self._press_pos.y()) >= 10.0
        ):
            src_slot = self._press_slot
            self._drag_mode = None
            self._press_pos = None
            self._hide_people_popup()
            self._start_slot_swap_drag(src_slot)
            return

        # Update hover cursor & floating child-ages popup
        if self._crop_slot >= 0:
            self._hide_people_popup()
            handle = self._resize_handle_at(pos, self._crop_slot)
            if handle in ("tl", "br"):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif handle in ("tr", "bl"):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif handle in ("t", "b"):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            elif handle in ("l", "r"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif self._slot_at(pos) == self._crop_slot:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            hovered = self._slot_at(pos)
            shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if (
                not shift_held
                and page is not None
                and 0 <= hovered < len(page.slots)
                and self._slot_kind(hovered) == "photo"
                and page.slots[hovered].photo_rel_path
            ):
                self._show_people_popup_for_slot(hovered)
            else:
                self._hide_popup_timer.start()

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_mode in ("pan", "resize"):
            if self._crop_dirty:
                self.page_modified.emit()
            self._crop_dirty = False
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._crop_slot >= 0 else Qt.CursorShape.ArrowCursor)
        self._drag_mode = None
        self._resize_handle = None
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            slot_idx = self._slot_at(event.position())
            page = self.current_page()
            if page is not None and 0 <= slot_idx < len(page.slots):
                if self._slot_kind(slot_idx) == "text":
                    self.select_slot(slot_idx)
                    self.text_slot_activated.emit(slot_idx)
                elif page.slots[slot_idx].photo_rel_path:
                    self.set_crop_mode(slot_idx)

    def wheelEvent(self, event) -> None:
        page = self.current_page()
        if page is None:
            return
        shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        slot_idx = self._crop_slot if self._crop_slot >= 0 else (self._slot_at(event.position()) if shift_held else -1)
        if slot_idx >= 0 and slot_idx < len(page.slots) and page.slots[slot_idx].photo_rel_path:
            if shift_held and self._crop_slot != slot_idx:
                self._set_crop_slot(slot_idx)
            slot = page.slots[slot_idx]
            delta = event.angleDelta().y()
            factor = 1.08 if delta > 0 else (1.0 / 1.08)
            old_zoom = slot.zoom
            slot.zoom = old_zoom * factor
            slot.clamp()
            if abs(slot.zoom - old_zoom) > 1e-4:
                self.update()
                self.page_modified.emit()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._crop_slot >= 0:
                self._set_crop_slot(-1)
                self.update()
                return
        super().keyPressEvent(event)

    # ---- Drag & Drop (from PhotoTray OR Slot-to-Slot Swap) ----

    def _start_slot_swap_drag(self, slot_idx: int) -> None:
        page = self.current_page()
        if page is None or self._project is None or not (0 <= slot_idx < len(page.slots)):
            return
        slot = page.slots[slot_idx]
        if not slot.photo_rel_path:
            return

        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MIME_SLOT_SWAP, str(slot_idx).encode("utf-8"))
        drag.setMimeData(mime)

        photo = self._project.photo_by_path(slot.photo_rel_path)
        rot = photo.rotation if photo is not None else 0
        pm = self._cache.get_best_available(
            self._project.resolve_photo_path(slot.photo_rel_path), 160, rotation=rot
        )
        if pm is not None and not pm.isNull():
            scaled = pm.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            drag.setPixmap(scaled)
            drag.setHotSpot(QPoint(scaled.width() // 2, scaled.height() // 2))

        drag.exec(Qt.DropAction.MoveAction)
        self._drop_target_slot = -1
        self.update()

    def dragEnterEvent(self, event) -> None:
        md = event.mimeData()
        is_internal = md.hasFormat(MIME_PHOTO_REL_PATH) or md.hasFormat(MIME_SLOT_SWAP)
        is_ext = has_external_file_mime(md)
        if is_internal or is_ext:
            if is_ext and not is_internal:
                accept_external_drop_event(event)
            else:
                event.acceptProposedAction()
            slot_idx = self._slot_at(event.position())
            self._drop_target_slot = slot_idx if (slot_idx >= 0 and self._slot_kind(slot_idx) == "photo") else -1
            self.update()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        md = event.mimeData()
        is_internal = md.hasFormat(MIME_PHOTO_REL_PATH) or md.hasFormat(MIME_SLOT_SWAP)
        is_ext = has_external_file_mime(md)
        if is_internal or is_ext:
            slot_idx = self._slot_at(event.position())
            valid_slot = slot_idx >= 0 and self._slot_kind(slot_idx) == "photo"
            new_target = slot_idx if valid_slot else -1
            if new_target != self._drop_target_slot:
                self._drop_target_slot = new_target
                self.update()
            # External folders/groups can be dropped anywhere on the editor canvas OR directly onto a slot
            if is_ext and not is_internal:
                accept_external_drop_event(event)
            elif valid_slot:
                event.acceptProposedAction()
            else:
                event.ignore()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_target_slot = -1
        self.update()

    def dropEvent(self, event) -> None:
        page = self.current_page()
        target_idx = self._slot_at(event.position())
        self._drop_target_slot = -1
        md = event.mimeData()

        if page is not None and target_idx >= 0 and md.hasFormat(MIME_SLOT_SWAP):
            try:
                src_idx = int(bytes(md.data(MIME_SLOT_SWAP)).decode("utf-8"))
            except ValueError:
                self.update()
                event.ignore()
                return
            if page.swap_slots(src_idx, target_idx):
                self._selected_slot = target_idx
                self._set_crop_slot(-1)
                self.slot_selected.emit(target_idx)
                self.page_modified.emit()
            self.update()
            event.acceptProposedAction()
            return

        if page is not None and target_idx >= 0 and md.hasFormat(MIME_PHOTO_REL_PATH):
            rel_path = bytes(md.data(MIME_PHOTO_REL_PATH)).decode("utf-8")
            self.place_photo_in_slot(target_idx, rel_path)
            event.acceptProposedAction()
            return

        res = extract_dropped_paths(md)
        if res.valid_paths:
            slot_target = target_idx if (page is not None and target_idx >= 0 and self._slot_kind(target_idx) == "photo") else -1
            self.external_files_dropped_on_slot.emit(slot_target, res.valid_paths)
            self.update()
            accept_external_drop_event(event)
            return

        if has_external_file_mime(md):
            self.drop_feedback.emit(res.feedback_message())
            self.update()
            accept_external_drop_event(event)
            return

        self.update()
        event.ignore()

    def place_photo_in_slot(self, slot_idx: int, photo_rel_path: str) -> None:
        page = self.current_page()
        if page is None or self._project is None:
            return
        page.ensure_slot_count()
        if not (0 <= slot_idx < len(page.slots)) or self._slot_kind(slot_idx) != "photo":
            return
        slot = page.slots[slot_idx]
        slot.photo_rel_path = photo_rel_path
        slot.caption_override = None
        slot.show_caption = True
        slot.show_date = False
        slot.shown_people_ids = []
        slot.reset_crop()
        self._selected_slot = slot_idx
        self._hide_people_popup()
        self._set_crop_slot(-1)
        self.update()
        self.slot_selected.emit(slot_idx)
        self.page_modified.emit()

    def _open_context_menu(self, pos: QPointF) -> None:
        page = self.current_page()
        slot_idx = self._slot_at(pos)
        if page is None or slot_idx < 0:
            return
        self.select_slot(slot_idx)
        slot = page.slots[slot_idx]
        if self._slot_kind(slot_idx) == "text":
            menu = QMenu(self)
            edit_action = menu.addAction("Edit Story Text")
            clear_txt = menu.addAction("Clear Story Text")
            chosen = menu.exec(self.mapToGlobal(pos.toPoint()))
            if chosen == edit_action:
                self.text_slot_activated.emit(slot_idx)
            elif chosen == clear_txt:
                slot.text_heading = ""
                slot.text_body = ""
                self.update()
                self.slot_selected.emit(slot_idx)
                self.page_modified.emit()
            return
        if not slot.photo_rel_path:
            return

        menu = QMenu(self)
        rot_cw_act = menu.addAction("Rotate 90° Clockwise (R)")
        rot_ccw_act = menu.addAction("Rotate 90° Counter-Clockwise")
        menu.addSeparator()
        cap_action = menu.addAction("Show Caption" if not slot.show_caption else "Hide Caption")
        box_toggle_act = None
        if page.no_padding or get_template(page.template_id).full_bleed:
            cur_style = page.effective_caption_box_style(slot)
            next_label = "Light (Dark Text)" if cur_style == "dark" else "Dark (White Text)"
            box_toggle_act = menu.addAction(f"Caption Box: Switch to {next_label}")
        crop_action = menu.addAction("Adjust Crop / Position (Shift+Drag)")
        reset_action = menu.addAction("Reset Crop")
        menu.addSeparator()
        clear_action = menu.addAction("Remove Photo from Slot")

        chosen = menu.exec(self.mapToGlobal(pos.toPoint()))
        if chosen == rot_cw_act:
            self.rotate_slot_photo(slot_idx, 90)
        elif chosen == rot_ccw_act:
            self.rotate_slot_photo(slot_idx, -90)
        elif chosen == cap_action:
            slot.show_caption = not slot.show_caption
            self.update()
            self.slot_selected.emit(slot_idx)
            self.page_modified.emit()
        elif box_toggle_act is not None and chosen == box_toggle_act:
            cur_style = page.effective_caption_box_style(slot)
            slot.caption_box_style = "light" if cur_style == "dark" else "dark"
            self.update()
            self.slot_selected.emit(slot_idx)
            self.page_modified.emit()
        elif chosen == crop_action:
            self.set_crop_mode(slot_idx)
        elif chosen == reset_action:
            slot.reset_crop()
            self.update()
            self.slot_selected.emit(slot_idx)
            self.page_modified.emit()
        elif chosen == clear_action:
            slot.photo_rel_path = None
            slot.caption_override = None
            slot.show_date = False
            slot.shown_people_ids = []
            slot.reset_crop()
            self._hide_people_popup()
            self._set_crop_slot(-1)
            self.update()
            self.slot_selected.emit(slot_idx)
            self.page_modified.emit()

    def _on_image_loaded(self, _path: str, _dim: int) -> None:
        if self.isVisible():
            self.update()


class SpreadPreviewWidget(QWidget):
    """Facing-page open-book spread preview (Unfolded Cover Spread, White Endpaper | Page 1, Page 2 | Page 3, etc.)."""

    page_selected = pyqtSignal(int)  # -1 = Cover, 0..N-1 = interior pages
    page_edit_requested = pyqtSignal(int)

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._project: AlbumProject | None = None
        self._active_page_index: int = 0  # -1=Front Cover, -2=Spine, -3=Back Cover, 0..N-1=Interior
        self._show_print_guides: bool = True
        self._left_rect: QRectF = QRectF()
        self._right_rect: QRectF = QRectF()
        self._cover_back_rect: QRectF = QRectF()
        self._cover_spine_rect: QRectF = QRectF()
        self._cover_front_rect: QRectF = QRectF()
        self._left_page_idx: int | None = None
        self._right_page_idx: int | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 260)

    def set_page(self, project: AlbumProject | None, page_index: int) -> None:
        self._project = project
        self._active_page_index = page_index
        self.update()

    def set_show_print_guides(self, show: bool) -> None:
        if self._show_print_guides != show:
            self._show_print_guides = show
            self.update()

    def spread_indices_for(self, page_index: int, total_pages: int) -> tuple[int | None, int | None]:
        """Return (left_page_idx, right_page_idx) for authentic right-start book spreads."""
        if total_pages <= 0:
            return (None, None)
        idx = max(0, min(total_pages - 1, page_index))
        if idx == 0:
            return (None, 0)
        # Odd 0-based index (Page 2, 4, 6...) sits on the left; even (Page 3, 5, 7...) sits on the right
        left_idx = idx if (idx % 2 == 1) else (idx - 1)
        right_idx = left_idx + 1 if (left_idx + 1) < total_pages else None
        return (left_idx, right_idx)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pal = self.palette()
        dark = is_dark_palette(pal)
        desk_bg = blend_colors(pal.color(QPalette.ColorRole.Window), QColor("#000000"), 0.22 if dark else 0.08)
        painter.fillRect(self.rect(), desk_bg)

        if self._project is None or not self._project.pages:
            painter.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No pages to preview")
            painter.end()
            return

        fmt = self._project.book_format
        pad_x = 26.0
        pad_top = 28.0
        pad_bot = 28.0
        avail_w = max(80.0, self.width() - 2.0 * pad_x)
        avail_h = max(60.0, self.height() - pad_top - pad_bot)

        # Unfolded Outer Cover Spread (Back Cover | Spine | Front Cover) whenever Front, Spine, or Back is selected
        if self._active_page_index in (PAGE_IDX_FRONT_COVER, PAGE_IDX_SPINE, PAGE_IDX_BACK_COVER):
            cover = self._project.cover
            spine_w_mm = max(3.0, cover.spine_width_mm)
            total_w_mm = 2.0 * fmt.page_width_mm + spine_w_mm
            total_h_mm = max(1.0, fmt.page_height_mm)
            aspect = total_w_mm / total_h_mm
            if aspect > (avail_w / avail_h):
                w = avail_w
                h = w / aspect
            else:
                h = avail_h
                w = h * aspect
            sx = (self.width() - w) * 0.5
            sy = pad_top + (avail_h - h) * 0.5
            px_per_mm = w / total_w_mm
            pw = fmt.page_width_mm * px_per_mm
            sw = spine_w_mm * px_per_mm

            self._cover_back_rect = QRectF(sx, sy, pw, h)
            self._cover_spine_rect = QRectF(sx + pw, sy, sw, h)
            self._cover_front_rect = QRectF(sx + pw + sw, sy, pw, h)
            self._left_rect = QRectF()
            self._right_rect = QRectF()
            self._left_page_idx = None
            self._right_page_idx = None

            outer_rect = QRectF(sx, sy, w, h)
            for i in range(4, 0, -1):
                shadow = QColor(0, 0, 0, 14 if not dark else 28)
                painter.fillRect(outer_rect.adjusted(-i + 2, -i + 3, i + 2, i + 4), shadow)

            accent = pal.color(QPalette.ColorRole.Highlight)
            for part_idx, part_page, part_rect in (
                (PAGE_IDX_BACK_COVER, self._project.back_cover_page, self._cover_back_rect),
                (PAGE_IDX_SPINE, self._project.spine_page, self._cover_spine_rect),
                (PAGE_IDX_FRONT_COVER, self._project.front_cover_page, self._cover_front_rect),
            ):
                painter.save()
                painter.setClipRect(part_rect)
                PageRenderer.render_page(
                    painter,
                    self._project,
                    part_page,
                    part_idx,
                    part_rect,
                    image_cache=self._cache,
                    print_mode=False,
                    interactive_hints=False,
                    accent_color=accent,
                    show_print_guides=self._show_print_guides,
                )
                painter.restore()

            # Subtle fold shadows along left & right edges of the spine
            for fold_x in (self._cover_spine_rect.left(), self._cover_spine_rect.right()):
                fgrad = QLinearGradient(fold_x - 4.0, sy, fold_x + 4.0, sy)
                fgrad.setColorAt(0.0, QColor(0, 0, 0, 0))
                fgrad.setColorAt(0.5, QColor(0, 0, 0, 56))
                fgrad.setColorAt(1.0, QColor(0, 0, 0, 0))
                painter.fillRect(QRectF(fold_x - 4.0, sy, 8.0, h), fgrad)

            # Highlight whichever cover section is currently selected
            for part_idx, part_rect in (
                (PAGE_IDX_BACK_COVER, self._cover_back_rect),
                (PAGE_IDX_SPINE, self._cover_spine_rect),
                (PAGE_IDX_FRONT_COVER, self._cover_front_rect),
            ):
                if part_idx == self._active_page_index:
                    pen = QPen(accent, 2.2)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(part_rect)

            painter.setPen(pal.color(QPalette.ColorRole.WindowText))
            painter.drawText(
                QRectF(sx, 4, w, 20),
                Qt.AlignmentFlag.AlignCenter,
                f"Outer Cover Spread: Back Cover  |  Spine ({spine_w_mm:g} mm)  |  Front Cover   (double-click any section to edit)",
            )
            painter.end()
            return

        self._cover_back_rect = QRectF()
        self._cover_spine_rect = QRectF()
        self._cover_front_rect = QRectF()
        spread_aspect = (2.0 * fmt.page_width_mm) / max(1.0, fmt.page_height_mm)
        if spread_aspect > (avail_w / avail_h):
            spread_w = avail_w
            spread_h = spread_w / spread_aspect
        else:
            spread_h = avail_h
            spread_w = spread_h * spread_aspect

        sx = (self.width() - spread_w) * 0.5
        sy = pad_top + (avail_h - spread_h) * 0.5
        half_w = spread_w * 0.5
        self._left_rect = QRectF(sx, sy, half_w, spread_h)
        self._right_rect = QRectF(sx + half_w, sy, half_w, spread_h)

        # Soft outer drop shadow behind open spread
        spread_rect = QRectF(sx, sy, spread_w, spread_h)
        for i in range(4, 0, -1):
            shadow = QColor(0, 0, 0, 14 if not dark else 28)
            painter.fillRect(spread_rect.adjusted(-i + 2, -i + 3, i + 2, i + 4), shadow)

        left_idx, right_idx = self.spread_indices_for(self._active_page_index, len(self._project.pages))
        self._left_page_idx = left_idx
        self._right_page_idx = right_idx
        accent = pal.color(QPalette.ColorRole.Highlight)

        inside_front_lbl = "Endpaper (White — Not Printed)" if self._project.cover.is_hardcover else "Inside Front Cover (Blank White)"
        inside_back_lbl = "Endpaper (White — Not Printed)" if self._project.cover.is_hardcover else "Inside Back Cover (Blank White)"

        for side_idx, rect, placeholder_lbl in (
            (left_idx, self._left_rect, inside_front_lbl),
            (right_idx, self._right_rect, inside_back_lbl),
        ):
            if side_idx is not None:
                PageRenderer.render_page(
                    painter,
                    self._project,
                    self._project.pages[side_idx],
                    side_idx,
                    rect,
                    image_cache=self._cache,
                    print_mode=False,
                    interactive_hints=False,
                    accent_color=accent,
                    show_print_guides=self._show_print_guides,
                )
            else:
                # Keep inside covers / endpapers crisp white per user preference
                painter.fillRect(rect, QColor("#FFFFFF"))
                painter.setPen(QColor("#A0A6B0"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, placeholder_lbl)

        # Realistic center spine fold shadow
        spine_w = max(10.0, spread_w * 0.032)
        spine_rect = QRectF(sx + half_w - spine_w * 0.5, sy, spine_w, spread_h)
        grad = QLinearGradient(spine_rect.left(), sy, spine_rect.right(), sy)
        grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        grad.setColorAt(0.45, QColor(0, 0, 0, 46))
        grad.setColorAt(0.50, QColor(0, 0, 0, 72))
        grad.setColorAt(0.55, QColor(0, 0, 0, 38))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(spine_rect, grad)

        # Subtle highlight around currently selected page side
        for side_idx, rect in ((left_idx, self._left_rect), (right_idx, self._right_rect)):
            if side_idx is not None and side_idx == self._active_page_index:
                pen = QPen(accent, 2.2)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect)

        # Spread label header
        left_txt = f"Page {left_idx + 1}" if left_idx is not None else "Inside Cover"
        right_txt = f"Page {right_idx + 1}" if right_idx is not None else "Inside Cover"
        painter.setPen(pal.color(QPalette.ColorRole.WindowText))
        painter.drawText(
            QRectF(sx, 4, spread_w, 20),
            Qt.AlignmentFlag.AlignCenter,
            f"Facing-Page Spread: {left_txt}  |  {right_txt}   (double-click a page to edit)",
        )
        painter.end()

    def _cover_part_at(self, pos: QPointF) -> int | None:
        if self._cover_spine_rect.contains(pos):
            return PAGE_IDX_SPINE
        if self._cover_back_rect.contains(pos):
            return PAGE_IDX_BACK_COVER
        if self._cover_front_rect.contains(pos):
            return PAGE_IDX_FRONT_COVER
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._active_page_index < 0:
                part = self._cover_part_at(pos)
                if part is not None:
                    self.page_selected.emit(part)
                    return
            if self._left_rect.contains(pos) and self._left_page_idx is not None:
                self.page_selected.emit(self._left_page_idx)
                return
            if self._right_rect.contains(pos) and self._right_page_idx is not None:
                self.page_selected.emit(self._right_page_idx)
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._active_page_index < 0:
                part = self._cover_part_at(pos)
                if part is not None:
                    self.page_edit_requested.emit(part)
                    return
            if self._left_rect.contains(pos) and self._left_page_idx is not None:
                self.page_edit_requested.emit(self._left_page_idx)
                return
            if self._right_rect.contains(pos) and self._right_page_idx is not None:
                self.page_edit_requested.emit(self._right_page_idx)
                return
        super().mouseDoubleClickEvent(event)

    def _on_image_loaded(self, _path: str, _dim: int) -> None:
        if self.isVisible():
            self.update()
