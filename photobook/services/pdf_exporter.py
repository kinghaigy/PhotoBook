"""Print-ready PDF exporter using Qt's native QPdfWriter + shared PageRenderer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable

from PyQt6.QtCore import QMarginsF, QPointF, QRectF, QSizeF
from PyQt6.QtGui import QColor, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from ..models.album import SUPPORTED_IMAGE_EXTENSIONS, AlbumProject
from .page_renderer import MM_PER_INCH, PT_PER_INCH, PageRenderer


def patch_pdf_page_boxes(
    pdf_path: Path,
    *,
    trim_w_mm: float,
    trim_h_mm: float,
    bleed_mm: float,
    crop_margin_mm: float = 0.0,
) -> None:
    """
    Patch Qt-generated PDF 1.4 page dictionaries with exact /TrimBox and /BleedBox coordinates
    (and rebuild the xref table offsets) so commercial print preflight systems read true trim & bleed.
    """
    raw = pdf_path.read_bytes()
    xref_pos = raw.rfind(b"\nxref\n")
    if xref_pos < 0:
        xref_pos = raw.rfind(b"\rxref\r")
    if xref_pos < 0:
        return
    trailer_pos = raw.find(b"trailer", xref_pos)
    startxref_pos = raw.find(b"startxref", trailer_pos)
    if trailer_pos < 0 or startxref_pos < 0:
        return

    body = raw[: xref_pos + 1]  # keeps trailing newline before 'xref'
    trailer_dict = raw[trailer_pos:startxref_pos]

    pt_per_mm = PT_PER_INCH / MM_PER_INCH
    bleed_mm = max(0.0, float(bleed_mm))
    crop_margin_mm = max(0.0, float(crop_margin_mm))

    media_re = re.compile(
        rb"/MediaBox\s*\[\s*0(?:\.0+)?\s+0(?:\.0+)?\s+([0-9.]+)\s+([0-9.]+)\s*\]"
    )
    trim_re = re.compile(
        rb"/TrimBox\s*\[\s*[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+[0-9.]+\s*\]"
    )
    bleed_re = re.compile(
        rb"/BleedBox\s*\[\s*[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+[0-9.]+\s*\]\r?\n?"
    )

    def _patch_page_obj(match: re.Match) -> bytes:
        obj = match.group(0)
        if b"/Type /Page\n" not in obj and b"/Type /Page\r" not in obj and b"/Type /Page " not in obj:
            return obj
        mm_match = media_re.search(obj)
        if not mm_match:
            return obj
        media_w = float(mm_match.group(1))
        media_h = float(mm_match.group(2))

        offset_trim = (bleed_mm + crop_margin_mm) * pt_per_mm
        offset_bleed = crop_margin_mm * pt_per_mm
        trim_w = trim_w_mm * pt_per_mm
        trim_h = trim_h_mm * pt_per_mm
        bleed_w = (trim_w_mm + 2.0 * bleed_mm) * pt_per_mm
        bleed_h = (trim_h_mm + 2.0 * bleed_mm) * pt_per_mm

        # PDF origin is bottom-left; Qt draws trim_rect at (offset_trim, offset_trim) from top-left
        tx0 = max(0.0, min(media_w, offset_trim))
        tx1 = max(tx0, min(media_w, offset_trim + trim_w))
        ty1 = max(0.0, min(media_h, media_h - offset_trim))
        ty0 = max(0.0, min(ty1, ty1 - trim_h))

        bx0 = max(0.0, min(media_w, offset_bleed))
        bx1 = max(bx0, min(media_w, offset_bleed + bleed_w))
        by1 = max(0.0, min(media_h, media_h - offset_bleed))
        by0 = max(0.0, min(by1, by1 - bleed_h))

        box_lines = (
            f"/TrimBox [{tx0:.3f} {ty0:.3f} {tx1:.3f} {ty1:.3f}]\n"
            f"/BleedBox [{bx0:.3f} {by0:.3f} {bx1:.3f} {by1:.3f}]"
        ).encode("ascii")

        obj = bleed_re.sub(b"", obj)
        if trim_re.search(obj):
            obj = trim_re.sub(box_lines, obj, count=1)
        else:
            obj = media_re.sub(mm_match.group(0) + b"\n" + box_lines, obj, count=1)
        return obj

    obj_re = re.compile(rb"(?m)^(\d+) 0 obj\b.*?^endobj\b", re.DOTALL)
    new_body = obj_re.sub(_patch_page_obj, body)

    # Rebuild exact xref table offsets from patched object positions
    offsets: dict[int, int] = {}
    for m in re.finditer(rb"(?m)^(\d+) 0 obj\b", new_body):
        offsets[int(m.group(1))] = m.start()
    max_obj = max(offsets.keys(), default=0)

    xref_lines = [f"xref\n0 {max_obj + 1}\n".encode("ascii"), b"0000000000 65535 f \n"]
    for obj_num in range(1, max_obj + 1):
        off = offsets.get(obj_num)
        if off is not None:
            xref_lines.append(f"{off:010d} 00000 n \n".encode("ascii"))
        else:
            xref_lines.append(b"0000000000 65535 f \n")

    new_xref_offset = len(new_body)
    rebuilt = (
        new_body
        + b"".join(xref_lines)
        + trailer_dict
        + f"startxref\n{new_xref_offset}\n%%EOF\n".encode("ascii")
    )
    pdf_path.write_bytes(rebuilt)


@dataclass
class ExportOptions:
    output_path: Path
    dpi: int = 300
    bleed_mm: float = 0.0
    draw_crop_marks: bool = False
    page_indices: list[int] | None = None  # None = all pages
    pad_to_multiple_of_4: bool = False  # Append clean unnumbered blank pages so count % 4 == 0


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
            pad_count = (4 - (len(indices) % 4)) % 4 if options.pad_to_multiple_of_4 else 0
            total = len(indices) + pad_count
            cancelled = False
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
                        cancelled = True
                        break

            if not cancelled and pad_count > 0:
                bg_color = QColor(fmt.background_color)
                if not bg_color.isValid():
                    bg_color = QColor("#FFFFFF")
                for p_step in range(pad_count):
                    writer.newPage()
                    painter.fillRect(bleed_rect, bg_color)
                    if bleed_mm > 0.0 and options.draw_crop_marks:
                        PdfExporter._draw_crop_marks(painter, trim_rect, px_per_mm)
                    if progress_cb is not None:
                        keep_going = progress_cb(len(indices) + p_step + 1, total)
                        if keep_going is False:
                            break
        finally:
            painter.end()

        patch_pdf_page_boxes(
            out_path,
            trim_w_mm=fmt.page_width_mm,
            trim_h_mm=fmt.page_height_mm,
            bleed_mm=bleed_mm,
            crop_margin_mm=crop_margin_mm,
        )
        return out_path

    @staticmethod
    def export_single_page(
        project: AlbumProject,
        page_index: int,
        options: ExportOptions,
    ) -> Path:
        """
        Export a single page (Front Cover -1, Spine -2, Back Cover -3, or interior page 0..N-1)
        as its own standalone print-ready PDF with exact TrimBox & BleedBox.
        """
        page = project.get_page_by_index(page_index)
        if page is None:
            raise ValueError(f"Page index {page_index} does not exist in project.")
        out_path = Path(options.output_path).resolve()
        if out_path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS or out_path.suffix.lower() != ".pdf":
            raise ValueError(f"Refusing to export PDF to non-PDF path: {out_path}")
        if project.project_file is not None and out_path == project.project_file.resolve():
            raise ValueError(f"Refusing to overwrite project file: {out_path}")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        trim_w_mm, trim_h_mm = project.page_dimensions_mm(page_index)
        bleed_mm = max(0.0, float(options.bleed_mm))
        crop_margin_mm = 6.0 if (bleed_mm > 0.0 and options.draw_crop_marks) else 0.0
        sheet_w_mm = trim_w_mm + 2.0 * (bleed_mm + crop_margin_mm)
        sheet_h_mm = trim_h_mm + 2.0 * (bleed_mm + crop_margin_mm)

        writer = QPdfWriter(str(out_path))
        writer.setTitle(f"{project.name} — {project.page_label(page_index)}")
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

        px_per_mm = options.dpi / MM_PER_INCH
        offset_px = (bleed_mm + crop_margin_mm) * px_per_mm
        trim_rect = QRectF(offset_px, offset_px, trim_w_mm * px_per_mm, trim_h_mm * px_per_mm)
        bleed_rect = QRectF(
            crop_margin_mm * px_per_mm,
            crop_margin_mm * px_per_mm,
            (trim_w_mm + 2.0 * bleed_mm) * px_per_mm,
            (trim_h_mm + 2.0 * bleed_mm) * px_per_mm,
        )

        painter = QPainter()
        if not painter.begin(writer):
            raise RuntimeError(f"Could not open PDF writer for {out_path}")
        try:
            PageRenderer.render_page(
                painter,
                project,
                page,
                page_index,
                trim_rect,
                image_cache=None,
                print_mode=True,
                interactive_hints=False,
                bleed_rect=bleed_rect,
            )
            if bleed_mm > 0.0 and options.draw_crop_marks:
                PdfExporter._draw_crop_marks(painter, trim_rect, px_per_mm)
        finally:
            painter.end()

        patch_pdf_page_boxes(
            out_path,
            trim_w_mm=trim_w_mm,
            trim_h_mm=trim_h_mm,
            bleed_mm=bleed_mm,
            crop_margin_mm=crop_margin_mm,
        )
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
