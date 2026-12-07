"""Tests for Solo (absolute paths) mode, external drag-and-drop linking, photo removal, and Path Fixer."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw
from PyQt6.QtCore import QMimeData, QPointF, Qt, QUrl
from PyQt6.QtGui import QDropEvent
from PyQt6.QtWidgets import QApplication

from photobook.models import (
    STORAGE_MODE_ABSOLUTE,
    STORAGE_MODE_RELATIVE,
    AlbumProject,
    BookFormat,
    RecentProjectsStore,
)
from photobook.services import (
    find_folder_relinks,
    find_prefix_relinks,
    group_missing_by_folder,
    infer_prefix_mapping,
    scan_and_match_missing,
)
from photobook.ui.launcher_dialog import NewProjectDialog
from photobook.ui.main_window import MainWindow
from photobook.ui.path_fixer_dialog import PathFixerDialog


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_unique_photo(path: Path, color: tuple[int, int, int], seed: int, exif_date: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), color)
    d = ImageDraw.Draw(img)
    # Unique geometry per image so file sizes and quick_hash fingerprints are distinct
    d.rectangle([10 + seed * 7, 15 + seed * 5, 300 + seed * 11, 240 + seed * 9], fill=(255 - color[0], color[1], 40))
    for i in range(seed + 1):
        d.line([(i * 19, 0), (639, i * 23)], fill=(255, 255, 255), width=3)
    exif = img.getexif()
    exif[36867] = exif_date
    img.save(path, format="JPEG", quality=85 + (seed % 10), exif=exif)


class TestSoloModeAndPathFixer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    def test_solo_mode_absolute_paths_linking_removal_and_source_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            photos_dir = Path(td) / "pictures_library" / "2026"
            proj_dir = Path(td) / "documents" / "books"
            p1 = photos_dir / "trip" / "lake.jpg"
            p2 = photos_dir / "trip" / "mountain.jpg"
            _make_unique_photo(p1, (50, 120, 190), 1, "2026:03:10 10:00:00")
            _make_unique_photo(p2, (180, 90, 60), 2, "2026:03:12 14:00:00")

            h1 = hashlib.sha256(p1.read_bytes()).hexdigest()
            h2 = hashlib.sha256(p2.read_bytes()).hexdigest()

            proj = AlbumProject.create_new_solo(
                proj_dir / "MyTrip.PhotoBook.json",
                "My Trip",
                BookFormat(),
            )
            self.assertTrue(proj.is_solo_mode)
            self.assertEqual(proj.storage_mode, STORAGE_MODE_ABSOLUTE)
            self.assertEqual(len(proj.photos), 0)

            linked, added = proj.add_external_files([photos_dir])
            self.assertEqual(added, 2)
            self.assertEqual(len(linked), 2)
            # Absolute paths stored
            self.assertTrue(Path(proj.photos[0].rel_path).is_absolute())
            self.assertTrue(proj.photos[0].file_size > 0)
            self.assertTrue(bool(proj.photos[0].quick_hash))

            # Place both photos on page 1, then remove photo 1 from project list
            proj.pages[0].set_template("two_side_by_side")
            proj.pages[0].slots[0].photo_rel_path = proj.photos[0].rel_path
            proj.pages[0].slots[1].photo_rel_path = proj.photos[1].rel_path
            proj.save()

            removed = proj.remove_photos({proj.photos[0].rel_path})
            self.assertEqual(removed, 1)
            self.assertEqual(len(proj.photos), 1)
            self.assertIsNone(proj.pages[0].slots[0].photo_rel_path)

            # Original files on disk must STILL exist and be byte-identical!
            self.assertTrue(p1.is_file())
            self.assertTrue(p2.is_file())
            self.assertEqual(hashlib.sha256(p1.read_bytes()).hexdigest(), h1)
            self.assertEqual(hashlib.sha256(p2.read_bytes()).hexdigest(), h2)

    def test_clever_path_fixer_prefix_inference_and_renamed_fingerprint_match(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_root = Path(td) / "old_drive" / "Photos" / "2026"
            p1 = old_root / "Holiday" / "IMG_001.jpg"
            p2 = old_root / "Holiday" / "IMG_002.jpg"
            p3 = old_root / "Holiday" / "IMG_003.jpg"
            p4 = old_root / "Farm" / "tractor.jpg"
            _make_unique_photo(p1, (40, 110, 180), 1, "2026:01:10 09:00:00")
            _make_unique_photo(p2, (70, 150, 90), 2, "2026:01:11 10:00:00")
            _make_unique_photo(p3, (200, 120, 60), 3, "2026:01:12 11:00:00")
            _make_unique_photo(p4, (140, 80, 130), 4, "2026:02:05 15:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "Solo.PhotoBook.json", "Solo", BookFormat())
            proj.add_external_files([old_root])
            proj.photos[0].caption = "Keep my caption!"
            proj.photos[0].add_tag("family")
            proj.pages[0].set_template("grid_2x2")
            for idx, item in enumerate(proj.photos):
                proj.pages[0].slots[idx].photo_rel_path = item.rel_path
            proj.save()

            # Simulate user reorganizing folders:
            # 1) Holiday folder moved to new_drive/Archive/Holiday (all 3 siblings together)
            # 2) tractor.jpg BOTH moved to new_drive/Archive/Misc/ AND renamed to red_tractor_final.jpg!
            new_root = Path(td) / "new_drive" / "Archive"
            shutil.move(str(old_root / "Holiday"), str(new_root / "Holiday"))
            (new_root / "Misc").mkdir(parents=True, exist_ok=True)
            renamed_p4 = new_root / "Misc" / "red_tractor_final.jpg"
            shutil.move(str(p4), str(renamed_p4))

            missing = proj.missing_photos()
            self.assertEqual(len(missing), 4)

            # Group by missing folder -> Holiday has 3, Farm has 1
            groups = group_missing_by_folder(proj, missing)
            self.assertEqual(len(groups[0][1]), 3)

            # 1) Locating just ONE photo (IMG_001.jpg) infers prefix and fixes all 3 Holiday siblings!
            old_p1_abs = proj.resolve_photo_path(proj.photos[0].rel_path)
            inferred = infer_prefix_mapping(old_p1_abs, new_root / "Holiday" / "IMG_001.jpg")
            self.assertIsNotNone(inferred)
            old_pref, new_pref = inferred
            prefix_hits = find_prefix_relinks(proj, missing, old_pref, new_pref)
            self.assertEqual(len(prefix_hits), 3)

            # Folder relink also finds all 3 directly
            folder_hits = find_folder_relinks(proj, missing, old_root / "Holiday", new_root / "Holiday")
            self.assertEqual(len(folder_hits), 3)

            # 2) Smart scan over new_root matches ALL 4 — including renamed tractor.jpg via 100% exact fingerprint!
            proposals = scan_and_match_missing(proj, missing, new_root)
            self.assertEqual(len(proposals), 4)
            for item in missing:
                prop = proposals[item.rel_path]
                self.assertEqual(prop.confidence, "exact")
                self.assertTrue(prop.best_path.is_file())
            self.assertEqual(proposals[proj.photos[3].rel_path].best_path, renamed_p4.resolve())

            # Apply via PathFixerDialog and confirm metadata & page placements survived 100%!
            dlg = PathFixerDialog(proj)
            dlg._on_scan_finished(proposals)
            dlg._apply_changes()
            self.assertEqual(dlg.applied_relinks, 4)
            self.assertEqual(len(proj.missing_photos()), 0)
            relinked_first = proj.photo_by_path(proj.pages[0].slots[0].photo_rel_path)
            self.assertIsNotNone(relinked_first)
            self.assertEqual(relinked_first.caption, "Keep my caption!")
            self.assertTrue(relinked_first.has_tag("family"))

    def test_two_step_new_project_wizard_and_solo_canvas_drop_ui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1) Verify 2-step NewProjectDialog starts on Step 0 (mode picker) and switches cleanly
            ndlg = NewProjectDialog()
            self.assertEqual(ndlg.step_stack.currentIndex(), 0)
            self.assertEqual(ndlg.storage_mode(), STORAGE_MODE_RELATIVE)
            ndlg.set_storage_mode(STORAGE_MODE_ABSOLUTE)
            self.assertEqual(ndlg.storage_mode(), STORAGE_MODE_ABSOLUTE)
            ndlg.close()

            # 2) Solo MainWindow: drop external photo onto Gallery AND directly onto PageCanvas slot!
            ext_dir = Path(td) / "external_pics"
            ext1 = ext_dir / "pic_a.jpg"
            ext2 = ext_dir / "pic_b.jpg"
            _make_unique_photo(ext1, (60, 140, 190), 5, "2026:04:01 10:00:00")
            _make_unique_photo(ext2, (190, 110, 70), 6, "2026:04:02 10:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "SoloBook.PhotoBook.json", "Solo Book", BookFormat())
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1360, 860)
            win.show()
            self.app.processEvents()

            # Solo mode shows Add Photos / Remove buttons and hides Rescan Folder
            self.assertTrue(win.organize_view.add_photos_btn.isVisible())
            self.assertTrue(win.organize_view.remove_photos_btn.isVisible())
            self.assertFalse(win.organize_view.rescan_btn.isVisible())

            # Drop ext1 onto Gallery Grid
            md1 = QMimeData()
            md1.setUrls([QUrl.fromLocalFile(str(ext1))])
            drop1 = QDropEvent(
                QPointF(50, 50), Qt.DropAction.CopyAction, md1, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            )
            win.organize_view.grid_view.dropEvent(drop1)
            self.app.processEvents()
            self.assertEqual(len(proj.photos), 1)
            self.assertEqual(proj.photos[0].rel_path, ext1.resolve().as_posix())

            # Switch to Book Layout and drop ext2 directly onto PageCanvas slot 0!
            win.switch_workflow(1)
            win.book_view._apply_template("two_side_by_side")
            win.book_view.canvas.repaint()
            self.app.processEvents()
            slot0_center = win.book_view.canvas._layout.slots[0].photo_rect.center()
            md2 = QMimeData()
            md2.setUrls([QUrl.fromLocalFile(str(ext2))])
            drop2 = QDropEvent(
                slot0_center, Qt.DropAction.CopyAction, md2, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            )
            win.book_view.canvas.dropEvent(drop2)
            self.app.processEvents()
            self.assertEqual(len(proj.photos), 2)
            self.assertEqual(proj.pages[0].slots[0].photo_rel_path, ext2.resolve().as_posix())

            # Remove ext1 from project in Solo mode (original file remains untouched!)
            win.switch_workflow(0)
            win.organize_view._select_row(0)
            removed = win.organize_view.remove_selected_photos(confirm_if_placed=False)
            self.assertEqual(removed, 1)
            self.assertEqual(len(proj.photos), 1)
            self.assertTrue(ext1.is_file())
            win.close()

    def test_solo_mixed_folder_drop_filters_only_images_into_editor(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as td:
            mixed_dir = Path(td) / "camera_dump"
            _make_unique_photo(mixed_dir / "keep_1.jpg", (40, 120, 180), 1, "2026:05:01 09:00:00")
            _make_unique_photo(mixed_dir / "sub" / "keep_2.jpg", (90, 160, 80), 2, "2026:05:02 10:00:00")
            # Non-image junk & hidden files that MUST be filtered out
            (mixed_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
            (mixed_dir / "clip.mp4").write_bytes(b"fake video")
            (mixed_dir / "doc.pdf").write_bytes(b"%PDF-1.4")
            _make_unique_photo(mixed_dir / ".hidden.jpg", (10, 10, 10), 3, "2026:05:03 10:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "SoloMix.PhotoBook.json", "Solo Mix", BookFormat())
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            win.switch_workflow(1)
            win.book_view._apply_template("two_side_by_side")
            win.book_view.canvas.repaint()
            self.app.processEvents()

            # Drop entire mixed folder directly onto Book Editor slot 0!
            slot0_center = win.book_view.canvas._layout.slots[0].photo_rect.center()
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(str(mixed_dir))])
            drop = QDropEvent(
                slot0_center, Qt.DropAction.CopyAction, md, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            )
            win.book_view.canvas.dropEvent(drop)

            deadline = time.monotonic() + 5.0
            while win._scan_active and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)
            self.app.processEvents()

            # Exactly the 2 valid images linked; non-images and hidden files filtered out!
            self.assertEqual(len(proj.photos), 2)
            names = sorted(p.filename for p in proj.photos)
            self.assertEqual(names, ["keep_1.jpg", "keep_2.jpg"])
            self.assertTrue(all(Path(p.rel_path).is_absolute() for p in proj.photos))
            self.assertIsNotNone(proj.pages[0].slots[0].photo_rel_path)
            win.close()

    def test_collaborative_copy_on_drop_and_auto_detect_new_photos(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "shared_book"
            ext_dir = Path(td) / "external_source"
            _make_unique_photo(proj_dir / "initial.jpg", (60, 120, 190), 1, "2026:01:05 09:00:00")
            ext_a = ext_dir / "IMG_0001.jpg"
            ext_b = ext_dir / "sub" / "IMG_0001.jpg"  # Same filename, DIFFERENT image content!
            _make_unique_photo(ext_a, (180, 90, 70), 2, "2026:02:10 10:00:00")
            _make_unique_photo(ext_b, (70, 170, 90), 3, "2026:02:11 11:00:00")
            (ext_dir / "readme.txt").write_text("not an image", encoding="utf-8")

            h_ext_a = hashlib.sha256(ext_a.read_bytes()).hexdigest()
            h_ext_b = hashlib.sha256(ext_b.read_bytes()).hexdigest()

            proj = AlbumProject.create_new(proj_dir, "Shared Book", BookFormat(), storage_mode=STORAGE_MODE_RELATIVE)
            self.assertEqual(len(proj.photos), 1)

            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            deadline = time.monotonic() + 5.0
            while win._scan_active and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)

            # 1) Drop external folder onto Collaborative Gallery -> copies images next to PhotoBook.json!
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(str(ext_dir))])
            drop = QDropEvent(
                QPointF(50, 50), Qt.DropAction.CopyAction, md, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            )
            win.organize_view.grid_view.dropEvent(drop)
            deadline = time.monotonic() + 5.0
            while win._scan_active and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)
            self.app.processEvents()

            # Both distinct IMG_0001.jpg files copied safely without overwriting each other!
            self.assertEqual(len(proj.photos), 3)
            self.assertTrue((proj_dir / "IMG_0001.jpg").is_file())
            self.assertTrue((proj_dir / "IMG_0001_2.jpg").is_file())
            self.assertFalse((proj_dir / "readme.txt").exists())
            # All paths remain relative!
            self.assertTrue(all(not Path(p.rel_path).is_absolute() for p in proj.photos))
            # Original external files completely untouched
            self.assertEqual(hashlib.sha256(ext_a.read_bytes()).hexdigest(), h_ext_a)
            self.assertEqual(hashlib.sha256(ext_b.read_bytes()).hexdigest(), h_ext_b)

            # Dropping ext_a a SECOND time deduplicates cleanly (no IMG_0001_3.jpg created)
            win.import_external_files([ext_a])
            self.app.processEvents()
            self.assertEqual(len(proj.photos), 3)
            self.assertFalse((proj_dir / "IMG_0001_3.jpg").exists())

            # 2) Simulate another photo added directly into the project folder -> auto-detected!
            _make_unique_photo(proj_dir / "added_externally.jpg", (120, 80, 160), 4, "2026:03:01 12:00:00")
            win._on_watch_rescan_triggered()
            deadline = time.monotonic() + 5.0
            while win._scan_active and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)
            self.app.processEvents()
            self.assertEqual(len(proj.photos), 4)
            self.assertIsNotNone(proj.photo_by_path("added_externally.jpg"))
            win.close()

    def test_wayland_deferred_mime_drag_and_viewport_drop_acceptance(self) -> None:
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent

        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "My Vacation Photos"
            img1 = src_dir / "beach day.jpg"
            img2 = src_dir / "sunset view.jpg"
            _make_unique_photo(img1, (80, 140, 200), 1, "2026:06:01 10:00:00")
            _make_unique_photo(img2, (200, 110, 60), 2, "2026:06:02 18:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "WaylandDnd.PhotoBook.json", "Wayland DND", BookFormat())
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            self.app.processEvents()

            # 1) All key viewports and widgets MUST keep acceptDrops() == True (even after setMovement(Static))
            self.assertTrue(win.acceptDrops())
            self.assertTrue(win.organize_view.grid_view.acceptDrops())
            self.assertTrue(win.organize_view.grid_view.viewport().acceptDrops())
            self.assertTrue(win.organize_view.filmstrip_view.viewport().acceptDrops())
            self.assertTrue(win.organize_view.loupe.acceptDrops())
            self.assertTrue(win.book_view.canvas.acceptDrops())
            self.assertTrue(win.book_view.photo_tray.acceptDrops())
            self.assertTrue(win.book_view.photo_tray.list_view.viewport().acceptDrops())

            # 2) Simulate Wayland data offer during dragEnter/dragMove where text/uri-list is advertised
            #    in formats() BEFORE payload bytes arrive (urls() is empty!) and Dolphin proposes MoveAction
            deferred_md = QMimeData()
            deferred_md.setData("text/uri-list", b"")
            self.assertEqual(deferred_md.urls(), [])

            for target in (
                win.organize_view.grid_view.viewport(),
                win.organize_view.loupe,
                win.book_view.canvas,
                win.book_view.photo_tray.list_view.viewport(),
                win,
            ):
                enter_ev = QDragEnterEvent(
                    QPoint(40, 40),
                    Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                    deferred_md,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(target, enter_ev)
                self.assertTrue(enter_ev.isAccepted(), f"{type(target).__name__} rejected Wayland dragEnterEvent")
                self.assertEqual(enter_ev.dropAction(), Qt.DropAction.CopyAction)

                move_ev = QDragMoveEvent(
                    QPoint(45, 45),
                    Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                    deferred_md,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(target, move_ev)
                self.assertTrue(move_ev.isAccepted(), f"{type(target).__name__} rejected Wayland dragMoveEvent")
                self.assertEqual(move_ev.dropAction(), Qt.DropAction.CopyAction)

            # 3) Deliver dropEvent through grid_view.viewport() using raw percent-encoded text/uri-list bytes
            uri_bytes = f"{QUrl.fromLocalFile(str(img1)).toEncoded().data().decode('ascii')}\r\n".encode("utf-8")
            drop_md1 = QMimeData()
            drop_md1.setData("text/uri-list", uri_bytes)
            drop_ev1 = QDropEvent(
                QPointF(40, 40),
                Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                drop_md1,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(win.organize_view.grid_view.viewport(), drop_ev1)
            self.app.processEvents()
            self.assertTrue(drop_ev1.isAccepted())
            self.assertEqual(len(proj.photos), 1)
            self.assertEqual(proj.photos[0].filename, "beach day.jpg")

            # 4) Deliver dragEnter + dropEvent onto MainWindow fallback using x-special/gnome-copied-files
            gnome_bytes = f"copy\n{QUrl.fromLocalFile(str(img2)).toEncoded().data().decode('ascii')}\n".encode("utf-8")
            drop_md2 = QMimeData()
            drop_md2.setData("x-special/gnome-copied-files", gnome_bytes)
            QApplication.sendEvent(
                win,
                QDragEnterEvent(
                    QPoint(20, 20),
                    Qt.DropAction.CopyAction,
                    drop_md2,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            drop_ev2 = QDropEvent(
                QPointF(20, 20),
                Qt.DropAction.CopyAction,
                drop_md2,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(win, drop_ev2)
            self.app.processEvents()
            self.assertTrue(drop_ev2.isAccepted())
            self.assertEqual(len(proj.photos), 2)

            # 5) Remote non-local KIO URL gives clear status-bar feedback instead of silent failure
            smb_md = QMimeData()
            smb_md.setData("text/uri-list", b"smb://nas.local/photos/pic.jpg\r\n")
            QApplication.sendEvent(
                win,
                QDragEnterEvent(
                    QPoint(20, 20),
                    Qt.DropAction.CopyAction,
                    smb_md,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
            smb_ev = QDropEvent(
                QPointF(20, 20),
                Qt.DropAction.CopyAction,
                smb_md,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(win, smb_ev)
            self.assertIn("smb://", win.status_label.text())
            self.app.processEvents()
            win.close()

    def test_menus_save_as_solo_only_and_removed_story_style_button(self) -> None:
        from PyQt6.QtWidgets import QPushButton

        with tempfile.TemporaryDirectory() as td:
            recent = RecentProjectsStore(Path(td) / "recent.json")
            v1_path = Path(td) / "Trip_v1.PhotoBook.json"
            solo_proj = AlbumProject.create_new_solo(v1_path, "Trip", BookFormat())
            win = MainWindow(solo_proj, recent)

            # 1) Story slot inspector no longer has the redundant Book Style & Font Settings button
            btn_texts = [b.text() for b in win.book_view.findChildren(QPushButton)]
            self.assertFalse(any("Book Style" in t for t in btn_texts))

            # 2) Settings actions moved from File -> Edit; Save As is under File and enabled in Solo mode
            menus = {act.text().replace("&", ""): act.menu() for act in win.menuBar().actions() if act.menu()}
            file_actions = [a.text().replace("&", "") for a in menus["File"].actions() if not a.isSeparator()]
            edit_actions = [a.text().replace("&", "") for a in menus["Edit"].actions() if not a.isSeparator()]

            self.assertIn("Save As…", file_actions)
            self.assertNotIn("Book Format Settings…", file_actions)
            self.assertNotIn("Family (Ages)…", file_actions)
            self.assertNotIn("Fix Broken Photo Paths…", file_actions)

            self.assertIn("Book Format Settings…", edit_actions)
            self.assertIn("Family (Ages)…", edit_actions)
            self.assertIn("Fix Broken Photo Paths…", edit_actions)
            self.assertTrue(win.save_as_act.isEnabled())

            # 3) Save As in Solo mode creates v2 (auto-appending .json), keeps v1 intact, records both in Recent
            v2_raw = Path(td) / "Trip_v2"
            self.assertTrue(win.save_project_as(v2_raw))
            v2_expected = (Path(td) / "Trip_v2.json").resolve()
            self.assertEqual(win._project.project_file, v2_expected)
            self.assertTrue(v1_path.is_file())
            self.assertTrue(v2_expected.is_file())
            recent_paths = {e.path for e in recent.list_entries()}
            self.assertIn(str(v1_path.resolve()), recent_paths)
            self.assertIn(str(v2_expected), recent_paths)

            # 4) Switching to Collaborative mode greys out Save As and refuses save_project_as
            collab_dir = Path(td) / "collab_book"
            collab_proj = AlbumProject.create_new(
                collab_dir, "Collab", BookFormat(), storage_mode=STORAGE_MODE_RELATIVE
            )
            win.load_project(collab_proj)
            self.assertFalse(win.save_as_act.isEnabled())
            self.assertFalse(win.save_project_as(Path(td) / "should_not_exist.json"))
            self.assertFalse((Path(td) / "should_not_exist.json").exists())
            win.close()

    def test_launcher_focuses_most_recent_project_and_opens_on_enter(self) -> None:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QDialog
        from photobook.ui.launcher_dialog import ProjectLauncherDialog

        with tempfile.TemporaryDirectory() as td:
            recent = RecentProjectsStore(Path(td) / "recent.json")

            # Empty recent list -> focuses New Project button
            empty_dlg = ProjectLauncherDialog(recent)
            empty_dlg.show()
            self.app.processEvents()
            self.assertIs(empty_dlg.focusWidget(), empty_dlg.new_btn)
            self.assertTrue(empty_dlg.new_btn.isDefault())
            self.assertFalse(empty_dlg.continue_btn.isEnabled())
            empty_dlg.close()

            # Populated recent list -> focuses recent_list on row 0 (most recent), Enter loads it
            older = AlbumProject.create_new_solo(Path(td) / "older.json", "Older Book", BookFormat())
            newest = AlbumProject.create_new_solo(Path(td) / "newest.json", "Newest Book", BookFormat())
            recent.record_project(older)
            recent.record_project(newest)

            dlg = ProjectLauncherDialog(recent)
            dlg.show()
            self.app.processEvents()
            self.assertIs(dlg.focusWidget(), dlg.recent_list)
            self.assertEqual(dlg.recent_list.currentRow(), 0)
            self.assertTrue(dlg.continue_btn.isDefault())
            self.assertFalse(dlg.new_btn.isDefault())

            QApplication.sendEvent(
                dlg.focusWidget(),
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
            self.assertIsNotNone(dlg.selected_project)
            self.assertEqual(dlg.selected_project.name, "Newest Book")
            dlg.close()

    def test_book_layout_arrow_keys_navigate_pages(self) -> None:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent

        with tempfile.TemporaryDirectory() as td:
            proj = AlbumProject.create_new_solo(Path(td) / "NavBook.PhotoBook.json", "Nav Book", BookFormat())
            proj.add_page("two_side_by_side", title="Page 2")
            proj.add_page("single_classic", title="Page 3")

            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            win.switch_workflow(1)
            self.app.processEvents()

            self.assertEqual(win.book_view._current_page_idx, 0)

            def press(key) -> None:
                target = QApplication.focusWidget() or win.book_view.canvas
                QApplication.sendEvent(
                    target,
                    QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier),
                )
                self.app.processEvents()

            # Clamped at page 0 on Up/Left
            press(Qt.Key.Key_Up)
            self.assertEqual(win.book_view._current_page_idx, 0)
            press(Qt.Key.Key_Left)
            self.assertEqual(win.book_view._current_page_idx, 0)

            # Down -> Page 1, Right -> Page 2, Right clamped at Page 2
            press(Qt.Key.Key_Down)
            self.assertEqual(win.book_view._current_page_idx, 1)
            press(Qt.Key.Key_Right)
            self.assertEqual(win.book_view._current_page_idx, 2)
            press(Qt.Key.Key_Right)
            self.assertEqual(win.book_view._current_page_idx, 2)

            # Left -> Page 1, Up -> Page 0
            press(Qt.Key.Key_Left)
            self.assertEqual(win.book_view._current_page_idx, 1)
            press(Qt.Key.Key_Up)
            self.assertEqual(win.book_view._current_page_idx, 0)

            # Typing in a text field (page title) should NOT flip pages
            win.book_view.show_title_chk.setChecked(True)
            win.book_view.page_title_edit.setFocus()
            self.app.processEvents()
            QApplication.sendEvent(
                win.book_view.page_title_edit,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(win.book_view._current_page_idx, 0)
            win.close()

    def test_remove_all_excluded_photos_solo_only_and_undoable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "pics"
            p1 = src_dir / "keep.jpg"
            p2 = src_dir / "drop_a.jpg"
            p3 = src_dir / "drop_b.jpg"
            _make_unique_photo(p1, (60, 120, 180), 1, "2026:01:01 10:00:00")
            _make_unique_photo(p2, (180, 90, 60), 2, "2026:01:02 10:00:00")
            _make_unique_photo(p3, (90, 170, 90), 3, "2026:01:03 10:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "SoloExcl.PhotoBook.json", "Solo Excl", BookFormat())
            proj.add_external_files([p1, p2, p3])
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.show()
            self.app.processEvents()

            btn = win.organize_view.remove_excluded_btn
            self.assertFalse(btn.isHidden())
            self.assertFalse(btn.isEnabled())
            self.assertEqual(btn.text(), "Remove Excluded")

            # Exclude p2 and p3 via UI toggle
            win.organize_view._select_row(1)
            win.organize_view.toggle_selected_included()
            win.organize_view._select_row(2)
            win.organize_view.toggle_selected_included()
            self.app.processEvents()

            self.assertTrue(btn.isEnabled())
            self.assertEqual(btn.text(), "Remove Excluded (2)")

            # Remove all excluded -> keeps p1, removes p2 & p3 from list, originals untouched on disk
            removed = win.organize_view.remove_excluded_photos(confirm=False)
            self.app.processEvents()
            self.assertEqual(removed, 2)
            self.assertEqual([p.filename for p in proj.photos], ["keep.jpg"])
            self.assertFalse(btn.isEnabled())
            self.assertEqual(btn.text(), "Remove Excluded")
            self.assertTrue(p2.is_file() and p3.is_file())

            # Undo restores them cleanly
            win.undo()
            self.app.processEvents()
            self.assertEqual(len(proj.photos), 3)
            self.assertEqual(btn.text(), "Remove Excluded (2)")

            # Collaborative mode hides the button and refuses removal
            collab_dir = Path(td) / "collab"
            _make_unique_photo(collab_dir / "c1.jpg", (50, 50, 50), 4, "2026:02:01 10:00:00")
            collab_proj = AlbumProject.create_new(
                collab_dir, "Collab", BookFormat(), storage_mode=STORAGE_MODE_RELATIVE
            )
            collab_proj.photos[0].included = False
            win.load_project(collab_proj)
            self.app.processEvents()
            self.assertTrue(btn.isHidden())
            self.assertEqual(win.organize_view.remove_excluded_photos(confirm=False), 0)
            self.assertEqual(len(collab_proj.photos), 1)
            win.close()

    def test_caption_enter_unfocuses_for_filmstrip_arrow_navigation(self) -> None:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent

        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "pics"
            p1 = src_dir / "a.jpg"
            p2 = src_dir / "b.jpg"
            _make_unique_photo(p1, (60, 120, 180), 1, "2026:01:01 10:00:00")
            _make_unique_photo(p2, (180, 90, 60), 2, "2026:01:02 10:00:00")

            proj = AlbumProject.create_new_solo(Path(td) / "CapEnter.PhotoBook.json", "Cap Enter", BookFormat())
            proj.add_external_files([p1, p2])
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.show()
            win.organize_view.set_view_mode("filmstrip")
            win.organize_view._select_row(0)
            self.app.processEvents()

            cap = win.organize_view.caption_edit
            cap.setFocus()
            cap.setPlainText("Sunny beach")
            self.app.processEvents()

            # Enter unfocuses caption box without inserting newline and returns focus to filmstrip
            QApplication.sendEvent(
                cap,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(cap.toPlainText(), "Sunny beach")
            self.assertFalse(cap.hasFocus())
            self.assertIs(win.focusWidget(), win.organize_view.filmstrip_view)

            # Arrow Right now progresses to the next photo in the filmstrip
            QApplication.sendEvent(
                win.organize_view.filmstrip_view,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].filename, "b.jpg")

            # Shift+Tab goes back to previous photo, Tab progresses to next photo (in Filmstrip and Gallery Grid)
            QApplication.sendEvent(
                win.organize_view.filmstrip_view,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier),
            )
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].filename, "a.jpg")

            QApplication.sendEvent(
                win.organize_view.filmstrip_view,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].filename, "b.jpg")

            win.organize_view.set_view_mode("grid")
            win.organize_view._select_row(0)
            self.app.processEvents()
            QApplication.sendEvent(
                win.organize_view.grid_view,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertEqual(win.organize_view.selected_photos()[0].filename, "b.jpg")
            win.close()

    def test_c_hotkey_focuses_caption_portable_naming_and_help_dialog(self) -> None:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QLabel
        from photobook.ui.help_dialog import HelpDialog, KEYBOARD_SHORTCUTS, USER_GUIDE_HTML

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "portable_book"
            _make_unique_photo(proj_dir / "one.jpg", (60, 120, 180), 1, "2026:01:01 10:00:00")
            proj = AlbumProject.create_new(
                proj_dir, "Portable Album", BookFormat(), storage_mode=STORAGE_MODE_RELATIVE
            )
            recent = RecentProjectsStore(Path(td) / "recent.json")
            recent.record_project(proj)

            # 1) Portable naming in model, recent store, and NewProjectDialog
            self.assertEqual(proj.storage_mode_label, "Portable")
            self.assertEqual(recent.list_entries()[0].storage_mode_label, "Portable")
            wiz = NewProjectDialog()
            card_texts = " ".join(lbl.text() for lbl in wiz.collab_card.findChildren(QLabel))
            self.assertIn("Portable", card_texts)
            self.assertIn("shared drive", card_texts.lower())
            self.assertIn("Portable", wiz.mode_badge_lbl.text())
            wiz.close()

            # 2) C hotkey focuses caption box in Organize & Caption
            win = MainWindow(proj, recent)
            win.resize(1340, 820)
            win.show()
            self.app.processEvents()
            self.assertIn("Portable", win.project_title_lbl.text())

            QApplication.sendEvent(
                win.organize_view.grid_view,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertIs(win.focusWidget(), win.organize_view.caption_edit)

            # 3) C hotkey focuses photo caption box in Book Layout (even when no slot was pre-selected)
            win.switch_workflow(1)
            win.book_view.canvas.place_photo_in_slot(0, "one.jpg")
            win.book_view.canvas.select_slot(-1)
            win.book_view.canvas.setFocus()
            self.app.processEvents()

            QApplication.sendEvent(
                win.book_view.canvas,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertIs(win.focusWidget(), win.book_view.slot_caption_edit)

            # 4) C hotkey on a Story page focuses Story body text box
            win.book_view._add_page()
            win.book_view._apply_template("story_full")
            win.book_view.canvas.setFocus()
            self.app.processEvents()
            QApplication.sendEvent(
                win.book_view.canvas,
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.NoModifier),
            )
            self.app.processEvents()
            self.assertIs(win.focusWidget(), win.book_view.text_body_edit)

            # 5) View -> Help menu action & HelpDialog content
            menus = {act.text().replace("&", ""): act.menu() for act in win.menuBar().actions() if act.menu()}
            view_actions = [a.text() for a in menus["View"].actions() if not a.isSeparator()]
            self.assertTrue(any("Help" in t for t in view_actions))

            help_dlg = HelpDialog(win)
            help_dlg.show()
            self.app.processEvents()
            self.assertEqual(help_dlg.tabs.count(), 2)
            all_keys = {k for _sec, rows in KEYBOARD_SHORTCUTS for k, _desc in rows}
            self.assertIn("C", all_keys)
            self.assertIn("Portable", USER_GUIDE_HTML)
            self.assertIn("shared drive", USER_GUIDE_HTML.lower())
            help_dlg.close()
            win.close()

    def test_rich_text_bold_italic_underline_in_captions_stories_and_pdf(self) -> None:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent, QTextCursor
        from photobook.models.rich_text import rich_text_to_plain
        from photobook.services.pdf_exporter import ExportOptions, PdfExporter

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "rich_book"
            _make_unique_photo(proj_dir / "pic.jpg", (70, 130, 190), 1, "2026:07:04 12:00:00")
            proj = AlbumProject.create_new(
                proj_dir, "Rich Text Book", BookFormat(), storage_mode=STORAGE_MODE_RELATIVE
            )
            win = MainWindow(proj, RecentProjectsStore(Path(td) / "recent.json"))
            win.resize(1340, 820)
            win.show()
            win.organize_view._select_row(0)
            self.app.processEvents()

            # 1) Organize caption: format Bold, Italic, Underline using buttons & Ctrl+B/I/U
            cap = win.organize_view.caption_edit
            cap.setPlainText("Big day at beach")
            cur = cap.textCursor()
            cur.setPosition(0)
            cur.setPosition(3, QTextCursor.MoveMode.KeepAnchor)  # "Big"
            cap.setTextCursor(cur)
            QApplication.sendEvent(
                cap, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_B, Qt.KeyboardModifier.ControlModifier)
            )

            cur.setPosition(4)
            cur.setPosition(7, QTextCursor.MoveMode.KeepAnchor)  # "day"
            cap.setTextCursor(cur)
            win.organize_view.caption_toolbar.italic_btn.click()

            cur.setPosition(11)
            cur.setPosition(16, QTextCursor.MoveMode.KeepAnchor)  # "beach"
            cap.setTextCursor(cur)
            QApplication.sendEvent(
                cap, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_U, Qt.KeyboardModifier.ControlModifier)
            )
            self.app.processEvents()

            self.assertEqual(proj.photos[0].caption, "<b>Big</b> <i>day</i> at <u>beach</u>")
            self.assertEqual(rich_text_to_plain(proj.photos[0].caption), "Big day at beach")
            # Search matches plain text, not HTML tags
            self.assertEqual(len(proj.sorted_photos(search_text="Big day")), 1)
            self.assertEqual(len(proj.sorted_photos(search_text="<b>")), 0)

            # 2) Book Layout photo caption reflects formatted caption & allows B/I/U editing
            win.switch_workflow(1)
            win.book_view.canvas.place_photo_in_slot(0, "pic.jpg")
            self.app.processEvents()
            self.assertEqual(win.book_view.slot_caption_edit.to_rich_text(), "<b>Big</b> <i>day</i> at <u>beach</u>")

            # 3) Story text box supports B / I / U formatting
            win.book_view._add_page()
            win.book_view._apply_template("story_full")
            self.app.processEvents()
            story = win.book_view.text_body_edit
            story.setPlainText("Unforgettable summer trip")
            sc = story.textCursor()
            sc.setPosition(0)
            sc.setPosition(13, QTextCursor.MoveMode.KeepAnchor)  # "Unforgettable"
            story.setTextCursor(sc)
            win.book_view.text_body_toolbar.bold_btn.click()
            win.book_view.text_body_toolbar.underline_btn.click()
            self.app.processEvents()
            self.assertEqual(proj.pages[1].slots[0].text_body, "<b><u>Unforgettable</u></b> summer trip")

            # 4) Save/reload round-trip preserves exact inline formatting & exports cleanly to PDF
            proj.save()
            reloaded = AlbumProject.load(proj.project_file)
            self.assertEqual(reloaded.photos[0].caption, "<b>Big</b> <i>day</i> at <u>beach</u>")
            self.assertEqual(reloaded.pages[1].slots[0].text_body, "<b><u>Unforgettable</u></b> summer trip")

            pdf_out = Path(td) / "rich_text_export.pdf"
            PdfExporter.export(reloaded, ExportOptions(output_path=pdf_out, dpi=150))
            self.assertTrue(pdf_out.is_file() and pdf_out.stat().st_size > 1000)
            win.close()


if __name__ == "__main__":
    unittest.main()
