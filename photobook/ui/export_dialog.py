"""Publish-to-PDF dialog with print resolution, bleed, crop marks, and live progress."""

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
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..models.album import AlbumProject
from ..services.pdf_exporter import ExportOptions, PdfExporter
from .theme import theme_icon


class ExportPdfDialog(QDialog):
    """Dialog to publish the completed photobook as a print-ready PDF."""

    def __init__(self, project: AlbumProject, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Publish Photobook as PDF")
        self.setMinimumWidth(520)
        self._project = project
        self._cancelled = False
        self.exported_path: Path | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel("Publish Print-Ready PDF")
        title.setObjectName("HeroTitle")
        layout.addWidget(title)

        fmt = project.book_format
        summary = QLabel(
            f"Project: {project.name}  •  {len(project.pages)} pages  •  {fmt.dimensions_label()}"
        )
        summary.setObjectName("MutedLabel")
        layout.addWidget(summary)

        # Warn immediately if any placed photos are missing on disk
        self._missing_placed = project.missing_placed_photos()
        if self._missing_placed:
            warn_lines = [f"Page {pg + 1}: {rel}" for pg, _sl, rel in self._missing_placed[:5]]
            extra = f"\n…and {len(self._missing_placed) - 5} more." if len(self._missing_placed) > 5 else ""
            warn_lbl = QLabel(
                f"Warning: {len(self._missing_placed)} placed photo(s) are missing from disk:\n"
                + "\n".join(warn_lines)
                + extra
            )
            warn_lbl.setStyleSheet("color: #D9822B; font-weight: 600;")
            warn_lbl.setWordWrap(True)
            layout.addWidget(warn_lbl)

        form = QFormLayout()
        form.setSpacing(10)

        out_row = QHBoxLayout()
        safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in project.name).strip() or "photobook"
        default_pdf = project.root_dir / f"{safe_name}.pdf"
        self.path_edit = QLineEdit(str(default_pdf))
        browse_btn = QPushButton(theme_icon("folder-open"), "Browse…")
        browse_btn.clicked.connect(self._browse_output)
        out_row.addWidget(self.path_edit, 1)
        out_row.addWidget(browse_btn)
        form.addRow("Output PDF:", out_row)

        self.dpi_combo = QComboBox()
        self.dpi_combo.addItem("300 DPI — Standard Print Quality (Recommended)", 300)
        self.dpi_combo.addItem("150 DPI — Fast Proof / Draft", 150)
        self.dpi_combo.addItem("600 DPI — Fine Art Print", 600)
        form.addRow("Resolution:", self.dpi_combo)

        self.bleed_spin = QDoubleSpinBox()
        self.bleed_spin.setRange(0.0, 10.0)
        self.bleed_spin.setDecimals(1)
        self.bleed_spin.setSingleStep(0.5)
        self.bleed_spin.setSuffix(" mm")
        self.bleed_spin.setValue(fmt.bleed_mm)
        self.bleed_spin.valueChanged.connect(self._update_crop_marks_enabled)
        form.addRow("Print Bleed:", self.bleed_spin)

        self.crop_marks_chk = QCheckBox("Include corner crop marks (when bleed > 0 mm)")
        self.crop_marks_chk.setEnabled(fmt.bleed_mm > 0.0)
        form.addRow("", self.crop_marks_chk)

        self.open_after_chk = QCheckBox("Open PDF in system viewer when finished")
        self.open_after_chk.setChecked(True)
        form.addRow("", self.open_after_chk)

        layout.addLayout(form)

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
        self.export_btn = QPushButton(theme_icon("document-export", "application-pdf"), "Publish PDF")
        self.export_btn.setObjectName("PrimaryButton")
        self.export_btn.clicked.connect(self._run_export)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.export_btn)
        layout.addLayout(btn_row)

    def _browse_output(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Photobook PDF",
            self.path_edit.text().strip() or str(self._project.root_dir / "photobook.pdf"),
            "PDF Document (*.pdf)",
        )
        if path:
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            self.path_edit.setText(path)

    def _update_crop_marks_enabled(self, val: float) -> None:
        self.crop_marks_chk.setEnabled(val > 0.0)
        if val <= 0.0:
            self.crop_marks_chk.setChecked(False)

    def _on_cancel(self) -> None:
        self._cancelled = True
        self.reject()

    def _run_export(self) -> None:
        out_str = self.path_edit.text().strip()
        if not out_str:
            QMessageBox.warning(self, "Output Path Required", "Please choose where to save the PDF.")
            return
        out_path = Path(out_str)
        if out_path.suffix.lower() != ".pdf":
            out_path = out_path.with_suffix(".pdf")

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
        self.progress.setRange(0, max(1, len(self._project.pages)))
        self.progress.setValue(0)
        self.status_lbl.setText("Rendering pages…")
        QApplication.processEvents()

        def on_progress(done: int, total: int) -> bool:
            self.progress.setValue(done)
            self.status_lbl.setText(f"Rendered page {done} of {total}…")
            QApplication.processEvents()
            return not self._cancelled

        try:
            opts = ExportOptions(
                output_path=out_path,
                dpi=int(self.dpi_combo.currentData() or 300),
                bleed_mm=self.bleed_spin.value(),
                draw_crop_marks=self.crop_marks_chk.isChecked(),
            )
            result = PdfExporter.export(self._project, opts, progress_cb=on_progress)
            if self._cancelled:
                self.export_btn.setEnabled(True)
                self.status_lbl.setText("Export cancelled.")
                return
            self.exported_path = result
            self.status_lbl.setText(f"Saved: {result}")
            if self.open_after_chk.isChecked():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(result)))
            QMessageBox.information(
                self,
                "PDF Published",
                f"Your photobook PDF has been published to:\n{result}",
            )
            self.accept()
        except Exception as exc:
            self.export_btn.setEnabled(True)
            self.status_lbl.setText("Export failed.")
            QMessageBox.critical(self, "Export Failed", f"Could not publish PDF:\n{exc}")
