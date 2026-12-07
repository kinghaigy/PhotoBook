"""Book Designer view: Pages strip, 10 page templates, interactive PageCanvas, and chronological PhotoTray."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QAbstractListModel, QEvent, QMimeData, QModelIndex, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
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
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..models.album import (
    PAGE_IDX_BACK_COVER,
    PAGE_IDX_FRONT_COVER,
    PAGE_IDX_SPINE,
    AlbumProject,
    BookCoverSpec,
    BookPage,
    format_dd_mm_yyyy,
    format_display_date,
)
from ..models.book_format import normalize_palette_colors
from ..models.templates import PAGE_TEMPLATES, get_template
from ..services.image_cache import ImageCache
from ..services.page_renderer import PageRenderer
from ..services.preflight import compute_slot_effective_dpi
from .page_canvas import PageCanvas, SpreadPreviewWidget
from .palette_dialog import PalettePickerDialog, make_swatch_button_stylesheet
from .photo_tray import PhotoTray
from .theme import blend_colors, is_dark_palette, make_template_icon, theme_icon
from .widgets import RichTextEdit, RichTextToolbar


MIME_PAGE_ROW = "application/x-photobook-page-row"


class _CoverPartButton(QPushButton):
    """Checkable sidebar button for Front Cover / Spine / Back Cover supporting double-click to edit."""

    double_clicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class _PagesListModel(QAbstractListModel):
    page_reordered = pyqtSignal(int, int)  # (old_index, new_index)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project: AlbumProject | None = None

    def set_project(self, project: AlbumProject | None) -> None:
        self.beginResetModel()
        self._project = project
        self.endResetModel()

    def refresh(self) -> None:
        self.beginResetModel()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._project is None:
            return 0
        return len(self._project.pages)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self._project is None:
            return None
        row = index.row()
        if not (0 <= row < len(self._project.pages)):
            return None
        page = self._project.pages[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return page.title.strip() or f"Page {row + 1}"
        if role == Qt.ItemDataRole.UserRole:
            return page
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if index.isValid():
            return (
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
        return Qt.ItemFlag.ItemIsDropEnabled

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return [MIME_PAGE_ROW]

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        md = QMimeData()
        rows = sorted({idx.row() for idx in indexes if idx.isValid()})
        if rows:
            md.setData(MIME_PAGE_ROW, str(rows[0]).encode("utf-8"))
        return md

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if self._project is None or action == Qt.DropAction.IgnoreAction:
            return False
        if not data.hasFormat(MIME_PAGE_ROW):
            return False
        try:
            src_row = int(bytes(data.data(MIME_PAGE_ROW)).decode("utf-8"))
        except ValueError:
            return False

        pages = self._project.pages
        if not (0 <= src_row < len(pages)):
            return False

        if row != -1:
            insert_at = row
        elif parent.isValid():
            insert_at = parent.row()
        else:
            insert_at = len(pages)

        if insert_at > src_row:
            insert_at -= 1
        insert_at = max(0, min(len(pages) - 1, insert_at))
        if insert_at == src_row:
            return False

        self.beginResetModel()
        moved = pages.pop(src_row)
        pages.insert(insert_at, moved)
        self.endResetModel()
        self.page_reordered.emit(src_row, insert_at)
        return True


class _PageThumbDelegate(QStyledItemDelegate):
    def __init__(self, project_getter, cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_getter = project_getter
        self._cache = cache

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(164, 128)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        project: AlbumProject | None = self._project_getter()
        page: BookPage | None = index.data(Qt.ItemDataRole.UserRole)
        if project is None or page is None:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = option.palette
        dark = is_dark_palette(pal)
        win = pal.color(QPalette.ColorRole.Window)
        base = pal.color(QPalette.ColorRole.Base)
        text = pal.color(QPalette.ColorRole.WindowText)
        accent = pal.color(QPalette.ColorRole.Highlight)
        muted = blend_colors(text, win, 0.45)

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        card = QRectF(option.rect).adjusted(4, 3, -4, -3)
        bg = blend_colors(base, win, 0.25 if dark else 0.05)
        if selected:
            bg = blend_colors(bg, accent, 0.22)
        painter.setBrush(bg)
        painter.setPen(QPen(accent if selected else blend_colors(win, text, 0.20), 2.0 if selected else 1.0))
        painter.drawRoundedRect(card, 6, 6)

        # Render live miniature of the page
        fmt = project.book_format
        avail = QRectF(card.left() + 8, card.top() + 6, card.width() - 16, card.height() - 28)
        aspect = fmt.page_width_mm / max(1.0, fmt.page_height_mm)
        if aspect > avail.width() / max(1.0, avail.height()):
            pw = avail.width()
            ph = pw / aspect
        else:
            ph = avail.height()
            pw = ph * aspect
        page_rect = QRectF(avail.center().x() - pw * 0.5, avail.center().y() - ph * 0.5, pw, ph)

        PageRenderer.render_page(
            painter,
            project,
            page,
            index.row(),
            page_rect,
            image_cache=self._cache,
            print_mode=False,
            interactive_hints=False,
        )
        painter.setPen(QPen(blend_colors(win, text, 0.35), 0.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(page_rect)

        # Footer label (elided cleanly so long titles never clip)
        lbl = f"Page {index.row() + 1}"
        if page.title.strip():
            lbl += f" — {page.title.strip()}"
        f = QFont(option.font)
        f.setPixelSize(11)
        f.setBold(selected)
        painter.setFont(f)
        painter.setPen(text if selected else muted)
        lbl_rect = QRectF(card.left() + 8, card.bottom() - 20, card.width() - 16, 16)
        elided = QFontMetrics(f).elidedText(lbl, Qt.TextElideMode.ElideRight, int(lbl_rect.width()))
        painter.drawText(lbl_rect, Qt.AlignmentFlag.AlignCenter, elided)
        painter.restore()


class BookView(QWidget):
    """Step 4 view: fast, consistent photobook page designer with chronological tag-filtered photo tray."""

    project_changed = pyqtSignal()
    open_format_requested = pyqtSignal()
    open_family_requested = pyqtSignal()
    export_pdf_requested = pyqtSignal()
    external_files_dropped = pyqtSignal(list)  # list[Path] onto tray
    external_files_dropped_on_slot = pyqtSignal(int, list)  # (slot_idx, list[Path]) onto canvas
    drop_feedback = pyqtSignal(str)
    collaborative_drop_notice = pyqtSignal()

    def __init__(self, image_cache: ImageCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project: AlbumProject | None = None
        self._cache = image_cache
        self._cache.image_loaded.connect(self._on_image_loaded)
        self._current_page_idx: int = 0  # 0..N-1 interior, -1 Front Cover, -2 Spine, -3 Back Cover
        self._updating_controls = False
        self._last_icon_palette_key: tuple[str, str, str, str] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top Book Action Bar
        topbar = QFrame()
        topbar.setObjectName("HeaderBar")
        tb = QHBoxLayout(topbar)
        tb.setContentsMargins(12, 7, 12, 7)
        tb.setSpacing(8)

        self.show_title_chk = QCheckBox("Page Title:")
        self.show_title_chk.toggled.connect(self._on_title_toggled)
        tb.addWidget(self.show_title_chk)

        self.page_title_edit = QLineEdit()
        self.page_title_edit.setPlaceholderText("Add an optional title for this page…")
        self.page_title_edit.setMaximumWidth(220)
        self.page_title_edit.textEdited.connect(self._on_title_edited)
        tb.addWidget(self.page_title_edit, 1)

        self.show_page_num_chk = QCheckBox("Page #")
        self.show_page_num_chk.setToolTip(
            "Show page number on this page (automatically off for Cover, Spine, Title Page, Chapter Title, No Padding, and Blank Page)"
        )
        self.show_page_num_chk.toggled.connect(self._on_page_num_toggled)
        tb.addWidget(self.show_page_num_chk)

        # Single-click Page BG swatch bar: White, Black, 5 active Book Palette colors, Palette picker, and Text Contrast toggle
        bg_bar = QWidget()
        bg_row = QHBoxLayout(bg_bar)
        bg_row.setContentsMargins(0, 0, 0, 0)
        bg_row.setSpacing(4)

        bg_lbl = QLabel("BG:")
        bg_lbl.setObjectName("MutedLabel")
        bg_row.addWidget(bg_lbl)

        self.bg_white_btn = QPushButton()
        self.bg_white_btn.setFixedSize(22, 22)
        self.bg_white_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bg_white_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bg_white_btn.setToolTip("White background (#FFFFFF)")
        self.bg_white_btn.clicked.connect(lambda: self._apply_page_bg_color("#FFFFFF"))
        bg_row.addWidget(self.bg_white_btn)

        self.bg_black_btn = QPushButton()
        self.bg_black_btn.setFixedSize(22, 22)
        self.bg_black_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bg_black_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bg_black_btn.setToolTip("Black background (#000000)")
        self.bg_black_btn.clicked.connect(lambda: self._apply_page_bg_color("#000000"))
        bg_row.addWidget(self.bg_black_btn)

        bg_row.addSpacing(3)

        self.palette_swatch_btns: list[QPushButton] = []
        for idx in range(5):
            sw_btn = QPushButton()
            sw_btn.setFixedSize(22, 22)
            sw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            sw_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            sw_btn.clicked.connect(lambda _c=False, i=idx: self._apply_palette_swatch(i))
            self.palette_swatch_btns.append(sw_btn)
            bg_row.addWidget(sw_btn)

        self.palette_picker_btn = QPushButton(theme_icon("color-management", "fill-color"), "Palette…")
        self.palette_picker_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.palette_picker_btn.setToolTip("Choose a 5-color book palette from popular presets or pick a custom color")
        self.palette_picker_btn.clicked.connect(self._open_palette_picker)
        bg_row.addWidget(self.palette_picker_btn)

        self.text_contrast_btn = QPushButton("Text: Auto")
        self.text_contrast_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.text_contrast_btn.setToolTip(
            "Font contrast on this page (Auto adapts to light/dark backgrounds — click to cycle Auto / Dark / Light)"
        )
        self.text_contrast_btn.clicked.connect(self._cycle_text_color_mode)
        bg_row.addWidget(self.text_contrast_btn)

        tb.addWidget(bg_bar)

        # Compact Spine Width controls (visible when Spine is selected)
        self.spine_width_widget = QWidget()
        sw_row = QHBoxLayout(self.spine_width_widget)
        sw_row.setContentsMargins(0, 0, 0, 0)
        sw_row.setSpacing(4)
        sw_lbl = QLabel("Spine:")
        sw_lbl.setObjectName("MutedLabel")
        sw_row.addWidget(sw_lbl)
        self.spine_width_spin = QDoubleSpinBox()
        self.spine_width_spin.setRange(3.0, 80.0)
        self.spine_width_spin.setDecimals(1)
        self.spine_width_spin.setSingleStep(0.5)
        self.spine_width_spin.setSuffix(" mm")
        self.spine_width_spin.setValue(12.0)
        self.spine_width_spin.setToolTip("Spine width in mm (12 mm starting point; check your printer's spine calculator)")
        self.spine_width_spin.valueChanged.connect(self._on_spine_width_changed)
        sw_row.addWidget(self.spine_width_spin)
        est_spine_btn = QPushButton("Est.")
        est_spine_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        est_spine_btn.setFixedWidth(40)
        est_spine_btn.setToolTip("Estimate spine width from interior page count (~150 gsm stock)")
        est_spine_btn.clicked.connect(self._estimate_spine_width)
        sw_row.addWidget(est_spine_btn)
        self.spine_width_widget.setVisible(False)
        tb.addWidget(self.spine_width_widget)

        tb.addStretch()

        self.size_badge = QLabel()
        self.size_badge.setObjectName("MutedLabel")
        tb.addWidget(self.size_badge)

        self.print_guides_btn = QPushButton(theme_icon("view-grid", "draw-rectangle"), "Print Guides")
        self.print_guides_btn.setCheckable(True)
        self.print_guides_btn.setChecked(True)
        self.print_guides_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.print_guides_btn.setToolTip("Show non-printing Bleed, Trim, and Safe Zone (5 mm / 12 mm spine) guides")
        self.print_guides_btn.toggled.connect(self._on_print_guides_toggled)
        tb.addWidget(self.print_guides_btn)

        self.spread_view_btn = QPushButton(theme_icon("view-pages-facing", "view-dual"), "Spread View")
        self.spread_view_btn.setCheckable(True)
        self.spread_view_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.spread_view_btn.setToolTip("Preview facing pages side-by-side (shows Back | Spine | Front together when a cover is selected)")
        self.spread_view_btn.toggled.connect(self._on_spread_view_toggled)
        tb.addWidget(self.spread_view_btn)

        root.addWidget(topbar)

        # Vertical splitter: Top Workspace | Bottom Chronological PhotoTray
        v_split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(v_split, 1)

        # Horizontal splitter: Left Pages Strip | Center Canvas | Right Layout & Slot Inspector
        h_split = QSplitter(Qt.Orientation.Horizontal)
        v_split.addWidget(h_split)

        # ---- Left Sidebar: Cover & Spine + Interior Pages ----
        pages_panel = QFrame()
        pages_panel.setObjectName("SidebarPanel")
        pages_panel.setMinimumWidth(182)
        pages_panel.setMaximumWidth(235)
        pl = QVBoxLayout(pages_panel)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(6)

        cov_hdr = QLabel("Cover & Spine")
        cov_hdr.setObjectName("SectionTitle")
        pl.addWidget(cov_hdr)

        self.front_cover_btn = _CoverPartButton(theme_icon("book", "view-pages-facing"), "Front Cover")
        self.front_cover_btn.setObjectName("NavTab")
        self.front_cover_btn.setCheckable(True)
        self.front_cover_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.front_cover_btn.setToolTip("Edit the Front Cover using the page editor (double-click in Spread View to edit)")
        self.front_cover_btn.clicked.connect(lambda: self._select_page(PAGE_IDX_FRONT_COVER))
        self.front_cover_btn.double_clicked.connect(lambda: self._edit_page_from_spread(PAGE_IDX_FRONT_COVER))
        pl.addWidget(self.front_cover_btn)

        self.spine_btn = _CoverPartButton(theme_icon("view-split-left-right", "object-columns"), "Spine (12 mm)")
        self.spine_btn.setObjectName("NavTab")
        self.spine_btn.setCheckable(True)
        self.spine_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.spine_btn.setToolTip("Edit the Spine (exported as a separate PDF; 12 mm starting width)")
        self.spine_btn.clicked.connect(lambda: self._select_page(PAGE_IDX_SPINE))
        self.spine_btn.double_clicked.connect(lambda: self._edit_page_from_spread(PAGE_IDX_SPINE))
        pl.addWidget(self.spine_btn)

        self.back_cover_btn = _CoverPartButton(theme_icon("book", "view-pages-facing"), "Back Cover")
        self.back_cover_btn.setObjectName("NavTab")
        self.back_cover_btn.setCheckable(True)
        self.back_cover_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back_cover_btn.setToolTip("Edit the Back Cover using the page editor (double-click in Spread View to edit)")
        self.back_cover_btn.clicked.connect(lambda: self._select_page(PAGE_IDX_BACK_COVER))
        self.back_cover_btn.double_clicked.connect(lambda: self._edit_page_from_spread(PAGE_IDX_BACK_COVER))
        pl.addWidget(self.back_cover_btn)

        cov_sep = QFrame()
        cov_sep.setFrameShape(QFrame.Shape.HLine)
        cov_sep.setFrameShadow(QFrame.Shadow.Sunken)
        pl.addWidget(cov_sep)

        p_hdr = QHBoxLayout()
        p_lbl = QLabel("Interior Pages")
        p_lbl.setObjectName("SectionTitle")
        p_hdr.addWidget(p_lbl)
        p_hdr.addStretch()
        self.page_count_lbl = QLabel("0")
        self.page_count_lbl.setObjectName("MutedLabel")
        p_hdr.addWidget(self.page_count_lbl)
        pl.addLayout(p_hdr)

        self.pages_model = _PagesListModel(self)
        self.pages_model.page_reordered.connect(self._on_page_reordered)
        self.pages_list = QListView()
        self.pages_list.setModel(self.pages_model)
        self.pages_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.pages_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.pages_list.setDragEnabled(True)
        self.pages_list.setAcceptDrops(True)
        self.pages_list.setDropIndicatorShown(True)
        self.pages_list.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.pages_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.pages_delegate = _PageThumbDelegate(lambda: self._project, self._cache, self.pages_list)
        self.pages_list.setItemDelegate(self.pages_delegate)
        self.pages_list.selectionModel().currentRowChanged.connect(self._on_page_row_changed)
        self.pages_list.doubleClicked.connect(self._on_page_double_clicked)
        pl.addWidget(self.pages_list, 1)

        p_btns1 = QHBoxLayout()
        add_pg_btn = QPushButton(theme_icon("list-add"), "Add")
        add_pg_btn.clicked.connect(self._add_page)
        self.dup_pg_btn = QPushButton(theme_icon("edit-copy"), "Copy")
        self.dup_pg_btn.clicked.connect(self._duplicate_page)
        p_btns1.addWidget(add_pg_btn)
        p_btns1.addWidget(self.dup_pg_btn)
        pl.addLayout(p_btns1)

        p_btns2 = QHBoxLayout()
        up_icon = theme_icon("go-up")
        self.up_pg_btn = QPushButton(up_icon, "" if not up_icon.isNull() else "↑")
        self.up_pg_btn.setToolTip("Move Page Up")
        self.up_pg_btn.clicked.connect(lambda: self._move_page(-1))
        dn_icon = theme_icon("go-down")
        self.dn_pg_btn = QPushButton(dn_icon, "" if not dn_icon.isNull() else "↓")
        self.dn_pg_btn.setToolTip("Move Page Down")
        self.dn_pg_btn.clicked.connect(lambda: self._move_page(1))
        self.del_pg_btn = QPushButton(theme_icon("edit-delete"), "Delete")
        self.del_pg_btn.clicked.connect(self._delete_page)
        p_btns2.addWidget(self.up_pg_btn)
        p_btns2.addWidget(self.dn_pg_btn)
        p_btns2.addWidget(self.del_pg_btn, 1)
        pl.addLayout(p_btns2)

        h_split.addWidget(pages_panel)

        # ---- Center: Interactive Page Canvas / Facing-Page Spread Preview ----
        center_wrap = QWidget()
        cl = QVBoxLayout(center_wrap)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        self.canvas_stack = QStackedWidget()
        self.canvas = PageCanvas(self._cache)
        self.canvas.slot_selected.connect(self._on_slot_selected)
        self.canvas.text_slot_activated.connect(self._on_text_slot_activated)
        self.canvas.page_modified.connect(self._on_canvas_modified)
        self.canvas.crop_mode_changed.connect(self._on_crop_mode_changed)
        self.canvas.manage_people_requested.connect(self.open_family_requested.emit)
        self.canvas.external_files_dropped_on_slot.connect(self.external_files_dropped_on_slot.emit)
        self.canvas.drop_feedback.connect(self.drop_feedback.emit)
        self.canvas.collaborative_drop_notice.connect(self.collaborative_drop_notice.emit)
        self.canvas_stack.addWidget(self.canvas)

        self.spread_preview = SpreadPreviewWidget(self._cache)
        self.spread_preview.page_selected.connect(self._on_spread_page_selected)
        self.spread_preview.page_edit_requested.connect(self._edit_page_from_spread)
        self.canvas_stack.addWidget(self.spread_preview)

        cl.addWidget(self.canvas_stack, 1)

        hint_bar = QLabel(
            "Drag photos onto slots  •  Hover a photo to check family ages  •  "
            "Drag photo-to-photo to swap  •  Shift+drag to crop/resize"
        )
        hint_bar.setObjectName("MutedLabel")
        hint_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_bar.setStyleSheet("padding: 4px 8px; font-size: 11px;")
        cl.addWidget(hint_bar)

        h_split.addWidget(center_wrap)

        # ---- Right Inspector: Unified Page & Cover/Spine Layout & Slot Inspector ----
        right_panel = QFrame()
        right_panel.setObjectName("InspectorPanel")
        right_panel.setMinimumWidth(312)
        right_panel.setMaximumWidth(365)
        rp_outer = QVBoxLayout(right_panel)
        rp_outer.setContentsMargins(0, 0, 0, 0)

        self.right_inspector_stack = QStackedWidget()
        rp_outer.addWidget(self.right_inspector_stack)

        rp_scroll = QScrollArea()
        rp_scroll.setWidgetResizable(True)
        rp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rp_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_inspector_stack.addWidget(rp_scroll)

        rp_content = QWidget()
        rp = QVBoxLayout(rp_content)
        rp.setContentsMargins(12, 12, 12, 12)
        rp.setSpacing(10)
        rp_scroll.setWidget(rp_content)

        tmpl_hdr_row = QHBoxLayout()
        tmpl_hdr_row.setContentsMargins(0, 0, 0, 0)
        tmpl_hdr_row.setSpacing(6)
        tmpl_hdr = QLabel("Photo Layouts")
        tmpl_hdr.setObjectName("SectionTitle")
        tmpl_hdr_row.addWidget(tmpl_hdr)
        tmpl_hdr_row.addStretch()
        self.no_padding_chk = QCheckBox("No Padding")
        self.no_padding_chk.setToolTip(
            "Remove all margins and photo gutters so images fill the full page and extend into the print bleed. "
            "Captions appear in a toggleable dark/light box in the lower-left corner of each photo."
        )
        self.no_padding_chk.toggled.connect(self._on_no_padding_toggled)
        tmpl_hdr_row.addWidget(self.no_padding_chk)
        rp.addLayout(tmpl_hdr_row)

        # Page-level Dark / Light overlay box toggle (visible when No Padding / Full Bleed is active)
        self.overlay_style_widget = QWidget()
        os_row = QHBoxLayout(self.overlay_style_widget)
        os_row.setContentsMargins(0, 0, 0, 0)
        os_row.setSpacing(6)
        os_lbl = QLabel("Overlay Box:")
        os_lbl.setObjectName("MutedLabel")
        os_row.addWidget(os_lbl)
        self.overlay_dark_btn = QPushButton("Dark")
        self.overlay_dark_btn.setCheckable(True)
        self.overlay_dark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.overlay_dark_btn.setToolTip("White text on a dark rectangular box (default for captions & optional page number)")
        self.overlay_dark_btn.clicked.connect(lambda: self._set_page_overlay_box_style("dark"))
        self.overlay_light_btn = QPushButton("Light")
        self.overlay_light_btn.setCheckable(True)
        self.overlay_light_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.overlay_light_btn.setToolTip("Dark text on a white rectangular box (for captions & optional page number)")
        self.overlay_light_btn.clicked.connect(lambda: self._set_page_overlay_box_style("light"))
        os_row.addWidget(self.overlay_dark_btn, 1)
        os_row.addWidget(self.overlay_light_btn, 1)
        self.overlay_style_widget.setVisible(False)
        rp.addWidget(self.overlay_style_widget)

        self.template_buttons: dict[str, QToolButton] = {}
        photo_tmpls = [t for t in PAGE_TEMPLATES if t.category == "Photos"]
        story_tmpls = [t for t in PAGE_TEMPLATES if t.category != "Photos"]

        tmpl_grid = QGridLayout()
        tmpl_grid.setSpacing(6)
        for idx, tmpl in enumerate(photo_tmpls):
            btn = QToolButton()
            btn.setObjectName("TemplateButton")
            btn.setCheckable(True)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIconSize(QSize(56, 42))
            btn.setText(tmpl.name)
            btn.setToolTip(f"{tmpl.name}: {tmpl.description}")
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked, tid=tmpl.id: self._apply_template(tid))
            self.template_buttons[tmpl.id] = btn
            tmpl_grid.addWidget(btn, idx // 2, idx % 2)
        rp.addLayout(tmpl_grid)

        story_hdr = QLabel("Story & Title Pages")
        story_hdr.setObjectName("SectionTitle")
        rp.addWidget(story_hdr)

        story_grid = QGridLayout()
        story_grid.setSpacing(6)
        for idx, tmpl in enumerate(story_tmpls):
            btn = QToolButton()
            btn.setObjectName("TemplateButton")
            btn.setCheckable(True)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIconSize(QSize(56, 42))
            btn.setText(tmpl.name)
            btn.setToolTip(f"{tmpl.name}: {tmpl.description}")
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked, tid=tmpl.id: self._apply_template(tid))
            self.template_buttons[tmpl.id] = btn
            story_grid.addWidget(btn, idx // 2, idx % 2)
        rp.addLayout(story_grid)
        self.refresh_theme_icons()

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        rp.addWidget(sep)

        self.slot_hdr = QLabel("Selected Slot")
        self.slot_hdr.setObjectName("SectionTitle")
        rp.addWidget(self.slot_hdr)

        self.slot_inspector_stack = QStackedWidget()
        rp.addWidget(self.slot_inspector_stack)

        # ---- Inspector Mode 0: Photo Slot ----
        photo_insp = QWidget()
        pi = QVBoxLayout(photo_insp)
        pi.setContentsMargins(0, 0, 0, 0)
        pi.setSpacing(8)

        self.slot_info_lbl = QLabel("Click a photo or text area on the page to edit it.")
        self.slot_info_lbl.setObjectName("MutedLabel")
        self.slot_info_lbl.setWordWrap(True)
        pi.addWidget(self.slot_info_lbl)

        self.slot_dpi_lbl = QLabel("")
        self.slot_dpi_lbl.setWordWrap(True)
        self.slot_dpi_lbl.setVisible(False)
        pi.addWidget(self.slot_dpi_lbl)

        cap_top_row = QHBoxLayout()
        self.slot_caption_chk = QCheckBox("Show caption")
        self.slot_caption_chk.setToolTip("Show caption under this photo (or in lower-left overlay box when No Padding is on)")
        self.slot_caption_chk.toggled.connect(self._on_slot_caption_toggled)
        cap_top_row.addWidget(self.slot_caption_chk)
        cap_top_row.addStretch()
        self.slot_box_style_btn = QPushButton("Dark Box")
        self.slot_box_style_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slot_box_style_btn.setToolTip("Toggle this photo's overlay caption box between Dark (white text) and Light (dark text)")
        self.slot_box_style_btn.clicked.connect(self._toggle_slot_caption_box_style)
        self.slot_box_style_btn.setVisible(False)
        cap_top_row.addWidget(self.slot_box_style_btn)

        self.slot_caption_edit = RichTextEdit()
        self.slot_caption_edit.setPlaceholderText("Photo description text…")
        self.slot_caption_edit.setFixedHeight(68)
        self.slot_caption_edit.textChanged.connect(self._on_slot_caption_text_changed)

        self.slot_caption_toolbar = RichTextToolbar(self.slot_caption_edit)
        cap_top_row.addWidget(self.slot_caption_toolbar)
        pi.addLayout(cap_top_row)
        pi.addWidget(self.slot_caption_edit)

        # Date & Ages checkboxes mirrored in inspector (in addition to on-photo hover popup)
        ages_hdr_row = QHBoxLayout()
        ages_lbl = QLabel("Show Date & Ages:")
        ages_lbl.setObjectName("SectionTitle")
        ages_hdr_row.addWidget(ages_lbl)
        ages_hdr_row.addStretch()
        edit_fam_link = QPushButton("Edit…")
        edit_fam_link.setFlat(True)
        edit_fam_link.clicked.connect(self.open_family_requested.emit)
        ages_hdr_row.addWidget(edit_fam_link)
        pi.addLayout(ages_hdr_row)

        self.slot_people_widget = QWidget()
        self.slot_people_layout = QVBoxLayout(self.slot_people_widget)
        self.slot_people_layout.setContentsMargins(2, 0, 2, 0)
        self.slot_people_layout.setSpacing(3)
        pi.addWidget(self.slot_people_widget)

        rot_row = QHBoxLayout()
        self.rot_ccw_btn = QPushButton("↺ Rotate Left")
        self.rot_ccw_btn.setToolTip("Rotate 90° counter-clockwise")
        self.rot_ccw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rot_ccw_btn.clicked.connect(lambda: self._rotate_selected_slot(-90))
        self.rot_cw_btn = QPushButton("↻ Rotate (R)")
        self.rot_cw_btn.setToolTip("Rotate 90° clockwise (Hotkey: R)")
        self.rot_cw_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rot_cw_btn.clicked.connect(lambda: self._rotate_selected_slot(90))
        rot_row.addWidget(self.rot_ccw_btn)
        rot_row.addWidget(self.rot_cw_btn)
        pi.addLayout(rot_row)

        crop_row = QHBoxLayout()
        self.crop_toggle_btn = QPushButton(theme_icon("transform-crop"), "Adjust Crop")
        self.crop_toggle_btn.setCheckable(True)
        self.crop_toggle_btn.clicked.connect(self._on_crop_toggle_clicked)
        self.reset_crop_btn = QPushButton("Reset Crop")
        self.reset_crop_btn.clicked.connect(self._reset_slot_crop)
        crop_row.addWidget(self.crop_toggle_btn)
        crop_row.addWidget(self.reset_crop_btn)
        pi.addLayout(crop_row)

        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("Zoom:"))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(100, 400)
        self.zoom_slider.setValue(100)
        self.zoom_slider.valueChanged.connect(self._on_zoom_slider_changed)
        self.zoom_slider.sliderReleased.connect(self._on_zoom_slider_released)
        self.zoom_val_lbl = QLabel("100%")
        self.zoom_val_lbl.setFixedWidth(38)
        zoom_row.addWidget(self.zoom_slider, 1)
        zoom_row.addWidget(self.zoom_val_lbl)
        pi.addLayout(zoom_row)

        self.clear_slot_btn = QPushButton(theme_icon("edit-clear"), "Remove Photo from Slot")
        self.clear_slot_btn.clicked.connect(self._clear_selected_slot)
        pi.addWidget(self.clear_slot_btn)
        self.slot_inspector_stack.addWidget(photo_insp)

        # ---- Inspector Mode 1: Story / Title Text Slot ----
        text_insp = QWidget()
        ti = QVBoxLayout(text_insp)
        ti.setContentsMargins(0, 0, 0, 0)
        ti.setSpacing(8)

        self.text_slot_hint = QLabel("Write a heading and story for this page. Pairs nicely with photos on adjacent pages.")
        self.text_slot_hint.setObjectName("MutedLabel")
        self.text_slot_hint.setWordWrap(True)
        ti.addWidget(self.text_slot_hint)

        ti.addWidget(QLabel("Heading / Subtitle:"))
        self.text_heading_edit = QLineEdit()
        self.text_heading_edit.setPlaceholderText("e.g. Our Summer Road Trip")
        self.text_heading_edit.textEdited.connect(self._on_text_heading_edited)
        ti.addWidget(self.text_heading_edit)

        story_hdr_row = QHBoxLayout()
        story_hdr_row.addWidget(QLabel("Story Text:"))
        story_hdr_row.addStretch()

        self.text_body_edit = RichTextEdit()
        self.text_body_edit.setPlaceholderText("Tell the story behind these photos…")
        self.text_body_edit.setMinimumHeight(150)
        self.text_body_edit.textChanged.connect(self._on_text_body_changed)

        self.text_body_toolbar = RichTextToolbar(self.text_body_edit)
        story_hdr_row.addWidget(self.text_body_toolbar)
        ti.addLayout(story_hdr_row)
        ti.addWidget(self.text_body_edit)

        align_row = QHBoxLayout()
        align_row.addWidget(QLabel("H-Align:"))
        self.text_align_combo = QComboBox()
        self.text_align_combo.addItems(["left", "center", "right", "justify"])
        self.text_align_combo.currentTextChanged.connect(self._on_text_align_changed)
        align_row.addWidget(self.text_align_combo, 1)

        align_row.addWidget(QLabel("V-Align:"))
        self.text_valign_combo = QComboBox()
        self.text_valign_combo.addItems(["top", "center", "bottom"])
        self.text_valign_combo.currentTextChanged.connect(self._on_text_valign_changed)
        align_row.addWidget(self.text_valign_combo, 1)
        ti.addLayout(align_row)

        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Text Size:"))
        self.text_size_spin = QDoubleSpinBox()
        self.text_size_spin.setRange(7.0, 48.0)
        self.text_size_spin.setDecimals(1)
        self.text_size_spin.setSingleStep(0.5)
        self.text_size_spin.setSuffix(" pt")
        self.text_size_spin.valueChanged.connect(self._on_text_size_changed)
        size_row.addWidget(self.text_size_spin)
        size_row.addStretch()
        ti.addLayout(size_row)

        clear_txt_btn = QPushButton(theme_icon("edit-clear"), "Clear Story Text")
        clear_txt_btn.clicked.connect(self._clear_selected_text_slot)
        ti.addWidget(clear_txt_btn)
        self.slot_inspector_stack.addWidget(text_insp)

        rp.addStretch()

        h_split.addWidget(right_panel)

        h_split.setStretchFactor(0, 0)
        h_split.setStretchFactor(1, 3)
        h_split.setStretchFactor(2, 1)

        # ---- Bottom: Chronological & Tag-Filtered Photo Tray ----
        self.photo_tray = PhotoTray(self._cache)
        self.photo_tray.photo_activated.connect(self._quick_place_photo)
        self.photo_tray.slot_returned_to_tray.connect(self.remove_photo_from_slot)
        self.photo_tray.external_files_dropped.connect(self.external_files_dropped.emit)
        self.photo_tray.drop_feedback.connect(self.drop_feedback.emit)
        v_split.addWidget(self.photo_tray)
        v_split.setStretchFactor(0, 4)
        v_split.setStretchFactor(1, 0)

        # Escape inside typing fields returns focus to the page canvas
        for field in (self.page_title_edit, self.slot_caption_edit, self.text_heading_edit, self.text_body_edit):
            field.installEventFilter(self)

        self._update_slot_inspector()

    def eventFilter(self, obj, event) -> bool:
        if (
            obj in (self.page_title_edit, self.slot_caption_edit, self.text_heading_edit, self.text_body_edit)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() == Qt.Key.Key_Escape:
                obj.clearFocus()
                self.canvas.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
            if (
                obj is self.slot_caption_edit
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                obj.clearFocus()
                self.canvas.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
        return super().eventFilter(obj, event)

    def refresh_theme_icons(self) -> None:
        pal = self.palette()
        key = (
            pal.color(QPalette.ColorRole.Window).name(),
            pal.color(QPalette.ColorRole.Base).name(),
            pal.color(QPalette.ColorRole.WindowText).name(),
            pal.color(QPalette.ColorRole.Highlight).name(),
        )
        if key == self._last_icon_palette_key:
            return
        self._last_icon_palette_key = key
        for tmpl in PAGE_TEMPLATES:
            btn = self.template_buttons.get(tmpl.id)
            if btn is not None:
                btn.setIcon(make_template_icon(tmpl, pal))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (event.Type.PaletteChange, event.Type.ApplicationPaletteChange):
            self.refresh_theme_icons()
            self._sync_bg_palette_bar()

    def select_cover_mode(self, part_idx: int = PAGE_IDX_FRONT_COVER) -> None:
        """Select Front Cover (-1), Spine (-2), or Back Cover (-3) in the unified page editor."""
        if part_idx not in (PAGE_IDX_FRONT_COVER, PAGE_IDX_SPINE, PAGE_IDX_BACK_COVER):
            part_idx = PAGE_IDX_FRONT_COVER
        self._select_page(part_idx)

    def _on_spine_width_changed(self, value: float) -> None:
        if self._updating_controls or self._project is None:
            return
        self._project.cover.spine_width_mm = float(value)
        self._update_spine_labels()
        self.canvas.update()
        self.spread_preview.update()
        self.project_changed.emit()

    def _estimate_spine_width(self) -> None:
        if self._project is None:
            return
        est = BookCoverSpec.estimate_spine_mm(len(self._project.pages), self._project.cover.binding_type)
        self.spine_width_spin.setValue(est)

    def _update_spine_labels(self) -> None:
        if self._project is None:
            return
        w_mm = self._project.cover.spine_width_mm
        self.spine_btn.setText(f"Spine ({w_mm:g} mm)")
        if self._current_page_idx == PAGE_IDX_SPINE:
            _, h_mm = self._project.page_dimensions_mm(PAGE_IDX_SPINE)
            self.size_badge.setText(f"Spine: {w_mm:g} × {h_mm:g} mm")
        else:
            self.size_badge.setText(self._project.book_format.dimensions_label())

    def _apply_page_bg_color(self, hex_color: str) -> None:
        page = self._current_page()
        if self._project is None or page is None:
            return
        cleaned = hex_color.strip().upper()
        default_bg = self._project.book_format.background_color.strip().upper()
        page.background_override = None if cleaned == default_bg else cleaned
        self._sync_page_controls()
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _apply_palette_swatch(self, swatch_idx: int) -> None:
        if self._project is None:
            return
        colors = normalize_palette_colors(self._project.book_format.palette_colors)
        if 0 <= swatch_idx < len(colors):
            self._apply_page_bg_color(colors[swatch_idx])

    def _open_palette_picker(self) -> None:
        if self._project is None:
            return
        fmt = self._project.book_format
        dlg = PalettePickerDialog(fmt.palette_name, fmt.palette_colors, self)
        if dlg.exec() != PalettePickerDialog.DialogCode.Accepted:
            return
        if dlg.one_off_page_color:
            self._apply_page_bg_color(dlg.one_off_page_color)
            return
        name, colors = dlg.result_palette()
        fmt.palette_name = name
        fmt.palette_colors = normalize_palette_colors(colors)
        self._sync_page_controls()
        self.project_changed.emit()

    def _cycle_text_color_mode(self) -> None:
        page = self._current_page()
        if page is None:
            return
        order = ("auto", "dark", "light")
        cur = page.text_color_mode if page.text_color_mode in order else "auto"
        page.text_color_mode = order[(order.index(cur) + 1) % len(order)]
        self._sync_page_controls()
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _sync_bg_palette_bar(self) -> None:
        page = self._current_page()
        if self._project is None or page is None:
            return
        fmt = self._project.book_format
        colors = normalize_palette_colors(fmt.palette_colors)
        active_bg = (page.background_override or fmt.background_color).strip().upper()
        accent_hex = self.palette().color(QPalette.ColorRole.Highlight).name()

        self.bg_white_btn.setStyleSheet(
            make_swatch_button_stylesheet("#FFFFFF", active=(active_bg == "#FFFFFF"), accent_hex=accent_hex)
        )
        self.bg_black_btn.setStyleSheet(
            make_swatch_button_stylesheet("#000000", active=(active_bg == "#000000"), accent_hex=accent_hex)
        )
        for i, btn in enumerate(self.palette_swatch_btns):
            hex_c = colors[i]
            btn.setToolTip(f"{fmt.palette_name} — Color {i + 1} ({hex_c})")
            btn.setStyleSheet(
                make_swatch_button_stylesheet(hex_c, active=(active_bg == hex_c), accent_hex=accent_hex)
            )
        self.palette_picker_btn.setToolTip(
            f"Choose a 5-color book palette (Current: {fmt.palette_name}) or pick a custom color"
        )

        mode = page.text_color_mode if page.text_color_mode in ("auto", "dark", "light") else "auto"
        ink_is_light = PageRenderer.effective_ink_is_light(fmt, page)
        resolved_lbl = "Light" if ink_is_light else "Dark"
        if mode == "auto":
            self.text_contrast_btn.setText("Text: Auto")
            self.text_contrast_btn.setToolTip(
                f"Font color: Auto (using {resolved_lbl} text on {active_bg}) — click to override (Auto / Dark / Light)"
            )
        elif mode == "dark":
            self.text_contrast_btn.setText("Text: Dark")
            self.text_contrast_btn.setToolTip("Font color: Forced Dark text on this page — click to switch to Light")
        else:
            self.text_contrast_btn.setText("Text: Light")
            self.text_contrast_btn.setToolTip("Font color: Forced Light text on this page — click to return to Auto")

    def _update_page_count_badge(self) -> None:
        if self._project is None:
            self.page_count_lbl.setText("0")
            self.page_count_lbl.setToolTip("")
            return
        n = len(self._project.pages)
        rem = (4 - (n % 4)) % 4 if n > 0 else 0
        if rem == 0 and n > 0:
            self.page_count_lbl.setText(f"{n}")
            self.page_count_lbl.setToolTip(f"{n} pages (multiple of 4 — ready for book printing)")
        else:
            self.page_count_lbl.setText(f"{n}")
            self.page_count_lbl.setToolTip(
                f"{n} pages — bound books print in multiples of 4 (add {rem} more page(s) to avoid blank padding)"
            )

    def _on_print_guides_toggled(self, checked: bool) -> None:
        self.canvas.set_show_print_guides(checked)
        self.spread_preview.set_show_print_guides(checked)

    def _on_spread_view_toggled(self, checked: bool) -> None:
        if checked:
            self.canvas_stack.setCurrentIndex(1)
            self.spread_preview.set_page(self._project, self._current_page_idx)
        else:
            self.canvas_stack.setCurrentIndex(0)
            self.canvas.update()

    def _on_spread_page_selected(self, page_idx: int) -> None:
        self._select_page(page_idx)

    def _edit_page_from_spread(self, page_idx: int) -> None:
        self._select_page(page_idx)
        self.spread_view_btn.setChecked(False)
        self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_project(self, project: AlbumProject) -> None:
        self._project = project
        self._current_page_idx = 0
        self.pages_model.set_project(project)
        self.photo_tray.set_project(project)
        self._update_spine_labels()
        self._update_page_count_badge()
        self._select_page(0)

    def refresh_from_project(self) -> None:
        if self._project is None:
            return
        if self._current_page_idx >= len(self._project.pages):
            self._current_page_idx = max(0, len(self._project.pages) - 1)
        self.pages_model.refresh()
        self.photo_tray.refresh()
        self._update_spine_labels()
        self._update_page_count_badge()
        self._select_page(self._current_page_idx)

    def _current_page(self) -> BookPage | None:
        if self._project is None:
            return None
        return self._project.get_page_by_index(self._current_page_idx)

    def _select_page(self, idx: int) -> None:
        if self._project is None or not self._project.pages:
            return
        is_cover = self._project.is_cover_page_index(idx)
        if not is_cover:
            idx = max(0, min(len(self._project.pages) - 1, idx))
        self._current_page_idx = idx

        self.front_cover_btn.setChecked(idx == PAGE_IDX_FRONT_COVER)
        self.spine_btn.setChecked(idx == PAGE_IDX_SPINE)
        self.back_cover_btn.setChecked(idx == PAGE_IDX_BACK_COVER)

        if is_cover:
            self.pages_list.clearSelection()
        else:
            model_idx = self.pages_model.index(idx, 0)
            self.pages_list.setCurrentIndex(model_idx)
            self.pages_list.scrollTo(model_idx)

        self.dup_pg_btn.setEnabled(not is_cover)
        self.up_pg_btn.setEnabled(not is_cover)
        self.dn_pg_btn.setEnabled(not is_cover)
        self.del_pg_btn.setEnabled(not is_cover)

        self.canvas_stack.setCurrentIndex(1 if self.spread_view_btn.isChecked() else 0)
        self.canvas.set_page(self._project, idx)
        self.spread_preview.set_page(self._project, idx)
        self._update_spine_labels()
        self._sync_page_controls()
        self._update_slot_inspector()

    def navigate_pages(self, delta: int) -> None:
        """Move to previous (delta < 0) or next (delta > 0) page (or spread including Outer Cover Spread)."""
        if self._project is None or not self._project.pages:
            return
        total = len(self._project.pages)
        is_cover = self._project.is_cover_page_index(self._current_page_idx)

        if self.spread_view_btn.isChecked():
            if is_cover:
                if delta > 0:
                    self._select_page(0)
                return
            left_idx, right_idx = self.spread_preview.spread_indices_for(self._current_page_idx, total)
            if delta > 0:
                anchor = right_idx if right_idx is not None else (left_idx if left_idx is not None else 0)
                target = min(total - 1, anchor + 1)
                if target != self._current_page_idx:
                    self._select_page(target)
            else:
                if left_idx is None:
                    # Step from Page 1 (Endpaper | Page 1) back to Outer Cover Spread (Back | Spine | Front)
                    self._select_page(PAGE_IDX_FRONT_COVER)
                else:
                    self._select_page(max(0, left_idx - 1))
            return

        if is_cover:
            order = [PAGE_IDX_FRONT_COVER, PAGE_IDX_SPINE, PAGE_IDX_BACK_COVER]
            pos = order.index(self._current_page_idx)
            nxt = pos + (1 if delta > 0 else -1)
            if nxt >= len(order):
                self._select_page(0)
            elif nxt >= 0:
                self._select_page(order[nxt])
            return

        target = max(0, min(total - 1, self._current_page_idx + delta))
        if target != self._current_page_idx:
            self._select_page(target)

    def rotate_active_photo(self, delta_deg: int = 90) -> bool:
        return self.canvas.rotate_active_photo(delta_deg)

    def focus_caption_editor(self) -> bool:
        """Give keyboard focus to the active photo slot's caption box (or Story text box) (hotkey: C)."""
        page = self._current_page()
        if self._project is None or page is None:
            return False
        tmpl = get_template(page.template_id)
        slot_idx = self.canvas.selected_slot_index()

        if slot_idx < 0:
            hovered = self.canvas._hover_slot
            if 0 <= hovered < len(page.slots) and tmpl.slots[hovered].kind == "photo" and page.slots[hovered].photo_rel_path:
                slot_idx = hovered
            else:
                for i, spec in enumerate(tmpl.slots):
                    if spec.kind == "photo" and i < len(page.slots) and page.slots[i].photo_rel_path:
                        slot_idx = i
                        break
                if slot_idx < 0:
                    for i, spec in enumerate(tmpl.slots):
                        if spec.kind == "text":
                            slot_idx = i
                            break
            if slot_idx >= 0:
                self.canvas.select_slot(slot_idx)

        if not (0 <= slot_idx < len(page.slots)):
            return False

        if tmpl.slots[slot_idx].kind == "text":
            self.text_body_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
            cursor = self.text_body_edit.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.text_body_edit.setTextCursor(cursor)
            return True

        if not self.slot_caption_edit.isEnabled():
            return False
        self.slot_caption_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        cursor = self.slot_caption_edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.slot_caption_edit.setTextCursor(cursor)
        return True

    def _sync_page_controls(self) -> None:
        page = self._current_page()
        if page is None or self._project is None:
            return
        is_cover = self._project.is_cover_page_index(self._current_page_idx)
        is_spine = self._current_page_idx == PAGE_IDX_SPINE
        self._updating_controls = True
        self.show_title_chk.setEnabled(not is_spine)
        self.show_title_chk.setChecked(page.show_title and not is_spine)
        self.page_title_edit.setText(page.title)
        self.page_title_edit.setEnabled(page.show_title and not is_spine)
        self.show_page_num_chk.setEnabled(not is_cover)
        self.show_page_num_chk.setChecked(page.show_page_number and not is_cover)
        self._sync_bg_palette_bar()
        self.spine_width_widget.setVisible(is_spine)
        self.spine_width_spin.setValue(self._project.cover.spine_width_mm)
        tmpl = get_template(page.template_id)
        is_no_pad = bool(page.no_padding or tmpl.full_bleed)
        self.no_padding_chk.setChecked(page.no_padding)
        self.overlay_style_widget.setVisible(is_no_pad)
        self.overlay_dark_btn.setChecked(page.overlay_box_style != "light")
        self.overlay_light_btn.setChecked(page.overlay_box_style == "light")
        for tid, btn in self.template_buttons.items():
            btn.setChecked(tid == page.template_id)
        self._updating_controls = False

    def _on_no_padding_toggled(self, checked: bool) -> None:
        page = self._current_page()
        if self._updating_controls or self._project is None or page is None:
            return
        page.no_padding = checked
        is_cover = self._project.is_cover_page_index(self._current_page_idx)
        tmpl = get_template(page.template_id)
        if checked:
            # Hide page numbers by default on full-bleed no-padding pages (user can still re-enable Page #)
            page.show_page_number = False
        elif not is_cover:
            page.show_page_number = not tmpl.hide_page_number_by_default
        self._sync_page_controls()
        self._update_slot_inspector()
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _set_page_overlay_box_style(self, style: str) -> None:
        page = self._current_page()
        if self._updating_controls or page is None:
            return
        normalized = "light" if style == "light" else "dark"
        page.overlay_box_style = normalized
        # Clear individual slot overrides so the page-level Dark/Light switch updates the whole page cleanly
        for slot in page.slots:
            slot.caption_box_style = None
        self._sync_page_controls()
        self._update_slot_inspector()
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _toggle_slot_caption_box_style(self) -> None:
        page = self._current_page()
        idx = self.canvas.selected_slot_index()
        if page is None or not (0 <= idx < len(page.slots)):
            return
        slot = page.slots[idx]
        cur = page.effective_caption_box_style(slot)
        slot.caption_box_style = "light" if cur == "dark" else "dark"
        self._update_slot_inspector()
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_page_row_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if current.isValid() and current.row() != self._current_page_idx:
            self._select_page(current.row())

    def _on_page_num_toggled(self, checked: bool) -> None:
        page = self._current_page()
        if self._updating_controls or page is None:
            return
        page.show_page_number = checked
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_page_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        self._select_page(index.row())
        if self.spread_view_btn.isChecked():
            self.spread_view_btn.setChecked(False)
            self.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_title_toggled(self, checked: bool) -> None:
        page = self._current_page()
        if self._updating_controls or page is None:
            return
        page.show_title = checked
        self.page_title_edit.setEnabled(checked)
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_title_edited(self, text: str) -> None:
        page = self._current_page()
        if self._updating_controls or page is None:
            return
        page.title = text
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _apply_template(self, template_id: str) -> None:
        page = self._current_page()
        if self._updating_controls or page is None or self._project is None:
            return
        if page.template_id == template_id:
            self._sync_page_controls()
            return
        page.set_template(template_id)
        if self._project.is_cover_page_index(self._current_page_idx):
            page.show_page_number = False
        if self._current_page_idx == PAGE_IDX_SPINE:
            page.show_title = False
        self._sync_page_controls()
        self.canvas.set_page(self._project, self._current_page_idx)
        self.spread_preview.set_page(self._project, self._current_page_idx)
        self.pages_list.viewport().update()
        self.photo_tray.refresh()
        self.project_changed.emit()

    def _add_page(self) -> None:
        if self._project is None:
            return
        is_cover = self._project.is_cover_page_index(self._current_page_idx)
        cur = None if is_cover else self._current_page()
        default_tmpl = cur.template_id if cur is not None else "grid_2x2"
        new_idx = len(self._project.pages) if is_cover else (self._current_page_idx + 1)
        self._project.add_page(template_id=default_tmpl, title="", index=new_idx)
        self.pages_model.refresh()
        self._update_page_count_badge()
        self._select_page(new_idx)
        self.project_changed.emit()

    def _duplicate_page(self) -> None:
        if self._project is None or self._project.is_cover_page_index(self._current_page_idx):
            return
        page = self._current_page()
        if page is None:
            return
        new_idx = self._current_page_idx + 1
        self._project.pages.insert(new_idx, page.clone())
        self.pages_model.refresh()
        self._update_page_count_badge()
        self.photo_tray.refresh()
        self._select_page(new_idx)
        self.project_changed.emit()

    def _on_page_reordered(self, _old_idx: int, new_idx: int) -> None:
        self._select_page(new_idx)
        self.project_changed.emit()

    def _move_page(self, delta: int) -> None:
        if self._project is None or self._project.is_cover_page_index(self._current_page_idx):
            return
        old = self._current_page_idx
        new = old + delta
        if not (0 <= new < len(self._project.pages)):
            return
        pages = self._project.pages
        pages[old], pages[new] = pages[new], pages[old]
        self.pages_model.refresh()
        self._select_page(new)
        self.project_changed.emit()

    def _delete_page(self) -> None:
        if self._project is None or self._project.is_cover_page_index(self._current_page_idx) or len(self._project.pages) <= 1:
            return
        self._project.pages.pop(self._current_page_idx)
        new_idx = min(self._current_page_idx, len(self._project.pages) - 1)
        self.pages_model.refresh()
        self._update_page_count_badge()
        self.photo_tray.refresh()
        self._select_page(new_idx)
        self.project_changed.emit()

    def _quick_place_photo(self, photo_rel_path: str) -> None:
        """Double-clicking a photo in the tray places it into the next empty photo slot on the active page/cover."""
        page = self._current_page()
        if page is None:
            return
        page.ensure_slot_count()
        tmpl = get_template(page.template_id)
        target = -1
        for i, slot in enumerate(page.slots):
            if tmpl.slots[i].kind == "photo" and not slot.photo_rel_path:
                target = i
                break
        if target < 0:
            sel = self.canvas.selected_slot_index()
            if 0 <= sel < len(page.slots) and tmpl.slots[sel].kind == "photo":
                target = sel
            else:
                for i, spec in enumerate(tmpl.slots):
                    if spec.kind == "photo":
                        target = i
                        break
        if target >= 0:
            self.canvas.place_photo_in_slot(target, photo_rel_path)

    def _on_text_slot_activated(self, slot_idx: int) -> None:
        self._update_slot_inspector()
        if self.slot_inspector_stack.currentIndex() == 1:
            self.text_body_edit.setFocus()

    def _on_slot_selected(self, _slot_idx: int) -> None:
        self._update_slot_inspector()

    def _on_crop_mode_changed(self, crop_slot: int) -> None:
        self._updating_controls = True
        self.crop_toggle_btn.setChecked(crop_slot >= 0)
        self._updating_controls = False

    def _on_canvas_modified(self) -> None:
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.photo_tray.refresh()
        self._update_slot_inspector()
        self.project_changed.emit()

    def _update_slot_inspector(self) -> None:
        self._updating_controls = True
        page = self._current_page()
        slot_idx = self.canvas.selected_slot_index()

        # Check if selected slot (or sole slot on a story/title page) is a text slot
        tmpl = get_template(page.template_id) if page is not None else None
        if page is not None and tmpl is not None and slot_idx < 0 and tmpl.slot_count == 1 and tmpl.slots[0].kind == "text":
            slot_idx = 0

        is_text_slot = (
            self._project is not None
            and page is not None
            and tmpl is not None
            and 0 <= slot_idx < len(page.slots)
            and tmpl.slots[slot_idx].kind == "text"
        )

        if is_text_slot:
            self.slot_hdr.setText(
                "Spine Text (Vertical)" if self._current_page_idx == PAGE_IDX_SPINE else "Story / Title Text"
            )
            self.slot_inspector_stack.setCurrentIndex(1)
            slot = page.slots[slot_idx]
            if self.text_heading_edit.text() != slot.text_heading:
                self.text_heading_edit.setText(slot.text_heading)
            self.text_body_edit.set_rich_text(slot.text_body)
            a_idx = self.text_align_combo.findText(slot.text_align)
            self.text_align_combo.setCurrentIndex(max(0, a_idx))
            effective_valign = slot.text_valign or tmpl.slots[slot_idx].valign
            v_idx = self.text_valign_combo.findText(effective_valign)
            self.text_valign_combo.setCurrentIndex(max(0, v_idx))
            default_pt = self._project.book_format.body_font_size_pt
            self.text_size_spin.setValue(slot.text_font_size_pt if slot.text_font_size_pt is not None else default_pt)
            self._updating_controls = False
            return

        self.slot_hdr.setText("Selected Photo Slot")
        self.slot_inspector_stack.setCurrentIndex(0)

        has_photo = (
            self._project is not None
            and page is not None
            and 0 <= slot_idx < len(page.slots)
            and bool(page.slots[slot_idx].photo_rel_path)
        )

        self.slot_caption_chk.setEnabled(has_photo)
        self.slot_caption_edit.setEnabled(has_photo)
        is_no_pad_page = page is not None and tmpl is not None and (page.no_padding or tmpl.full_bleed)
        self.slot_box_style_btn.setVisible(is_no_pad_page)
        self.slot_box_style_btn.setEnabled(has_photo)
        self.rot_ccw_btn.setEnabled(has_photo)
        self.rot_cw_btn.setEnabled(has_photo)
        self.crop_toggle_btn.setEnabled(has_photo)
        self.reset_crop_btn.setEnabled(has_photo)
        self.zoom_slider.setEnabled(has_photo)
        self.clear_slot_btn.setEnabled(has_photo)

        # Clear old people checkboxes
        while self.slot_people_layout.count():
            item = self.slot_people_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not has_photo:
            self.slot_info_lbl.setText(
                f"Slot {slot_idx + 1} is empty — drag a photo from the bottom strip."
                if slot_idx >= 0
                else "Click any photo or text block on the page to edit it."
            )
            self.slot_dpi_lbl.setVisible(False)
            self.slot_caption_chk.setChecked(False)
            self.slot_caption_edit.set_rich_text("")
            self.crop_toggle_btn.setChecked(False)
            self.zoom_slider.setValue(100)
            self.zoom_val_lbl.setText("100%")
            lbl = QLabel("Select a photo to toggle date & family ages.")
            lbl.setObjectName("MutedLabel")
            self.slot_people_layout.addWidget(lbl)
        else:
            slot = page.slots[slot_idx]
            photo = self._project.photo_by_path(slot.photo_rel_path)
            name = photo.filename if photo else str(slot.photo_rel_path)
            date_str = format_display_date(photo.effective_date) if photo else ""
            missing_note = "\n⚠ Source file missing on disk" if self._project.is_photo_missing(slot.photo_rel_path or "") else ""
            self.slot_info_lbl.setText(f"Slot {slot_idx + 1}: {name}\n{date_str}{missing_note}")
            self._update_slot_dpi_badge(slot_idx)
            self.slot_caption_chk.setChecked(slot.show_caption)
            if is_no_pad_page:
                eff_box = page.effective_caption_box_style(slot)
                self.slot_box_style_btn.setText("Light Box" if eff_box == "light" else "Dark Box")
            cap_text = slot.caption_override if slot.caption_override is not None else (photo.caption if photo else "")
            self.slot_caption_edit.set_rich_text(cap_text)
            self.crop_toggle_btn.setChecked(self.canvas.crop_slot_index() == slot_idx)
            pct = int(round(slot.zoom * 100))
            self.zoom_slider.setValue(max(100, min(400, pct)))
            self.zoom_val_lbl.setText(f"{pct}%")

            photo_date = photo.effective_date if photo else ""
            date_str = format_dd_mm_yyyy(photo_date)
            if date_str:
                date_chk = QCheckBox(f"Date: {date_str}")
                date_chk.setChecked(slot.show_date)
                date_chk.toggled.connect(
                    lambda checked, s_idx=slot_idx: self._on_inspector_date_toggled(s_idx, checked)
                )
                self.slot_people_layout.addWidget(date_chk)

            if not self._project.people:
                lbl = QLabel("No family members added yet. Click 'Edit…' above to add birthdates.")
                lbl.setObjectName("MutedLabel")
                lbl.setWordWrap(True)
                self.slot_people_layout.addWidget(lbl)
            else:
                shown = set(slot.shown_people_ids)
                for person in self._project.people:
                    age = person.age_on(photo_date) if photo_date else None
                    text_lbl = f"{person.name}: {age}" if age else f"{person.name} (before birth)"
                    chk = QCheckBox(text_lbl)
                    chk.setChecked(person.id in shown)
                    chk.setEnabled(age is not None)
                    chk.toggled.connect(
                        lambda checked, s_idx=slot_idx, pid=person.id: self._on_inspector_person_toggled(s_idx, pid, checked)
                    )
                    self.slot_people_layout.addWidget(chk)

        self._updating_controls = False

    def _active_text_slot_index(self) -> int:
        page = self._current_page()
        if page is None:
            return -1
        tmpl = get_template(page.template_id)
        idx = self.canvas.selected_slot_index()
        if 0 <= idx < len(page.slots) and tmpl.slots[idx].kind == "text":
            return idx
        if tmpl.slot_count == 1 and tmpl.slots[0].kind == "text":
            return 0
        return -1

    def _on_inspector_date_toggled(self, slot_idx: int, checked: bool) -> None:
        page = self._current_page()
        if self._updating_controls or page is None or not (0 <= slot_idx < len(page.slots)):
            return
        page.slots[slot_idx].show_date = checked
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_inspector_person_toggled(self, slot_idx: int, person_id: str, checked: bool) -> None:
        page = self._current_page()
        if self._updating_controls or page is None or not (0 <= slot_idx < len(page.slots)):
            return
        slot = page.slots[slot_idx]
        if checked:
            if person_id not in slot.shown_people_ids:
                slot.shown_people_ids.append(person_id)
        else:
            slot.shown_people_ids = [pid for pid in slot.shown_people_ids if pid != person_id]
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_text_heading_edited(self, text: str) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if self._updating_controls or page is None or idx < 0:
            return
        page.slots[idx].text_heading = text
        self.canvas.update()
        self.spread_preview.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_text_body_changed(self) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if self._updating_controls or page is None or idx < 0:
            return
        new_text = self.text_body_edit.to_rich_text()
        if page.slots[idx].text_body != new_text:
            page.slots[idx].text_body = new_text
            self.canvas.update()
            self.spread_preview.update()
            self.pages_list.viewport().update()
            self.project_changed.emit()

    def _on_text_align_changed(self, align: str) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if self._updating_controls or page is None or idx < 0:
            return
        page.slots[idx].text_align = align
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_text_valign_changed(self, valign: str) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if self._updating_controls or page is None or idx < 0:
            return
        page.slots[idx].text_valign = valign
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_text_size_changed(self, value: float) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if self._updating_controls or page is None or idx < 0:
            return
        page.slots[idx].text_font_size_pt = value
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _clear_selected_text_slot(self) -> None:
        idx = self._active_text_slot_index()
        page = self._current_page()
        if page is None or idx < 0:
            return
        page.slots[idx].text_heading = ""
        page.slots[idx].text_body = ""
        self._update_slot_inspector()
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_slot_caption_toggled(self, checked: bool) -> None:
        page = self._current_page()
        idx = self.canvas.selected_slot_index()
        if self._updating_controls or page is None or not (0 <= idx < len(page.slots)):
            return
        page.slots[idx].show_caption = checked
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _on_slot_caption_text_changed(self) -> None:
        page = self._current_page()
        idx = self.canvas.selected_slot_index()
        if self._updating_controls or self._project is None or page is None or not (0 <= idx < len(page.slots)):
            return
        slot = page.slots[idx]
        photo = self._project.photo_by_path(slot.photo_rel_path)
        text = self.slot_caption_edit.to_rich_text()
        if photo is not None:
            # Update the photo's canonical caption directly when no custom override is active
            if slot.caption_override is None:
                photo.caption = text
            else:
                slot.caption_override = text
        else:
            slot.caption_override = text
        self.canvas.update()
        self.pages_list.viewport().update()
        self.project_changed.emit()

    def _rotate_selected_slot(self, delta_deg: int) -> None:
        idx = self.canvas.selected_slot_index()
        if idx >= 0:
            self.canvas.rotate_slot_photo(idx, delta_deg)

    def _on_crop_toggle_clicked(self, checked: bool) -> None:
        if self._updating_controls:
            return
        idx = self.canvas.selected_slot_index()
        self.canvas.set_crop_mode(idx if checked else -1)

    def _reset_slot_crop(self) -> None:
        page = self._current_page()
        idx = self.canvas.selected_slot_index()
        if page is None or not (0 <= idx < len(page.slots)):
            return
        page.slots[idx].reset_crop()
        self.canvas.update()
        self.pages_list.viewport().update()
        self._update_slot_inspector()
        self.project_changed.emit()

    def _update_slot_dpi_badge(self, slot_idx: int) -> None:
        if self._project is None:
            self.slot_dpi_lbl.setVisible(False)
            return
        eff_dpi = compute_slot_effective_dpi(self._project, self._current_page_idx, slot_idx)
        if eff_dpi is None:
            self.slot_dpi_lbl.setVisible(False)
            return
        rounded = int(round(eff_dpi))
        self.slot_dpi_lbl.setVisible(True)
        if eff_dpi >= 300.0:
            self.slot_dpi_lbl.setStyleSheet("color: #2E9E5B; font-size: 11px; font-weight: 600;")
            self.slot_dpi_lbl.setText(f"Print resolution: {rounded} DPI ✓ (300+ DPI)")
        elif eff_dpi >= 200.0:
            self.slot_dpi_lbl.setStyleSheet("color: #D9822B; font-size: 11px; font-weight: 600;")
            self.slot_dpi_lbl.setText(f"⚠ Print resolution: {rounded} DPI (300 DPI recommended)")
        else:
            self.slot_dpi_lbl.setStyleSheet("color: #D9534F; font-size: 11px; font-weight: 700;")
            self.slot_dpi_lbl.setText(f"⚠ Low print resolution: {rounded} DPI (may print blurry)")

    def _on_zoom_slider_changed(self, value: int) -> None:
        page = self._current_page()
        idx = self.canvas.selected_slot_index()
        self.zoom_val_lbl.setText(f"{value}%")
        if self._updating_controls or page is None or not (0 <= idx < len(page.slots)):
            return
        page.slots[idx].zoom = value / 100.0
        page.slots[idx].clamp()
        self._update_slot_dpi_badge(idx)
        self.canvas.update()
        self.pages_list.viewport().update()

    def _on_zoom_slider_released(self) -> None:
        if not self._updating_controls:
            self.project_changed.emit()

    def remove_photo_from_slot(self, idx: int) -> None:
        """Remove a placed photo from slot `idx` (e.g. dragged back onto the photo tray)."""
        page = self._current_page()
        if page is None or not (0 <= idx < len(page.slots)):
            return
        if not page.slots[idx].photo_rel_path:
            return
        page.slots[idx].photo_rel_path = None
        page.slots[idx].caption_override = None
        page.slots[idx].show_date = False
        page.slots[idx].shown_people_ids = []
        page.slots[idx].reset_crop()
        self.canvas.set_crop_mode(-1)
        self.canvas.update()
        self.pages_list.viewport().update()
        self.photo_tray.refresh()
        self._update_slot_inspector()
        self.project_changed.emit()

    def _clear_selected_slot(self) -> None:
        self.remove_photo_from_slot(self.canvas.selected_slot_index())

    def _on_image_loaded(self, _path: str, _dim: int) -> None:
        if self.isVisible():
            self.pages_list.viewport().update()
