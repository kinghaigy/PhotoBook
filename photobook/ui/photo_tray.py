"""Chronological tag-filtered bottom photo tray with usage fade, count badges, and hide-used."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import (
    QAbstractListModel,
    QMimeData,
    QModelIndex,
    QPoint,
    QRectF,
    QSize,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from ..models.album import SUPPORTED_IMAGE_EXTENSIONS, AlbumProject, PhotoItem, format_short_date
from ..models.rich_text import rich_text_to_plain
from ..services.image_cache import ImageCache
from .drag_drop import accept_external_drop_event, extract_dropped_paths, has_external_file_mime
from .theme import blend_colors, is_dark_palette, theme_icon

MIME_PHOTO_REL_PATH = "application/x-photobook-photo"
MIME_SLOT_SWAP = "application/x-photobook-slot"
TRAY_PHOTO_ROLE = Qt.ItemDataRole.UserRole + 1
TRAY_USAGE_ROLE = Qt.ItemDataRole.UserRole + 2


class _TrayPhotoModel(QAbstractListModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._photos: list[PhotoItem] = []
        self._usage: dict[str, int] = {}

    def set_data(self, photos: list[PhotoItem], usage: dict[str, int]) -> None:
        self.beginResetModel()
        self._photos = list(photos)
        self._usage = dict(usage)
        self.endResetModel()

    def update_usage(self, usage: dict[str, int]) -> None:
        self._usage = dict(usage)
        if self._photos:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._photos) - 1, 0))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._photos)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._photos)):
            return None
        photo = self._photos[index.row()]
        if role == TRAY_PHOTO_ROLE:
            return photo
        if role == TRAY_USAGE_ROLE:
            return self._usage.get(photo.rel_path, 0)
        if role == Qt.ItemDataRole.ToolTipRole:
            count = self._usage.get(photo.rel_path, 0)
            tags = ", ".join(photo.tags) if photo.tags else "Untagged"
            tip = f"{photo.filename}\nTaken: {photo.effective_date[:16].replace('T', ' ')}\nTags: {tags}\nUsed in book: {count}×"
            plain_cap = rich_text_to_plain(photo.caption).strip()
            if plain_cap:
                tip += f"\nCaption: {plain_cap}"
            return tip
        return None


class _TrayPhotoDelegate(QStyledItemDelegate):
    """Paints chronological photo cards with subtle fade & usage count indicator when placed."""

    def __init__(self, project_getter, cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_getter = project_getter
        self._cache = cache

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(124, 128)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        photo: PhotoItem | None = index.data(TRAY_PHOTO_ROLE)
        usage: int = int(index.data(TRAY_USAGE_ROLE) or 0)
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
        text = pal.color(QPalette.ColorRole.WindowText)
        accent = pal.color(QPalette.ColorRole.Highlight)
        muted = blend_colors(text, win, 0.45)

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        card = QRectF(option.rect).adjusted(3, 3, -3, -3)
        bg = blend_colors(base, win, 0.22 if dark else 0.05)
        if is_selected:
            bg = blend_colors(bg, accent, 0.22)
        elif is_hovered:
            bg = blend_colors(bg, accent, 0.12)

        border = accent if is_selected else blend_colors(win, text, 0.22)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.8 if is_selected else 1.0))
        painter.drawRoundedRect(card, 6, 6)

        thumb_rect = QRectF(card.left() + 5, card.top() + 5, card.width() - 10, card.height() - 28)
        well = blend_colors(win, QColor("#000000"), 0.26 if dark else 0.07)
        painter.fillRect(thumb_rect, well)

        abs_path = project.resolve_photo_path(photo.rel_path)
        is_missing = not self._cache.is_file_cached(abs_path)
        pm = None if is_missing else self._cache.get_best_available(abs_path, 240, rotation=photo.rotation)
        if pm is not None and not pm.isNull():
            scaled = pm.size().scaled(
                int(thumb_rect.width()),
                int(thumb_rect.height()),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            dx = thumb_rect.center().x() - scaled.width() / 2.0
            dy = thumb_rect.center().y() - scaled.height() / 2.0
            # Fade photo slightly when already added to the book
            if usage > 0:
                painter.setOpacity(0.48)
            painter.drawPixmap(QRectF(dx, dy, scaled.width(), scaled.height()), pm, QRectF(0, 0, pm.width(), pm.height()))
            painter.setOpacity(1.0)
        else:
            painter.setPen(QColor("#E08E2B") if is_missing else muted)
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, "Missing" if is_missing else "…")

        # Missing file badge (top-left)
        if is_missing:
            miss_rect = QRectF(thumb_rect.left() + 3, thumb_rect.top() + 3, 46, 17)
            painter.setBrush(QColor(210, 125, 25, 235))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(miss_rect, 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            mf = QFont(option.font)
            mf.setPixelSize(9)
            mf.setBold(True)
            painter.setFont(mf)
            painter.drawText(miss_rect, Qt.AlignmentFlag.AlignCenter, "Missing")

        # Usage count indicator badge (top-right)
        if usage > 0:
            badge_text = f"×{usage}"
            bf = QFont(option.font)
            bf.setPixelSize(11)
            bf.setBold(True)
            painter.setFont(bf)
            bw = max(24, QFontMetrics(bf).horizontalAdvance(badge_text) + 10)
            badge_rect = QRectF(thumb_rect.right() - bw - 3, thumb_rect.top() + 3, bw, 19)
            painter.setBrush(accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, 9, 9)
            painter.setPen(pal.color(QPalette.ColorRole.HighlightedText))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

        # Date footer (oldest first on left)
        df = QFont(option.font)
        df.setPixelSize(10)
        painter.setFont(df)
        painter.setPen(muted if usage > 0 else text)
        date_rect = QRectF(card.left() + 4, thumb_rect.bottom() + 3, card.width() - 8, 16)
        painter.drawText(date_rect, Qt.AlignmentFlag.AlignCenter, format_short_date(photo.effective_date))

        painter.restore()


class _DraggableTrayListView(QListView):
    """Horizontal photo strip supporting drag onto Book Canvas slots, drop-back removal, and external drops."""

    slot_dropped = pyqtSignal(int)  # slot_idx dragged back from PageCanvas
    external_paths_dropped = pyqtSignal(list)
    drop_feedback = pyqtSignal(str)
    drop_hover_changed = pyqtSignal(bool, bool)  # (active, is_external)

    def __init__(self, project_getter, cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_getter = project_getter
        self._cache = cache
        self._drag_start_pos: QPoint | None = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setMouseTracking(True)

    def setMovement(self, movement: QListView.Movement) -> None:
        """Preserve drop acceptance (Qt's setMovement(Static) resets viewport acceptDrops to False)."""
        super().setMovement(movement)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            event.acceptProposedAction()
            self.drop_hover_changed.emit(True, False)
        elif has_external_file_mime(md):
            accept_external_drop_event(event)
            self.drop_hover_changed.emit(True, True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            event.acceptProposedAction()
        elif has_external_file_mime(md):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.drop_hover_changed.emit(False, False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.drop_hover_changed.emit(False, False)
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            try:
                slot_idx = int(bytes(md.data(MIME_SLOT_SWAP)).decode("utf-8"))
            except ValueError:
                event.ignore()
                return
            self.slot_dropped.emit(slot_idx)
            event.acceptProposedAction()
            return
        res = extract_dropped_paths(md)
        if res.valid_paths:
            self.external_paths_dropped.emit(res.valid_paths)
            accept_external_drop_event(event)
            return
        if has_external_file_mime(md):
            self.drop_feedback.emit(res.feedback_message())
            accept_external_drop_event(event)
            return
        event.ignore()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start_pos).manhattanLength() >= 10
        ):
            idx = self.indexAt(self._drag_start_pos)
            if idx.isValid():
                photo: PhotoItem | None = idx.data(TRAY_PHOTO_ROLE)
                if photo is not None:
                    self._start_photo_drag(photo)
                    self._drag_start_pos = None
                    return
        super().mouseMoveEvent(event)

    def _start_photo_drag(self, photo: PhotoItem) -> None:
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MIME_PHOTO_REL_PATH, photo.rel_path.encode("utf-8"))
        mime.setText(photo.rel_path)
        drag.setMimeData(mime)

        project: AlbumProject | None = self._project_getter()
        if project is not None:
            pm = self._cache.get_best_available(
                project.resolve_photo_path(photo.rel_path), 160, rotation=photo.rotation
            )
            if pm is not None and not pm.isNull():
                scaled = pm.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                drag.setPixmap(scaled)
                drag.setHotSpot(QPoint(scaled.width() // 2, scaled.height() // 2))

        drag.exec(Qt.DropAction.CopyAction)


class PhotoTray(QFrame):
    """Bottom photo picker: always sorted chronologically (oldest left), tag-filtered, hide-used default on."""

    photo_activated = pyqtSignal(str)  # rel_path on double-click for quick placement
    slot_returned_to_tray = pyqtSignal(int)  # slot_idx dragged from page back onto tray to remove
    external_files_dropped = pyqtSignal(list)  # list[Path]
    drop_feedback = pyqtSignal(str)

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TrayPanel")
        self.setAcceptDrops(True)
        self._project: AlbumProject | None = None
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._active_tag: str | None = None  # None = All, "__untagged__" = Untagged, else tag string
        self._hide_used = True
        self._drop_hover = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        # Header row: Title + Tag filter buttons + Hide Used toggle
        header = QHBoxLayout()
        header.setSpacing(8)

        title = QLabel("Photos (Oldest → Newest)")
        title.setObjectName("SectionTitle")
        header.addWidget(title)

        # Scrollable tag buttons bar
        tag_scroll = QScrollArea()
        tag_scroll.setObjectName("TagScrollArea")
        tag_scroll.setWidgetResizable(True)
        tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tag_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tag_scroll.setFixedHeight(32)

        self.tag_bar_widget = QWidget()
        self.tag_bar_widget.setObjectName("TagBarWidget")
        self.tag_bar_layout = QHBoxLayout(self.tag_bar_widget)
        self.tag_bar_layout.setContentsMargins(0, 0, 0, 0)
        self.tag_bar_layout.setSpacing(6)
        tag_scroll.setWidget(self.tag_bar_widget)
        header.addWidget(tag_scroll, 1)

        self.summary_label = QLabel()
        self.summary_label.setObjectName("MutedLabel")
        header.addWidget(self.summary_label)

        self.hide_used_btn = QPushButton(theme_icon("view-hidden", "view-filter"), "Hide Used")
        self.hide_used_btn.setObjectName("TagChip")
        self.hide_used_btn.setCheckable(True)
        self.hide_used_btn.setChecked(True)
        self.hide_used_btn.toggled.connect(self._on_hide_used_toggled)
        header.addWidget(self.hide_used_btn)

        layout.addLayout(header)

        # Horizontal chronological list
        self.model = _TrayPhotoModel(self)
        self.list_view = _DraggableTrayListView(lambda: self._project, self._cache)
        self.list_view.setModel(self.model)
        self.list_view.setFlow(QListView.Flow.LeftToRight)
        self.list_view.setWrapping(False)
        self.list_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.list_view.setMovement(QListView.Movement.Static)
        self.list_view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_view.setFixedHeight(138)
        self.list_view.setUniformItemSizes(True)
        self.delegate = _TrayPhotoDelegate(lambda: self._project, self._cache, self.list_view)
        self.list_view.setItemDelegate(self.delegate)
        self.list_view.doubleClicked.connect(self._on_double_clicked)
        self.list_view.slot_dropped.connect(self.slot_returned_to_tray.emit)
        self.list_view.external_paths_dropped.connect(self.external_files_dropped.emit)
        self.list_view.drop_feedback.connect(self.drop_feedback.emit)
        self.list_view.drop_hover_changed.connect(self._set_drop_hover)
        layout.addWidget(self.list_view)

    def _set_drop_hover(self, active: bool, is_external: bool = False) -> None:
        if self._drop_hover == active:
            return
        self._drop_hover = active
        if active:
            accent = self.palette().color(QPalette.ColorRole.Highlight).name()
            self.setStyleSheet(f"QFrame#TrayPanel {{ border: 2px dashed {accent}; }}")
            self.summary_label.setText(
                "Drop photos or folders here to add to photobook"
                if is_external
                else "Drop here to remove photo from page"
            )
        else:
            self.setStyleSheet("")
            self._refresh_photos()

    def dragEnterEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            event.acceptProposedAction()
            self._set_drop_hover(True, False)
        elif has_external_file_mime(md):
            accept_external_drop_event(event)
            self._set_drop_hover(True, True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            event.acceptProposedAction()
        elif has_external_file_mime(md):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._set_drop_hover(False, False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._set_drop_hover(False, False)
        md = event.mimeData()
        if md.hasFormat(MIME_SLOT_SWAP):
            try:
                slot_idx = int(bytes(md.data(MIME_SLOT_SWAP)).decode("utf-8"))
            except ValueError:
                event.ignore()
                return
            self.slot_returned_to_tray.emit(slot_idx)
            event.acceptProposedAction()
            return
        res = extract_dropped_paths(md)
        if res.valid_paths:
            self.external_files_dropped.emit(res.valid_paths)
            accept_external_drop_event(event)
            return
        if has_external_file_mime(md):
            self.drop_feedback.emit(res.feedback_message())
            accept_external_drop_event(event)
            return
        event.ignore()

    def set_project(self, project: AlbumProject) -> None:
        self._project = project
        self._active_tag = None
        self.refresh()

    def refresh(self) -> None:
        if self._project is None:
            return
        self._rebuild_tag_buttons()
        self._refresh_photos()

    def set_tag_filter(self, tag: str | None) -> None:
        self._active_tag = tag
        self._rebuild_tag_buttons()
        self._refresh_photos()

    def set_hide_used(self, hide: bool) -> None:
        if self.hide_used_btn.isChecked() != hide:
            self.hide_used_btn.setChecked(hide)
        else:
            self._hide_used = hide
            self._refresh_photos()

    def visible_photo_paths(self) -> list[str]:
        return [self.model.data(self.model.index(r, 0), TRAY_PHOTO_ROLE).rel_path for r in range(self.model.rowCount())]

    def _on_hide_used_toggled(self, checked: bool) -> None:
        self._hide_used = checked
        self._refresh_photos()

    def _rebuild_tag_buttons(self) -> None:
        while self.tag_bar_layout.count():
            item = self.tag_bar_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if self._project is None:
            return

        tags = self._project.all_tags()
        if self._active_tag not in (None, "__untagged__") and self._active_tag not in tags:
            self._active_tag = None

        options: list[tuple[str, str | None]] = [("All", None)]
        for t in tags:
            options.append((t, t))
        options.append(("Untagged", "__untagged__"))

        for label, value in options:
            btn = QPushButton(label)
            btn.setObjectName("TagChip")
            btn.setCheckable(True)
            btn.setChecked(self._active_tag == value)
            btn.clicked.connect(lambda _checked, v=value: self.set_tag_filter(v))
            self.tag_bar_layout.addWidget(btn)
        self.tag_bar_layout.addStretch()

    def _refresh_photos(self) -> None:
        if self._project is None:
            return
        usage = self._project.photo_usage_counts()
        photos = self._project.sorted_photos(
            included_only=True,
            untagged_only=(self._active_tag == "__untagged__"),
            tag_filter=(self._active_tag if self._active_tag not in (None, "__untagged__") else None),
        )
        total_matching = len(photos)
        used_matching = sum(1 for p in photos if usage.get(p.rel_path, 0) > 0)
        if self._hide_used:
            photos = [p for p in photos if usage.get(p.rel_path, 0) == 0]

        self.model.set_data(photos, usage)
        self.summary_label.setText(f"{len(photos)} shown  •  {used_matching}/{total_matching} placed")

    def _on_double_clicked(self, index: QModelIndex) -> None:
        photo: PhotoItem | None = index.data(TRAY_PHOTO_ROLE)
        if photo is not None:
            self.photo_activated.emit(photo.rel_path)

    def _on_image_loaded(self, _path: str, _dim: int) -> None:
        if self.isVisible():
            self.list_view.viewport().update()
