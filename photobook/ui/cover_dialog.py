"""Print-ready Cover & Spine Wrap Designer dialog with live WYSIWYG preview and PDF export."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QRectF, Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QPainter, QPalette
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..models.album import AlbumProject, BookCoverSpec
from ..services.cover_renderer import COVER_LAYOUT_STYLES, CoverRenderer, export_cover_pdf
from ..services.image_cache import ImageCache
from .theme import blend_colors, is_dark_palette, theme_icon


class _CoverPreviewCanvas(QWidget):
    def __init__(self, project: AlbumProject, cover: BookCoverSpec, image_cache: ImageCache | None, parent=None) -> None:
        super().__init__(parent)
        self._project = project
        self._cover = cover
        self._cache = image_cache
        self._show_guides = True
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_cover(self, cover: BookCoverSpec) -> None:
        self._cover = cover
        self.update()

    def set_show_guides(self, show: bool) -> None:
        self._show_guides = show
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self.palette()
        dark = is_dark_palette(pal)
        desk = blend_colors(pal.color(QPalette.ColorRole.Window), QColor("#000000"), 0.22 if dark else 0.08)
        painter.fillRect(self.rect(), desk)

        fmt = self._project.book_format
        sw_mm, sh_mm = self._cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        pad = 18.0
        avail_w = max(80.0, self.width() - 2 * pad)
        avail_h = max(60.0, self.height() - 2 * pad)
        aspect = sw_mm / max(1.0, sh_mm)
        if aspect > (avail_w / avail_h):
            w = avail_w
            h = w / aspect
        else:
            h = avail_h
            w = h * aspect
        rect = QRectF((self.width() - w) * 0.5, (self.height() - h) * 0.5, w, h)

        for i in range(4, 0, -1):
            painter.fillRect(rect.adjusted(-i + 2, -i + 3, i + 2, i + 4), QColor(0, 0, 0, 14 if not dark else 28))

        CoverRenderer.render_cover(
            painter,
            self._project,
            self._cover,
            rect,
            image_cache=self._cache,
            print_mode=False,
            show_guides=self._show_guides,
        )
        painter.end()


class CoverDesignerDialog(QDialog):
    """Design and export a single-piece Cover + Spine wrap PDF (Hardcover or Paperback)."""

    def __init__(self, project: AlbumProject, parent: QWidget | None = None, *, image_cache: ImageCache | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cover & Spine Designer (Wrap Spread)")
        self.resize(900, 680)
        self.setMinimumSize(760, 580)
        self._project = project
        self._cover = project.cover.clone()
        if not self._cover.front_title:
            self._cover.front_title = project.name
        if not self._cover.spine_text:
            self._cover.spine_text = project.name
        self._cache = image_cache
        self.exported_pdf_path: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header + guides toggle
        hdr_row = QHBoxLayout()
        title = QLabel("Cover & Spine Wrap Designer")
        title.setObjectName("HeroTitle")
        hdr_row.addWidget(title)
        hdr_row.addStretch()
        self.guides_chk = QCheckBox("Show Print Guides (Bleed / Hinges / Safe Zone)")
        self.guides_chk.setChecked(True)
        self.guides_chk.toggled.connect(self._on_guides_toggled)
        hdr_row.addWidget(self.guides_chk)
        root.addLayout(hdr_row)

        self.dims_lbl = QLabel()
        self.dims_lbl.setObjectName("MutedLabel")
        root.addWidget(self.dims_lbl)

        # Live WYSIWYG Cover Spread Preview
        self.preview = _CoverPreviewCanvas(project, self._cover, image_cache)
        root.addWidget(self.preview, 2)

        # Two-column controls
        cols = QHBoxLayout()
        cols.setSpacing(16)

        # Left column: Binding, Spine, Colors
        left_form = QFormLayout()
        left_form.setSpacing(8)

        self.binding_combo = QComboBox()
        self.binding_combo.addItem("Hardcover (20 mm wrap bleed + 5 mm hinges)", "hardcover")
        self.binding_combo.addItem("Paperback / Softcover (3 mm bleed)", "paperback")
        idx = self.binding_combo.findData(self._cover.binding_type)
        self.binding_combo.setCurrentIndex(max(0, idx))
        self.binding_combo.currentIndexChanged.connect(self._sync_from_ui)
        left_form.addRow("Binding:", self.binding_combo)

        spine_row = QHBoxLayout()
        self.spine_spin = QDoubleSpinBox()
        self.spine_spin.setRange(0.0, 80.0)
        self.spine_spin.setDecimals(1)
        self.spine_spin.setSingleStep(0.5)
        self.spine_spin.setSuffix(" mm")
        self.spine_spin.setValue(self._cover.spine_width_mm)
        self.spine_spin.setToolTip("Enter exact spine width from your printer's spine calculator")
        self.spine_spin.valueChanged.connect(self._sync_from_ui)
        spine_row.addWidget(self.spine_spin, 1)

        est_btn = QPushButton("Estimate")
        est_btn.setToolTip("Estimate spine width from current page count (~150 gsm stock)")
        est_btn.clicked.connect(self._estimate_spine)
        spine_row.addWidget(est_btn)
        left_form.addRow("Spine Width:", spine_row)

        color_row = QHBoxLayout()
        self.bg_btn = QPushButton("Background Color…")
        self.bg_btn.clicked.connect(self._pick_bg_color)
        self.fg_btn = QPushButton("Text Color…")
        self.fg_btn.clicked.connect(self._pick_fg_color)
        color_row.addWidget(self.bg_btn)
        color_row.addWidget(self.fg_btn)
        left_form.addRow("Colors:", color_row)

        self.spine_edit = QLineEdit(self._cover.spine_text)
        self.spine_edit.setPlaceholderText("Spine title (shown when spine ≥ 4 mm)…")
        self.spine_edit.textEdited.connect(self._sync_from_ui)
        left_form.addRow("Spine Text:", self.spine_edit)

        self.back_photo_combo = self._make_photo_combo(self._cover.back_photo_rel_path)
        self.back_photo_combo.currentIndexChanged.connect(self._sync_from_ui)
        left_form.addRow("Back Photo:", self.back_photo_combo)

        self.back_text_edit = QPlainTextEdit(self._cover.back_text)
        self.back_text_edit.setPlaceholderText("Optional back cover blurb…")
        self.back_text_edit.setFixedHeight(64)
        self.back_text_edit.textChanged.connect(self._sync_from_ui)
        left_form.addRow("Back Text:", self.back_text_edit)

        cols.addLayout(left_form, 1)

        # Right column: Front Cover
        right_form = QFormLayout()
        right_form.setSpacing(8)

        self.front_title_edit = QLineEdit(self._cover.front_title)
        self.front_title_edit.setPlaceholderText("Front cover title…")
        self.front_title_edit.textEdited.connect(self._sync_from_ui)
        right_form.addRow("Front Title:", self.front_title_edit)

        self.front_sub_edit = QLineEdit(self._cover.front_subtitle)
        self.front_sub_edit.setPlaceholderText("Optional subtitle or year (e.g. 2026)…")
        self.front_sub_edit.textEdited.connect(self._sync_from_ui)
        right_form.addRow("Subtitle:", self.front_sub_edit)

        self.front_photo_combo = self._make_photo_combo(self._cover.front_photo_rel_path)
        self.front_photo_combo.currentIndexChanged.connect(self._sync_from_ui)
        right_form.addRow("Front Photo:", self.front_photo_combo)

        self.style_combo = QComboBox()
        for style_id, style_label in COVER_LAYOUT_STYLES:
            self.style_combo.addItem(style_label, style_id)
        s_idx = self.style_combo.findData(self._cover.effective_layout_style)
        self.style_combo.setCurrentIndex(max(0, s_idx))
        self.style_combo.currentIndexChanged.connect(self._sync_from_ui)
        right_form.addRow("Cover Style:", self.style_combo)

        tip = QLabel(
            "Tip: Check your printer's spine calculator for your exact spine width based on "
            "page count and paper weight. Exported Cover PDF embeds exact TrimBox & BleedBox."
        )
        tip.setObjectName("MutedLabel")
        tip.setWordWrap(True)
        right_form.addRow(tip)

        cols.addLayout(right_form, 1)
        root.addLayout(cols, 1)

        # Footer buttons
        btn_row = QHBoxLayout()
        self.export_cover_btn = QPushButton(theme_icon("document-export", "application-pdf"), "Export Cover PDF…")
        self.export_cover_btn.clicked.connect(self._export_cover_pdf)
        btn_row.addWidget(self.export_cover_btn)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Cover")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._save_and_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

        self._update_color_buttons()
        self._update_dims_label()

    def _make_photo_combo(self, current_rel: str | None) -> QComboBox:
        combo = QComboBox()
        combo.addItem("(None)", None)
        for p in self._project.sorted_photos(included_only=False):
            combo.addItem(p.filename, p.rel_path)
        if current_rel:
            idx = combo.findData(current_rel)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        return combo

    def _on_guides_toggled(self, checked: bool) -> None:
        self.preview.set_show_guides(checked)

    def _estimate_spine(self) -> None:
        bt = str(self.binding_combo.currentData() or "hardcover")
        est = BookCoverSpec.estimate_spine_mm(len(self._project.pages), bt)
        self.spine_spin.setValue(est)

    def _pick_bg_color(self) -> None:
        col = QColorDialog.getColor(QColor(self._cover.background_color), self, "Cover Background Color")
        if col.isValid():
            self._cover.background_color = col.name()
            self._update_color_buttons()
            self.preview.update()

    def _pick_fg_color(self) -> None:
        col = QColorDialog.getColor(QColor(self._cover.text_color), self, "Cover Text Color")
        if col.isValid():
            self._cover.text_color = col.name()
            self._update_color_buttons()
            self.preview.update()

    def _update_color_buttons(self) -> None:
        self.bg_btn.setText(f"Background ({self._cover.background_color})")
        self.fg_btn.setText(f"Text ({self._cover.text_color})")

    def _sync_from_ui(self, *_args) -> None:
        self._cover.binding_type = str(self.binding_combo.currentData() or "hardcover")
        self._cover.spine_width_mm = float(self.spine_spin.value())
        self._cover.front_title = self.front_title_edit.text()
        self._cover.front_subtitle = self.front_sub_edit.text()
        self._cover.front_photo_rel_path = self.front_photo_combo.currentData()
        style = str(self.style_combo.currentData() or "framed")
        self._cover.layout_style = style
        self._cover.front_photo_full_bleed = style in ("full_bleed", "photo_only")
        self._cover.spine_text = self.spine_edit.text()
        self._cover.back_photo_rel_path = self.back_photo_combo.currentData()
        self._cover.back_text = self.back_text_edit.toPlainText()
        self._update_dims_label()
        self.preview.set_cover(self._cover)

    def _update_dims_label(self) -> None:
        fmt = self._project.book_format
        tw, th = self._cover.trim_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        sw, sh = self._cover.sheet_size_mm(fmt.page_width_mm, fmt.page_height_mm)
        hinge_txt = f"  •  Hinges: {self._cover.hinge_mm:g} mm each side" if self._cover.hinge_mm > 0 else ""
        self.dims_lbl.setText(
            f"Cover Trim: {tw:.1f} × {th:.1f} mm (Spine {self._cover.spine_width_mm:.1f} mm)  •  "
            f"Export PDF with {self._cover.bleed_mm:g} mm bleed: {sw:.1f} × {sh:.1f} mm{hinge_txt}"
        )

    def result_cover(self) -> BookCoverSpec:
        return self._cover.clone()

    def _save_and_accept(self) -> None:
        self._project.cover = self._cover.clone()
        self.accept()

    def _export_cover_pdf(self) -> None:
        self._project.cover = self._cover.clone()
        safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in self._project.name).strip() or "photobook"
        default_out = self._project.root_dir / f"{safe_name}_Cover.pdf"
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "Export Cover & Spine PDF",
            str(default_out),
            "PDF Document (*.pdf)",
        )
        if not chosen:
            return
        if not chosen.lower().endswith(".pdf"):
            chosen += ".pdf"
        try:
            saved = export_cover_pdf(self._project, Path(chosen), dpi=300)
            self.exported_pdf_path = saved
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved)))
            QMessageBox.information(
                self,
                "Cover PDF Exported",
                f"Cover & Spine wrap PDF saved to:\n{saved}\n\n"
                "Includes exact PDF TrimBox and BleedBox for commercial printing.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Cover Export Failed", f"Could not export Cover PDF:\n{exc}")
