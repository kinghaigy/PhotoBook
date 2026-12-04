"""Tests for shared PageRenderer and print-ready PDF export (verified via pdfinfo & pdftoppm)."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw
from PyQt6.QtCore import QRectF
from PyQt6.QtWidgets import QApplication

from photobook.models import AlbumProject, BookFormat
from photobook.services import ExportOptions, PdfExporter, compute_image_draw_rect


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_photo(path: Path, bg: tuple[int, int, int], accent: tuple[int, int, int], size=(1200, 800)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([w * 0.1, h * 0.1, w * 0.9, h * 0.9], outline=accent, width=18)
    draw.ellipse([w * 0.3, h * 0.25, w * 0.7, h * 0.75], fill=accent)
    img.save(path, format="JPEG", quality=92)


class TestRendererAndPdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    def test_crop_draw_rect_always_covers_slot(self) -> None:
        slot = QRectF(100, 50, 300, 200)
        for img_w, img_h in [(1600, 900), (900, 1600), (1000, 1000)]:
            for zoom in (1.0, 1.5, 3.0):
                for px in (-1.0, 0.0, 1.0):
                    for py in (-1.0, 0.0, 1.0):
                        dr = compute_image_draw_rect(slot, img_w, img_h, zoom, px, py)
                        self.assertLessEqual(dr.left(), slot.left() + 1e-4)
                        self.assertLessEqual(dr.top(), slot.top() + 1e-4)
                        self.assertGreaterEqual(dr.right(), slot.right() - 1e-4)
                        self.assertGreaterEqual(dr.bottom(), slot.bottom() - 1e-4)

    def test_pdf_export_landscape_dimensions_and_content(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "album"
            _make_sample_photo(root / "p1.jpg", (40, 110, 180), (245, 205, 90), (1200, 800))
            _make_sample_photo(root / "p2.jpg", (55, 130, 80), (235, 120, 95), (800, 1200))
            _make_sample_photo(root / "p3.jpg", (150, 75, 100), (240, 235, 160), (1000, 1000))

            fmt = BookFormat(name="A4 Landscape", page_width_mm=297.0, page_height_mm=210.0)
            proj = AlbumProject.create_new(root, "Summer Memories", fmt)
            proj.photos[0].caption = "Sunrise over the valley"
            proj.photos[1].caption = "Garden harvest"
            proj.photos[2].caption = "Evening bonfire"

            # Page 1: Feature Left + 2
            p0 = proj.pages[0]
            p0.set_template("feature_left_two_right")
            p0.title = "Chapter 1 — Family & Farm"
            p0.slots[0].photo_rel_path = "p1.jpg"
            p0.slots[0].show_caption = True
            p0.slots[0].zoom = 1.35
            p0.slots[0].pan_x = 0.25
            p0.slots[1].photo_rel_path = "p2.jpg"
            p0.slots[1].show_caption = True
            p0.slots[2].photo_rel_path = "p3.jpg"
            p0.slots[2].show_caption = False

            # Page 2: Single Classic
            p1 = proj.add_page("single_classic", title="Favorite Moment")
            p1.slots[0].photo_rel_path = "p1.jpg"
            p1.slots[0].show_caption = True

            out_pdf = Path(td) / "book_a4_landscape.pdf"
            progress_calls: list[tuple[int, int]] = []
            PdfExporter.export(
                proj,
                ExportOptions(output_path=out_pdf, dpi=150, bleed_mm=0.0),
                progress_cb=lambda done, total: (progress_calls.append((done, total)) or True),
            )

            self.assertTrue(out_pdf.is_file())
            self.assertGreater(out_pdf.stat().st_size, 5000)
            self.assertEqual(progress_calls, [(1, 2), (2, 2)])

            # Verify physical PDF dimensions & page count with pdfinfo!
            info = subprocess.check_output(["pdfinfo", str(out_pdf)], text=True)
            self.assertIn("Pages:", info)
            m_pages = re.search(r"Pages:\s+(\d+)", info)
            self.assertIsNotNone(m_pages)
            self.assertEqual(int(m_pages.group(1)), 2)

            m_size = re.search(r"Page size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", info)
            self.assertIsNotNone(m_size)
            w_pts = float(m_size.group(1))
            h_pts = float(m_size.group(2))
            # A4 Landscape: 297 mm = 841.89 pts, 210 mm = 595.28 pts
            self.assertAlmostEqual(w_pts, 297.0 * 72.0 / 25.4, delta=2.0)
            self.assertAlmostEqual(h_pts, 210.0 * 72.0 / 25.4, delta=2.0)

            # Rasterize page 1 with pdftoppm to verify actual pixels are rendered
            png_prefix = Path(td) / "rendered"
            subprocess.check_call(["pdftoppm", "-png", "-r", "72", str(out_pdf), str(png_prefix)])
            p1_png = Path(td) / "rendered-1.png"
            self.assertTrue(p1_png.is_file())
            with Image.open(p1_png) as rendered:
                self.assertGreater(rendered.width, rendered.height)
                # Ensure page is not blank white (has diverse photo/text colors)
                extrema = rendered.convert("RGB").getextrema()
                self.assertTrue(any(lo < 200 for lo, _hi in extrema))

    def test_pdf_export_square_with_bleed_and_crop_marks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "sq"
            _make_sample_photo(root / "photo.jpg", (90, 60, 140), (220, 180, 100))
            fmt = BookFormat(name='10x10 Square', page_width_mm=254.0, page_height_mm=254.0, bleed_mm=3.0)
            proj = AlbumProject.create_new(root, "Square Book", fmt)
            proj.pages[0].slots[0].photo_rel_path = "photo.jpg"

            out_pdf = Path(td) / "square_bleed.pdf"
            PdfExporter.export(
                proj,
                ExportOptions(output_path=out_pdf, dpi=150, bleed_mm=3.0, draw_crop_marks=True),
            )
            info = subprocess.check_output(["pdfinfo", str(out_pdf)], text=True)
            m_size = re.search(r"Page size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", info)
            self.assertIsNotNone(m_size)
            # 254 + 2*(3 + 6) = 272 mm
            expected_pts = 272.0 * 72.0 / 25.4
            self.assertAlmostEqual(float(m_size.group(1)), expected_pts, delta=2.0)
            self.assertAlmostEqual(float(m_size.group(2)), expected_pts, delta=2.0)

            # PdfExporter must refuse to overwrite source images or PhotoBook.json
            with self.assertRaises(ValueError):
                PdfExporter.export(proj, ExportOptions(output_path=root / "photo.jpg", dpi=150))
            with self.assertRaises(ValueError):
                PdfExporter.export(proj, ExportOptions(output_path=root / "PhotoBook.json", dpi=150))


if __name__ == "__main__":
    unittest.main()
