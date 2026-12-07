"""Startup project launcher (recent projects list, open PhotoBook.json, and 2-step new project wizard)."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.album import (
    DEFAULT_PROJECT_FILENAME,
    STORAGE_MODE_ABSOLUTE,
    STORAGE_MODE_RELATIVE,
    AlbumProject,
    ProjectSettingsBundle,
    extract_project_settings,
    format_display_date,
)
from ..models.book_format import BookFormat, builtin_formats, list_saved_formats
from ..models.page_sizes import COMMON_PAGE_SIZES, inches_to_mm, mm_to_inches
from ..models.recent_projects import RecentProjectEntry, RecentProjectsStore
from .family_dialog import FamilyMembersEditor
from .format_dialog import BookFormatDialog
from .theme import blend_colors, is_dark_palette, theme_icon


def _make_mode_pixmap(mode: str, palette: QPalette, size: int = 48) -> QPixmap:
    """Draw a crisp palette-aware vector icon for Collaborative (folder) or Solo (computer + link)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    accent = palette.color(QPalette.ColorRole.Highlight)
    text = palette.color(QPalette.ColorRole.WindowText)
    base = palette.color(QPalette.ColorRole.Base)
    soft = blend_colors(accent, base, 0.70 if not is_dark_palette(palette) else 0.58)

    if mode == STORAGE_MODE_RELATIVE:
        # Shared Project Folder with two people dots
        p.setBrush(soft)
        p.setPen(QPen(accent, 2.0))
        p.drawRoundedRect(QRectF(5, 13, 38, 27), 4, 4)
        p.drawRoundedRect(QRectF(5, 8, 17, 9), 3, 3)
        # Subtle person/share badges inside folder
        p.setBrush(accent)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(19.0, 24.0), 3.3, 3.3)
        p.drawRoundedRect(QRectF(14.5, 29.0, 9.0, 6.0), 3.0, 3.0)
        p.drawEllipse(QPointF(30.0, 24.0), 3.3, 3.3)
        p.drawRoundedRect(QRectF(25.5, 29.0, 9.0, 6.0), 3.0, 3.0)
    else:
        # Single PC monitor with link chain symbol
        p.setBrush(soft)
        p.setPen(QPen(accent, 2.0))
        p.drawRoundedRect(QRectF(6, 7, 36, 25), 4, 4)
        p.drawLine(QPointF(18, 37), QPointF(30, 37))
        p.drawLine(QPointF(24, 32), QPointF(24, 37))
        # Chain link inside screen
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(accent, 2.2))
        p.drawRoundedRect(QRectF(14.5, 16.5, 10.5, 6.5), 3.2, 3.2)
        p.drawRoundedRect(QRectF(23.0, 16.5, 10.5, 6.5), 3.2, 3.2)
        p.setPen(QPen(text, 1.4))

    p.end()
    return pm


class _ModeCard(QFrame):
    """Selectable KDE-styled card for choosing Collaborative vs Solo project structure."""

    clicked = pyqtSignal(str)
    double_clicked = pyqtSignal(str)

    def __init__(
        self,
        mode: str,
        title: str,
        badge: str,
        description: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.mode = mode
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("ModeCard")
        self.setProperty("selected", False)
        self.setMinimumHeight(185)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(48, 48)
        top_row.addWidget(self.icon_lbl)
        top_row.addSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setObjectName("SectionTitle")
        t_lbl.setStyleSheet("font-size: 14px; font-weight: 700;")
        b_lbl = QLabel(badge)
        b_lbl.setObjectName("MutedLabel")
        b_lbl.setStyleSheet("font-size: 11px;")
        title_col.addWidget(t_lbl)
        title_col.addWidget(b_lbl)
        top_row.addLayout(title_col, 1)
        layout.addLayout(top_row)

        desc_lbl = QLabel(description)
        desc_lbl.setWordWrap(True)
        layout.addWidget(desc_lbl, 1)

        self._refresh_visuals()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        app = QApplication.instance()
        pal = app.palette() if isinstance(app, QApplication) else self.palette()
        self.icon_lbl.setPixmap(_make_mode_pixmap(self.mode, pal, 48))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (event.Type.PaletteChange, event.Type.ApplicationPaletteChange):
            self._refresh_visuals()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.mode)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.mode)
        super().mouseDoubleClickEvent(event)


