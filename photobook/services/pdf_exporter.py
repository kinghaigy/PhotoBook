"""Print-ready PDF exporter using Qt's native QPdfWriter + shared PageRenderer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QMarginsF, QPointF, QRectF, QSizeF
from PyQt6.QtGui import QColor, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from ..models.album import SUPPORTED_IMAGE_EXTENSIONS, AlbumProject
from .page_renderer import MM_PER_INCH, PageRenderer


@dataclass
class ExportOptions:
    output_path: Path
    dpi: int = 300
    bleed_mm: float = 0.0
    draw_crop_marks: bool = False
    page_indices: list[int] | None = None  # None = all pages


class PdfExporter:
    """Exports an AlbumProject to a high-resolution print-ready PDF."""

    @staticmethod
    def export(
        project: AlbumProject,
        options: ExportOptions,
        progress_cb: Callable[[int, int], bool] | None = None,
    ) -> Path:
        """
        Render pages to PDF.
        `progress_cb(done_pages, total_pages)` may return False to cancel export.
        """
        out_path = Path(options.output_path).resolve()
        if out_path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS or out_path.suffix.lower() != ".pdf":
            raise ValueError(f"Refusing to export PDF to non-PDF path: {out_path}")
        if project.project_file is not None and out_path == project.project_file.resolve():
            raise ValueError(f"Refusing to overwrite project file: {out_path}")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        fmt = project.book_format
        bleed_mm = max(0.0, float(options.bleed_mm))
        crop_margin_mm = 6.0 if (bleed_mm > 0.0 and options.draw_crop_marks) else 0.0

        sheet_w_mm = fmt.page_width_mm + 2.0 * (bleed_mm + crop_margin_mm)
        sheet_h_mm = fmt.page_height_mm + 2.0 * (bleed_mm + crop_margin_mm)

        writer = QPdfWriter(str(out_path))
        writer.setTitle(project.name)
        writer.setCreator("Photobook")
        writer.setResolution(max(72, int(options.dpi)))

        page_size = QPageSize(QSizeF(sheet_w_mm, sheet_h_mm), QPageSize.Unit.Millimeter)
        page_layout = QPageLayout(
            page_size,
            QPageLayout.Orientation.Portrait,
            QMarginsF(0.0, 0.0, 0.0, 0.0),
            QPageLayout.Unit.Millimeter,
        )
        writer.setPageLayout(page_layout)

        indices = (
            list(options.page_indices)
            if options.page_indices is not None
            else list(range(len(project.pages)))
        )
        indices = [i for i in indices if 0 <= i < len(project.pages)]
        if not indices:
            raise ValueError("No pages selected to export.")

        px_per_mm = options.dpi / MM_PER_INCH
        offset_px = (bleed_mm + crop_margin_mm) * px_per_mm
        trim_rect = QRectF(
            offset_px,
            offset_px,
            fmt.page_width_mm * px_per_mm,
            fmt.page_height_mm * px_per_mm,
        )
        bleed_rect = QRectF(
            crop_margin_mm * px_per_mm,
            crop_margin_mm * px_per_mm,
            (fmt.page_width_mm + 2.0 * bleed_mm) * px_per_mm,
            (fmt.page_height_mm + 2.0 * bleed_mm) * px_per_mm,
        )

        painter = QPainter()
        if not painter.begin(writer):
            raise RuntimeError(f"Could not open PDF writer for {out_path}")

        try:
            total = len(indices)
            for step, page_idx in enumerate(indices):
                if step > 0:
                    writer.newPage()
                page = project.pages[page_idx]
                PageRenderer.render_page(
                    painter,
                    project,
                    page,
                    page_idx,
                    trim_rect,
                    image_cache=None,
                    print_mode=True,
                    interactive_hints=False,
                    bleed_rect=bleed_rect,
                )
                if bleed_mm > 0.0 and options.draw_crop_marks:
                    PdfExporter._draw_crop_marks(painter, trim_rect, px_per_mm)

                if progress_cb is not None:
                    keep_going = progress_cb(step + 1, total)
                    if keep_going is False:
                        break
        finally:
            painter.end()

        return out_path

    @staticmethod
    def _draw_crop_marks(painter: QPainter, trim: QRectF, px_per_mm: float) -> None:
        painter.save()
        pen = QPen(QColor("#000000"), max(0.5, 0.2 * px_per_mm))
        painter.setPen(pen)
        gap = 2.0 * px_per_mm
        length = 4.5 * px_per_mm

        corners = [
            (trim.left(), trim.top(), -1, -1),
            (trim.right(), trim.top(), 1, -1),
            (trim.left(), trim.bottom(), -1, 1),
            (trim.right(), trim.bottom(), 1, 1),
        ]
        for x, y, dx, dy in corners:
            painter.drawLine(QPointF(x + dx * gap, y), QPointF(x + dx * (gap + length), y))
            painter.drawLine(QPointF(x, y + dy * gap), QPointF(x, y + dy * (gap + length)))
        painter.restore()
