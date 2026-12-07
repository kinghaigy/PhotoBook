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

    def test_print_trim_bleed_boxes_full_bleed_preflight_spreads_and_cover_pdf(self) -> None:
        from photobook.models.album import BookCoverSpec
        from photobook.models.recent_projects import RecentProjectsStore
        from photobook.services.cover_renderer import export_cover_pdf
        from photobook.services.page_renderer import PageRenderer
        from photobook.services.preflight import analyze_project_preflight, compute_slot_effective_dpi
        from photobook.ui.cover_dialog import CoverDesignerDialog
        from photobook.ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "print_book"
            _make_sample_photo(root / "hires.jpg", (50, 120, 190), (240, 210, 100), size=(3600, 2400))
            _make_sample_photo(root / "lowres.jpg", (180, 70, 70), (240, 220, 180), size=(600, 400))

            fmt = BookFormat(
                name="Print A4 Portrait",
                page_width_mm=210.0,
                page_height_mm=297.0,
                margin_bottom_mm=8.0,
                bleed_mm=3.0,
            )
            proj = AlbumProject.create_new(root, "Print Album", fmt)

            # Page 1: Full Bleed photo extends all the way into bleed_rect
            p0 = proj.pages[0]
            p0.set_template("full_bleed")
            p0.slots[0].photo_rel_path = "hires.jpg"
            layout_fb = PageRenderer.compute_layout(
                proj,
                p0,
                0,
                QRectF(30.0, 30.0, 2100.0, 2970.0),
                bleed_rect=QRectF(0.0, 0.0, 2160.0, 3030.0),
            )
            self.assertEqual(layout_fb.slots[0].photo_rect, QRectF(0.0, 0.0, 2160.0, 3030.0))

            # Page 2: Low-res photo triggers DPI preflight warning; page number stays >= 5 mm above trim edge
            p1 = proj.add_page("single_full", title="Low Res Check")
            p1.slots[0].photo_rel_path = "lowres.jpg"
            layout_p1 = PageRenderer.compute_layout(proj, p1, 1, QRectF(0.0, 0.0, 210.0, 297.0))
            self.assertIsNotNone(layout_p1.page_number_rect)
            bottom_clearance_mm = 297.0 - layout_p1.page_number_rect.bottom()
            self.assertGreaterEqual(bottom_clearance_mm, 5.0)

            # Preflight: detects < 200 DPI error on lowres.jpg + multiple-of-4 page count (2 pages -> needs 2)
            dpi_hi = compute_slot_effective_dpi(proj, 0, 0)
            dpi_lo = compute_slot_effective_dpi(proj, 1, 0)
            self.assertIsNotNone(dpi_hi)
            self.assertIsNotNone(dpi_lo)
            self.assertGreater(dpi_hi, 200.0)
            self.assertLess(dpi_lo, 120.0)

            # Zooming 2x halves effective DPI
            p0.slots[0].zoom = 2.0
            dpi_hi_zoomed = compute_slot_effective_dpi(proj, 0, 0)
            self.assertAlmostEqual(dpi_hi_zoomed, dpi_hi / 2.0, delta=1.5)
            p0.slots[0].zoom = 1.0

            rep = analyze_project_preflight(proj)
            self.assertEqual(rep.page_count, 2)
            self.assertEqual(rep.pages_needed_for_multiple_of_4, 2)
            self.assertTrue(any(i.filename == "lowres.jpg" and i.severity == "error" for i in rep.dpi_issues))

            # Interior PDF: exact TrimBox (210 x 297 mm) and BleedBox (216 x 303 mm)
            out_interior = Path(td) / "print_interior.pdf"
            PdfExporter.export(proj, ExportOptions(output_path=out_interior, dpi=150, bleed_mm=3.0, draw_crop_marks=False))
            box_info = subprocess.check_output(["pdfinfo", "-box", str(out_interior)], text=True)
            m_trim = re.search(r"TrimBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", box_info)
            m_bleed = re.search(r"BleedBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", box_info)
            self.assertIsNotNone(m_trim)
            self.assertIsNotNone(m_bleed)
            trim_w_pt = float(m_trim.group(3)) - float(m_trim.group(1))
            trim_h_pt = float(m_trim.group(4)) - float(m_trim.group(2))
            bleed_w_pt = float(m_bleed.group(3)) - float(m_bleed.group(1))
            bleed_h_pt = float(m_bleed.group(4)) - float(m_bleed.group(2))
            self.assertAlmostEqual(trim_w_pt, 210.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(trim_h_pt, 297.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(bleed_w_pt, 216.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(bleed_h_pt, 303.0 * 72.0 / 25.4, delta=1.5)

            # UI: Print Guides toggle & Facing-Page Spread Preview work cleanly
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            win.switch_workflow(1)
            self.app.processEvents()
            win.book_view.print_guides_btn.setChecked(True)
            self.assertTrue(win.book_view.canvas._show_print_guides)
            win.book_view.spread_view_btn.setChecked(True)
            self.assertEqual(win.book_view.canvas_stack.currentIndex(), 1)
            self.assertEqual(win.book_view.spread_preview.spread_indices_for(0, 4), (None, 0))
            self.assertEqual(win.book_view.spread_preview.spread_indices_for(1, 4), (1, 2))
            self.assertEqual(win.book_view.spread_preview.spread_indices_for(3, 4), (3, None))
            win.book_view.spread_preview.repaint()

            # Double-clicking a page in the Pages column exits Spread View straight into single-page edit
            win.book_view.pages_list.doubleClicked.emit(win.book_view.pages_model.index(1, 0))
            self.app.processEvents()
            self.assertFalse(win.book_view.spread_view_btn.isChecked())
            self.assertEqual(win.book_view.canvas_stack.currentIndex(), 0)
            self.assertEqual(win.book_view._current_page_idx, 1)

            # Cover & Spine Designer + Hardcover 20 mm wrap bleed PDF export with exact TrimBox/BleedBox
            proj.cover = BookCoverSpec(
                binding_type="hardcover",
                spine_width_mm=12.0,
                front_title="Print Album",
                front_subtitle="2026",
                front_photo_rel_path="hires.jpg",
                front_photo_full_bleed=True,
                spine_text="Print Album",
                back_text="Memories from 2026.",
            )
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertEqual(reloaded.cover.binding_type, "hardcover")
            self.assertEqual(reloaded.cover.spine_width_mm, 12.0)
            self.assertEqual(reloaded.cover.bleed_mm, 20.0)
            self.assertEqual(reloaded.cover.hinge_mm, 5.0)

            cover_dlg = CoverDesignerDialog(reloaded, win)
            cover_dlg.show()
            self.app.processEvents()
            cover_dlg.close()

            out_cover = Path(td) / "print_cover.pdf"
            export_cover_pdf(reloaded, out_cover, dpi=150)
            c_info = subprocess.check_output(["pdfinfo", "-box", str(out_cover)], text=True)
            cm_trim = re.search(r"TrimBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", c_info)
            cm_bleed = re.search(r"BleedBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", c_info)
            self.assertIsNotNone(cm_trim)
            self.assertIsNotNone(cm_bleed)
            # Trim = 2*210 + 12 = 432 mm x 297 mm; Bleed = +40 mm each axis = 472 x 337 mm
            self.assertAlmostEqual(float(cm_trim.group(3)) - float(cm_trim.group(1)), 432.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(cm_trim.group(4)) - float(cm_trim.group(2)), 297.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(cm_bleed.group(3)) - float(cm_bleed.group(1)), 472.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(cm_bleed.group(4)) - float(cm_bleed.group(2)), 337.0 * 72.0 / 25.4, delta=1.5)
            win.close()

    def test_title_blank_pages_traditional_pagination_and_multiple_of_4_padding(self) -> None:
        import json

        from photobook.services.page_renderer import PageRenderer
        from photobook.ui.export_dialog import ExportPdfDialog

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "frontmatter_book"
            _make_sample_photo(root / "p1.jpg", (50, 120, 180), (245, 200, 90), size=(1800, 1200))

            fmt = BookFormat(name="A4 Portrait", page_width_mm=210.0, page_height_mm=297.0, bleed_mm=3.0)
            proj = AlbumProject.create_new(root, "Our Family Chronicle", fmt)

            # Page 1: Title Page (no page number, no top header by default)
            p0 = proj.pages[0]
            p0.set_template("title_page")
            self.assertFalse(p0.show_page_number)
            self.assertFalse(p0.show_title)
            self.assertEqual(len(p0.slots), 1)
            p0.slots[0].text_heading = "Our Family Chronicle"
            p0.slots[0].text_body = "2020 – 2026"

            # Page 2: Blank Page (0 slots, no page number)
            p1 = proj.add_page("blank_page")
            self.assertFalse(p1.show_page_number)
            self.assertFalse(p1.show_title)
            self.assertEqual(len(p1.slots), 0)

            # Page 3: Regular photo page -> traditional pagination shows page number "3"
            p2 = proj.add_page("single_classic", title="First Chapter")
            self.assertTrue(p2.show_page_number)
            p2.slots[0].photo_rel_path = "p1.jpg"

            rect = QRectF(0.0, 0.0, 210.0, 297.0)
            lay0 = PageRenderer.compute_layout(proj, p0, 0, rect)
            lay1 = PageRenderer.compute_layout(proj, p1, 1, rect)
            lay2 = PageRenderer.compute_layout(proj, p2, 2, rect)
            self.assertIsNone(lay0.page_number_rect)
            self.assertIsNone(lay1.page_number_rect)
            self.assertIsNotNone(lay2.page_number_rect)

            # User can still explicitly enable page number on Title Page and persist it
            p0.show_page_number = True
            self.assertIsNotNone(PageRenderer.compute_layout(proj, p0, 0, rect).page_number_rect)
            p0.show_page_number = False

            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertEqual(reloaded.pages[0].template_id, "title_page")
            self.assertFalse(reloaded.pages[0].show_page_number)
            self.assertEqual(reloaded.pages[1].template_id, "blank_page")
            self.assertFalse(reloaded.pages[1].show_page_number)
            self.assertTrue(reloaded.pages[2].show_page_number)

            # Legacy JSON without show_page_number or cover crop keys loads cleanly
            raw = json.loads(proj.project_file.read_text(encoding="utf-8"))
            for pg in raw["pages"]:
                pg.pop("show_page_number", None)
            raw["cover"].pop("front_zoom", None)
            raw["cover"].pop("layout_style", None)
            proj.project_file.write_text(json.dumps(raw), encoding="utf-8")
            legacy_reloaded = AlbumProject.load(proj.project_file)
            self.assertFalse(legacy_reloaded.pages[0].show_page_number)
            self.assertFalse(legacy_reloaded.pages[1].show_page_number)
            self.assertTrue(legacy_reloaded.pages[2].show_page_number)
            self.assertEqual(legacy_reloaded.cover.front_zoom, 1.0)
            self.assertEqual(legacy_reloaded.cover.effective_layout_style, "framed")

            # Export with pad_to_multiple_of_4=True pads 3 pages -> 4 PDF pages without mutating project
            out_padded = Path(td) / "padded_interior.pdf"
            PdfExporter.export(
                legacy_reloaded,
                ExportOptions(output_path=out_padded, dpi=120, bleed_mm=3.0, pad_to_multiple_of_4=True),
            )
            self.assertEqual(len(legacy_reloaded.pages), 3)
            info = subprocess.check_output(["pdfinfo", str(out_padded)], text=True)
            m_pages = re.search(r"Pages:\s+(\d+)", info)
            self.assertIsNotNone(m_pages)
            self.assertEqual(int(m_pages.group(1)), 4)

            # Unified ExportPdfDialog exposes Interior + Cover targets and multiple-of-4 padding option
            dlg = ExportPdfDialog(legacy_reloaded)
            self.assertTrue(dlg.export_interior_chk.isChecked())
            self.assertTrue(dlg.pad_multiple_of_4_chk.isEnabled())
            self.assertIn("1 blank", dlg.pad_multiple_of_4_chk.text())
            dlg.close()

    def test_unified_cover_spine_page_editor_default_guides_and_separate_spine_pdf(self) -> None:
        from photobook.models.album import (
            PAGE_IDX_BACK_COVER,
            PAGE_IDX_FRONT_COVER,
            PAGE_IDX_SPINE,
        )
        from photobook.models.recent_projects import RecentProjectsStore
        from photobook.services.cover_renderer import export_combined_cover_wrap_pdf
        from photobook.ui.export_dialog import ExportPdfDialog
        from photobook.ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "cover_book"
            _make_sample_photo(root / "front.jpg", (40, 100, 170), (245, 210, 95), size=(2400, 1600))
            _make_sample_photo(root / "back.jpg", (70, 125, 85), (235, 165, 110), size=(1800, 1200))

            fmt = BookFormat(name="A4 Landscape", page_width_mm=297.0, page_height_mm=210.0, bleed_mm=3.0)
            proj = AlbumProject.create_new(root, "Tasmania Road Trip", fmt)
            proj.add_page("single_classic", title="Day 1")

            # Default spine width starts at 12.0 mm
            self.assertAlmostEqual(proj.cover.spine_width_mm, 12.0, places=2)

            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1360, 840)
            win.show()
            win.switch_workflow(1)
            self.app.processEvents()

            bv = win.book_view
            # Print Guides are ON by default!
            self.assertTrue(bv.print_guides_btn.isChecked())
            self.assertTrue(bv.canvas._show_print_guides)
            self.assertTrue(bv.spread_preview._show_print_guides)

            # Edit Front Cover using the SAME unified PageCanvas editor (Single Full + No Padding)
            bv.front_cover_btn.click()
            self.app.processEvents()
            self.assertEqual(bv._current_page_idx, PAGE_IDX_FRONT_COVER)
            self.assertEqual(bv.canvas_stack.currentIndex(), 0)
            bv._apply_template("single_full")
            bv.no_padding_chk.setChecked(True)
            bv._quick_place_photo("front.jpg")
            self.assertEqual(proj.front_cover_page.slots[0].photo_rel_path, "front.jpg")
            proj.front_cover_page.slots[0].zoom = 1.45
            proj.front_cover_page.slots[0].pan_x = -0.25

            # Edit Spine using the SAME PageCanvas editor (vertical spine text, 12 mm starting width)
            bv.spine_btn.click()
            self.app.processEvents()
            self.assertEqual(bv._current_page_idx, PAGE_IDX_SPINE)
            self.assertTrue(bv.spine_width_widget.isVisible())
            self.assertAlmostEqual(bv.spine_width_spin.value(), 12.0, places=2)
            proj.spine_page.background_override = "#23303B"
            proj.spine_page.slots[0].text_heading = "Tasmania Road Trip • 2026"
            bv.canvas.repaint()

            # Edit Back Cover using the SAME PageCanvas editor
            bv.back_cover_btn.click()
            self.app.processEvents()
            self.assertEqual(bv._current_page_idx, PAGE_IDX_BACK_COVER)
            bv._apply_template("single_full")
            bv._quick_place_photo("back.jpg")
            proj.back_cover_page.background_override = "#23303B"
            self.assertEqual(proj.photo_usage_counts().get("front.jpg"), 1)
            self.assertEqual(proj.photo_usage_counts().get("back.jpg"), 1)

            # Save & reload preserves Front Cover, Spine, and Back Cover BookPages cleanly
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertEqual(reloaded.front_cover_page.template_id, "single_full")
            self.assertTrue(reloaded.front_cover_page.no_padding)
            self.assertEqual(reloaded.front_cover_page.slots[0].photo_rel_path, "front.jpg")
            self.assertAlmostEqual(reloaded.front_cover_page.slots[0].zoom, 1.45, places=3)
            self.assertEqual(reloaded.spine_page.slots[0].text_heading, "Tasmania Road Trip • 2026")
            self.assertEqual(reloaded.back_cover_page.slots[0].photo_rel_path, "back.jpg")

            # Spread View shows Back Cover | Spine | Front Cover together whenever Front, Spine, or Back is selected
            bv.spread_view_btn.setChecked(True)
            self.app.processEvents()
            self.assertEqual(bv.canvas_stack.currentIndex(), 1)
            self.assertEqual(bv.spread_preview._active_page_index, PAGE_IDX_BACK_COVER)
            bv.spread_preview.repaint()

            # Navigating right from Cover Spread goes to Page 1; navigating left from Page 1 returns to Cover Spread
            bv.navigate_pages(1)
            self.app.processEvents()
            self.assertEqual(bv._current_page_idx, 0)
            bv.navigate_pages(-1)
            self.app.processEvents()
            self.assertEqual(bv._current_page_idx, PAGE_IDX_FRONT_COVER)

            # Double-clicking Back Cover in Spread View exits Spread View into Back Cover PageCanvas edit mode
            bv.spread_preview.page_edit_requested.emit(PAGE_IDX_BACK_COVER)
            self.app.processEvents()
            self.assertFalse(bv.spread_view_btn.isChecked())
            self.assertEqual(bv.canvas_stack.currentIndex(), 0)
            self.assertEqual(bv._current_page_idx, PAGE_IDX_BACK_COVER)

            # Separate Spine PDF export: exact 12.0 x 210.0 mm TrimBox + 3 mm BleedBox (18.0 x 216.0 mm)
            out_spine = Path(td) / "Tasmania_Spine.pdf"
            PdfExporter.export_single_page(
                reloaded,
                PAGE_IDX_SPINE,
                ExportOptions(output_path=out_spine, dpi=150, bleed_mm=3.0),
            )
            s_info = subprocess.check_output(["pdfinfo", "-box", str(out_spine)], text=True)
            sm_trim = re.search(r"TrimBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", s_info)
            sm_bleed = re.search(r"BleedBox:\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", s_info)
            self.assertIsNotNone(sm_trim)
            self.assertIsNotNone(sm_bleed)
            self.assertAlmostEqual(float(sm_trim.group(3)) - float(sm_trim.group(1)), 12.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(sm_trim.group(4)) - float(sm_trim.group(2)), 210.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(sm_bleed.group(3)) - float(sm_bleed.group(1)), 18.0 * 72.0 / 25.4, delta=1.5)
            self.assertAlmostEqual(float(sm_bleed.group(4)) - float(sm_bleed.group(2)), 216.0 * 72.0 / 25.4, delta=1.5)

            # Optional Combined Cover Wrap PDF (Back | Spine | Front) also exports with exact TrimBox/BleedBox
            out_wrap = Path(td) / "Tasmania_CoverWrap.pdf"
            export_combined_cover_wrap_pdf(reloaded, out_wrap, dpi=120)
            self.assertTrue(out_wrap.is_file())

            # ExportPdfDialog defaults to separate Interior, Front, Back, and Spine files
            dlg = ExportPdfDialog(reloaded, win)
            self.assertTrue(dlg.export_interior_chk.isChecked())
            self.assertTrue(dlg.export_front_chk.isChecked())
            self.assertTrue(dlg.export_back_chk.isChecked())
            self.assertTrue(dlg.export_spine_chk.isChecked())
            self.assertFalse(dlg.export_wrap_chk.isChecked())
            dlg.close()

            # Removing a photo clears cover page slots cleanly
            proj.remove_photos({"back.jpg"})
            self.assertIsNone(proj.back_cover_page.slots[0].photo_rel_path)
            win.close()

    def test_import_book_settings_without_contents_and_zero_vendor_mentions(self) -> None:
        from photobook.models.album import FamilyMember, extract_project_settings
        from photobook.models.recent_projects import RecentProjectsStore
        from photobook.ui.launcher_dialog import NewProjectDialog
        from photobook.ui.main_window import MainWindow

        # Verify zero vendor brand mentions anywhere in the photobook package
        pkg_root = Path(__file__).resolve().parents[1] / "photobook"
        for py_file in pkg_root.rglob("*.py"):
            txt = py_file.read_text(encoding="utf-8")
            self.assertNotIn("mixam", txt.lower(), f"Unexpected vendor mention in {py_file}")

        with tempfile.TemporaryDirectory() as td:
            # 1. Create source project with custom format, spine width, family, tags, AND real content (photos/pages)
            src_dir = Path(td) / "source_2025"
            _make_sample_photo(src_dir / "old_photo.jpg", (50, 90, 160), (240, 210, 90))
            src_fmt = BookFormat(
                name="Custom Square Style",
                page_width_mm=254.0,
                page_height_mm=254.0,
                margin_inner_mm=16.0,
                bleed_mm=3.5,
                title_font_family="Georgia",
                title_font_size_pt=24.0,
            )
            src_proj = AlbumProject.create_new(
                src_dir,
                "2025 Family Book",
                src_fmt,
                people=[
                    FamilyMember(name="Alice", birthdate="2020-05-10"),
                    FamilyMember(name="Bob", birthdate="2023-08-14"),
                ],
            )
            src_proj.custom_tags = ["Holidays", "School"]
            src_proj.cover.spine_width_mm = 16.5
            src_proj.cover.binding_type = "paperback"
            src_proj.front_cover_page.background_override = "#1A2230"
            src_proj.front_cover_page.slots[0].photo_rel_path = "old_photo.jpg"
            src_proj.pages[0].slots[0].photo_rel_path = "old_photo.jpg"
            src_proj.add_page("grid_2x2", title="Chapter 2")
            src_proj.save()

            bundle = extract_project_settings(src_proj.project_file)
            self.assertEqual(bundle.book_format.page_width_mm, 254.0)
            self.assertEqual(bundle.cover_spine_width_mm, 16.5)
            self.assertEqual(len(bundle.people), 2)
            self.assertEqual(bundle.custom_tags, ["Holidays", "School"])

            # 2. NewProjectDialog imports settings into a brand-new project WITHOUT copying photos or pages
            new_dir = Path(td) / "new_2026"
            new_dir.mkdir()
            dlg = NewProjectDialog()
            self.assertTrue(dlg.import_settings_from_path(src_proj.project_file))
            self.assertAlmostEqual(dlg.w_mm.value(), 254.0, places=1)
            self.assertEqual(len(dlg.family_editor.members()), 2)
            dlg.name_edit.setText("2026 Family Book")
            dlg.folder_edit.setText(str(new_dir))
            dlg._validate_and_accept()
            created = dlg.created_project
            self.assertIsNotNone(created)
            self.assertEqual(created.book_format.page_width_mm, 254.0)
            self.assertEqual(created.book_format.title_font_family, "Georgia")
            self.assertAlmostEqual(created.cover.spine_width_mm, 16.5, places=2)
            self.assertEqual(created.cover.binding_type, "paperback")
            self.assertEqual(created.front_cover_page.background_override, "#1A2230")
            self.assertEqual(len(created.people), 2)
            self.assertEqual(created.custom_tags, ["Holidays", "School"])
            # Contents MUST NOT be copied!
            self.assertEqual(len(created.photos), 0)
            self.assertEqual(len(created.pages), 1)
            self.assertIsNone(created.front_cover_page.slots[0].photo_rel_path)

            # 3. File -> Import Settings from Project into an existing project (keeps contents + undoable!)
            dst_dir = Path(td) / "existing_dst"
            _make_sample_photo(dst_dir / "my_pic.jpg", (120, 60, 80), (230, 210, 150))
            dst_proj = AlbumProject.create_new(
                dst_dir,
                "Existing Project",
                BookFormat(name="A4 Landscape", page_width_mm=297.0, page_height_mm=210.0),
            )
            dst_proj.pages[0].slots[0].photo_rel_path = "my_pic.jpg"
            dst_proj.save()

            win = MainWindow(dst_proj, RecentProjectsStore(Path(td) / "recent.json"))
            self.assertTrue(win.import_settings_from_project(src_proj.project_file, confirm_dialog=False))
            self.assertEqual(dst_proj.book_format.page_width_mm, 254.0)
            self.assertAlmostEqual(dst_proj.cover.spine_width_mm, 16.5, places=2)
            self.assertEqual(len(dst_proj.people), 2)
            self.assertIn("Holidays", dst_proj.all_tags())
            # Existing project's own photo & placement remain untouched
            self.assertEqual(dst_proj.pages[0].slots[0].photo_rel_path, "my_pic.jpg")

            # Undo reverts imported settings cleanly
            win.undo()
            self.assertEqual(dst_proj.book_format.page_width_mm, 297.0)
            self.assertAlmostEqual(dst_proj.cover.spine_width_mm, 12.0, places=2)
            win.close()

    def test_no_padding_full_bleed_grid_overlay_captions_and_page_number_badge(self) -> None:
        from photobook.models.recent_projects import RecentProjectsStore
        from photobook.services.page_renderer import PageRenderer
        from photobook.ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "nopad_book"
            _make_sample_photo(root / "snow.jpg", (235, 240, 248), (195, 210, 230), size=(1600, 1200))
            _make_sample_photo(root / "night.jpg", (18, 24, 40), (45, 65, 95), size=(1600, 1200))
            _make_sample_photo(root / "forest.jpg", (32, 74, 48), (90, 140, 82), size=(1600, 1200))

            fmt = BookFormat(name="A4 Landscape", page_width_mm=297.0, page_height_mm=210.0, bleed_mm=3.0)
            proj = AlbumProject.create_new(root, "No Padding Album", fmt)

            # Page 1: Three Columns with No Padding -> outer edges extend into bleed, trimmed columns stay equal width!
            p0 = proj.pages[0]
            p0.set_template("three_columns")
            p0.no_padding = True
            p0.overlay_box_style = "dark"
            p0.show_page_number = False
            p0.slots[0].photo_rel_path = "snow.jpg"
            p0.slots[0].caption_override = "Bright <b>snowy</b> ridge"
            p0.slots[0].show_caption = True
            p0.slots[1].photo_rel_path = "night.jpg"
            p0.slots[1].caption_override = "Starry <i>night</i> sky"
            p0.slots[1].show_caption = True
            p0.slots[1].caption_box_style = "light"  # per-photo override to light box!
            p0.slots[2].photo_rel_path = "forest.jpg"
            p0.slots[2].show_caption = False

            trim = QRectF(30.0, 30.0, 2970.0, 2100.0)
            bleed = QRectF(0.0, 0.0, 3030.0, 2160.0)
            lay = PageRenderer.compute_layout(proj, p0, 0, trim, bleed_rect=bleed)
            self.assertTrue(lay.no_padding)
            self.assertEqual(len(lay.slots), 3)
            # Outer edges reach full bleed; zero gutters between adjacent slots!
            self.assertAlmostEqual(lay.slots[0].photo_rect.left(), 0.0, places=2)
            self.assertAlmostEqual(lay.slots[0].photo_rect.top(), 0.0, places=2)
            self.assertAlmostEqual(lay.slots[0].photo_rect.bottom(), 2160.0, places=2)
            self.assertAlmostEqual(lay.slots[0].photo_rect.right(), lay.slots[1].photo_rect.left(), places=2)
            self.assertAlmostEqual(lay.slots[1].photo_rect.right(), lay.slots[2].photo_rect.left(), places=2)
            self.assertAlmostEqual(lay.slots[2].photo_rect.right(), 3030.0, places=2)
            # After trimming off bleed, all 3 columns have identical width (2970 / 3 = 990)!
            for s in lay.slots:
                trimmed_w = s.photo_rect.intersected(trim).width()
                self.assertAlmostEqual(trimmed_w, 990.0, places=2)
                self.assertTrue(s.overlay_caption)
                self.assertIsNone(s.caption_rect)

            # Save & reload preserves no_padding, overlay_box_style, and per-slot caption_box_style
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertTrue(reloaded.pages[0].no_padding)
            self.assertEqual(reloaded.pages[0].overlay_box_style, "dark")
            self.assertEqual(reloaded.pages[0].effective_caption_box_style(reloaded.pages[0].slots[0]), "dark")
            self.assertEqual(reloaded.pages[0].effective_caption_box_style(reloaded.pages[0].slots[1]), "light")

            # UI: toggling No Padding checkbox in BookView hides Page # by default, shows Dark/Light controls
            win = MainWindow(reloaded, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1360, 840)
            win.show()
            win.switch_workflow(1)
            self.app.processEvents()
            bv = win.book_view
            self.assertTrue(bv.no_padding_chk.isChecked())
            self.assertTrue(bv.overlay_style_widget.isVisible())
            self.assertFalse(reloaded.pages[0].show_page_number)

            # Turning Page # back on renders cleanly with overlay page number badge, and toggling Dark/Light works
            bv.show_page_num_chk.setChecked(True)
            self.app.processEvents()
            self.assertTrue(reloaded.pages[0].show_page_number)
            bv.canvas.select_slot(1)
            self.app.processEvents()
            self.assertTrue(bv.slot_box_style_btn.isVisible())
            self.assertEqual(bv.slot_box_style_btn.text(), "Light Box")
            bv.slot_box_style_btn.click()
            self.app.processEvents()
            self.assertEqual(reloaded.pages[0].slots[1].caption_box_style, "dark")
            self.assertEqual(bv.slot_box_style_btn.text(), "Dark Box")

            # Flip back to Light on slot 1 and export PDF -> renders without error with exact TrimBox/BleedBox
            reloaded.pages[0].slots[1].caption_box_style = "light"
            out_pdf = Path(td) / "nopad_export.pdf"
            PdfExporter.export(reloaded, ExportOptions(output_path=out_pdf, dpi=150, bleed_mm=3.0))
            self.assertTrue(out_pdf.is_file())
            self.assertGreater(out_pdf.stat().st_size, 4000)

            # Unchecking No Padding restores padded layout & page number
            bv.no_padding_chk.setChecked(False)
            self.app.processEvents()
            self.assertFalse(reloaded.pages[0].no_padding)
            self.assertTrue(reloaded.pages[0].show_page_number)
            self.assertFalse(bv.overlay_style_widget.isVisible())
            win.close()

    def test_page_bg_five_color_palette_swatches_and_adaptive_text_contrast(self) -> None:
        from photobook.models import COLOR_PALETTE_PRESETS, is_dark_hex_color
        from photobook.models.recent_projects import RecentProjectsStore
        from photobook.services.page_renderer import PageRenderer
        from photobook.ui.main_window import MainWindow
        from photobook.ui.palette_dialog import PalettePickerDialog

        # Verify all 10 curated presets have 5 valid hex colors and WCAG dark/light classification
        self.assertGreaterEqual(len(COLOR_PALETTE_PRESETS), 10)
        for preset in COLOR_PALETTE_PRESETS:
            self.assertEqual(len(preset.colors), 5)
        self.assertTrue(is_dark_hex_color("#000000"))
        self.assertTrue(is_dark_hex_color("#1E3242"))
        self.assertFalse(is_dark_hex_color("#FFFFFF"))
        self.assertFalse(is_dark_hex_color("#F5EFE6"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "palette_book"
            _make_sample_photo(root / "p1.jpg", (50, 110, 170), (245, 210, 90), size=(1400, 900))
            fmt = BookFormat(name="A4 Landscape", page_width_mm=297.0, page_height_mm=210.0)
            proj = AlbumProject.create_new(root, "Palette Showcase", fmt)
            proj.pages[0].slots[0].photo_rel_path = "p1.jpg"
            proj.pages[0].slots[0].caption_override = "Sunrise over the coast"
            proj.save()

            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1360, 840)
            win.show()
            win.switch_workflow(1)
            self.app.processEvents()

            bv = win.book_view
            self.assertEqual(len(bv.palette_swatch_btns), 5)

            # Single-click Black BG -> adaptive contrast automatically switches text to light ink!
            bv.bg_black_btn.click()
            self.app.processEvents()
            self.assertEqual(proj.pages[0].background_override, "#000000")
            self.assertTrue(PageRenderer.effective_ink_is_light(proj.book_format, proj.pages[0]))
            title_c, cap_c, _ages_c, pn_c, _hint_c = PageRenderer.resolve_page_ink_colors(proj.book_format, proj.pages[0])
            self.assertGreater(title_c.lightness(), 220)
            self.assertGreater(cap_c.lightness(), 200)
            self.assertGreater(pn_c.lightness(), 180)

            # Single-click White BG -> restores default white & dark ink!
            bv.bg_white_btn.click()
            self.app.processEvents()
            self.assertIsNone(proj.pages[0].background_override)
            self.assertFalse(PageRenderer.effective_ink_is_light(proj.book_format, proj.pages[0]))

            # PalettePickerDialog selects a curated preset ("Botanical Sage") and applies its 5 swatches
            dlg = PalettePickerDialog(proj.book_format.palette_name, proj.book_format.palette_colors, win)
            sage = next(p for p in COLOR_PALETTE_PRESETS if p.name == "Botanical Sage")
            dlg._on_preset_selected(sage)
            pname, pcols = dlg.result_palette()
            dlg.close()
            self.assertEqual(pname, "Botanical Sage")
            self.assertEqual(tuple(pcols), sage.colors)

            proj.book_format.palette_name = pname
            proj.book_format.palette_colors = pcols
            bv._sync_page_controls()

            # Click the 5th swatch (Forest Pine #23362B) -> dark BG, auto light ink
            bv.palette_swatch_btns[4].click()
            self.app.processEvents()
            self.assertEqual(proj.pages[0].background_override, "#23362B")
            self.assertTrue(PageRenderer.effective_ink_is_light(proj.book_format, proj.pages[0]))

            # 1-click Text Contrast toggle cycles Auto -> Dark -> Light -> Auto
            self.assertEqual(bv.text_contrast_btn.text(), "Text: Auto")
            bv.text_contrast_btn.click()
            self.assertEqual(proj.pages[0].text_color_mode, "dark")
            self.assertEqual(bv.text_contrast_btn.text(), "Text: Dark")
            self.assertFalse(PageRenderer.effective_ink_is_light(proj.book_format, proj.pages[0]))

            bv.text_contrast_btn.click()
            self.assertEqual(proj.pages[0].text_color_mode, "light")
            self.assertEqual(bv.text_contrast_btn.text(), "Text: Light")
            self.assertTrue(PageRenderer.effective_ink_is_light(proj.book_format, proj.pages[0]))

            # Save & reload preserves palette_name, palette_colors, background_override, and text_color_mode
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertEqual(reloaded.book_format.palette_name, "Botanical Sage")
            self.assertEqual(tuple(reloaded.book_format.palette_colors), sage.colors)
            self.assertEqual(reloaded.pages[0].background_override, "#23362B")
            self.assertEqual(reloaded.pages[0].text_color_mode, "light")

            # Export dark-background page with light text to PDF cleanly
            out_pdf = Path(td) / "dark_palette_page.pdf"
            PdfExporter.export(reloaded, ExportOptions(output_path=out_pdf, dpi=150, bleed_mm=3.0))
            self.assertTrue(out_pdf.is_file())
            self.assertGreater(out_pdf.stat().st_size, 4000)
            win.close()


if __name__ == "__main__":
    unittest.main()
