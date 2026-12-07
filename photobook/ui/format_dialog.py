"""Book Format settings editor with metric/imperial sizes and JSON preset save/load."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.book_format import (
    BookFormat,
    builtin_formats,
    list_saved_formats,
    load_format_file,
    save_format_file,
    user_formats_dir,
)
from ..models.page_sizes import (
    COMMON_PAGE_SIZES,
    find_matching_size_preset,
    format_dimensions,
    inches_to_mm,
    mm_to_inches,
)
from .theme import theme_icon


class _ColorButton(QPushButton):
    def __init__(self, hex_color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(hex_color)
        self.setFixedWidth(110)
        self.clicked.connect(self._pick)
        self._refresh()

    @property
    def hex_color(self) -> str:
        return self._color.name().upper()

    def set_hex_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._color = c
            self._refresh()

    def _refresh(self) -> None:
        fg = "#000000" if self._color.lightness() > 140 else "#FFFFFF"
        self.setText(self.hex_color)
        self.setStyleSheet(
            f"background-color: {self._color.name()}; color: {fg}; border: 1px solid #888; border-radius: 4px; padding: 3px 8px;"
        )

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(self._color, self, "Choose Color")
        if chosen.isValid():
            self._color = chosen
            self._refresh()


class BookFormatDialog(QDialog):
    """Edit book format settings (page size, margins, fonts, spacing) and load/save JSON presets."""

    def __init__(self, current_format: BookFormat, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Book Format Settings")
        self.setMinimumSize(580, 520)
        self._format = current_format.clone()
        self._syncing_dims = False

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        # Top Preset Bar
        preset_box = QGroupBox("Format Presets (JSON)")
        preset_row = QHBoxLayout(preset_box)
        self.preset_combo = QComboBox()
        self.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        preset_row.addWidget(self.preset_combo, 1)

        apply_preset_btn = QPushButton("Apply")
        apply_preset_btn.clicked.connect(self._apply_selected_preset)
        preset_row.addWidget(apply_preset_btn)

        load_json_btn = QPushButton(theme_icon("document-open"), "Load JSON…")
        load_json_btn.clicked.connect(self._load_from_json)
        preset_row.addWidget(load_json_btn)

        save_json_btn = QPushButton(theme_icon("document-save-as"), "Save Preset…")
        save_json_btn.clicked.connect(self._save_to_json)
        preset_row.addWidget(save_json_btn)
        layout.addWidget(preset_box)

        # Tabs: Page & Margins | Typography & Colors
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        # Tab 1: Page & Spacing
        page_tab = QWidget()
        page_form = QFormLayout(page_tab)
        page_form.setSpacing(10)

        self.name_edit = QLineEdit()
        page_form.addRow("Format Name:", self.name_edit)

        self.size_combo = QComboBox()
        for preset in COMMON_PAGE_SIZES:
            self.size_combo.addItem(preset.display_label, preset.id)
        self.size_combo.addItem("Custom Size", "custom")
        self.size_combo.currentIndexChanged.connect(self._on_size_preset_changed)
        page_form.addRow("Common Print Size:", self.size_combo)

        # Width & Height in mm and inches synchronized
        dim_widget = QWidget()
        dim_row = QHBoxLayout(dim_widget)
        dim_row.setContentsMargins(0, 0, 0, 0)

        self.w_mm = QDoubleSpinBox()
        self.w_mm.setRange(80.0, 600.0)
        self.w_mm.setDecimals(1)
        self.w_mm.setSuffix(" mm")
        self.h_mm = QDoubleSpinBox()
        self.h_mm.setRange(80.0, 600.0)
        self.h_mm.setDecimals(1)
        self.h_mm.setSuffix(" mm")

        self.w_in = QDoubleSpinBox()
        self.w_in.setRange(3.0, 24.0)
        self.w_in.setDecimals(2)
        self.w_in.setSuffix(" in")
        self.h_in = QDoubleSpinBox()
        self.h_in.setRange(3.0, 24.0)
        self.h_in.setDecimals(2)
        self.h_in.setSuffix(" in")

        self.w_mm.valueChanged.connect(self._on_mm_changed)
        self.h_mm.valueChanged.connect(self._on_mm_changed)
        self.w_in.valueChanged.connect(self._on_in_changed)
        self.h_in.valueChanged.connect(self._on_in_changed)

        dim_row.addWidget(QLabel("W:"))
        dim_row.addWidget(self.w_mm)
        dim_row.addWidget(QLabel("H:"))
        dim_row.addWidget(self.h_mm)
        dim_row.addSpacing(12)
        dim_row.addWidget(QLabel("W:"))
        dim_row.addWidget(self.w_in)
        dim_row.addWidget(QLabel("H:"))
        dim_row.addWidget(self.h_in)
        page_form.addRow("Dimensions:", dim_widget)

        self.dim_summary = QLabel()
        self.dim_summary.setObjectName("MutedLabel")
        page_form.addRow("", self.dim_summary)

        margins_widget = QWidget()
        m_row = QHBoxLayout(margins_widget)
        m_row.setContentsMargins(0, 0, 0, 0)
        self.m_top = self._mm_spin(0.0, 60.0)
        self.m_bottom = self._mm_spin(0.0, 60.0)
        self.m_inner = self._mm_spin(0.0, 60.0)
        self.m_outer = self._mm_spin(0.0, 60.0)
        for lbl, spin in [("Top:", self.m_top), ("Bottom:", self.m_bottom), ("Inner:", self.m_inner), ("Outer:", self.m_outer)]:
            m_row.addWidget(QLabel(lbl))
            m_row.addWidget(spin)
        page_form.addRow("Page Margins:", margins_widget)

        self.spacing_spin = self._mm_spin(0.0, 30.0)
        page_form.addRow("Photo Spacing (Gutter):", self.spacing_spin)

        self.title_space_spin = self._mm_spin(4.0, 40.0)
        page_form.addRow("Page Title Height:", self.title_space_spin)

        self.caption_space_spin = self._mm_spin(4.0, 30.0)
        page_form.addRow("Caption Height:", self.caption_space_spin)

        self.bleed_spin = self._mm_spin(0.0, 10.0)
        page_form.addRow("Default Print Bleed:", self.bleed_spin)

        tabs.addTab(page_tab, "Page Size & Spacing")

        # Tab 2: Typography & Colors
        typo_tab = QWidget()
        typo_form = QFormLayout(typo_tab)
        typo_form.setSpacing(10)

        self.title_font_combo = QFontComboBox()
        typo_form.addRow("Title Font:", self.title_font_combo)

        title_opts = QWidget()
        to_row = QHBoxLayout(title_opts)
        to_row.setContentsMargins(0, 0, 0, 0)
        self.title_size_spin = QDoubleSpinBox()
        self.title_size_spin.setRange(8.0, 48.0)
        self.title_size_spin.setSuffix(" pt")
        self.title_bold_chk = QCheckBox("Bold")
        self.title_align_combo = QComboBox()
        self.title_align_combo.addItems(["left", "center", "right"])
        to_row.addWidget(self.title_size_spin)
        to_row.addWidget(self.title_bold_chk)
        to_row.addWidget(QLabel("Align:"))
        to_row.addWidget(self.title_align_combo)
        to_row.addStretch()
        typo_form.addRow("Title Style:", title_opts)

        self.caption_font_combo = QFontComboBox()
        typo_form.addRow("Caption Font:", self.caption_font_combo)

        cap_opts = QWidget()
        co_row = QHBoxLayout(cap_opts)
        co_row.setContentsMargins(0, 0, 0, 0)
        self.caption_size_spin = QDoubleSpinBox()
        self.caption_size_spin.setRange(6.0, 24.0)
        self.caption_size_spin.setSuffix(" pt")
        self.caption_italic_chk = QCheckBox("Italic")
        co_row.addWidget(self.caption_size_spin)
        co_row.addWidget(self.caption_italic_chk)
        co_row.addStretch()
        typo_form.addRow("Caption Style:", cap_opts)

        self.body_font_combo = QFontComboBox()
        typo_form.addRow("Story Text Font:", self.body_font_combo)

        body_opts = QWidget()
        bo_row = QHBoxLayout(body_opts)
        bo_row.setContentsMargins(0, 0, 0, 0)
        self.body_size_spin = QDoubleSpinBox()
        self.body_size_spin.setRange(7.0, 32.0)
        self.body_size_spin.setSuffix(" pt")
        bo_row.addWidget(self.body_size_spin)
        bo_row.addStretch()
        typo_form.addRow("Story Text Size:", body_opts)

        pn_opts = QWidget()
        pn_row = QHBoxLayout(pn_opts)
        pn_row.setContentsMargins(0, 0, 0, 0)
        self.show_pn_chk = QCheckBox("Show page numbers")
        self.pn_size_spin = QDoubleSpinBox()
        self.pn_size_spin.setRange(6.0, 20.0)
        self.pn_size_spin.setSuffix(" pt")
        pn_row.addWidget(self.show_pn_chk)
        pn_row.addWidget(self.pn_size_spin)
        pn_row.addStretch()
        typo_form.addRow("Page Numbers:", pn_opts)

        colors_widget = QWidget()
        c_row = QHBoxLayout(colors_widget)
        c_row.setContentsMargins(0, 0, 0, 0)
        self.bg_btn = _ColorButton("#FFFFFF")
        self.title_color_btn = _ColorButton("#1E1E1E")
        self.caption_color_btn = _ColorButton("#4A4A4A")
        for lbl, btn in [("Paper:", self.bg_btn), ("Title:", self.title_color_btn), ("Caption:", self.caption_color_btn)]:
            c_row.addWidget(QLabel(lbl))
            c_row.addWidget(btn)
        c_row.addStretch()
        typo_form.addRow("Print Colors:", colors_widget)

        tabs.addTab(typo_tab, "Fonts & Print Colors")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._reload_presets()
        self._load_format_into_ui(self._format)

    @staticmethod
    def _mm_spin(low: float, high: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setDecimals(1)
        spin.setSingleStep(0.5)
        spin.setSuffix(" mm")
        return spin

    def _reload_presets(self) -> None:
        self.preset_combo.clear()
        self._preset_formats: list[BookFormat] = []
        for fmt in builtin_formats():
            self._preset_formats.append(fmt)
            self.preset_combo.addItem(f"Built-in: {fmt.name}")
        for path, fmt in list_saved_formats():
            self._preset_formats.append(fmt)
            self.preset_combo.addItem(f"Saved: {fmt.name} ({path.name})")

    def _load_format_into_ui(self, fmt: BookFormat) -> None:
        self._format = fmt.clone()
        self._syncing_dims = True
        self.name_edit.setText(fmt.name)
        self.w_mm.setValue(fmt.page_width_mm)
        self.h_mm.setValue(fmt.page_height_mm)
        self.w_in.setValue(mm_to_inches(fmt.page_width_mm))
        self.h_in.setValue(mm_to_inches(fmt.page_height_mm))
        self._sync_size_combo()
        self.dim_summary.setText(format_dimensions(fmt.page_width_mm, fmt.page_height_mm))
        self._syncing_dims = False

        self.m_top.setValue(fmt.margin_top_mm)
        self.m_bottom.setValue(fmt.margin_bottom_mm)
        self.m_inner.setValue(fmt.margin_inner_mm)
        self.m_outer.setValue(fmt.margin_outer_mm)
        self.spacing_spin.setValue(fmt.photo_spacing_mm)
        self.title_space_spin.setValue(fmt.title_space_mm)
        self.caption_space_spin.setValue(fmt.caption_space_mm)
        self.bleed_spin.setValue(fmt.bleed_mm)

        self.title_font_combo.setCurrentFont(QFont(fmt.title_font_family))
        self.title_size_spin.setValue(fmt.title_font_size_pt)
        self.title_bold_chk.setChecked(fmt.title_bold)
        idx = self.title_align_combo.findText(fmt.title_alignment)
        self.title_align_combo.setCurrentIndex(max(0, idx))

        self.caption_font_combo.setCurrentFont(QFont(fmt.caption_font_family))
        self.caption_size_spin.setValue(fmt.caption_font_size_pt)
        self.caption_italic_chk.setChecked(fmt.caption_italic)

        self.body_font_combo.setCurrentFont(QFont(fmt.body_font_family))
        self.body_size_spin.setValue(fmt.body_font_size_pt)

        self.show_pn_chk.setChecked(fmt.show_page_numbers)
        self.pn_size_spin.setValue(fmt.page_number_font_size_pt)

        self.bg_btn.set_hex_color(fmt.background_color)
        self.title_color_btn.set_hex_color(fmt.title_color)
        self.caption_color_btn.set_hex_color(fmt.caption_color)

    def _sync_size_combo(self) -> None:
        matched = find_matching_size_preset(self.w_mm.value(), self.h_mm.value())
        if matched:
            idx = self.size_combo.findData(matched.id)
            if idx >= 0:
                self.size_combo.setCurrentIndex(idx)
                return
        self.size_combo.setCurrentIndex(self.size_combo.count() - 1)

    def _on_size_preset_changed(self) -> None:
        if self._syncing_dims:
            return
        preset_id = self.size_combo.currentData()
        for preset in COMMON_PAGE_SIZES:
            if preset.id == preset_id:
                self._syncing_dims = True
                self.w_mm.setValue(preset.width_mm)
                self.h_mm.setValue(preset.height_mm)
                self.w_in.setValue(preset.width_in)
                self.h_in.setValue(preset.height_in)
                self.dim_summary.setText(format_dimensions(preset.width_mm, preset.height_mm))
                self._syncing_dims = False
                return

    def _on_mm_changed(self) -> None:
        if self._syncing_dims:
            return
        self._syncing_dims = True
        self.w_in.setValue(mm_to_inches(self.w_mm.value()))
        self.h_in.setValue(mm_to_inches(self.h_mm.value()))
        self._sync_size_combo()
        self.dim_summary.setText(format_dimensions(self.w_mm.value(), self.h_mm.value()))
        self._syncing_dims = False

    def _on_in_changed(self) -> None:
        if self._syncing_dims:
            return
        self._syncing_dims = True
        self.w_mm.setValue(inches_to_mm(self.w_in.value()))
        self.h_mm.setValue(inches_to_mm(self.h_in.value()))
        self._sync_size_combo()
        self.dim_summary.setText(format_dimensions(self.w_mm.value(), self.h_mm.value()))
        self._syncing_dims = False

    def result_format(self) -> BookFormat:
        return BookFormat(
            name=self.name_edit.text().strip() or "Custom Format",
            page_width_mm=round(self.w_mm.value(), 2),
            page_height_mm=round(self.h_mm.value(), 2),
            margin_top_mm=self.m_top.value(),
            margin_bottom_mm=self.m_bottom.value(),
            margin_inner_mm=self.m_inner.value(),
            margin_outer_mm=self.m_outer.value(),
            photo_spacing_mm=self.spacing_spin.value(),
            title_font_family=self.title_font_combo.currentFont().family(),
            title_font_size_pt=self.title_size_spin.value(),
            title_bold=self.title_bold_chk.isChecked(),
            title_alignment=self.title_align_combo.currentText(),
            title_space_mm=self.title_space_spin.value(),
            caption_font_family=self.caption_font_combo.currentFont().family(),
            caption_font_size_pt=self.caption_size_spin.value(),
            caption_italic=self.caption_italic_chk.isChecked(),
            caption_space_mm=self.caption_space_spin.value(),
            body_font_family=self.body_font_combo.currentFont().family(),
            body_font_size_pt=self.body_size_spin.value(),
            show_page_numbers=self.show_pn_chk.isChecked(),
            page_number_font_size_pt=self.pn_size_spin.value(),
            background_color=self.bg_btn.hex_color,
            title_color=self.title_color_btn.hex_color,
            caption_color=self.caption_color_btn.hex_color,
            palette_name=self._format.palette_name,
            palette_colors=list(self._format.palette_colors),
            bleed_mm=self.bleed_spin.value(),
        )

    def _apply_selected_preset(self) -> None:
        idx = self.preset_combo.currentIndex()
        if 0 <= idx < len(self._preset_formats):
            self._load_format_into_ui(self._preset_formats[idx])

    def _load_from_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load Book Format JSON",
            str(user_formats_dir()),
            "Book Format JSON (*.json)",
        )
        if not path:
            return
        try:
            fmt = load_format_file(Path(path))
            self._load_format_into_ui(fmt)
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Load Format", f"Failed to load format JSON:\n{exc}")

    def _save_to_json(self) -> None:
        fmt = self.result_format()
        safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in fmt.name).strip().replace(" ", "_") or "format"
        default_path = user_formats_dir() / f"{safe_name}.json"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Book Format Preset",
            str(default_path),
            "Book Format JSON (*.json)",
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            save_format_file(fmt, Path(path))
            self._reload_presets()
            QMessageBox.information(self, "Format Saved", f"Saved book format preset to:\n{path}")
        except Exception as exc:
            QMessageBox.warning(self, "Save Failed", f"Could not save format JSON:\n{exc}")
