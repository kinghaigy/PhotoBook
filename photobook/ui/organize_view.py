"""Lightroom-style photo organization view: Gallery Grid, Filmstrip + Loupe, batch tagging & captions."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import (
    QAbstractListModel,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPalette, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListView,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..models.album import (
    DEFAULT_PROJECT_FILENAME,
    SUPPORTED_IMAGE_EXTENSIONS,
    AlbumProject,
    PhotoItem,
    format_display_date,
    format_short_date,
)
from ..models.rich_text import rich_text_to_plain
from ..services.image_cache import ImageCache
from .drag_drop import (
    accept_external_drop_event,
    extract_dropped_image_paths,
    extract_dropped_paths,
    has_external_file_mime,
)
from .theme import blend_colors, is_dark_palette, theme_icon
from .widgets import RichTextEdit, RichTextToolbar, ToggleSwitch

PHOTO_ROLE = Qt.ItemDataRole.UserRole + 1


class _HoverRotateBar(QFrame):
    """Compact floating mouse-over rotate control (↺ / ↻) for Gallery thumbnails and Loupe preview."""

    rotate_clicked = pyqtSignal(int)  # -90 or +90

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(3)

        ccw = QPushButton("↺", self)
        ccw.setToolTip("Rotate 90° counter-clockwise")
        ccw.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        ccw.setFixedSize(24, 22)
        ccw.clicked.connect(lambda: self.rotate_clicked.emit(-90))
        lay.addWidget(ccw)

        cw = QPushButton("↻", self)
        cw.setToolTip("Rotate 90° clockwise (R)")
        cw.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cw.setFixedSize(24, 22)
        cw.clicked.connect(lambda: self.rotate_clicked.emit(90))
        lay.addWidget(cw)

        self.adjustSize()
        self.hide()


class _DropAwarePhotoListView(QListView):
    """Photo QListView supporting Wayland-safe external drag-and-drop, empty-state guide, and hover rotate."""

    external_paths_dropped = pyqtSignal(list)
    drop_feedback = pyqtSignal(str)
    collaborative_drop_notice = pyqtSignal()
    hover_rotate_requested = pyqtSignal(int, int)  # (row, delta_deg)

    def __init__(self, project_getter, *, enable_hover_rotate: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_getter = project_getter
        self._enable_hover_rotate = enable_hover_rotate
        self._drop_hover = False
        self._hover_row: int = -1
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        self._hover_bar: _HoverRotateBar | None = None
        if enable_hover_rotate:
            self._hover_bar = _HoverRotateBar(self.viewport())
            self._hover_bar.rotate_clicked.connect(self._on_hover_rotate)

    def setMovement(self, movement: QListView.Movement) -> None:
        """Preserve external drop acceptance (Qt's setMovement(Static) resets viewport acceptDrops to False)."""
        super().setMovement(movement)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def _on_hover_rotate(self, delta_deg: int) -> None:
        if self._hover_row >= 0:
            self.hover_rotate_requested.emit(self._hover_row, delta_deg)

    def hide_hover_bar(self) -> None:
        self._hover_row = -1
        if self._hover_bar is not None:
            self._hover_bar.hide()

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if self._hover_bar is None:
            return
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        if idx.isValid():
            photo: PhotoItem | None = idx.data(PHOTO_ROLE)
            project: AlbumProject | None = self._project_getter()
            if photo is not None and project is not None and not project.is_photo_missing(photo.rel_path):
                rect = self.visualRect(idx)
                bw = self._hover_bar.width()
                bh = self._hover_bar.height()
                # Place neatly in bottom-right of thumbnail well (clear of top-left T/C & top-right Excluded)
                bx = rect.right() - bw - 12
                by = rect.bottom() - bh - 58
                self._hover_row = idx.row()
                self._hover_bar.move(max(rect.left() + 8, bx), max(rect.top() + 8, by))
                self._hover_bar.show()
                self._hover_bar.raise_()
                return
        if not self._hover_bar.underMouse():
            self.hide_hover_bar()

    def leaveEvent(self, event) -> None:
        self.hide_hover_bar()
        super().leaveEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.hide_hover_bar()
        super().scrollContentsBy(dx, dy)

    def dragEnterEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
            self._drop_hover = True
            self.viewport().update()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_hover = False
        self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._drop_hover = False
        self.viewport().update()
        res = extract_dropped_paths(event.mimeData())
        if res.valid_paths:
            self.external_paths_dropped.emit(res.valid_paths)
            accept_external_drop_event(event)
            return
        if has_external_file_mime(event.mimeData()):
            self.drop_feedback.emit(res.feedback_message())
            accept_external_drop_event(event)
            return
        event.ignore()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        project: AlbumProject | None = self._project_getter()
        vp = self.viewport()
        if self._drop_hover:
            painter = QPainter(vp)
            accent = self.palette().color(QPalette.ColorRole.Highlight)
            fill = QColor(accent)
            fill.setAlpha(28)
            painter.fillRect(vp.rect(), fill)
            painter.setPen(QPen(accent, 3.0, Qt.PenStyle.DashLine))
            painter.drawRect(vp.rect().adjusted(4, 4, -4, -4))
            painter.end()
        elif project is not None and self.model() is not None and self.model().rowCount() == 0:
            painter = QPainter(vp)
            painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
            f = QFont(self.font())
            f.setPointSize(max(11, f.pointSize() + 1))
            painter.setFont(f)
            msg = (
                "Drag & drop photos or folders here from your file browser, or click 'Add Photos…' above.\n\n"
                "Original photos are linked in place — Photobook never copies, modifies, or deletes them."
                if project.is_solo_mode
                else "Drag & drop photos or folders here, click 'Add Photos…', or place photos directly into the project folder.\n\n"
                "Dropped photos are safely copied next to PhotoBook.json; your original files are never modified."
            )
            painter.drawText(
                vp.rect().adjusted(24, 24, -24, -24),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                msg,
            )
            painter.end()


class FlowLayout(QLayout):
    """Wrapping horizontal layout for tag chips."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def clear(self) -> None:
        while self._items:
            item = self._items.pop()
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._spacing
                next_x = x + hint.width() + self._spacing
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class PhotoListModel(QAbstractListModel):
    """List model backing both the Gallery Grid and the Filmstrip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._photos: list[PhotoItem] = []

    def set_photos(self, photos: list[PhotoItem]) -> None:
        self.beginResetModel()
        self._photos = list(photos)
        self.endResetModel()

    def photos(self) -> list[PhotoItem]:
        return self._photos

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._photos)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._photos)):
            return None
        photo = self._photos[index.row()]
        if role == PHOTO_ROLE:
            return photo
        if role == Qt.ItemDataRole.DisplayRole:
            return photo.filename
        if role == Qt.ItemDataRole.ToolTipRole:
            tags_str = ", ".join(photo.tags) if photo.tags else "No tags"
            status = "Included" if photo.included else "Excluded"
            tip = f"{photo.rel_path}\nDate: {format_display_date(photo.effective_date)}\nStatus: {status}\nTags: {tags_str}"
            plain_cap = rich_text_to_plain(photo.caption).strip()
            if plain_cap:
                tip += f"\nCaption: {plain_cap}"
            return tip
        return None

    def index_of_rel_path(self, rel_path: str) -> int:
        for idx, p in enumerate(self._photos):
            if p.rel_path == rel_path:
                return idx
        return -1

    def notify_rows_changed(self, rows: list[int] | None = None) -> None:
        if not self._photos:
            return
        if rows is None:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._photos) - 1, 0))
        else:
            for r in rows:
                if 0 <= r < len(self._photos):
                    idx = self.index(r, 0)
                    self.dataChanged.emit(idx, idx)


