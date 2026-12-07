"""Publish-to-PDF dialog with print resolution, bleed, crop marks, blank-page padding, and separate Cover/Spine PDFs."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..models.album import (
    PAGE_IDX_BACK_COVER,
    PAGE_IDX_FRONT_COVER,
    PAGE_IDX_SPINE,
    AlbumProject,
    BookCoverSpec,
)
from ..services.cover_renderer import export_combined_cover_wrap_pdf
from ..services.pdf_exporter import ExportOptions, PdfExporter
from ..services.preflight import analyze_project_preflight
from .theme import theme_icon


class ExportPdfDialog(QDialog):
    """Unified print-ready PDF publish dialog: Interior, Front Cover, Back Cover, separate Spine, or Combined Wrap."""

    def __init__(self, project: AlbumProject, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Publish Photobook for Print (PDF)")
        self.setMinimumWidth(620)
        self._project = project
        self._cancelled = False
        self.exported_path: Path | None = None
        self.exported_paths: list[Path] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel("Publish Print-Ready PDFs")
        title.setObjectName("HeroTitle")
        layout.addWidget(title)

        fmt = project.book_format
        cover = project.cover
        summary = QLabel(
            f"Project: {project.name}  •  {len(project.pages)} interior pages  •  "
            f"{fmt.dimensions_label()}  •  Spine: {cover.spine_width_mm:g} mm"
        )
        summary.setObjectName("MutedLabel")
        summary.setWordWrap(True)
        layout.addWidget(summary)

        # Print preflight summary (missing photos, <300 DPI warnings, multiple-of-4 page count, margins, spine)
        self.preflight_report = analyze_project_preflight(project)
        self._missing_placed = self.preflight_report.missing_placed
        self._build_preflight_card(layout)

        # Output folder + file name prefix + export file checkboxes
        targets_card = QFrame()
        targets_card.setObjectName("Card")
        tc = QVBoxLayout(targets_card)
        tc.setContentsMargins(12, 10, 12, 10)
        tc.setSpacing(8)

        targets_hdr = QLabel("Print-Ready Output Files")
        targets_hdr.setObjectName("SectionTitle")
        tc.addWidget(targets_hdr)

        dir_row = QHBoxLayout()
        dir_lbl = QLabel("Output Folder:")
        dir_lbl.setMinimumWidth(110)
        self.dir_edit = QLineEdit(str(project.root_dir))
        browse_dir_btn = QPushButton(theme_icon("folder-open"), "Browse…")
        browse_dir_btn.clicked.connect(self._browse_output_dir)
        dir_row.addWidget(dir_lbl)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse_dir_btn)
        tc.addLayout(dir_row)

        safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in project.name).strip() or "photobook"
        prefix_row = QHBoxLayout()
        prefix_lbl = QLabel("File Name Prefix:")
        prefix_lbl.setMinimumWidth(110)
        self.prefix_edit = QLineEdit(safe_name)
        self.prefix_edit.textChanged.connect(self._update_export_controls)
        prefix_row.addWidget(prefix_lbl)
        prefix_row.addWidget(self.prefix_edit, 1)
        tc.addLayout(prefix_row)

        spine_w, spine_h = project.page_dimensions_mm(PAGE_IDX_SPINE)

        self.export_interior_chk = QCheckBox()
        self.export_interior_chk.setChecked(True)
        self.export_interior_chk.toggled.connect(self._update_export_controls)
        tc.addWidget(self.export_interior_chk)

        self.export_front_chk = QCheckBox()
        self.export_front_chk.setChecked(True)
        self.export_front_chk.toggled.connect(self._update_export_controls)
        tc.addWidget(self.export_front_chk)

        self.export_back_chk = QCheckBox()
        self.export_back_chk.setChecked(True)
        self.export_back_chk.toggled.connect(self._update_export_controls)
        tc.addWidget(self.export_back_chk)

        self.export_spine_chk = QCheckBox()
        self.export_spine_chk.setChecked(True)
        self.export_spine_chk.setToolTip(
            f"Exports the Spine ({spine_w:g} × {spine_h:g} mm) as its own standalone print-ready PDF file."
        )
        self.export_spine_chk.toggled.connect(self._update_export_controls)
        tc.addWidget(self.export_spine_chk)

        self.export_wrap_chk = QCheckBox()
        self.export_wrap_chk.setChecked(False)
        self.export_wrap_chk.setToolTip(
            "Optional: combines Back Cover | Spine | Front Cover into a single wrap-around PDF for printers that request one file."
        )
        self.export_wrap_chk.toggled.connect(self._update_export_controls)
        tc.addWidget(self.export_wrap_chk)

        layout.addWidget(targets_card)

        form = QFormLayout()
        form.setSpacing(10)

        self.dpi_combo = QComboBox()
        self.dpi_combo.addItem("300 DPI — Standard Print Quality (Recommended)", 300)
        self.dpi_combo.addItem("150 DPI — Fast Proof / Draft", 150)
        self.dpi_combo.addItem("600 DPI — Fine Art Print", 600)
        form.addRow("Resolution:", self.dpi_combo)

        self.bleed_spin = QDoubleSpinBox()
        self.bleed_spin.setRange(0.0, 25.0)
        self.bleed_spin.setDecimals(1)
        self.bleed_spin.setSingleStep(0.5)
        self.bleed_spin.setSuffix(" mm")
        self.bleed_spin.setValue(fmt.bleed_mm)
        self.bleed_spin.valueChanged.connect(self._update_crop_marks_enabled)
        form.addRow("Print Bleed:", self.bleed_spin)

        needed = self.preflight_report.pages_needed_for_multiple_of_4
        self.pad_multiple_of_4_chk = QCheckBox(
            f"Pad interior with {needed} blank end page(s) to reach {len(project.pages) + needed} pages (multiple of 4)"
            if needed > 0
            else "Pad interior to multiple of 4 (already a multiple of 4)"
        )
        self.pad_multiple_of_4_chk.setToolTip(
            "Appends clean unnumbered blank pages at the end of the exported interior PDF without modifying your project."
        )
        self.pad_multiple_of_4_chk.setEnabled(needed > 0)
        self.pad_multiple_of_4_chk.setVisible(needed > 0)
        form.addRow("", self.pad_multiple_of_4_chk)

        self.crop_marks_chk = QCheckBox("Include corner crop marks (when bleed > 0 mm)")
        self.crop_marks_chk.setToolTip(
            "PDF exports always embed exact TrimBox & BleedBox — most commercial printers recommend leaving crop marks unchecked"
        )
        self.crop_marks_chk.setEnabled(fmt.bleed_mm > 0.0)
        form.addRow("", self.crop_marks_chk)

        self.open_after_chk = QCheckBox("Open exported PDF(s) in system viewer when finished")
        self.open_after_chk.setChecked(True)
        form.addRow("", self.open_after_chk)

        layout.addLayout(form)

        boxes_note = QLabel(
            "All exported PDFs embed exact PDF TrimBox & BleedBox (most commercial book printers recommend leaving crop marks unchecked)."
        )
        boxes_note.setObjectName("MutedLabel")
        boxes_note.setWordWrap(True)
        layout.addWidget(boxes_note)

        self.progress = QProgressBar()
        self.progress.setRange(0, max(1, len(project.pages)))
        self.progress.setValue(0)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedLabel")
        layout.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.export_btn = QPushButton(theme_icon("document-export", "application-pdf"), "Publish PDFs")
        self.export_btn.setObjectName("PrimaryButton")
        self.export_btn.clicked.connect(self._run_export)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.export_btn)
        layout.addLayout(btn_row)

        self._update_export_controls()

    def _build_preflight_card(self, parent_layout: QVBoxLayout) -> None:
        rep = self.preflight_report
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(4)

        hdr = QLabel("Print Preflight Check")
        hdr.setObjectName("SectionTitle")
        cl.addWidget(hdr)

        cover = self._project.cover
        est_spine = BookCoverSpec.estimate_spine_mm(len(self._project.pages), cover.binding_type)
        spine_mismatch = abs(cover.spine_width_mm - est_spine) >= 3.0

        if not rep.has_issues and not spine_mismatch:
            ok_lbl = QLabel(
                f"✓ All placed photos meet 300+ DPI, margins clear the quiet area, "
                f"and {rep.page_count} interior pages is a multiple of 4."
            )
            ok_lbl.setStyleSheet("color: #2E9E5B; font-weight: 600;")
            ok_lbl.setWordWrap(True)
            cl.addWidget(ok_lbl)
        else:
            if rep.missing_placed:
                lines = [f"{self._project.page_label(pg)}: {rel}" for pg, _sl, rel in rep.missing_placed[:4]]
                extra = f" (+{len(rep.missing_placed) - 4} more)" if len(rep.missing_placed) > 4 else ""
                lbl = QLabel(
                    f"⚠ {len(rep.missing_placed)} missing placed photo(s): " + ", ".join(lines) + extra
                )
                lbl.setStyleSheet("color: #D9534F; font-weight: 600;")
                lbl.setWordWrap(True)
                cl.addWidget(lbl)

            if rep.dpi_issues:
                low_cnt = sum(1 for i in rep.dpi_issues if i.severity == "error")
                sample = [
                    f"{self._project.page_label(i.page_index)} ({i.filename}: {int(round(i.effective_dpi))} DPI)"
                    for i in rep.dpi_issues[:4]
                ]
                extra = f" (+{len(rep.dpi_issues) - 4} more)" if len(rep.dpi_issues) > 4 else ""
                lbl = QLabel(
                    f"⚠ {len(rep.dpi_issues)} photo(s) below 300 DPI"
                    + (f" ({low_cnt} under 200 DPI)" if low_cnt else "")
                    + ": "
                    + ", ".join(sample)
                    + extra
                )
                lbl.setStyleSheet(
                    "color: #D9534F; font-weight: 600;" if low_cnt else "color: #D9822B; font-weight: 600;"
                )
                lbl.setWordWrap(True)
                cl.addWidget(lbl)

            if rep.pages_needed_for_multiple_of_4 > 0:
                lbl = QLabel(
                    f"ℹ Interior page count is {rep.page_count} — bound books print in multiples of 4 "
                    f"(add {rep.pages_needed_for_multiple_of_4} page(s) or enable blank padding below)."
                )
                lbl.setStyleSheet("color: #D9822B;")
                lbl.setWordWrap(True)
                cl.addWidget(lbl)

            for mw in rep.margin_warnings:
                lbl = QLabel(f"ℹ {mw}")
                lbl.setStyleSheet("color: #D9822B;")
                lbl.setWordWrap(True)
                cl.addWidget(lbl)

            if spine_mismatch:
                lbl = QLabel(
                    f"ℹ Spine width is set to {cover.spine_width_mm:g} mm "
                    f"(estimated ~{est_spine:g} mm for {len(self._project.pages)} pages — "
                    f"confirm exact width with your printer's spine calculator)."
                )
                lbl.setStyleSheet("color: #D9822B;")
                lbl.setWordWrap(True)
                cl.addWidget(lbl)

        parent_layout.addWidget(card)

    def _safe_prefix(self) -> str:
        raw = self.prefix_edit.text().strip()
        cleaned = "".join(c if c.isalnum() or c in "-_ " else "_" for c in raw).strip()
        return cleaned or "photobook"

    def _update_export_controls(self) -> None:
        prefix = self._safe_prefix()
        spine_w, spine_h = self._project.page_dimensions_mm(PAGE_IDX_SPINE)
        self.export_interior_chk.setText(f"Interior Pages PDF (pages 1–{len(self._project.pages)})  →  {prefix}_Interior.pdf")
        self.export_front_chk.setText(f"Front Cover PDF  →  {prefix}_FrontCover.pdf")
        self.export_back_chk.setText(f"Back Cover PDF  →  {prefix}_BackCover.pdf")
        self.export_spine_chk.setText(
            f"Spine PDF ({spine_w:g} × {spine_h:g} mm, separate file)  →  {prefix}_Spine.pdf"
        )
        self.export_wrap_chk.setText(
            f"Combined Cover Wrap PDF (Back | Spine | Front)  →  {prefix}_CoverWrap.pdf"
        )

        selected_count = sum(
            1
            for chk in (
                self.export_interior_chk,
                self.export_front_chk,
                self.export_back_chk,
                self.export_spine_chk,
                self.export_wrap_chk,
            )
            if chk.isChecked()
        )
        if self.preflight_report.pages_needed_for_multiple_of_4 > 0:
            self.pad_multiple_of_4_chk.setEnabled(self.export_interior_chk.isChecked())

        self.export_btn.setEnabled(selected_count > 0)
        if selected_count == 1:
            self.export_btn.setText("Publish PDF")
        else:
            self.export_btn.setText(f"Publish {selected_count} PDFs")

    def _browse_output_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Choose Output Folder for Print PDFs",
            self.dir_edit.text().strip() or str(self._project.root_dir),
        )
        if chosen:
            self.dir_edit.setText(chosen)

    def _update_crop_marks_enabled(self, val: float) -> None:
        self.crop_marks_chk.setEnabled(val > 0.0)
        if val <= 0.0:
            self.crop_marks_chk.setChecked(False)

    def _on_cancel(self) -> None:
        self._cancelled = True
        self.reject()

    def _run_export(self) -> None:
        do_int = self.export_interior_chk.isChecked()
        do_front = self.export_front_chk.isChecked()
        do_back = self.export_back_chk.isChecked()
        do_spine = self.export_spine_chk.isChecked()
        do_wrap = self.export_wrap_chk.isChecked()
        if not any((do_int, do_front, do_back, do_spine, do_wrap)):
            QMessageBox.warning(self, "Nothing Selected", "Select at least one PDF file to publish.")
            return

        out_dir_str = self.dir_edit.text().strip()
        if not out_dir_str:
            QMessageBox.warning(self, "Output Folder Required", "Please choose an output folder.")
            return
        out_dir = Path(out_dir_str)
        prefix = self._safe_prefix()

        missing_now = self._project.missing_placed_photos()
        if missing_now:
            reply = QMessageBox.warning(
                self,
                "Missing Source Photos",
                f"{len(missing_now)} photo(s) placed in this book are currently missing on disk "
                "and will appear as placeholders in the PDF.\n\nPublish PDF anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._cancelled = False
        self.export_btn.setEnabled(False)
        self.progress.setVisible(True)
        extra_files = sum(1 for flag in (do_front, do_back, do_spine, do_wrap) if flag)
        total_steps = (len(self._project.pages) if do_int else 0) + extra_files
        self.progress.setRange(0, max(1, total_steps))
        self.progress.setValue(0)
        self.status_lbl.setText("Rendering PDFs…")
        QApplication.processEvents()

        dpi = int(self.dpi_combo.currentData() or 300)
        bleed = float(self.bleed_spin.value())
        crop_marks = self.crop_marks_chk.isChecked()
        exported_files: list[Path] = []
        done_steps = 0

        def on_progress(done: int, total: int) -> bool:
            self.progress.setRange(0, max(1, total + extra_files))
            self.progress.setValue(done)
            self.status_lbl.setText(f"Rendered interior page {done} of {total}…")
            QApplication.processEvents()
            return not self._cancelled

        try:
            if do_int:
                int_path = out_dir / f"{prefix}_Interior.pdf"
                opts = ExportOptions(
                    output_path=int_path,
                    dpi=dpi,
                    bleed_mm=bleed,
                    draw_crop_marks=crop_marks,
                    pad_to_multiple_of_4=self.pad_multiple_of_4_chk.isChecked(),
                )
                result = PdfExporter.export(self._project, opts, progress_cb=on_progress)
                if self._cancelled:
                    self._update_export_controls()
                    self.status_lbl.setText("Export cancelled.")
                    return
                self.exported_path = result
                exported_files.append(result)
                done_steps = self.progress.value()

            for enabled, idx, suffix, label in (
                (do_front, PAGE_IDX_FRONT_COVER, "_FrontCover.pdf", "Front Cover"),
                (do_back, PAGE_IDX_BACK_COVER, "_BackCover.pdf", "Back Cover"),
                (do_spine, PAGE_IDX_SPINE, "_Spine.pdf", "Spine"),
            ):
                if not enabled:
                    continue
                self.status_lbl.setText(f"Rendering {label} PDF…")
                QApplication.processEvents()
                p_out = out_dir / f"{prefix}{suffix}"
                saved = PdfExporter.export_single_page(
                    self._project,
                    idx,
                    ExportOptions(
                        output_path=p_out,
                        dpi=dpi,
                        bleed_mm=bleed,
                        draw_crop_marks=crop_marks,
                    ),
                )
                exported_files.append(saved)
                if self.exported_path is None:
                    self.exported_path = saved
                done_steps += 1
                self.progress.setValue(min(self.progress.maximum(), done_steps))

            if do_wrap:
                self.status_lbl.setText("Rendering Combined Cover Wrap PDF…")
                QApplication.processEvents()
                w_out = out_dir / f"{prefix}_CoverWrap.pdf"
                saved = export_combined_cover_wrap_pdf(self._project, w_out, dpi=dpi)
                exported_files.append(saved)
                if self.exported_path is None:
                    self.exported_path = saved
                self.progress.setValue(self.progress.maximum())

            self.exported_paths = exported_files
            saved_summary = "\n".join(f"• {p}" for p in exported_files)
            self.status_lbl.setText(f"Saved {len(exported_files)} PDF file(s).")
            if self.open_after_chk.isChecked():
                for p in exported_files:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
            QMessageBox.information(
                self,
                "PDFs Published",
                f"Published print-ready PDF file(s) with exact TrimBox & BleedBox:\n\n{saved_summary}",
            )
            self.accept()
        except Exception as exc:
            self._update_export_controls()
            self.status_lbl.setText("Export failed.")
            QMessageBox.critical(self, "Export Failed", f"Could not publish PDF:\n{exc}")
