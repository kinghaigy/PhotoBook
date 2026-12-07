"""Offscreen PyQt6 integration tests covering all user workflows in PLAN.md."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw
from PyQt6.QtCore import QEvent, QItemSelectionModel, QMimeData, QPointF, Qt
from PyQt6.QtGui import QColor, QDropEvent, QKeyEvent, QMouseEvent, QPalette
from PyQt6.QtWidgets import QApplication

from photobook.models import AlbumProject, BookFormat, FamilyMember, RecentProjectsStore
from photobook.services import resolve_slot_ages_line
from photobook.ui.family_dialog import FamilyDialog
from photobook.ui.launcher_dialog import ProjectLauncherDialog
from photobook.ui.main_window import MainWindow
from photobook.ui.theme import apply_app_stylesheet


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_photo(path: Path, color: tuple[int, int, int], exif_date: str, size=(1200, 800)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, size[0] - 40, size[1] - 40], outline=(255, 255, 255), width=14)
    exif = img.getexif()
    exif[36867] = exif_date
    img.save(path, format="JPEG", exif=exif)


class TestUIWorkflows(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    def test_end_to_end_ui_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            album_dir = Path(td) / "yearbook"
            _make_photo(album_dir / "01_jan.jpg", (50, 120, 190), "2026:01:10 10:00:00", (1200, 800))
            _make_photo(album_dir / "02_mar.jpg", (70, 150, 80), "2026:03:22 15:30:00", (800, 1200))
            _make_photo(album_dir / "03_jul.jpg", (200, 130, 50), "2026:07:04 18:15:00", (1400, 800))
            _make_photo(album_dir / "04_oct.jpg", (160, 70, 90), "2026:10:12 08:45:00", (1000, 1000))

            proj = AlbumProject.create_new(album_dir, "2026 Family Yearbook", BookFormat())
            recent = RecentProjectsStore(Path(td) / "recent.json")
            recent.record_project(proj)

            # 1. Startup Launcher shows recent project
            launcher = ProjectLauncherDialog(recent)
            self.assertEqual(launcher.recent_list.count(), 1)
            launcher.close()

            # 2. MainWindow -> Organize View (Gallery multi-select, tags, include/exclude, filmstrip, caption)
            win = MainWindow(proj, recent)
            win.resize(1360, 860)
            win.show()
            self.app.processEvents()

            org = win.organize_view
            self.assertEqual(org.current_view_mode(), "grid")
            self.assertEqual(org.model.rowCount(), 4)

            # Multi-select first two photos and batch-tag "family"
            sm = org.grid_view.selectionModel()
            sm.clearSelection()
            sm.select(org.model.index(0, 0), QItemSelectionModel.SelectionFlag.Select)
            sm.select(org.model.index(1, 0), QItemSelectionModel.SelectionFlag.Select)
            self.app.processEvents()
            org.new_tag_edit.setText("family")
            org._add_new_tag_to_selection()
            self.assertTrue(proj.photos[0].has_tag("family"))
            self.assertTrue(proj.photos[1].has_tag("family"))

            # Tag third photo "farm", toggle fourth photo excluded via sliding switch / X toggle
            org._select_row(2)
            org.new_tag_edit.setText("farm")
            org._add_new_tag_to_selection()
            self.assertTrue(proj.photos[2].has_tag("farm"))

            # Default state is included (True)
            org._select_row(3)
            self.assertTrue(org.include_switch.isChecked())
            org.toggle_selected_included()
            self.assertFalse(proj.photos[3].included)
            self.assertFalse(org.include_switch.isChecked())
            # Toggling again re-includes, then exclude once more for rest of test
            org.toggle_selected_included()
            self.assertTrue(proj.photos[3].included)
            org.toggle_selected_included()
            self.assertFalse(proj.photos[3].included)

            # Multi-selecting an included + excluded photo displays mixed state on the sliding switch
            sm = org.grid_view.selectionModel()
            sm.clearSelection()
            sm.select(org.model.index(0, 0), QItemSelectionModel.SelectionFlag.Select)
            sm.select(org.model.index(3, 0), QItemSelectionModel.SelectionFlag.Select)
            self.app.processEvents()
            self.assertTrue(org.include_switch.is_mixed())

            # Switch to Filmstrip view on photo 0, edit caption, press Escape -> field loses focus so X works!
            org._select_row(0)
            org.set_view_mode("filmstrip")
            self.assertEqual(org.current_view_mode(), "filmstrip")
            org.caption_edit.setFocus()
            self.app.processEvents()
            org.caption_edit.setPlainText("First snow of the year")
            self.assertEqual(proj.photos[0].caption, "First snow of the year")

            # While typing in caption_edit, _shortcut_toggle_included must NOT toggle
            org._shortcut_toggle_included()
            self.assertTrue(proj.photos[0].included)

            # Pressing Escape inside caption_edit clears focus so hotkeys work again!
            esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(org.caption_edit, esc)
            self.app.processEvents()
            self.assertFalse(org.caption_edit.hasFocus())
            org._shortcut_toggle_included()
            self.assertFalse(proj.photos[0].included)
            org._shortcut_toggle_included()
            self.assertTrue(proj.photos[0].included)

            # 3. Switch to Book Designer
            win.switch_workflow(1)
            self.app.processEvents()
            book = win.book_view
            tray = book.photo_tray

            # Tray must contain ONLY included photos (3), strictly oldest first!
            self.assertEqual(tray.visible_photo_paths(), ["01_jan.jpg", "02_mar.jpg", "03_jul.jpg"])

            # Tag filtering in Tray
            tray.set_tag_filter("family")
            self.assertEqual(tray.visible_photo_paths(), ["01_jan.jpg", "02_mar.jpg"])
            tray.set_tag_filter("farm")
            self.assertEqual(tray.visible_photo_paths(), ["03_jul.jpg"])
            tray.set_tag_filter(None)
            self.assertEqual(tray.visible_photo_paths(), ["01_jan.jpg", "02_mar.jpg", "03_jul.jpg"])

            # Choose 2-up layout, set page title, place photos
            book._apply_template("two_side_by_side")
            book.page_title_edit.setText("Winter & Spring")
            book._on_title_edited("Winter & Spring")
            book.canvas.place_photo_in_slot(0, "01_jan.jpg")
            book.canvas.place_photo_in_slot(1, "02_mar.jpg")
            self.app.processEvents()

            # Hide Used is ON by default; placing photos automatically hides them from the strip!
            self.assertTrue(tray.hide_used_btn.isChecked())
            self.assertEqual(proj.photo_usage_counts(), {"01_jan.jpg": 1, "02_mar.jpg": 1})
            self.assertEqual(tray.visible_photo_paths(), ["03_jul.jpg"])

            # Unchecking Hide Used reveals all included photos again
            tray.set_hide_used(False)
            self.assertEqual(tray.visible_photo_paths(), ["01_jan.jpg", "02_mar.jpg", "03_jul.jpg"])
            tray.set_hide_used(True)

            # Dragging a photo from the page back onto the filmstrip removes it from the page & returns it to strip
            md = QMimeData()
            md.setData("application/x-photobook-slot", b"1")
            drop = QDropEvent(
                QPointF(20.0, 20.0),
                Qt.DropAction.MoveAction,
                md,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            tray.dropEvent(drop)
            self.app.processEvents()
            self.assertIsNone(proj.pages[0].slots[1].photo_rel_path)
            self.assertEqual(tray.visible_photo_paths(), ["02_mar.jpg", "03_jul.jpg"])
            # Place 02_mar.jpg back into slot 1 for the swap/crop tests below
            book.canvas.place_photo_in_slot(1, "02_mar.jpg")
            self.app.processEvents()

            # Toggle per-photo caption off on slot 0
            book.canvas.select_slot(0)
            book.slot_caption_chk.setChecked(False)
            self.assertFalse(proj.pages[0].slots[0].show_caption)

            # Swap slots 0 and 1
            proj.pages[0].swap_slots(0, 1)
            self.assertEqual(proj.pages[0].slots[0].photo_rel_path, "02_mar.jpg")
            self.assertEqual(proj.pages[0].slots[1].photo_rel_path, "01_jan.jpg")

            # Shift-click and drag on slot 1 (landscape photo in portrait-ish slot -> horizontal crop slack!)
            book.canvas.repaint()
            self.app.processEvents()
            geom1 = book.canvas._layout.slots[1]
            start_pt = geom1.photo_rect.center()
            drag_pt = QPointF(start_pt.x() + 30.0, start_pt.y())

            press = QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                start_pt,
                start_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ShiftModifier,
            )
            move = QMouseEvent(
                QMouseEvent.Type.MouseMove,
                drag_pt,
                drag_pt,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ShiftModifier,
            )
            release = QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                drag_pt,
                drag_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.ShiftModifier,
            )
            book.canvas.mousePressEvent(press)
            self.assertEqual(book.canvas.crop_slot_index(), 1)
            book.canvas.mouseMoveEvent(move)
            book.canvas.mouseReleaseEvent(release)
            self.assertGreater(proj.pages[0].slots[1].pan_x, 0.0)

            # Drag a corner resize handle on the active crop slot to zoom in
            rects = book.canvas._crop_draw_rect(1)
            self.assertIsNotNone(rects)
            br_handle = rects[1].bottomRight()
            br_out = QPointF(br_handle.x() + 35.0, br_handle.y() + 35.0)
            book.canvas.mousePressEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    br_handle,
                    br_handle,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            book.canvas.mouseMoveEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseMove,
                    br_out,
                    br_out,
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            book.canvas.mouseReleaseEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease,
                    br_out,
                    br_out,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertGreater(proj.pages[0].slots[1].zoom, 1.05)

            # Test Undo/Redo
            zoom_after = proj.pages[0].slots[1].zoom
            win.undo()
            self.assertAlmostEqual(proj.pages[0].slots[1].zoom, 1.0, places=2)
            win.redo()
            self.assertAlmostEqual(proj.pages[0].slots[1].zoom, zoom_after, places=2)

            # Test Light & Dark palette switching cleanly
            dark_pal = QPalette()
            dark_pal.setColor(QPalette.ColorRole.Window, QColor("#232629"))
            dark_pal.setColor(QPalette.ColorRole.Base, QColor("#1B1E20"))
            dark_pal.setColor(QPalette.ColorRole.WindowText, QColor("#EFF0F1"))
            dark_pal.setColor(QPalette.ColorRole.Highlight, QColor("#3DAEE9"))
            self.app.setPalette(dark_pal)
            apply_app_stylesheet(self.app)
            self.app.processEvents()

            # Test drag-and-drop page reordering in the Pages panel
            p_a = proj.pages[0]
            p_b = proj.add_page("single_full", title="Page B")
            p_c = proj.add_page("grid_2x2", title="Page C")
            book.pages_model.refresh()
            self.assertEqual([p.id for p in proj.pages], [p_a.id, p_b.id, p_c.id])

            # Drag Page 0 to the end (row=3) -> [B, C, A]
            md_drag = book.pages_model.mimeData([book.pages_model.index(0, 0)])
            self.assertTrue(
                book.pages_model.dropMimeData(md_drag, Qt.DropAction.MoveAction, 3, 0, book.pages_model.index(-1, -1))
            )
            self.assertEqual([p.id for p in proj.pages], [p_b.id, p_c.id, p_a.id])

            # Drag Page 2 (A) back to index 0 -> [A, B, C]
            md_drag2 = book.pages_model.mimeData([book.pages_model.index(2, 0)])
            self.assertTrue(
                book.pages_model.dropMimeData(md_drag2, Qt.DropAction.MoveAction, 0, 0, book.pages_model.index(-1, -1))
            )
            self.assertEqual([p.id for p in proj.pages], [p_a.id, p_b.id, p_c.id])

            self.assertTrue(win.save_project())
            win.close()

    def test_async_folder_scan_and_missing_photo_ui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            album_dir = Path(td) / "async_album"
            _make_photo(album_dir / "a.jpg", (40, 120, 180), "2026:01:01 09:00:00")
            _make_photo(album_dir / "b.jpg", (90, 160, 80), "2026:01:02 09:00:00")
            _make_photo(album_dir / "c.jpg", (180, 90, 70), "2026:01:03 09:00:00")

            # Create project without blocking scan (exact NewProjectDialog path)
            proj = AlbumProject.create_new(album_dir, "Async Test", BookFormat(), scan_now=False)
            self.assertEqual(len(proj.photos), 0)
            self.assertEqual(proj.project_file.name, "PhotoBook.json")

            recent = RecentProjectsStore(Path(td) / "recent.json")
            win = MainWindow(proj, recent)
            win.show()

            # Wait briefly for background FolderScannerWorker AND thumbnail pool to finish
            import time
            deadline = time.monotonic() + 5.0
            while (win._scan_active or win.image_cache.pending_count() > 0) and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)
            self.app.processEvents()

            self.assertFalse(win._scan_active)
            self.assertEqual(len(proj.photos), 3)
            self.assertIn("3", win.status_label.text())

            # Delete a source file and confirm UI flags missing photo cleanly without crashing
            (album_dir / "b.jpg").unlink()
            win._update_idle_status()
            self.assertTrue(win.missing_status_btn.isVisible())
            self.assertIn("1 missing", win.missing_status_btn.text())

            win._jump_to_missing_photos()
            self.app.processEvents()
            self.assertEqual(win.organize_view.model.rowCount(), 1)
            self.assertTrue(win.organize_view.missing_banner.isVisible())
            win.close()

    def test_hover_people_ages_popup_and_story_page_ui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            album_dir = Path(td) / "story_book"
            _make_photo(album_dir / "kids1.jpg", (60, 140, 190), "2026:07:15 10:00:00")
            _make_photo(album_dir / "kids2.jpg", (180, 110, 70), "2026:07:16 10:00:00")

            # 1. With NO family members AND NO date on photo, hovering shows ONLY the compact rotate controls
            #    (never a blank rectangle, and zero date/age checkboxes!)
            proj_empty = AlbumProject.create_new(album_dir, "Empty Fam", BookFormat(), people=[])
            proj_empty.photos[0].taken_at = ""
            win_empty = MainWindow(proj_empty, RecentProjectsStore(Path(td) / "recent_empty.json"))
            win_empty.resize(1380, 860)
            win_empty.show()
            win_empty.switch_workflow(1)
            win_empty.book_view._apply_template("two_side_by_side")
            win_empty.book_view.canvas.place_photo_in_slot(0, "kids1.jpg")
            win_empty.book_view.canvas.repaint()
            self.app.processEvents()
            c0_empty = win_empty.book_view.canvas._layout.slots[0].photo_rect.center()
            win_empty.book_view.canvas.mouseMoveEvent(
                QMouseEvent(QMouseEvent.Type.MouseMove, c0_empty, c0_empty, Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            )
            self.app.processEvents()
            from PyQt6.QtWidgets import QCheckBox, QPushButton
            popup_empty = win_empty.book_view.canvas._people_popup
            self.assertTrue(popup_empty.isVisible())
            empty_chks = popup_empty.findChildren(QCheckBox)
            self.assertEqual(len(empty_chks), 1)
            self.assertEqual(empty_chks[0].text(), "Image caption")
            rot_btns = popup_empty.findChildren(QPushButton)
            self.assertEqual(len(rot_btns), 2)
            self.assertTrue(all(b.isVisible() for b in rot_btns))
            win_empty.close()

            # 2. FamilyDialog: pressing Enter adds member, keeps dialog open, and returns focus to name field
            emma = FamilyMember(name="Emma", birthdate="2022-01-15")
            fdlg = FamilyDialog([emma])
            fdlg.show()
            self.app.processEvents()
            fdlg.editor.name_input.setText("Max")
            fdlg.editor.name_input.setFocus()
            enter_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(fdlg.editor.name_input, enter_ev)
            self.app.processEvents()
            self.assertTrue(fdlg.isVisible())  # Must NOT close on Enter!
            self.assertEqual(len(fdlg.result_members()), 2)
            self.assertEqual(fdlg.editor.name_input.text(), "")
            self.assertEqual(fdlg.editor.table.columnCount(), 3)  # Name, Birthdate, Age Today (no Pet/Type)

            # Pressing Enter in Birthdate field also adds without closing
            fdlg.editor.name_input.setText("Noah")
            fdlg.editor.dob_input.setFocus()
            QApplication.sendEvent(fdlg.editor.dob_input, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertTrue(fdlg.isVisible())
            self.assertEqual(len(fdlg.result_members()), 3)
            fdlg.close()

            # 3. Hover popup moving from slot 0 -> slot 1 while visible must keep all checkbox children visible!
            max_member = FamilyMember(name="Max", birthdate="2024-04-15")
            proj = AlbumProject.create_new(album_dir, "Our Year", BookFormat(), people=[emma, max_member])
            proj.photos[0].caption = "At the creek"

            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1380, 860)
            win.show()

            # Verify Organize & Caption arrow keys work after switching tabs even without clicking the carousel
            win.switch_workflow(1)
            win.switch_workflow(0)
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].rel_path, "kids1.jpg")
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].rel_path, "kids2.jpg")
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].rel_path, "kids1.jpg")

            # Pressing X via window event filter toggles inclusion cleanly once
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_X, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertFalse(proj.photos[0].included)
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_X, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertTrue(proj.photos[0].included)

            # Pressing R in Organize rotates selected photo 90° clockwise (metadata only, never touches disk!)
            import hashlib
            orig_hash = hashlib.sha256((album_dir / "kids1.jpg").read_bytes()).hexdigest()
            self.assertEqual(proj.photos[0].rotation, 0)
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_R, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(proj.photos[0].rotation, 90)
            self.assertEqual(hashlib.sha256((album_dir / "kids1.jpg").read_bytes()).hexdigest(), orig_hash)

            # Switch to Book Layout -> Story page + Photo page with hover popup across two slots
            win.switch_workflow(1)
            book = win.book_view

            book._apply_template("story_full")
            self.app.processEvents()
            self.assertEqual(book.slot_inspector_stack.currentIndex(), 1)
            # Story pages default to centered horizontal and vertical alignment
            self.assertEqual(book.text_align_combo.currentText(), "center")
            self.assertEqual(book.text_valign_combo.currentText(), "center")
            self.assertEqual(proj.pages[0].slots[0].text_align, "center")
            book.text_heading_edit.setText("Summer Adventures")
            book._on_text_heading_edited("Summer Adventures")
            book.text_body_edit.setPlainText("What a memorable trip to the creek.")
            book.text_align_combo.setCurrentText("left")
            book.text_valign_combo.setCurrentText("bottom")
            self.assertEqual(proj.pages[0].slots[0].text_heading, "Summer Adventures")
            self.assertEqual(proj.pages[0].slots[0].text_align, "left")
            self.assertEqual(proj.pages[0].slots[0].text_valign, "bottom")

            book._add_page()
            book._apply_template("two_side_by_side")
            book.canvas.place_photo_in_slot(0, "kids1.jpg")
            book.canvas.place_photo_in_slot(1, "kids2.jpg")
            book.canvas.repaint()
            self.app.processEvents()

            from PyQt6.QtWidgets import QCheckBox
            for slot_i in (0, 1):
                center = book.canvas._layout.slots[slot_i].photo_rect.center()
                book.canvas.mouseMoveEvent(
                    QMouseEvent(QMouseEvent.Type.MouseMove, center, center, Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
                )
                self.app.processEvents()
                popup = book.canvas._people_popup
                self.assertTrue(popup.isVisible())
                chks = popup.findChildren(QCheckBox)
                # 1 Image caption checkbox + 1 Date checkbox + 2 family checkboxes = 4 visible checkboxes
                self.assertEqual(len(chks), 4)
                self.assertEqual(chks[0].text(), "Image caption")
                self.assertTrue(all(c.isVisible() for c in chks))

            # Toggling Image caption from the hover popup updates slot.show_caption cleanly
            self.assertTrue(proj.pages[1].slots[0].show_caption)
            book.canvas._on_popup_caption_toggled(0, False)
            self.assertFalse(proj.pages[1].slots[0].show_caption)
            book.canvas._on_popup_caption_toggled(0, True)
            self.assertTrue(proj.pages[1].slots[0].show_caption)

            # Date only -> DD-MM-YYYY
            book.canvas._on_popup_date_toggled(0, True)
            self.assertEqual(resolve_slot_ages_line(proj, proj.pages[1].slots[0]), "15-07-2026")

            # Date + Family -> DD-MM-YYYY - Name: age, Name2: age
            book.canvas._on_popup_person_toggled(0, emma.id, True)
            book.canvas._on_popup_person_toggled(0, max_member.id, True)
            self.assertEqual(
                resolve_slot_ages_line(proj, proj.pages[1].slots[0]),
                "15-07-2026 - Emma: 4 yrs 6 mos, Max: 2 yrs 3 mos",
            )

            # Uncheck Date -> Family only
            book.canvas._on_popup_date_toggled(0, False)
            self.assertEqual(
                resolve_slot_ages_line(proj, proj.pages[1].slots[0]),
                "Emma: 4 yrs 6 mos, Max: 2 yrs 3 mos",
            )

            # Pressing R in Book Layout rotates the selected/hovered photo another 90° clockwise (90 -> 180)
            book.canvas.select_slot(0)
            QApplication.sendEvent(win, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_R, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(proj.photos[0].rotation, 180)

            # Re-enable date, save, and verify PhotoBook.json persistence of date AND rotation
            book.canvas._on_popup_date_toggled(0, True)
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertTrue(reloaded.pages[1].slots[0].show_date)
            self.assertEqual(reloaded.photos[0].rotation, 180)
            win.close()


if __name__ == "__main__":
    unittest.main()