class PhotoCardDelegate(QStyledItemDelegate):
    """High-performance palette-aware Lightroom card delegate for Gallery & Filmstrip."""

    def __init__(
        self,
        project_getter,
        image_cache: ImageCache,
        *,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._project_getter = project_getter
        self._cache = image_cache
        self._compact = compact
        self._thumb_size = 110 if compact else 190

    def set_thumb_size(self, size: int) -> None:
        self._thumb_size = max(90, min(320, size))

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if self._compact:
            return QSize(self._thumb_size + 14, self._thumb_size + 28)
        return QSize(self._thumb_size + 20, self._thumb_size + 62)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        photo: PhotoItem | None = index.data(PHOTO_ROLE)
        project: AlbumProject | None = self._project_getter()
        if photo is None or project is None:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        pal = option.palette
        dark = is_dark_palette(pal)
        win = pal.color(QPalette.ColorRole.Window)
        base = pal.color(QPalette.ColorRole.Base)
        text_col = pal.color(QPalette.ColorRole.WindowText)
        accent = pal.color(QPalette.ColorRole.Highlight)
        muted = blend_colors(text_col, win, 0.45)

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        card = QRectF(option.rect).adjusted(4, 4, -4, -4)
        card_bg = blend_colors(base, win, 0.22 if dark else 0.06)
        if is_selected:
            card_bg = blend_colors(card_bg, accent, 0.24 if dark else 0.16)
        elif is_hovered:
            card_bg = blend_colors(card_bg, accent, 0.10)

        border_col = accent if is_selected else blend_colors(win, text_col, 0.20)
        painter.setBrush(card_bg)
        painter.setPen(QPen(border_col, 2.0 if is_selected else 1.0))
        painter.drawRoundedRect(card, 7, 7)

        # Thumbnail frame
        pad = 6
        footer_h = 20 if self._compact else 50
        thumb_box = QRectF(
            card.left() + pad,
            card.top() + pad,
            card.width() - 2 * pad,
            max(20.0, card.height() - footer_h - pad * 1.5),
        )
        well_bg = blend_colors(win, QColor("#000000"), 0.28 if dark else 0.08)
        painter.fillRect(thumb_box, well_bg)

        abs_path = project.resolve_photo_path(photo.rel_path)
        is_missing = not self._cache.is_file_cached(abs_path)
        pm = (
            None
            if is_missing
            else self._cache.get_best_available(
                abs_path, max(240, int(self._thumb_size * 1.5)), rotation=photo.rotation
            )
        )
        if pm is not None and not pm.isNull():
            scaled = pm.size().scaled(
                int(thumb_box.width()),
                int(thumb_box.height()),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            tx = thumb_box.center().x() - scaled.width() / 2.0
            ty = thumb_box.center().y() - scaled.height() / 2.0
            draw_rect = QRectF(tx, ty, scaled.width(), scaled.height())
            if not photo.included:
                painter.setOpacity(0.38)
            painter.drawPixmap(draw_rect, pm, QRectF(0, 0, pm.width(), pm.height()))
            painter.setOpacity(1.0)
        else:
            painter.setPen(QColor("#E08E2B") if is_missing else muted)
            painter.drawText(thumb_box, Qt.AlignmentFlag.AlignCenter, "Missing file" if is_missing else "Loading…")

        # Top-right badge: Missing or Excluded
        if is_missing:
            badge_w = 56 if not self._compact else 20
            badge_rect = QRectF(thumb_box.right() - badge_w - 4, thumb_box.top() + 4, badge_w, 18)
            painter.setBrush(QColor(210, 125, 25, 235))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            bf = QFont(option.font)
            bf.setPixelSize(10)
            bf.setBold(True)
            painter.setFont(bf)
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "Missing" if not self._compact else "!")
        elif not photo.included:
            badge_w = 56 if not self._compact else 20
            badge_rect = QRectF(thumb_box.right() - badge_w - 4, thumb_box.top() + 4, badge_w, 18)
            painter.setBrush(QColor(190, 58, 58, 220))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            bf = QFont(option.font)
            bf.setPixelSize(10)
            bf.setBold(True)
            painter.setFont(bf)
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "Excluded" if not self._compact else "✕")

        # Top-left badges: 'T' = Tagged, 'C' = Captioned
        has_caption_text = bool(rich_text_to_plain(photo.caption).strip())
        if not is_missing and (photo.tags or has_caption_text):
            bx = thumb_box.left() + 4
            by = thumb_box.top() + 4
            bf = QFont(option.font)
            bf.setPixelSize(10)
            bf.setBold(True)
            painter.setFont(bf)
            painter.setPen(Qt.PenStyle.NoPen)

            if photo.tags:
                tag_rect = QRectF(bx, by, 18, 18)
                painter.setBrush(QColor(46, 139, 87, 220))
                painter.drawRoundedRect(tag_rect, 4, 4)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, "T")
                bx += 21

            if has_caption_text:
                cap_rect = QRectF(bx, by, 18, 18)
                painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 220))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(cap_rect, 4, 4)
                painter.setPen(pal.color(QPalette.ColorRole.HighlightedText))
                painter.drawText(cap_rect, Qt.AlignmentFlag.AlignCenter, "C")

        # Footer text
        if self._compact:
            date_rect = QRectF(card.left() + 6, thumb_box.bottom() + 2, card.width() - 12, 16)
            f = QFont(option.font)
            f.setPixelSize(10)
            painter.setFont(f)
            painter.setPen(muted)
            painter.drawText(date_rect, Qt.AlignmentFlag.AlignCenter, format_short_date(photo.effective_date))
        else:
            f_main = QFont(option.font)
            f_main.setPixelSize(11)
            f_main.setBold(True)
            painter.setFont(f_main)
            painter.setPen(text_col if photo.included else muted)
            fm_main = QFontMetrics(f_main)
            name_rect = QRectF(card.left() + 8, thumb_box.bottom() + 4, card.width() - 16, 16)
            elided_name = fm_main.elidedText(photo.filename, Qt.TextElideMode.ElideMiddle, int(name_rect.width()))
            painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_name)

            f_sub = QFont(option.font)
            f_sub.setPixelSize(10)
            painter.setFont(f_sub)
            painter.setPen(muted)
            date_rect = QRectF(card.left() + 8, name_rect.bottom() + 1, card.width() - 16, 14)
            painter.drawText(
                date_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                format_short_date(photo.effective_date),
            )

            # Up to 3 tag pills
            if photo.tags:
                tx = card.left() + 8
                ty = date_rect.bottom() + 2
                fm_sub = QFontMetrics(f_sub)
                pill_bg = blend_colors(accent, base, 0.72 if dark else 0.78)
                pill_fg = text_col
                for tag in photo.tags[:3]:
                    tw = min(76, fm_sub.horizontalAdvance(tag) + 10)
                    if tx + tw > card.right() - 8:
                        break
                    pill = QRectF(tx, ty, tw, 15)
                    painter.setBrush(pill_bg)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(pill, 4, 4)
                    painter.setPen(pill_fg)
                    painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, fm_sub.elidedText(tag, Qt.TextElideMode.ElideRight, int(tw - 4)))
                    tx += tw + 4

        painter.restore()


