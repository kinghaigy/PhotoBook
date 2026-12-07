"""Interactive unfolded Cover & Spine Wrap Canvas supporting drag-and-drop photos and Shift-drag crop."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPalette
from PyQt6.QtWidgets import QMenu, QSizePolicy, QWidget

from ..models.album import AlbumProject
from ..services.cover_renderer import ComputedCoverLayout, CoverRenderer
from ..services.image_cache import ImageCache
from ..services.page_renderer import compute_image_draw_rect
from .drag_drop import accept_external_drop_event, extract_dropped_paths, has_external_file_mime
from .photo_tray import MIME_PHOTO_REL_PATH
from .theme import blend_colors, is_dark_palette


class CoverCanvas(QWidget):
    """Interactive WYSIWYG Cover + Spine wrap canvas (Back Cover | Spine | Front Cover)."""

    cover_modified = pyqtSignal()
    zone_selected = pyqtSignal(str)  # "front", "back", or ""
    external_files_dropped_on_cover = pyqtSignal(str, list)  # (zone, list[Path])
    drop_feedback = pyqtSignal(str)

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._project: AlbumProject | None = None
        self._layout: ComputedCoverLayout | None = None
        self._show_guides: bool = True
        self._selected_zone: str = "front"  # "front", "back", or ""
        self._drop_zone: str = ""

        # Shift-drag pan state
        self._panning_zone: str = ""
        self._press_pos: QPointF | None = None
        self._start_pan_x: float = 0.0
        self._start_pan_y: float = 0.0
        self._pan_dirty: bool = False

        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(360, 260)

    def set_project(self, project: AlbumProject | None) -> None:
        self._project = project
        self._drop_zone = ""
        self.update()

    def set_show_print_guides(self, show: bool) -> None:
        if self._show_guides != show:
            self._show_guides = show
            self.update()

    def selected_zone(self) -> str:
        return self._selected_zone

    def _compute_sheet_rect(self) -> QRectF:
        if self._project is None:
            return QRectF()
        fmt = self._project.book_format
        sw_mm, sh_mm = self._project.cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        pad_x = 24.0
        pad_top = 30.0
        pad_bot = 24.0
        avail_w = max(80.0, self.width() - 2.0 * pad_x)
        avail_h = max(60.0, self.height() - pad_top - pad_bot)
        aspect = sw_mm / max(1.0, sh_mm)
        if aspect > (avail_w / avail_h):
            w = avail_w
            h = w / aspect
        else:
            h = avail_h
            w = h * aspect
        return QRectF((self.width() - w) * 0.5, pad_top + (avail_h - h) * 0.5, w, h)

    def _zone_at(self, pos: QPointF) -> str:
        if self._layout is None:
            return ""
        if self._layout.front_photo_rect is not None and self._layout.front_photo_rect.contains(pos):
            return "front"
        if self._layout.back_photo_rect is not None and self._layout.back_photo_rect.contains(pos):
            return "back"
        if self._layout.front_rect.contains(pos):
            return "front"
        if self._layout.back_rect.contains(pos):
            return "back"
        return ""

    def place_photo_in_zone(self, zone: str, photo_rel_path: str) -> None:
        if self._project is None:
            return
        cover = self._project.cover
        if zone == "back":
            cover.back_photo_rel_path = photo_rel_path
            cover.reset_back_crop()
        else:
            cover.front_photo_rel_path = photo_rel_path
            cover.reset_front_crop()
            if cover.effective_layout_style == "minimal_text":
                cover.layout_style = "framed"
        self._selected_zone = "back" if zone == "back" else "front"
        self.zone_selected.emit(self._selected_zone)
        self.update()
        self.cover_modified.emit()

    def rotate_active_cover_photo(self, delta_deg: int = 90) -> bool:
        if self._project is None:
            return False
        cover = self._project.cover
        rel = cover.back_photo_rel_path if self._selected_zone == "back" else cover.front_photo_rel_path
        if not rel:
            return False
        photo = self._project.photo_by_path(rel)
        if photo is None:
            return False
        photo.rotate(delta_deg)
        self.update()
        self.cover_modified.emit()
        return True

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self.palette()
        dark = is_dark_palette(pal)
        desk = blend_colors(pal.color(QPalette.ColorRole.Window), QColor("#000000"), 0.22 if dark else 0.08)
        painter.fillRect(self.rect(), desk)

        if self._project is None:
            painter.end()
            return

        sheet = self._compute_sheet_rect()
        for i in range(4, 0, -1):
            painter.fillRect(sheet.adjusted(-i + 2, -i + 3, i + 2, i + 4), QColor(0, 0, 0, 14 if not dark else 28))

        self._layout = CoverRenderer.render_cover(
            painter,
            self._project,
            self._project.cover,
            sheet,
            image_cache=self._cache,
            print_mode=False,
            show_guides=self._show_guides,
            interactive_hints=True,
            selected_zone=(self._selected_zone or None),
            drop_zone=(self._drop_zone or None),
            accent_color=pal.color(QPalette.ColorRole.Highlight),
        )

        # Compact header banner showing unfolded wrap dimensions
        fmt = self._project.book_format
        cover = self._project.cover
        tw, th = cover.trim_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        sw, sh = cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        painter.setPen(pal.color(QPalette.ColorRole.WindowText))
        painter.drawText(
            QRectF(sheet.left(), 4, sheet.width(), 20),
            Qt.AlignmentFlag.AlignCenter,
            f"Unfolded Cover Wrap: Back | Spine ({cover.spine_width_mm:.1f} mm) | Front  •  "
            f"Trim {tw:.1f}×{th:.1f} mm (PDF w/ {cover.bleed_mm:g} mm bleed: {sw:.1f}×{sh:.1f} mm)",
        )
        painter.end()

    # ---- Mouse Crop / Pan / Context Menu ----

    def _zone_photo_and_rect(self, zone: str) -> tuple[str | None, QRectF | None, float, float, float]:
        if self._project is None or self._layout is None:
            return (None, None, 1.0, 0.0, 0.0)
        c = self._project.cover
        if zone == "back":
            return (c.back_photo_rel_path, self._layout.back_photo_rect, c.back_zoom, c.back_pan_x, c.back_pan_y)
        return (c.front_photo_rel_path, self._layout.front_photo_rect, c.front_zoom, c.front_pan_x, c.front_pan_y)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.position())
            return
        if event.button() != Qt.MouseButton.LeftButton or self._project is None:
            super().mousePressEvent(event)
            return

        zone = self._zone_at(event.position())
        self._selected_zone = zone
        self.zone_selected.emit(zone)
        self.update()

        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        rel, rect, _zoom, px, py = self._zone_photo_and_rect(zone)
        if shift and zone and rel and rect is not None:
            self._panning_zone = zone
            self._press_pos = event.position()
            self._start_pan_x = px
            self._start_pan_y = py
            self._pan_dirty = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self._panning_zone and self._press_pos is not None and self._project is not None:
            rel, rect, zoom, _px, _py = self._zone_photo_and_rect(self._panning_zone)
            if rel and rect is not None:
                photo = self._project.photo_by_path(rel)
                w, h = photo.display_dimensions if (photo and photo.width > 0 and photo.height > 0) else (1200, 900)
                draw_rect = compute_image_draw_rect(rect, float(w), float(h), zoom=zoom, pan_x=0.0, pan_y=0.0)
                slack_x = (draw_rect.width() - rect.width()) * 0.5
                slack_y = (draw_rect.height() - rect.height()) * 0.5
                dx = event.position().x() - self._press_pos.x()
                dy = event.position().y() - self._press_pos.y()
                nx = self._start_pan_x + (dx / slack_x if slack_x > 0.5 else 0.0)
                ny = self._start_pan_y + (dy / slack_y if slack_y > 0.5 else 0.0)
                if self._panning_zone == "back":
                    self._project.cover.back_pan_x = nx
                    self._project.cover.back_pan_y = ny
                else:
                    self._project.cover.front_pan_x = nx
                    self._project.cover.front_pan_y = ny
                self._project.cover.clamp_crops()
                self._pan_dirty = True
                self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._panning_zone:
            if self._pan_dirty:
                self.cover_modified.emit()
            self._panning_zone = ""
            self._press_pos = None
            self._pan_dirty = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if self._project is None:
            return
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            zone = self._zone_at(event.position()) or self._selected_zone
            rel, _rect, zoom, _px, _py = self._zone_photo_and_rect(zone)
            if zone and rel:
                factor = 1.08 if event.angleDelta().y() > 0 else (1.0 / 1.08)
                new_zoom = max(1.0, min(6.0, zoom * factor))
                if zone == "back":
                    self._project.cover.back_zoom = new_zoom
                else:
                    self._project.cover.front_zoom = new_zoom
                self._project.cover.clamp_crops()
                self.update()
                self.cover_modified.emit()
                event.accept()
                return
        super().wheelEvent(event)

    def _open_context_menu(self, pos: QPointF) -> None:
        if self._project is None:
            return
        zone = self._zone_at(pos)
        if not zone:
            return
        self._selected_zone = zone
        rel, _rect, _z, _px, _py = self._zone_photo_and_rect(zone)
        if not rel:
            return
        menu = QMenu(self)
        rot_cw = menu.addAction("Rotate 90° Clockwise (R)")
        rot_ccw = menu.addAction("Rotate 90° Counter-Clockwise")
        menu.addSeparator()
        reset_crop = menu.addAction("Reset Cover Photo Crop")
        clear_pic = menu.addAction(f"Remove {'Back' if zone == 'back' else 'Front'} Cover Photo")
        chosen = menu.exec(self.mapToGlobal(pos.toPoint()))
        if chosen == rot_cw:
            self.rotate_active_cover_photo(90)
        elif chosen == rot_ccw:
            self.rotate_active_cover_photo(-90)
        elif chosen == reset_crop:
            if zone == "back":
                self._project.cover.reset_back_crop()
            else:
                self._project.cover.reset_front_crop()
            self.update()
            self.cover_modified.emit()
        elif chosen == clear_pic:
            if zone == "back":
                self._project.cover.back_photo_rel_path = None
                self._project.cover.reset_back_crop()
            else:
                self._project.cover.front_photo_rel_path = None
                self._project.cover.reset_front_crop()
            self.update()
            self.cover_modified.emit()

    # ---- Drag & Drop from PhotoTray or External File Manager ----

    def dragEnterEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_PHOTO_REL_PATH):
            event.acceptProposedAction()
            self._drop_zone = self._zone_at(event.position()) or "front"
            self.update()
        elif has_external_file_mime(md):
            accept_external_drop_event(event)
            self._drop_zone = self._zone_at(event.position()) or "front"
            self.update()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_PHOTO_REL_PATH) or has_external_file_mime(md):
            z = self._zone_at(event.position()) or "front"
            if z != self._drop_zone:
                self._drop_zone = z
                self.update()
            if md.hasFormat(MIME_PHOTO_REL_PATH):
                event.acceptProposedAction()
            else:
                accept_external_drop_event(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_zone = ""
        self.update()

    def dropEvent(self, event) -> None:
        zone = self._zone_at(event.position()) or "front"
        self._drop_zone = ""
        md = event.mimeData()
        if md.hasFormat(MIME_PHOTO_REL_PATH):
            rel_path = bytes(md.data(MIME_PHOTO_REL_PATH)).decode("utf-8")
            self.place_photo_in_zone(zone, rel_path)
            event.acceptProposedAction()
            return
        res = extract_dropped_paths(md)
        if res.valid_paths:
            self.external_files_dropped_on_cover.emit(zone, res.valid_paths)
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

    def _on_image_loaded(self, _path: str, _dim: int) -> None:
        self.update()