class ImportSettingsDialog(QDialog):
    """Confirm which non-content settings to import from another PhotoBook.json into the current project."""

    def __init__(self, bundle: ProjectSettingsBundle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import Book Settings from Project")
        self.setMinimumWidth(480)
        self.bundle = bundle

        lay = QVBoxLayout(self)
        lay.setSpacing(12)

        hdr = QLabel(f"Import Settings from “{bundle.source_name}”")
        hdr.setObjectName("HeroTitle")
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        src_lbl = QLabel(str(bundle.source_path))
        src_lbl.setObjectName("MutedLabel")
        src_lbl.setWordWrap(True)
        lay.addWidget(src_lbl)

        note = QLabel(
            "Only book settings are imported. Your current project's photos, interior pages, "
            "captions, stories, and cover contents will not be touched."
        )
        note.setWordWrap(True)
        lay.addWidget(note)

        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        self.format_chk = QCheckBox(
            f"Book Format && Typography ({bundle.book_format.dimensions_label()}, margins, fonts, colors, page numbers)"
        )
        self.format_chk.setChecked(True)
        cl.addWidget(self.format_chk)

        self.cover_chk = QCheckBox(
            f"Cover && Spine Specifications ({bundle.cover_binding_type.title()}, {bundle.cover_spine_width_mm:g} mm spine, cover background colors)"
        )
        self.cover_chk.setChecked(True)
        cl.addWidget(self.cover_chk)

        fam_count = len(bundle.people)
        self.people_chk = QCheckBox(
            f"Family Members ({fam_count} member(s) — merges without duplicates)"
            if fam_count
            else "Family Members (none in source project)"
        )
        self.people_chk.setChecked(fam_count > 0)
        self.people_chk.setEnabled(fam_count > 0)
        cl.addWidget(self.people_chk)

        tag_count = len(bundle.custom_tags)
        self.tags_chk = QCheckBox(
            f"Custom Tags ({tag_count} tag(s) — merges without duplicates)"
            if tag_count
            else "Custom Tags (none in source project)"
        )
        self.tags_chk.setChecked(tag_count > 0)
        self.tags_chk.setEnabled(tag_count > 0)
        cl.addWidget(self.tags_chk)

        lay.addWidget(card)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("Import Settings")
        ok_btn.setObjectName("PrimaryButton")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


class NewProjectDialog(QDialog):
    """Two-step New Photobook wizard: Step 1 chooses Portable vs Solo; Step 2 configures project."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New Photobook Project")
        self.setMinimumWidth(680)
        self._format: BookFormat = builtin_formats()[0].clone()
        self._imported_bundle: ProjectSettingsBundle | None = None
        self._storage_mode: str = STORAGE_MODE_RELATIVE
        self._syncing = False
        self.created_project: AlbumProject | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 16)
        outer.setSpacing(12)

        self.step_stack = QStackedWidget()
        outer.addWidget(self.step_stack, 1)

        self._build_step1_mode_picker()
        self._build_step2_details()

        self.set_storage_mode(STORAGE_MODE_RELATIVE)

    def _build_step1_mode_picker(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        header = QLabel("Choose Photobook Type")
        header.setObjectName("HeroTitle")
        lay.addWidget(header)

        intro = QLabel("How would you like Photobook to store and reference your photos?")
        intro.setObjectName("MutedLabel")
        lay.addWidget(intro)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(14)

        self.collab_card = _ModeCard(
            STORAGE_MODE_RELATIVE,
            "Portable — Project Folder",
            "Relative paths • Move or share across computers",
            "Pictures live in one project folder that is automatically watched for new photos, and any "
            "dropped or added photos are safely copied next to PhotoBook.json using relative paths. "
            "Because it is self-contained, you can also put the folder on a shared drive (e.g. Synology Drive, "
            "Nextcloud, or a NAS) to take turns editing collaboratively on different computers.",
        )
        self.collab_card.clicked.connect(self.set_storage_mode)
        self.collab_card.double_clicked.connect(self._choose_and_advance)

        self.solo_card = _ModeCard(
            STORAGE_MODE_ABSOLUTE,
            "Solo — This PC Only",
            "Absolute paths • Link photos from anywhere",
            "The photobook file can be saved anywhere on this PC, and you link (not copy) pictures from "
            "where your computer currently sees them by dragging and dropping into the gallery or pages. "
            "Includes a smart Path Fixer if folders move later.",
        )
        self.solo_card.clicked.connect(self.set_storage_mode)
        self.solo_card.double_clicked.connect(self._choose_and_advance)

        cards_row.addWidget(self.collab_card, 1)
        cards_row.addWidget(self.solo_card, 1)
        lay.addLayout(cards_row)

        # Reassurance banner underneath both options
        safety_frame = QFrame()
        safety_frame.setObjectName("Card")
        sf_lay = QHBoxLayout(safety_frame)
        sf_lay.setContentsMargins(12, 10, 12, 10)
        sf_lay.setSpacing(8)
        shield_lbl = QLabel("✓")
        shield_lbl.setStyleSheet("color: #2E9E5B; font-size: 15px; font-weight: 700;")
        sf_lay.addWidget(shield_lbl)
        safety_lbl = QLabel(
            "Photobook will never modify, move, or delete your original images on disk. "
            "All edits, tags, captions, and layouts are stored strictly inside the photobook JSON file."
        )
        safety_lbl.setWordWrap(True)
        sf_lay.addWidget(safety_lbl, 1)
        lay.addWidget(safety_frame)

        lay.addStretch()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setAutoDefault(False)
        cancel_btn.setDefault(False)
        cancel_btn.clicked.connect(self.reject)
        self.next_step_btn = QPushButton(theme_icon("go-next"), "Continue →")
        self.next_step_btn.setObjectName("PrimaryButton")
        self.next_step_btn.setAutoDefault(False)
        self.next_step_btn.setDefault(False)
        self.next_step_btn.clicked.connect(lambda: self.step_stack.setCurrentIndex(1))
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.next_step_btn)
        lay.addLayout(btn_row)

        self.step_stack.addWidget(page)

    def _build_step2_details(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        header = QLabel("Create New Photobook")
        header.setObjectName("HeroTitle")
        top_row.addWidget(header)
        top_row.addStretch()
        self.mode_badge_lbl = QLabel()
        self.mode_badge_lbl.setObjectName("MutedLabel")
        top_row.addWidget(self.mode_badge_lbl)
        back_btn = QPushButton(theme_icon("go-previous"), "Change Type")
        back_btn.setAutoDefault(False)
        back_btn.setDefault(False)
        back_btn.clicked.connect(lambda: self.step_stack.setCurrentIndex(0))
        top_row.addWidget(back_btn)
        layout.addLayout(top_row)

        self.step2_subtitle = QLabel()
        self.step2_subtitle.setObjectName("MutedLabel")
        self.step2_subtitle.setWordWrap(True)
        layout.addWidget(self.step2_subtitle)

        self.form_layout = QFormLayout()
        self.form_layout.setSpacing(10)
        form = self.form_layout

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. 2026 Family Yearbook")
        form.addRow("Project Name:", self.name_edit)

        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.browse_btn = QPushButton(theme_icon("folder-open"), "Browse…")
        self.browse_btn.setAutoDefault(False)
        self.browse_btn.setDefault(False)
        self.browse_btn.clicked.connect(self._browse_location)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(self.browse_btn)
        self.location_row_lbl = QLabel("Photos Folder:")
        form.addRow(self.location_row_lbl, folder_row)

        # Page Size selector showing BOTH metric and imperial dimensions
        self.size_combo = QComboBox()
        for preset in COMMON_PAGE_SIZES:
            self.size_combo.addItem(preset.display_label, preset.id)
        self.size_combo.addItem("Custom Dimensions…", "custom")
        self.size_combo.setCurrentIndex(3)
        self.size_combo.currentIndexChanged.connect(self._on_size_changed)
        form.addRow("Output Page Size:", self.size_combo)

        # Custom size row (visible when Custom selected)
        self.custom_widget = QWidget()
        cw_row = QHBoxLayout(self.custom_widget)
        cw_row.setContentsMargins(0, 0, 0, 0)
        self.w_mm = QDoubleSpinBox()
        self.w_mm.setRange(80, 600)
        self.w_mm.setValue(297.0)
        self.w_mm.setSuffix(" mm")
        self.h_mm = QDoubleSpinBox()
        self.h_mm.setRange(80, 600)
        self.h_mm.setValue(210.0)
        self.h_mm.setSuffix(" mm")
        self.w_in = QDoubleSpinBox()
        self.w_in.setRange(3, 24)
        self.w_in.setDecimals(2)
        self.w_in.setValue(mm_to_inches(297.0))
        self.w_in.setSuffix(" in")
        self.h_in = QDoubleSpinBox()
        self.h_in.setRange(3, 24)
        self.h_in.setDecimals(2)
        self.h_in.setValue(mm_to_inches(210.0))
        self.h_in.setSuffix(" in")
        self.w_mm.valueChanged.connect(self._sync_from_mm)
        self.h_mm.valueChanged.connect(self._sync_from_mm)
        self.w_in.valueChanged.connect(self._sync_from_in)
        self.h_in.valueChanged.connect(self._sync_from_in)
        cw_row.addWidget(QLabel("W:"))
        cw_row.addWidget(self.w_mm)
        cw_row.addWidget(QLabel("H:"))
        cw_row.addWidget(self.h_mm)
        cw_row.addSpacing(8)
        cw_row.addWidget(self.w_in)
        cw_row.addWidget(QLabel("×"))
        cw_row.addWidget(self.h_in)
        self.custom_widget.setVisible(False)
        form.addRow("Custom Size:", self.custom_widget)
        form.setRowVisible(self.custom_widget, False)

        # Book Format preset + Customize button
        fmt_row = QHBoxLayout()
        self.format_combo = QComboBox()
        self._all_formats: list[BookFormat] = []
        for fmt in builtin_formats():
            self._all_formats.append(fmt)
            self.format_combo.addItem(fmt.name)
        for path, fmt in list_saved_formats():
            self._all_formats.append(fmt)
            self.format_combo.addItem(f"{fmt.name} ({path.name})")
        self.format_combo.currentIndexChanged.connect(self._on_format_combo_changed)
        fmt_row.addWidget(self.format_combo, 1)

        customize_btn = QPushButton(theme_icon("configure"), "Customize Format…")
        customize_btn.setAutoDefault(False)
        customize_btn.setDefault(False)
        customize_btn.clicked.connect(self._customize_format)
        fmt_row.addWidget(customize_btn)
        form.addRow("Book Style Preset:", fmt_row)

        # Optional: import all book settings (excluding contents) from an existing PhotoBook.json
        imp_row = QHBoxLayout()
        self.import_settings_btn = QPushButton(
            theme_icon("document-import", "document-open"), "Import from PhotoBook.json…"
        )
        self.import_settings_btn.setAutoDefault(False)
        self.import_settings_btn.setDefault(False)
        self.import_settings_btn.setToolTip(
            "Copy book format, typography, cover/spine specs, family birthdates, and tags from another project (no photos or pages)"
        )
        self.import_settings_btn.clicked.connect(self._browse_import_settings)
        imp_row.addWidget(self.import_settings_btn)

        self.clear_import_btn = QPushButton("Clear")
        self.clear_import_btn.setAutoDefault(False)
        self.clear_import_btn.setDefault(False)
        self.clear_import_btn.setVisible(False)
        self.clear_import_btn.clicked.connect(self._clear_imported_settings)
        imp_row.addWidget(self.clear_import_btn)
        imp_row.addStretch()
        form.addRow("Copy Settings:", imp_row)

        layout.addLayout(form)

        self.imported_settings_lbl = QLabel(
            "Optional: copy format, cover/spine specs, family & tags from an existing project (no photos or pages)."
        )
        self.imported_settings_lbl.setObjectName("MutedLabel")
        self.imported_settings_lbl.setWordWrap(True)
        layout.addWidget(self.imported_settings_lbl)

        # Family section during book creation
        fam_group = QGroupBox("Family (Optional — for automatic ages in photo captions)")
        fam_lay = QVBoxLayout(fam_group)
        fam_lay.setContentsMargins(10, 8, 10, 8)
        self.family_editor = FamilyMembersEditor()
        fam_lay.addWidget(self.family_editor)
        layout.addWidget(fam_group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("Create Project")
        ok_btn.setObjectName("PrimaryButton")
        for btn in buttons.buttons():
            btn.setAutoDefault(False)
            btn.setDefault(False)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.step_stack.addWidget(page)

    def storage_mode(self) -> str:
        return self._storage_mode

    def set_storage_mode(self, mode: str) -> None:
        self._storage_mode = STORAGE_MODE_ABSOLUTE if mode == STORAGE_MODE_ABSOLUTE else STORAGE_MODE_RELATIVE
        is_solo = self._storage_mode == STORAGE_MODE_ABSOLUTE
        self.collab_card.set_selected(not is_solo)
        self.solo_card.set_selected(is_solo)

        if is_solo:
            self.mode_badge_lbl.setText("Solo — This PC Only (Absolute Paths)")
            self.step2_subtitle.setText(
                "Choose where to save your photobook file. Afterward, drag and drop photos or folders "
                "from your file manager into the gallery or pages — original photos are never touched or copied."
            )
            self.location_row_lbl.setText("Save Project File:")
            self.folder_edit.setPlaceholderText("Choose where to save <ProjectName>.PhotoBook.json…")
        else:
            self.mode_badge_lbl.setText("Portable — Project Folder (Relative Paths)")
            self.step2_subtitle.setText(
                f"A {DEFAULT_PROJECT_FILENAME} file will be created inside your photos folder using relative paths "
                "so the folder can be opened on any computer or shared drive. Original photos are never touched."
            )
            self.location_row_lbl.setText("Photos Folder:")
            self.folder_edit.setPlaceholderText("Choose folder containing your photos…")

    def _choose_and_advance(self, mode: str) -> None:
        self.set_storage_mode(mode)
        self.step_stack.setCurrentIndex(1)

    def _browse_location(self) -> None:
        if self._storage_mode == STORAGE_MODE_ABSOLUTE:
            base_name = self.name_edit.text().strip() or "MyPhotobook"
            safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in base_name).strip().replace(" ", "_")
            default_dir = Path.home() / "Documents" if (Path.home() / "Documents").is_dir() else Path.home()
            default_file = default_dir / f"{safe_name}.{DEFAULT_PROJECT_FILENAME}"
            chosen, _ = QFileDialog.getSaveFileName(
                self,
                "Save Photobook Project File",
                str(default_file),
                "Photobook Project (*.json)",
            )
            if chosen:
                if not chosen.lower().endswith(".json"):
                    chosen += ".json"
                self.folder_edit.setText(chosen)
                if not self.name_edit.text().strip():
                    stem = Path(chosen).name
                    if stem.lower().endswith(".photobook.json"):
                        stem = stem[: -len(".photobook.json")]
                    else:
                        stem = Path(chosen).stem
                    self.name_edit.setText(stem.replace("_", " "))
        else:
            folder = QFileDialog.getExistingDirectory(self, "Select Photos Folder", str(Path.home()))
            if folder:
                self.folder_edit.setText(folder)
                if not self.name_edit.text().strip():
                    self.name_edit.setText(Path(folder).name)

    def _on_size_changed(self) -> None:
        preset_id = self.size_combo.currentData()
        is_custom = preset_id == "custom"
        self.custom_widget.setVisible(is_custom)
        self.form_layout.setRowVisible(self.custom_widget, is_custom)
        if not is_custom:
            for preset in COMMON_PAGE_SIZES:
                if preset.id == preset_id:
                    self._syncing = True
                    self.w_mm.setValue(preset.width_mm)
                    self.h_mm.setValue(preset.height_mm)
                    self.w_in.setValue(preset.width_in)
                    self.h_in.setValue(preset.height_in)
                    self._syncing = False
                    self._format.page_width_mm = preset.width_mm
                    self._format.page_height_mm = preset.height_mm
                    break

    def _sync_from_mm(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        self.w_in.setValue(mm_to_inches(self.w_mm.value()))
        self.h_in.setValue(mm_to_inches(self.h_mm.value()))
        self._format.page_width_mm = self.w_mm.value()
        self._format.page_height_mm = self.h_mm.value()
        self._syncing = False

    def _sync_from_in(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        self.w_mm.setValue(inches_to_mm(self.w_in.value()))
        self.h_mm.setValue(inches_to_mm(self.h_in.value()))
        self._format.page_width_mm = self.w_mm.value()
        self._format.page_height_mm = self.h_mm.value()
        self._syncing = False

    def _on_format_combo_changed(self, idx: int) -> None:
        if 0 <= idx < len(self._all_formats):
            w, h = self._format.page_width_mm, self._format.page_height_mm
            self._format = self._all_formats[idx].clone()
            self._format.page_width_mm = w
            self._format.page_height_mm = h

    def _customize_format(self) -> None:
        dlg = BookFormatDialog(self._format, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._format = dlg.result_format()
            self._syncing = True
            self.w_mm.setValue(self._format.page_width_mm)
            self.h_mm.setValue(self._format.page_height_mm)
            self.w_in.setValue(mm_to_inches(self._format.page_width_mm))
            self.h_in.setValue(mm_to_inches(self._format.page_height_mm))
            self._syncing = False

    def _browse_import_settings(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Import Book Settings from Project",
            str(Path.home()),
            "Photobook Project (*.json)",
        )
        if chosen:
            self.import_settings_from_path(Path(chosen))

    def import_settings_from_path(self, path: Path) -> bool:
        """Load non-content book settings from an existing PhotoBook.json into the New Project form."""
        try:
            bundle = extract_project_settings(path)
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not read settings from:\n{path}\n\n{exc}")
            return False

        self._imported_bundle = bundle
        self._format = bundle.book_format.clone()

        # Sync page size combo & spinboxes
        matched_idx = -1
        for i, preset in enumerate(COMMON_PAGE_SIZES):
            if (
                abs(preset.width_mm - self._format.page_width_mm) < 0.6
                and abs(preset.height_mm - self._format.page_height_mm) < 0.6
            ):
                matched_idx = i
                break
        self._syncing = True
        if matched_idx >= 0:
            self.size_combo.setCurrentIndex(matched_idx)
        else:
            self.size_combo.setCurrentIndex(self.size_combo.count() - 1)  # Custom
        self.w_mm.setValue(self._format.page_width_mm)
        self.h_mm.setValue(self._format.page_height_mm)
        self.w_in.setValue(mm_to_inches(self._format.page_width_mm))
        self.h_in.setValue(mm_to_inches(self._format.page_height_mm))
        self._syncing = False
        is_custom = matched_idx < 0
        self.custom_widget.setVisible(is_custom)
        self.form_layout.setRowVisible(self.custom_widget, is_custom)

        if bundle.people:
            self.family_editor.set_members(bundle.people)

        parts = [
            f"format ({self._format.dimensions_label()})",
            f"{bundle.cover_binding_type} / {bundle.cover_spine_width_mm:g} mm spine",
        ]
        if bundle.people:
            parts.append(f"{len(bundle.people)} family")
        if bundle.custom_tags:
            parts.append(f"{len(bundle.custom_tags)} tags")
        self.imported_settings_lbl.setText(f"✓ Imported from “{bundle.source_name}”: " + ", ".join(parts) + ".")
        self.imported_settings_lbl.setStyleSheet("color: #2E9E5B; font-weight: 600;")
        self.clear_import_btn.setVisible(True)
        self.adjustSize()
        return True

    def _clear_imported_settings(self) -> None:
        self._imported_bundle = None
        self.imported_settings_lbl.setStyleSheet("")
        self.imported_settings_lbl.setText(
            "Optional: copy format, cover/spine specs, family & tags from an existing project (no photos or pages)."
        )
        self.clear_import_btn.setVisible(False)

    def _apply_imported_bundle_to_new_project(self, project: AlbumProject) -> None:
        if self._imported_bundle is None:
            return
        project.apply_imported_settings(
            self._imported_bundle,
            include_format=False,  # self._format already applied (including any user tweaks)
            include_cover_settings=True,
            include_people=False,  # family_editor already populated & passed into create_new
            include_tags=True,
            apply_cover_templates=True,
        )
        project.save()

    def _validate_and_accept(self) -> None:
        loc_str = self.folder_edit.text().strip()
        if not loc_str:
            msg = (
                "Please choose where to save your photobook JSON file."
                if self._storage_mode == STORAGE_MODE_ABSOLUTE
                else "Please select a folder for your photobook project."
            )
            QMessageBox.warning(self, "Location Required", msg)
            return

        self._format.page_width_mm = round(self.w_mm.value(), 2)
        self._format.page_height_mm = round(self.h_mm.value(), 2)

        if self._storage_mode == STORAGE_MODE_ABSOLUTE:
            target = Path(loc_str)
            if target.is_dir():
                base_name = self.name_edit.text().strip() or "MyPhotobook"
                safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in base_name).strip().replace(" ", "_")
                target = target / f"{safe_name}.{DEFAULT_PROJECT_FILENAME}"
            elif target.suffix.lower() != ".json":
                target = target.with_suffix(".json")
            if target.is_file():
                reply = QMessageBox.question(
                    self,
                    "Existing Project Found",
                    f"The project file already exists:\n{target}\n\nOpen the existing project instead?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                )
                if reply == QMessageBox.StandardButton.Cancel:
                    return
                if reply == QMessageBox.StandardButton.Yes:
                    self.created_project = AlbumProject.load(target)
                    self.accept()
                    return
            name = self.name_edit.text().strip() or target.stem or "Untitled Photobook"
            try:
                self.created_project = AlbumProject.create_new_solo(
                    target,
                    name=name,
                    book_format=self._format,
                    people=self.family_editor.members(),
                )
                self._apply_imported_bundle_to_new_project(self.created_project)
                self.accept()
            except Exception as exc:
                QMessageBox.critical(self, "Creation Failed", f"Could not create project:\n{exc}")
            return

        # Collaborative mode (relative paths inside project folder)
        folder = Path(loc_str)
        existing_project = folder / DEFAULT_PROJECT_FILENAME
        if not existing_project.is_file() and (folder / "album.json").is_file():
            existing_project = folder / "album.json"
        if existing_project.is_file():
            reply = QMessageBox.question(
                self,
                "Existing Project Found",
                f"A {existing_project.name} project already exists in:\n{folder}\n\nOpen the existing project instead?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return
            if reply == QMessageBox.StandardButton.Yes:
                self.created_project = AlbumProject.load(existing_project)
                self.accept()
                return

        name = self.name_edit.text().strip() or folder.name or "Untitled Photobook"
        try:
            self.created_project = AlbumProject.create_new(
                folder,
                name,
                self._format,
                filename=DEFAULT_PROJECT_FILENAME,
                storage_mode=STORAGE_MODE_RELATIVE,
                people=self.family_editor.members(),
                scan_now=False,
            )
            self._apply_imported_bundle_to_new_project(self.created_project)
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Creation Failed", f"Could not create project:\n{exc}")


class _RecentItemWidget(QWidget):
    def __init__(self, entry: RecentProjectEntry, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)

        top = QHBoxLayout()
        title = QLabel(entry.name)
        title.setObjectName("SectionTitle")
        top.addWidget(title)

        mode_lbl = QLabel(f"[{entry.storage_mode_label}]")
        mode_lbl.setObjectName("MutedLabel")
        mode_lbl.setStyleSheet("font-size: 11px;")
        top.addWidget(mode_lbl)
        top.addStretch()

        if not entry.exists:
            missing = QLabel("Missing")
            missing.setStyleSheet("color: #D9534F; font-weight: 600;")
            top.addWidget(missing)
        elif entry.last_opened:
            dt = QLabel(format_display_date(entry.last_opened))
            dt.setObjectName("MutedLabel")
            top.addWidget(dt)
        layout.addLayout(top)

        meta_parts = []
        if entry.page_size_label:
            meta_parts.append(entry.page_size_label)
        meta_parts.append(f"{entry.photo_count} photos")
        meta_parts.append(f"{entry.page_count} pages")
        meta = QLabel("  •  ".join(meta_parts))
        meta.setObjectName("MutedLabel")
        layout.addWidget(meta)

        path_lbl = QLabel(entry.path)
        path_lbl.setObjectName("MutedLabel")
        path_lbl.setStyleSheet("font-size: 11px;")
        layout.addWidget(path_lbl)


class ProjectLauncherDialog(QDialog):
    """Startup window displaying recent projects to resume, plus New / Open project actions."""

    def __init__(self, recent_store: RecentProjectsStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Photobook — Projects")
        self.setMinimumSize(680, 480)
        self.recent_store = recent_store
        self.selected_project: AlbumProject | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)

        # Header
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Photobook")
        title.setObjectName("HeroTitle")
        subtitle = QLabel("Continue a recent photobook or start a new one.")
        subtitle.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header_row.addLayout(title_col, 1)

        self.new_btn = QPushButton(theme_icon("document-new"), "New Project…")
        self.new_btn.setObjectName("PrimaryButton")
        self.new_btn.setAutoDefault(False)
        self.new_btn.setDefault(False)
        self.new_btn.clicked.connect(self._new_project)
        header_row.addWidget(self.new_btn)

        open_btn = QPushButton(theme_icon("document-open"), f"Open {DEFAULT_PROJECT_FILENAME}…")
        open_btn.setAutoDefault(False)
        open_btn.setDefault(False)
        open_btn.clicked.connect(self._open_project_file)
        header_row.addWidget(open_btn)
        root.addLayout(header_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        root.addWidget(sep)

        recent_label = QLabel("Recent Projects")
        recent_label.setObjectName("SectionTitle")
        root.addWidget(recent_label)

        self.recent_list = QListWidget()
        self.recent_list.setObjectName("RecentProjectsList")
        self.recent_list.setAlternatingRowColors(True)
        self.recent_list.setSpacing(2)
        self.recent_list.itemDoubleClicked.connect(self._open_selected_recent)
        root.addWidget(self.recent_list, 1)

        # Bottom action bar
        bottom = QHBoxLayout()
        self.remove_btn = QPushButton(theme_icon("list-remove"), "Remove from Recent")
        self.remove_btn.setAutoDefault(False)
        self.remove_btn.setDefault(False)
        self.remove_btn.clicked.connect(self._remove_selected_recent)
        bottom.addWidget(self.remove_btn)
        bottom.addStretch()

        close_btn = QPushButton("Quit")
        close_btn.setAutoDefault(False)
        close_btn.setDefault(False)
        close_btn.clicked.connect(self.reject)
        bottom.addWidget(close_btn)

        self.continue_btn = QPushButton(theme_icon("go-next"), "Open Selected")
        self.continue_btn.setObjectName("PrimaryButton")
        self.continue_btn.setAutoDefault(True)
        self.continue_btn.clicked.connect(self._open_selected_recent)
        bottom.addWidget(self.continue_btn)
        root.addLayout(bottom)

        self.recent_list.currentRowChanged.connect(self._update_buttons)
        self._populate_recent()

    def _populate_recent(self) -> None:
        self.recent_list.clear()
        entries = self.recent_store.list_entries()
        if not entries:
            placeholder = QListWidgetItem("No recent projects yet. Click 'New Project…' to get started.")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recent_list.addItem(placeholder)
        else:
            for entry in entries:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, entry.path)
                widget = _RecentItemWidget(entry)
                item.setSizeHint(QSize(widget.sizeHint().width(), max(68, widget.sizeHint().height())))
                self.recent_list.addItem(item)
                self.recent_list.setItemWidget(item, widget)
            self.recent_list.setCurrentRow(0)
        self._update_buttons()
        if entries:
            self.recent_list.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.new_btn.setFocus(Qt.FocusReason.OtherFocusReason)

    def _update_buttons(self) -> None:
        item = self.recent_list.currentItem()
        has_valid = item is not None and bool(item.data(Qt.ItemDataRole.UserRole))
        self.continue_btn.setEnabled(has_valid)
        self.remove_btn.setEnabled(has_valid)
        self.continue_btn.setDefault(has_valid)
        self.new_btn.setDefault(not has_valid)

    def _open_selected_recent(self) -> None:
        item = self.recent_list.currentItem()
        if item is None:
            return
        path_str = item.data(Qt.ItemDataRole.UserRole)
        if not path_str:
            return
        self._load_and_accept(Path(path_str))

    def _remove_selected_recent(self) -> None:
        item = self.recent_list.currentItem()
        if item is None:
            return
        path_str = item.data(Qt.ItemDataRole.UserRole)
        if path_str:
            self.recent_store.remove(path_str)
            self._populate_recent()

    def _open_project_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Photobook Project",
            str(Path.home()),
            "Photobook Project (*.json)",
        )
        if path:
            self._load_and_accept(Path(path))

    def _new_project(self) -> None:
        dlg = NewProjectDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.created_project is not None:
            self.selected_project = dlg.created_project
            self.recent_store.record_project(self.selected_project)
            self.accept()

    def _load_and_accept(self, path: Path) -> None:
        if not path.is_file():
            QMessageBox.warning(
                self,
                "Project Not Found",
                f"The project file could not be found:\n{path}\n\nIt may have been moved or renamed.",
            )
            return
        try:
            project = AlbumProject.load(path)
            self.selected_project = project
            self.recent_store.record_project(project)
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Could Not Open Project", f"Failed to load {path}:\n{exc}")