class _LoupePreviewWidget(QWidget):
    """High-resolution centered photo preview for Filmstrip View with EXIF date header, hover rotate & drop support."""

    prev_requested = pyqtSignal()
    next_requested = pyqtSignal()
    rotate_requested = pyqtSignal(int)
    external_paths_dropped = pyqtSignal(list)
    drop_feedback = pyqtSignal(str)

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cache = image_cache
        self._photo: PhotoItem | None = None
        self._abs_path: Path | None = None
        self._drop_hover = False
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)
        self._hover_bar = _HoverRotateBar(self)
        self._hover_bar.rotate_clicked.connect(self.rotate_requested.emit)

    def dragEnterEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
            self._drop_hover = True
            self.update()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_hover = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._drop_hover = False
        self.update()
        res = extract_dropped_paths(event.mimeData())
        if res.valid_paths:
            self.external_paths_dropped.emit(res.valid_paths)
            accept_external_drop_event(event)
            return
        if has_external_file_mime(event.mimeData()):
            self.drop_feedback.emit(res.feedback_message())
            accept_external_drop_event(event)
            return
        event.ignore()

    def set_photo(self, photo: PhotoItem | None, abs_path: Path | None) -> None:
        self._photo = photo
        self._abs_path = abs_path
        if photo is None or abs_path is None or not abs_path.is_file():
            self._hover_bar.hide()
        self.update()

    def enterEvent(self, event) -> None:
        if self._photo is not None and self._abs_path is not None and self._abs_path.is_file():
            self._position_hover_bar()
            self._hover_bar.show()
            self._hover_bar.raise_()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_bar.hide()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:
        self._position_hover_bar()
        super().resizeEvent(event)

    def _position_hover_bar(self) -> None:
        self._hover_bar.move(max(8, self.width() - self._hover_bar.width() - 16), 42)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        pal = self.palette()
        dark = is_dark_palette(pal)
        bg = blend_colors(pal.color(QPalette.ColorRole.Window), QColor("#000000"), 0.25 if dark else 0.08)
        painter.fillRect(self.rect(), bg)

        if self._photo is None or self._abs_path is None:
            painter.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select a photo to preview")
            painter.end()
            return

        # Top subtle info strip showing Date Taken prominently
        bar_h = 34
        bar_rect = QRectF(0, 0, self.width(), bar_h)
        bar_bg = blend_colors(pal.color(QPalette.ColorRole.Base), pal.color(QPalette.ColorRole.Window), 0.35)
        bar_bg.setAlpha(215)
        painter.fillRect(bar_rect, bar_bg)

        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(pal.color(QPalette.ColorRole.WindowText))
        date_text = f"Taken: {format_display_date(self._photo.effective_date)}"
        painter.drawText(
            QRectF(14, 0, self.width() * 0.55, bar_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            date_text,
        )

        font.setBold(False)
        painter.setFont(font)
        status_txt = "Included" if self._photo.included else "Excluded"
        right_txt = f"{self._photo.filename}  •  {status_txt}"
        painter.setPen(
            QColor("#D9534F") if not self._photo.included else pal.color(QPalette.ColorRole.WindowText)
        )
        painter.drawText(
            QRectF(self.width() * 0.45, 0, self.width() * 0.55 - 14, bar_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            right_txt,
        )

        # Photo area
        img_area = QRectF(16, bar_h + 12, max(10, self.width() - 32), max(10, self.height() - bar_h - 24))
        desired = max(600, min(1600, int(max(img_area.width(), img_area.height()) * 1.4)))
        pm = self._cache.get_best_available(self._abs_path, desired, rotation=self._photo.rotation)
        if pm is not None and not pm.isNull():
            scaled = pm.size().scaled(
                int(img_area.width()),
                int(img_area.height()),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            dx = img_area.center().x() - scaled.width() / 2.0
            dy = img_area.center().y() - scaled.height() / 2.0
            if not self._photo.included:
                painter.setOpacity(0.45)
            painter.drawPixmap(QRectF(dx, dy, scaled.width(), scaled.height()), pm, QRectF(0, 0, pm.width(), pm.height()))
            painter.setOpacity(1.0)
        else:
            painter.setPen(pal.color(QPalette.ColorRole.WindowText))
            msg = "Loading preview…" if self._abs_path.is_file() else f"File missing:\n{self._abs_path}"
            painter.drawText(img_area, Qt.AlignmentFlag.AlignCenter, msg)

        if self._drop_hover:
            accent = pal.color(QPalette.ColorRole.Highlight)
            fill = QColor(accent)
            fill.setAlpha(28)
            painter.fillRect(self.rect(), fill)
            painter.setPen(QPen(accent, 3.0, Qt.PenStyle.DashLine))
            painter.drawRect(self.rect().adjusted(4, 4, -4, -4))

        painter.end()


class OrganizeView(QWidget):
    """Step 2 & 3 view: Lightroom-style Gallery Grid + Filmstrip View + Batch Tag/Include/Caption Inspector."""

    project_changed = pyqtSignal()
    proceed_to_book = pyqtSignal()
    rescan_requested = pyqtSignal()
    external_files_dropped = pyqtSignal(list)  # list[Path]
    drop_feedback = pyqtSignal(str)
    collaborative_drop_notice = pyqtSignal()
    fix_paths_requested = pyqtSignal()

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project: AlbumProject | None = None
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._updating_inspector = False
        self._syncing_selection = False

        self.model = PhotoListModel(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Toolbar
        toolbar = QFrame()
        toolbar.setObjectName("HeaderBar")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(12, 8, 12, 8)
        tb.setSpacing(8)

        self.grid_mode_btn = QPushButton(theme_icon("view-grid", "view-list-icons"), "Gallery Grid")
        self.grid_mode_btn.setObjectName("NavTab")
        self.grid_mode_btn.setCheckable(True)
        self.grid_mode_btn.setChecked(True)
        self.grid_mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.grid_mode_btn.clicked.connect(lambda: self.set_view_mode("grid"))

        self.filmstrip_mode_btn = QPushButton(theme_icon("view-preview", "image-x-generic"), "Filmstrip View")
        self.filmstrip_mode_btn.setObjectName("NavTab")
        self.filmstrip_mode_btn.setCheckable(True)
        self.filmstrip_mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.filmstrip_mode_btn.clicked.connect(lambda: self.set_view_mode("filmstrip"))

        tb.addWidget(self.grid_mode_btn)
        tb.addWidget(self.filmstrip_mode_btn)

        tb.addSpacing(10)
        tb.addWidget(QLabel("Show:"))
        self.status_filter = QComboBox()
        self.status_filter.addItems(["All Photos", "Included Only", "Excluded Only", "Missing Files"])
        self.status_filter.currentIndexChanged.connect(self._refresh_list)
        self.status_filter.activated.connect(lambda _idx: self.focus_active_photo_view())
        tb.addWidget(self.status_filter)

        self.tag_filter = QComboBox()
        self.tag_filter.setMinimumWidth(130)
        self.tag_filter.currentIndexChanged.connect(self._refresh_list)
        self.tag_filter.activated.connect(lambda _idx: self.focus_active_photo_view())
        tb.addWidget(self.tag_filter)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by name, tag, caption…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumWidth(220)
        self.search_edit.textChanged.connect(self._refresh_list)
        tb.addWidget(self.search_edit)

        tb.addStretch()

        self.count_label = QLabel()
        self.count_label.setObjectName("MutedLabel")
        tb.addWidget(self.count_label)

        tb.addSpacing(8)
        self.size_label = QLabel("Thumb:")
        self.size_label.setObjectName("MutedLabel")
        tb.addWidget(self.size_label)
        self.thumb_slider = QSlider(Qt.Orientation.Horizontal)
        self.thumb_slider.setRange(120, 280)
        self.thumb_slider.setValue(185)
        self.thumb_slider.setFixedWidth(95)
        self.thumb_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.thumb_slider.valueChanged.connect(self._on_thumb_size_changed)
        tb.addWidget(self.thumb_slider)

        self.add_photos_btn = QPushButton(theme_icon("list-add"), "Add Photos…")
        self.add_photos_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_photos_btn.clicked.connect(self._browse_add_photos)
        tb.addWidget(self.add_photos_btn)

        self.add_folder_btn = QPushButton(theme_icon("folder-add", "folder-open"), "Add Folder…")
        self.add_folder_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_folder_btn.clicked.connect(self._browse_add_folder)
        tb.addWidget(self.add_folder_btn)

        self.rescan_btn = QPushButton(theme_icon("view-refresh"), "Rescan Folder")
        self.rescan_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rescan_btn.clicked.connect(self._rescan_folder)
        tb.addWidget(self.rescan_btn)

        self.remove_photos_btn = QPushButton(theme_icon("edit-delete"), "Remove")
        self.remove_photos_btn.setToolTip("Remove selected photo(s) from this photobook (Delete) — originals on disk are untouched")
        self.remove_photos_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.remove_photos_btn.clicked.connect(self.remove_selected_photos)
        self.remove_photos_btn.setVisible(False)
        tb.addWidget(self.remove_photos_btn)

        self.remove_excluded_btn = QPushButton(theme_icon("edit-clear", "edit-delete"), "Remove Excluded")
        self.remove_excluded_btn.setToolTip(
            "Remove all excluded photos from this photobook list — original files on disk are never touched"
        )
        self.remove_excluded_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.remove_excluded_btn.clicked.connect(lambda: self.remove_excluded_photos())
        self.remove_excluded_btn.setVisible(False)
        tb.addWidget(self.remove_excluded_btn)

        root.addWidget(toolbar)

        # Main splitter: Left (Gallery / Filmstrip stack) | Right (Inspector)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        self.view_stack = QStackedWidget()
        splitter.addWidget(self.view_stack)

        # Page 0: Gallery Grid
        self.grid_view = _DropAwarePhotoListView(lambda: self._project, enable_hover_rotate=True)
        self.grid_view.hover_rotate_requested.connect(self._rotate_row_photo)
        self.grid_view.setModel(self.model)
        self.grid_view.setViewMode(QListView.ViewMode.IconMode)
        self.grid_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid_view.setMovement(QListView.Movement.Static)
        self.grid_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid_view.setUniformItemSizes(True)
        self.grid_view.setSpacing(6)
        self.grid_view.setMouseTracking(True)
        self.grid_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid_view.customContextMenuRequested.connect(lambda pos: self._open_photo_context_menu(self.grid_view, pos))
        self.grid_view.external_paths_dropped.connect(self.external_files_dropped.emit)
        self.grid_view.drop_feedback.connect(self.drop_feedback.emit)
        self.grid_view.collaborative_drop_notice.connect(self.collaborative_drop_notice.emit)
        self.grid_delegate = PhotoCardDelegate(lambda: self._project, self._cache, compact=False, parent=self.grid_view)
        self.grid_view.setItemDelegate(self.grid_delegate)
        self.grid_view.selectionModel().selectionChanged.connect(self._on_grid_selection_changed)
        self.grid_view.doubleClicked.connect(self._on_grid_double_clicked)
        self.view_stack.addWidget(self.grid_view)

        # Page 1: Filmstrip + Loupe
        film_page = QWidget()
        film_layout = QVBoxLayout(film_page)
        film_layout.setContentsMargins(0, 0, 0, 0)
        film_layout.setSpacing(0)

        self.loupe = _LoupePreviewWidget(self._cache)
        self.loupe.rotate_requested.connect(self.rotate_selected_photos)
        self.loupe.external_paths_dropped.connect(self.external_files_dropped.emit)
        self.loupe.drop_feedback.connect(self.drop_feedback.emit)
        film_layout.addWidget(self.loupe, 1)

        # Filmstrip navigation strip
        nav_strip = QFrame()
        nav_strip.setObjectName("HeaderBar")
        nav_row = QHBoxLayout(nav_strip)
        nav_row.setContentsMargins(10, 4, 10, 4)
        self.prev_btn = QPushButton(theme_icon("go-previous"), "Previous")
        self.prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_btn.clicked.connect(self._step_prev)
        self.next_btn = QPushButton(theme_icon("go-next"), "Next")
        self.next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_btn.clicked.connect(self._step_next)
        self.back_grid_btn = QPushButton(theme_icon("view-grid"), "Back to Gallery (G)")
        self.back_grid_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back_grid_btn.clicked.connect(lambda: self.set_view_mode("grid"))
        self.film_pos_label = QLabel()
        self.film_pos_label.setObjectName("MutedLabel")
        nav_row.addWidget(self.back_grid_btn)
        nav_row.addStretch()
        nav_row.addWidget(self.prev_btn)
        nav_row.addWidget(self.film_pos_label)
        nav_row.addWidget(self.next_btn)
        nav_row.addStretch()
        film_layout.addWidget(nav_strip)

        self.filmstrip_view = _DropAwarePhotoListView(lambda: self._project)
        self.filmstrip_view.setModel(self.model)
        self.filmstrip_view.setFlow(QListView.Flow.LeftToRight)
        self.filmstrip_view.setWrapping(False)
        self.filmstrip_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.filmstrip_view.setMovement(QListView.Movement.Static)
        self.filmstrip_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.filmstrip_view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.filmstrip_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.filmstrip_view.setFixedHeight(152)
        self.filmstrip_view.setUniformItemSizes(True)
        self.filmstrip_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.filmstrip_view.customContextMenuRequested.connect(lambda pos: self._open_photo_context_menu(self.filmstrip_view, pos))
        self.filmstrip_view.external_paths_dropped.connect(self.external_files_dropped.emit)
        self.filmstrip_view.drop_feedback.connect(self.drop_feedback.emit)
        self.filmstrip_view.collaborative_drop_notice.connect(self.collaborative_drop_notice.emit)
        self.filmstrip_delegate = PhotoCardDelegate(lambda: self._project, self._cache, compact=True, parent=self.filmstrip_view)
        self.filmstrip_view.setItemDelegate(self.filmstrip_delegate)
        self.filmstrip_view.selectionModel().selectionChanged.connect(self._on_filmstrip_selection_changed)
        film_layout.addWidget(self.filmstrip_view)

        self.view_stack.addWidget(film_page)

        # Right Inspector Panel
        inspector_frame = QFrame()
        inspector_frame.setObjectName("InspectorPanel")
        inspector_frame.setMinimumWidth(290)
        inspector_frame.setMaximumWidth(380)
        insp_outer = QVBoxLayout(inspector_frame)
        insp_outer.setContentsMargins(0, 0, 0, 0)

        insp_scroll = QScrollArea()
        insp_scroll.setWidgetResizable(True)
        insp_scroll.setFrameShape(QFrame.Shape.NoFrame)
        insp_outer.addWidget(insp_scroll)

        insp_content = QWidget()
        insp = QVBoxLayout(insp_content)
        insp.setContentsMargins(14, 14, 14, 14)
        insp.setSpacing(12)
        insp_scroll.setWidget(insp_content)

        self.sel_title = QLabel("No Photo Selected")
        self.sel_title.setObjectName("SectionTitle")
        self.sel_title.setWordWrap(True)
        insp.addWidget(self.sel_title)

        self.sel_meta = QLabel("Click a photo to inspect it, or Ctrl/Shift-click multiple photos to batch-tag and curate.")
        self.sel_meta.setObjectName("MutedLabel")
        self.sel_meta.setWordWrap(True)
        insp.addWidget(self.sel_meta)

        # Missing-file warning banner (hidden unless a selected photo is missing on disk)
        self.missing_banner = QFrame()
        self.missing_banner.setObjectName("Card")
        mb_lay = QVBoxLayout(self.missing_banner)
        mb_lay.setContentsMargins(10, 8, 10, 8)
        mb_lay.setSpacing(6)
        self.missing_banner_lbl = QLabel("Source file is missing on disk.")
        self.missing_banner_lbl.setStyleSheet("color: #D9822B; font-weight: 600;")
        self.missing_banner_lbl.setWordWrap(True)
        mb_lay.addWidget(self.missing_banner_lbl)
        self.fix_missing_btn = QPushButton(theme_icon("edit-find"), "Fix Broken Paths…")
        self.fix_missing_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fix_missing_btn.clicked.connect(self.fix_paths_requested.emit)
        mb_lay.addWidget(self.fix_missing_btn)
        self.remove_missing_btn = QPushButton(theme_icon("edit-delete"), "Remove Missing Photo(s) from Project")
        self.remove_missing_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.remove_missing_btn.clicked.connect(self._remove_selected_missing)
        mb_lay.addWidget(self.remove_missing_btn)
        self.missing_banner.setVisible(False)
        insp.addWidget(self.missing_banner)

        # Quick action buttons
        quick_row = QHBoxLayout()
        self.open_filmstrip_btn = QPushButton(theme_icon("view-preview"), "Open in Filmstrip")
        self.open_filmstrip_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.open_filmstrip_btn.clicked.connect(lambda: self.set_view_mode("filmstrip"))
        quick_row.addWidget(self.open_filmstrip_btn)

        self.edit_date_btn = QPushButton(theme_icon("view-calendar"), "Edit Date…")
        self.edit_date_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_date_btn.clicked.connect(self._edit_selected_date)
        quick_row.addWidget(self.edit_date_btn)
        insp.addLayout(quick_row)

        rot_row = QHBoxLayout()
        self.rot_ccw_btn = QPushButton("↺ Rotate Left")
        self.rot_ccw_btn.setToolTip("Rotate selected photo(s) 90° counter-clockwise")
        self.rot_ccw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rot_ccw_btn.clicked.connect(lambda: self.rotate_selected_photos(-90))
        self.rot_cw_btn = QPushButton("↻ Rotate (R)")
        self.rot_cw_btn.setToolTip("Rotate selected photo(s) 90° clockwise (Hotkey: R)")
        self.rot_cw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rot_cw_btn.clicked.connect(lambda: self.rotate_selected_photos(90))
        rot_row.addWidget(self.rot_ccw_btn)
        rot_row.addWidget(self.rot_cw_btn)
        insp.addLayout(rot_row)

        # Include in Book sliding toggle switch (included by default; X toggles)
        inc_card = QFrame()
        inc_card.setObjectName("Card")
        inc_row = QHBoxLayout(inc_card)
        inc_row.setContentsMargins(10, 8, 10, 8)
        inc_row.setSpacing(10)

        inc_text_col = QVBoxLayout()
        inc_text_col.setSpacing(1)
        inc_label = QLabel("Include in Book")
        inc_label.setObjectName("SectionTitle")
        self.include_status_lbl = QLabel("Included  •  Press X to toggle")
        self.include_status_lbl.setObjectName("MutedLabel")
        inc_text_col.addWidget(inc_label)
        inc_text_col.addWidget(self.include_status_lbl)
        inc_row.addLayout(inc_text_col, 1)

        self.include_switch = ToggleSwitch()
        self.include_switch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.include_switch.setToolTip("Toggle whether photo(s) are included in the book (Hotkey: X)")
        self.include_switch.toggled.connect(self._on_include_switch_toggled)
        inc_row.addWidget(self.include_switch)
        insp.addWidget(inc_card)

        # Tags section
        tag_label = QLabel("Tags")
        tag_label.setObjectName("SectionTitle")
        insp.addWidget(tag_label)

        add_tag_row = QHBoxLayout()
        self.new_tag_edit = QLineEdit()
        self.new_tag_edit.setPlaceholderText("New tag (family, work, farm…)")
        self.new_tag_edit.returnPressed.connect(self._add_new_tag_to_selection)
        add_tag_btn = QPushButton(theme_icon("list-add"), "Add")
        add_tag_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        add_tag_btn.clicked.connect(self._add_new_tag_to_selection)
        add_tag_row.addWidget(self.new_tag_edit, 1)
        add_tag_row.addWidget(add_tag_btn)
        insp.addLayout(add_tag_row)

        self.tags_container = QWidget()
        self.tags_flow = FlowLayout(self.tags_container, spacing=6)
        self.tags_flow.setContentsMargins(0, 2, 0, 2)
        insp.addWidget(self.tags_container)

        # Caption section with compact Bold / Italic / Underline toolbar
        cap_hdr_row = QHBoxLayout()
        cap_label = QLabel("Caption / Description")
        cap_label.setObjectName("SectionTitle")
        cap_hdr_row.addWidget(cap_label)
        cap_hdr_row.addStretch()

        self.caption_edit = RichTextEdit()
        self.caption_edit.setPlaceholderText("Write a caption or story for this photo…")
        self.caption_edit.setMinimumHeight(110)
        self.caption_edit.setMaximumHeight(180)
        self.caption_edit.textChanged.connect(self._on_caption_changed)

        self.caption_toolbar = RichTextToolbar(self.caption_edit)
        cap_hdr_row.addWidget(self.caption_toolbar)
        insp.addLayout(cap_hdr_row)
        insp.addWidget(self.caption_edit)

        self.caption_hint = QLabel(
            f"Captions are saved in {DEFAULT_PROJECT_FILENAME} and can be toggled on/off per photo in the Book Designer. "
            "Press Enter or Esc to finish typing and navigate with arrow keys (Shift+Enter for a new line)."
        )
        self.caption_hint.setObjectName("MutedLabel")
        self.caption_hint.setWordWrap(True)
        insp.addWidget(self.caption_hint)

        self.solo_remove_btn = QPushButton(theme_icon("edit-delete"), "Remove Selected from Photobook")
        self.solo_remove_btn.setToolTip("Removes linked photo(s) from this project list (Delete). Original files on disk are never touched.")
        self.solo_remove_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.solo_remove_btn.clicked.connect(self.remove_selected_photos)
        self.solo_remove_btn.setVisible(False)
        insp.addWidget(self.solo_remove_btn)

        insp.addStretch()

        next_step_btn = QPushButton(theme_icon("go-next"), "Continue to Book Layout →")
        next_step_btn.setObjectName("PrimaryButton")
        next_step_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        next_step_btn.clicked.connect(self.proceed_to_book.emit)
        insp.addWidget(next_step_btn)

        splitter.addWidget(inspector_frame)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)

        # Install Escape-to-unfocus event filter on typing fields so hotkeys work immediately after Esc
        for field in (self.new_tag_edit, self.caption_edit, self.search_edit):
            field.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj in (self.new_tag_edit, self.caption_edit, self.search_edit) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                obj.clearFocus()
                self.focus_active_photo_view()
                return True
            if (
                obj is self.caption_edit
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                obj.clearFocus()
                self.focus_active_photo_view()
                return True
        return super().eventFilter(obj, event)

    def _is_typing_in_text_field(self) -> bool:
        focus = self.focusWidget()
        return isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit))

    def _shortcut_toggle_included(self) -> None:
        if not self._is_typing_in_text_field():
            self.toggle_selected_included()

    def toggle_selected_included(self) -> None:
        """Toggle included state for selected photo(s): if all excluded -> include; else -> exclude."""
        selected = self.selected_photos()
        if not selected:
            return
        all_excluded = all(not p.included for p in selected)
        self._set_selected_included(all_excluded)

    def set_project(self, project: AlbumProject) -> None:
        self._project = project
        is_solo = project.is_solo_mode
        self.rescan_btn.setVisible(not is_solo)
        self.add_photos_btn.setVisible(True)
        self.add_folder_btn.setVisible(True)
        self.add_photos_btn.setToolTip(
            "Link photos in place without copying"
            if is_solo
            else "Copy selected photos into the project folder next to PhotoBook.json"
        )
        self.add_folder_btn.setToolTip(
            "Link all images inside a folder (non-image files are ignored)"
            if is_solo
            else "Copy all images inside a folder into the project folder (non-image files are ignored)"
        )
        self.remove_photos_btn.setVisible(is_solo)
        self.remove_excluded_btn.setVisible(is_solo)
        self.solo_remove_btn.setVisible(is_solo)
        self._update_remove_excluded_button()
        self._rebuild_tag_filter_combo()
        self._refresh_list()
        if self.model.rowCount() > 0:
            self._select_row(0)
        else:
            self._refresh_inspector()

    def refresh_from_project(self) -> None:
        if self._project is None:
            return
        selected_paths = {p.rel_path for p in self.selected_photos()}
        self._rebuild_tag_filter_combo()
        self._refresh_list(preserve_paths=selected_paths)

    def set_view_mode(self, mode: str) -> None:
        is_film = mode == "filmstrip"
        self.grid_mode_btn.setChecked(not is_film)
        self.filmstrip_mode_btn.setChecked(is_film)
        self.view_stack.setCurrentIndex(1 if is_film else 0)
        self.thumb_slider.setVisible(not is_film)
        self.size_label.setVisible(not is_film)
        self.open_filmstrip_btn.setVisible(not is_film)
        if is_film:
            if not self.selected_photos() and self.model.rowCount() > 0:
                self._select_row(0)
            self._update_loupe()
            self._scroll_filmstrip_to_current()
        self.focus_active_photo_view()

    def focus_active_photo_view(self) -> None:
        """Give keyboard focus to the currently active Gallery Grid or Filmstrip view."""
        self._active_view().setFocus(Qt.FocusReason.OtherFocusReason)

    def focus_caption_editor(self) -> bool:
        """Give keyboard focus to the Caption / Description box (hotkey: C)."""
        if self._project is None:
            return False
        if not self.selected_photos() and self.model.rowCount() > 0:
            self._select_row(0)
        if not self.caption_edit.isEnabled():
            return False
        self.caption_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        cursor = self.caption_edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.caption_edit.setTextCursor(cursor)
        return True

    def navigate_photos(self, delta: int) -> None:
        """Move photo selection backward or forward by delta items (clamped to bounds)."""
        total = self.model.rowCount()
        if total <= 0:
            return
        cur = self._active_view().currentIndex()
        row = cur.row() if cur.isValid() else 0
        target = max(0, min(total - 1, row + delta))
        self._select_row(target)
        idx = self.model.index(target, 0)
        self._active_view().scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)

    def navigate_grid_vertical(self, row_delta: int) -> None:
        """Move up/down by one visual row in Gallery Grid (or prev/next in Filmstrip)."""
        if self.current_view_mode() == "filmstrip":
            self.navigate_photos(row_delta)
            return
        total = self.model.rowCount()
        if total <= 0:
            return
        item_w = max(1, self.grid_delegate.sizeHint(QStyleOptionViewItem(), self.model.index(0, 0)).width() + self.grid_view.spacing())
        cols = max(1, self.grid_view.viewport().width() // item_w)
        self.navigate_photos(row_delta * cols)

    def current_view_mode(self) -> str:
        return "filmstrip" if self.view_stack.currentIndex() == 1 else "grid"

    def _rebuild_tag_filter_combo(self) -> None:
        if self._project is None:
            return
        prev_data = self.tag_filter.currentData()
        self.tag_filter.blockSignals(True)
        self.tag_filter.clear()
        self.tag_filter.addItem("All Tags", ("all", None))
        self.tag_filter.addItem("Untagged Only", ("untagged", None))
        for tag in self._project.all_tags():
            self.tag_filter.addItem(f"Tag: {tag}", ("tag", tag))
        # Restore selection if possible
        for i in range(self.tag_filter.count()):
            if self.tag_filter.itemData(i) == prev_data:
                self.tag_filter.setCurrentIndex(i)
                break
        self.tag_filter.blockSignals(False)

    def _refresh_list(self, *_args, preserve_paths: set[str] | None = None) -> None:
        if self._project is None:
            return
        if preserve_paths is None:
            preserve_paths = {p.rel_path for p in self.selected_photos()}

        status_idx = self.status_filter.currentIndex()
        tag_mode, tag_val = self.tag_filter.currentData() or ("all", None)
        photos = self._project.sorted_photos(
            included_only=(status_idx == 1),
            excluded_only=(status_idx == 2),
            untagged_only=(tag_mode == "untagged"),
            tag_filter=(tag_val if tag_mode == "tag" else None),
            search_text=self.search_edit.text(),
        )
        if status_idx == 3:
            photos = [p for p in photos if self._project.is_photo_missing(p.rel_path)]
        self.model.set_photos(photos)

        total = len(self._project.photos)
        included = sum(1 for p in self._project.photos if p.included)
        self.count_label.setText(f"Showing {len(photos)} of {total} photos ({included} included)")
        self._update_remove_excluded_button()

        # Restore selection
        if preserve_paths:
            self._select_paths(preserve_paths)
        elif photos:
            self._select_row(0)
        else:
            self._refresh_inspector()
            self._update_loupe()

    def _active_view(self) -> QListView:
        return self.filmstrip_view if self.view_stack.currentIndex() == 1 else self.grid_view

    def selected_photos(self) -> list[PhotoItem]:
        indexes = self._active_view().selectionModel().selectedIndexes()
        rows = sorted({idx.row() for idx in indexes})
        photos = self.model.photos()
        return [photos[r] for r in rows if 0 <= r < len(photos)]

    def _select_row(self, row: int) -> None:
        if not (0 <= row < self.model.rowCount()):
            return
        idx = self.model.index(row, 0)
        self._syncing_selection = True
        for view in (self.grid_view, self.filmstrip_view):
            view.selectionModel().setCurrentIndex(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect,
            )
        self._syncing_selection = False
        self._refresh_inspector()
        self._update_loupe()
        self._scroll_filmstrip_to_current()

    def _select_paths(self, paths: set[str]) -> None:
        self._syncing_selection = True
        for view in (self.grid_view, self.filmstrip_view):
            sm = view.selectionModel()
            sm.clearSelection()
            first_idx: QModelIndex | None = None
            for row, p in enumerate(self.model.photos()):
                if p.rel_path in paths:
                    idx = self.model.index(row, 0)
                    sm.select(idx, QItemSelectionModel.SelectionFlag.Select)
                    if first_idx is None:
                        first_idx = idx
            if first_idx is not None:
                sm.setCurrentIndex(first_idx, QItemSelectionModel.SelectionFlag.NoUpdate)
        self._syncing_selection = False
        self._refresh_inspector()
        self._update_loupe()

    def _mirror_selection(self, src: QListView, dst: QListView) -> None:
        if self._syncing_selection:
            return
        self._syncing_selection = True
        dst_sm = dst.selectionModel()
        dst_sm.clearSelection()
        selected = src.selectionModel().selectedIndexes()
        for idx in selected:
            dst_sm.select(idx, QItemSelectionModel.SelectionFlag.Select)
        cur = src.currentIndex()
        if cur.isValid():
            dst_sm.setCurrentIndex(cur, QItemSelectionModel.SelectionFlag.NoUpdate)
        self._syncing_selection = False

    def _on_grid_selection_changed(self, _sel: QItemSelection, _desel: QItemSelection) -> None:
        self._mirror_selection(self.grid_view, self.filmstrip_view)
        self._refresh_inspector()
        self._update_loupe()

    def _on_filmstrip_selection_changed(self, _sel: QItemSelection, _desel: QItemSelection) -> None:
        self._mirror_selection(self.filmstrip_view, self.grid_view)
        self._refresh_inspector()
        self._update_loupe()

    def _on_grid_double_clicked(self, index: QModelIndex) -> None:
        if index.isValid():
            self._select_row(index.row())
            self.set_view_mode("filmstrip")

    def _on_thumb_size_changed(self, value: int) -> None:
        self.grid_delegate.set_thumb_size(value)
        self.grid_view.doItemsLayout()

    def _on_image_loaded(self, _path_str: str, _max_dim: int) -> None:
        if not self.isVisible():
            return
        if self.view_stack.currentIndex() == 0:
            self.grid_view.viewport().update()
        else:
            self.filmstrip_view.viewport().update()
            self.loupe.update()

    def _scroll_filmstrip_to_current(self) -> None:
        cur = self.filmstrip_view.currentIndex()
        if cur.isValid():
            self.filmstrip_view.scrollTo(cur, QAbstractItemView.ScrollHint.EnsureVisible)

    def _step_prev(self) -> None:
        cur = self.filmstrip_view.currentIndex()
        row = cur.row() - 1 if cur.isValid() else 0
        if row >= 0:
            self._select_row(row)

    def _step_next(self) -> None:
        cur = self.filmstrip_view.currentIndex()
        row = cur.row() + 1 if cur.isValid() else 0
        if row < self.model.rowCount():
            self._select_row(row)

    def _update_loupe(self) -> None:
        if self._project is None:
            self.loupe.set_photo(None, None)
            self.film_pos_label.setText("")
            return
        selected = self.selected_photos()
        total = self.model.rowCount()
        if not selected:
            self.loupe.set_photo(None, None)
            self.film_pos_label.setText(f"0 / {total}")
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            return

        cur_idx = self._active_view().currentIndex()
        row = cur_idx.row() if (cur_idx.isValid() and cur_idx.row() < total) else self.model.index_of_rel_path(selected[0].rel_path)
        photo = self.model.photos()[row] if 0 <= row < total else selected[0]
        abs_path = self._project.resolve_photo_path(photo.rel_path)
        self.loupe.set_photo(photo, abs_path)
        self.film_pos_label.setText(f"{row + 1} / {total}")
        self.prev_btn.setEnabled(row > 0)
        self.next_btn.setEnabled(row < total - 1)

    def _refresh_inspector(self) -> None:
        self._updating_inspector = True
        selected = self.selected_photos()
        has_sel = len(selected) > 0

        self.include_switch.setEnabled(has_sel)
        self.new_tag_edit.setEnabled(has_sel)
        self.open_filmstrip_btn.setEnabled(has_sel)
        self.edit_date_btn.setEnabled(len(selected) == 1)
        self.rot_ccw_btn.setEnabled(has_sel)
        self.rot_cw_btn.setEnabled(has_sel)
        self.remove_photos_btn.setEnabled(has_sel)
        self.solo_remove_btn.setEnabled(has_sel)

        missing_sel = (
            [p for p in selected if self._project is not None and self._project.is_photo_missing(p.rel_path)]
            if has_sel
            else []
        )
        self.missing_banner.setVisible(len(missing_sel) > 0)
        if missing_sel:
            if len(missing_sel) == 1:
                self.missing_banner_lbl.setText(
                    f"Source file is missing on disk:\n{missing_sel[0].rel_path}\n"
                    "If the file was deleted, you can remove it from the project or restore the file and Rescan."
                )
            else:
                self.missing_banner_lbl.setText(
                    f"{len(missing_sel)} selected source files are missing on disk."
                )

        if not has_sel:
            self.sel_title.setText("No Photo Selected")
            self.sel_meta.setText("Select one or more photos to tag, include/exclude, or add captions.")
            self.include_switch.set_state(False, mixed=False)
            self.include_status_lbl.setText("Press X to toggle inclusion")
            self.caption_edit.setEnabled(False)
            self.caption_edit.set_rich_text("")
        elif len(selected) == 1:
            photo = selected[0]
            self.sel_title.setText(photo.filename)
            dw, dh = photo.display_dimensions
            dims = f"{dw} × {dh} px" if dw and dh else "Dimensions unknown"
            rot_note = f"  •  Rotated {photo.rotation}°" if photo.rotation else ""
            self.sel_meta.setText(
                f"Date: {format_display_date(photo.effective_date)}\n"
                f"Path: {photo.rel_path}\n"
                f"Size: {dims}{rot_note}"
            )
            self.include_switch.set_state(photo.included, mixed=False)
            self.include_status_lbl.setText(
                "Included  •  Press X to toggle" if photo.included else "Excluded  •  Press X to toggle"
            )
            self.caption_edit.setEnabled(True)
            self.caption_edit.set_rich_text(photo.caption)
        else:
            inc_count = sum(1 for p in selected if p.included)
            self.sel_title.setText(f"{len(selected)} Photos Selected")
            self.sel_meta.setText(
                f"{inc_count} included, {len(selected) - inc_count} excluded.\n"
                "Tag and Include toggle apply to all selected photos."
            )
            if inc_count == len(selected):
                self.include_switch.set_state(True, mixed=False)
                self.include_status_lbl.setText("All included  •  Press X to toggle")
            elif inc_count == 0:
                self.include_switch.set_state(False, mixed=False)
                self.include_status_lbl.setText("All excluded  •  Press X to toggle")
            else:
                self.include_switch.set_state(False, mixed=True)
                self.include_status_lbl.setText(f"Mixed ({inc_count}/{len(selected)} included)  •  X toggles")
            self.caption_edit.setEnabled(False)
            self.caption_edit.set_rich_text("")
            self.caption_edit.setPlaceholderText("Select a single photo to edit its caption…")

        self._rebuild_tag_chips(selected)
        self._updating_inspector = False

    def _on_include_switch_toggled(self, checked: bool) -> None:
        if self._updating_inspector:
            return
        self._set_selected_included(checked)

    def _remove_selected_missing(self) -> None:
        if self._project is None:
            return
        missing_paths = {
            p.rel_path for p in self.selected_photos() if self._project.is_photo_missing(p.rel_path)
        }
        if not missing_paths:
            return
        self._project.photos = [p for p in self._project.photos if p.rel_path not in missing_paths]
        for page in self._project.pages:
            for slot in page.slots:
                if slot.photo_rel_path in missing_paths:
                    slot.photo_rel_path = None
                    slot.caption_override = None
                    slot.reset_crop()
        self._refresh_list(preserve_paths=set())
        self.project_changed.emit()

    def _rebuild_tag_chips(self, selected: list[PhotoItem]) -> None:
        self.tags_flow.clear()
        if self._project is None:
            return
        all_tags = self._project.all_tags()
        if not all_tags:
            empty = QLabel("No tags yet. Type a tag above and press Enter.")
            empty.setObjectName("MutedLabel")
            empty.setWordWrap(True)
            self.tags_flow.addWidget(empty)
            return

        for tag in all_tags:
            have_count = sum(1 for p in selected if p.has_tag(tag))
            btn = QPushButton(tag if not (0 < have_count < len(selected)) else f"{tag} ({have_count}/{len(selected)})")
            btn.setObjectName("TagChip")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setEnabled(len(selected) > 0)
            btn.setChecked(len(selected) > 0 and have_count == len(selected))
            btn.clicked.connect(lambda checked, t=tag: self._toggle_tag_on_selection(t, checked))
            self.tags_flow.addWidget(btn)

    def _rotate_row_photo(self, row: int, delta_deg: int) -> None:
        photos = self.model.photos()
        if not (0 <= row < len(photos)):
            return
        photos[row].rotate(delta_deg)
        self.model.notify_rows_changed([row])
        self._refresh_inspector()
        self._update_loupe()
        self.project_changed.emit()

    def rotate_selected_photos(self, delta_deg: int = 90) -> int:
        """Rotate all selected photos non-destructively by delta_deg (metadata only)."""
        selected = self.selected_photos()
        if not selected:
            return 0
        for photo in selected:
            photo.rotate(delta_deg)
        self.model.notify_rows_changed()
        self._refresh_inspector()
        self._update_loupe()
        self.project_changed.emit()
        return len(selected)

    def _set_selected_included(self, included: bool) -> None:
        if self._updating_inspector or self._project is None:
            return
        selected = self.selected_photos()
        if not selected:
            return
        changed = False
        for photo in selected:
            if photo.included != included:
                photo.included = included
                changed = True
        if changed:
            self.model.notify_rows_changed()
            self._refresh_inspector()
            self._update_loupe()
            total = len(self._project.photos)
            inc = sum(1 for p in self._project.photos if p.included)
            self.count_label.setText(f"Showing {self.model.rowCount()} of {total} photos ({inc} included)")
            self._update_remove_excluded_button()
            self.project_changed.emit()

    def _add_new_tag_to_selection(self) -> None:
        if self._project is None:
            return
        raw = self.new_tag_edit.text().strip()
        if not raw:
            return
        selected = self.selected_photos()
        # Allow comma-separated quick entry e.g. "family, summer"
        tags = [part.strip() for part in raw.split(",") if part.strip()]
        changed = False
        for t in tags:
            canonical = self._project.register_tag(t)
            for photo in selected:
                if photo.add_tag(canonical):
                    changed = True
        self.new_tag_edit.clear()
        self._rebuild_tag_filter_combo()
        self._refresh_inspector()
        self.model.notify_rows_changed()
        if changed or tags:
            self.project_changed.emit()

    def _toggle_tag_on_selection(self, tag: str, checked: bool) -> None:
        if self._project is None:
            return
        selected = self.selected_photos()
        if not selected:
            return
        changed = False
        for photo in selected:
            if checked:
                if photo.add_tag(tag):
                    changed = True
            else:
                if photo.remove_tag(tag):
                    changed = True
        if changed:
            self.model.notify_rows_changed()
            self._refresh_inspector()
            self.project_changed.emit()

    def _on_caption_changed(self) -> None:
        if self._updating_inspector or self._project is None:
            return
        selected = self.selected_photos()
        if len(selected) != 1:
            return
        new_text = self.caption_edit.to_rich_text()
        if selected[0].caption != new_text:
            selected[0].caption = new_text
            self.model.notify_rows_changed()
            self.project_changed.emit()

    def _edit_selected_date(self) -> None:
        selected = self.selected_photos()
        if len(selected) != 1 or self._project is None:
            return
        photo = selected[0]
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Photo Date & Time")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(f"Adjust date taken for {photo.filename}:"))
        dt_edit = QDateTimeEdit()
        dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        dt_edit.setCalendarPopup(True)
        try:
            dt = datetime.fromisoformat(photo.effective_date)
            dt_edit.setDateTime(dt)
        except Exception:
            dt_edit.setDateTime(datetime.now())
        lay.addWidget(dt_edit)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            py_dt = dt_edit.dateTime().toPyDateTime()
            photo.date_override = py_dt.replace(microsecond=0).isoformat()
            self._refresh_list(preserve_paths={photo.rel_path})
            self.project_changed.emit()

    def _rescan_folder(self) -> None:
        if self._project is None:
            return
        self.rescan_requested.emit()

    def _browse_add_photos(self) -> None:
        if self._project is None:
            return
        start_dir = str(Path.home() / "Pictures" if (Path.home() / "Pictures").is_dir() else Path.home())
        title = (
            "Add Photos to Photobook (Linked, Not Copied)"
            if self._project.is_solo_mode
            else "Add Photos to Portable Photobook (Copied into Project Folder)"
        )
        files, _ = QFileDialog.getOpenFileNames(
            self,
            title,
            start_dir,
            "Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.heic *.heif *.avif *.jxl *.gif);;All Files (*)",
        )
        if files:
            self.external_files_dropped.emit([Path(f) for f in files])

    def _browse_add_folder(self) -> None:
        if self._project is None:
            return
        start_dir = str(Path.home() / "Pictures" if (Path.home() / "Pictures").is_dir() else Path.home())
        title = (
            "Add Folder of Photos (Linked, Not Copied)"
            if self._project.is_solo_mode
            else "Add Folder of Photos (Images Copied into Project Folder)"
        )
        folder = QFileDialog.getExistingDirectory(self, title, start_dir)
        if folder:
            self.external_files_dropped.emit([Path(folder)])

    def _update_remove_excluded_button(self) -> None:
        if self._project is None or not self._project.is_solo_mode:
            self.remove_excluded_btn.setVisible(False)
            self.remove_excluded_btn.setEnabled(False)
            return
        excluded_count = sum(1 for p in self._project.photos if not p.included)
        self.remove_excluded_btn.setVisible(True)
        self.remove_excluded_btn.setEnabled(excluded_count > 0)
        self.remove_excluded_btn.setText(
            f"Remove Excluded ({excluded_count})" if excluded_count > 0 else "Remove Excluded"
        )

    def remove_excluded_photos(self, *, confirm: bool = True) -> int:
        """Remove all excluded photos from the project list in Solo mode (originals on disk are never touched)."""
        if self._project is None or not self._project.is_solo_mode:
            return 0
        excluded_paths = {p.rel_path for p in self._project.photos if not p.included}
        if not excluded_paths:
            return 0
        usage = self._project.photo_usage_counts()
        placed_count = sum(1 for p in excluded_paths if usage.get(p, 0) > 0)
        if confirm:
            extra = (
                f"\n({placed_count} of them are currently placed on book pages and will be cleared from those slots.)"
                if placed_count > 0
                else ""
            )
            reply = QMessageBox.question(
                self,
                "Remove All Excluded Photos",
                f"Remove all {len(excluded_paths)} excluded photo(s) from this photobook?{extra}\n\n"
                "Original image files on disk will NOT be modified or deleted.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return 0
        keep_selected = {p.rel_path for p in self.selected_photos() if p.rel_path not in excluded_paths}
        removed = self._project.remove_photos(excluded_paths)
        if removed > 0:
            self._refresh_list(preserve_paths=keep_selected)
            self.project_changed.emit()
        return removed

    def remove_selected_photos(self, *, confirm_if_placed: bool = True) -> int:
        """Remove selected photo(s) from the project list in Solo mode (never deletes source files)."""
        if self._project is None or not self._project.is_solo_mode:
            return 0
        selected = self.selected_photos()
        if not selected:
            return 0
        paths = {p.rel_path for p in selected}
        usage = self._project.photo_usage_counts()
        placed_count = sum(1 for p in paths if usage.get(p, 0) > 0)
        if confirm_if_placed and placed_count > 0:
            reply = QMessageBox.question(
                self,
                "Remove Photos from Photobook",
                f"Remove {len(paths)} photo(s) from this photobook?\n"
                f"({placed_count} of them are currently placed on book pages and will be cleared from those slots.)\n\n"
                "Original image files on disk will NOT be modified or deleted.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return 0
        removed = self._project.remove_photos(paths)
        if removed > 0:
            self._refresh_list(preserve_paths=set())
            self.project_changed.emit()
        return removed

    def _open_photo_context_menu(self, view: QListView, pos: QPoint) -> None:
        if self._project is None:
            return
        idx = view.indexAt(pos)
        if idx.isValid() and not view.selectionModel().isSelected(idx):
            self._select_row(idx.row())
        selected = self.selected_photos()
        if not selected:
            return
        menu = QMenu(self)
        toggle_act = menu.addAction("Toggle Include in Book (X)")
        film_act = menu.addAction("Open in Filmstrip") if self.current_view_mode() == "grid" else None
        remove_act = None
        if self._project.is_solo_mode:
            menu.addSeparator()
            remove_act = menu.addAction(f"Remove {len(selected)} Photo(s) from Photobook…")
        chosen = menu.exec(view.viewport().mapToGlobal(pos))
        if chosen == toggle_act:
            self.toggle_selected_included()
        elif film_act is not None and chosen == film_act:
            self.set_view_mode("filmstrip")
        elif remove_act is not None and chosen == remove_act:
            self.remove_selected_photos()

    def show_missing_filter(self) -> None:
        self.status_filter.setCurrentIndex(3)
        self._refresh_list()
