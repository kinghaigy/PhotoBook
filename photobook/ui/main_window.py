"""Main application window combining Organize (Gallery/Filmstrip), Book Designer, and PDF Publish."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QFileSystemWatcher, QTimer, Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..models.album import DEFAULT_PROJECT_FILENAME, AlbumProject, PhotoItem, extract_project_settings
from ..models.recent_projects import RecentProjectsStore
from ..services.folder_scanner import ExternalImportWorker, FolderScannerWorker
from ..services.image_cache import ImageCache
from .book_view import BookView
from .drag_drop import accept_external_drop_event, extract_dropped_paths, has_external_file_mime
from .export_dialog import ExportPdfDialog
from .family_dialog import FamilyDialog
from .format_dialog import BookFormatDialog
from .help_dialog import HelpDialog
from .launcher_dialog import ImportSettingsDialog, NewProjectDialog, ProjectLauncherDialog
from .organize_view import OrganizeView
from .path_fixer_dialog import PathFixerDialog
from .theme import apply_app_stylesheet, theme_icon


_KEY_PRESS = QEvent.Type.KeyPress


class MainWindow(QMainWindow):
    """Primary KDE-native Photobook studio window."""

    MAX_UNDO = 40

    def __init__(
        self,
        project: AlbumProject,
        recent_store: RecentProjectsStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.recent_store = recent_store
        self.image_cache = ImageCache(max_entries=450, parent=self)
        self.image_cache.queue_changed.connect(self._on_thumbnail_queue_changed)
        self._project: AlbumProject = project
        self._dirty = False
        self._scanner: FolderScannerWorker | None = None
        self._importer: ExternalImportWorker | None = None
        self._import_target_slot: int | None = None
        self._scan_active = False
        self._scan_quiet = False

        # Live folder watcher for Collaborative mode to auto-detect new photos dropped into the folder
        self._folder_watcher = QFileSystemWatcher(self)
        self._folder_watcher.directoryChanged.connect(self._on_watched_dir_changed)
        self._watch_rescan_timer = QTimer(self)
        self._watch_rescan_timer.setSingleShot(True)
        self._watch_rescan_timer.setInterval(1200)
        self._watch_rescan_timer.timeout.connect(self._on_watch_rescan_triggered)

        # Snapshot undo/redo stacks
        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []
        self._last_snapshot: dict[str, Any] = project.snapshot_dict()

        self.setMinimumSize(1120, 720)
        self.resize(1380, 860)
        self.setAcceptDrops(True)

        # Debounced auto-save timer (saves smoothly 2.5s after edits)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(2500)
        self._autosave_timer.timeout.connect(self._autosave_if_dirty)

        self._build_menus()
        self._build_ui()
        self.load_project(project)

        # Install window-aware key filter so arrow keys & shortcuts always navigate photos
        # in Organize & Caption unless the user is actively typing into a text input.
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _build_menus(self) -> None:
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        new_act = QAction(theme_icon("document-new"), "&New Project…", self)
        new_act.setShortcut(QKeySequence.StandardKey.New)
        new_act.triggered.connect(self._new_project)
        file_menu.addAction(new_act)

        open_act = QAction(theme_icon("document-open"), "&Open Project…", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self._open_project_file)
        file_menu.addAction(open_act)

        launcher_act = QAction(theme_icon("document-open-recent"), "Recent &Projects…", self)
        launcher_act.triggered.connect(self._open_launcher)
        file_menu.addAction(launcher_act)

        file_menu.addSeparator()

        save_act = QAction(theme_icon("document-save"), "&Save", self)
        save_act.setShortcut(QKeySequence.StandardKey.Save)
        save_act.triggered.connect(self.save_project)
        file_menu.addAction(save_act)

        self.save_as_act = QAction(theme_icon("document-save-as"), "Save &As…", self)
        self.save_as_act.setShortcut(QKeySequence.StandardKey.SaveAs)
        self.save_as_act.triggered.connect(lambda: self.save_project_as())
        file_menu.addAction(self.save_as_act)

        file_menu.addSeparator()

        self.import_settings_act = QAction(
            theme_icon("document-import", "document-open"), "&Import Settings from Project…", self
        )
        self.import_settings_act.setToolTip(
            "Copy book format, typography, cover/spine specs, family birthdates, and tags from another PhotoBook.json (without copying photos or pages)"
        )
        self.import_settings_act.triggered.connect(lambda: self.import_settings_from_project())
        file_menu.addAction(self.import_settings_act)

        file_menu.addSeparator()

        export_act = QAction(theme_icon("document-export", "application-pdf"), "&Publish PDF…", self)
        export_act.setShortcut(QKeySequence("Ctrl+Shift+E"))
        export_act.triggered.connect(self.open_export_dialog)
        file_menu.addAction(export_act)

        file_menu.addSeparator()

        quit_act = QAction(theme_icon("application-exit"), "&Quit", self)
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        edit_menu = menubar.addMenu("&Edit")
        self.undo_act = QAction(theme_icon("edit-undo"), "&Undo", self)
        self.undo_act.setShortcut(QKeySequence.StandardKey.Undo)
        self.undo_act.triggered.connect(self.undo)
        edit_menu.addAction(self.undo_act)

        self.redo_act = QAction(theme_icon("edit-redo"), "&Redo", self)
        self.redo_act.setShortcut(QKeySequence.StandardKey.Redo)
        self.redo_act.triggered.connect(self.redo)
        edit_menu.addAction(self.redo_act)

        edit_menu.addSeparator()

        fmt_act = QAction(theme_icon("configure"), "Book &Format Settings…", self)
        fmt_act.triggered.connect(self.open_format_dialog)
        edit_menu.addAction(fmt_act)

        cover_act = QAction(theme_icon("book", "view-pages-facing"), "&Cover && Spine Designer…", self)
        cover_act.triggered.connect(self.open_cover_dialog)
        edit_menu.addAction(cover_act)

        fam_act = QAction(theme_icon("user-group-properties", "system-users"), "&Family (Ages)…", self)
        fam_act.triggered.connect(self.open_family_dialog)
        edit_menu.addAction(fam_act)

        fix_paths_act = QAction(theme_icon("edit-find"), "Fix &Broken Photo Paths…", self)
        fix_paths_act.triggered.connect(self.open_path_fixer_dialog)
        edit_menu.addAction(fix_paths_act)

        view_menu = menubar.addMenu("&View")
        org_act = QAction("1. &Organize Photos (Gallery & Filmstrip)", self)
        org_act.setShortcut(QKeySequence("Ctrl+1"))
        org_act.triggered.connect(lambda: self.switch_workflow(0))
        view_menu.addAction(org_act)

        book_act = QAction("2. &Book Layout Designer", self)
        book_act.setShortcut(QKeySequence("Ctrl+2"))
        book_act.triggered.connect(lambda: self.switch_workflow(1))
        view_menu.addAction(book_act)

        view_menu.addSeparator()

        help_act = QAction(theme_icon("help-contents", "help-about"), "&Help && Shortcuts…", self)
        help_act.setShortcut(QKeySequence.StandardKey.HelpContents)
        help_act.triggered.connect(self.open_help_dialog)
        view_menu.addAction(help_act)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Modern KDE-style top workflow header bar
        header = QFrame()
        header.setObjectName("HeaderBar")
        hb = QHBoxLayout(header)
        hb.setContentsMargins(14, 8, 14, 8)
        hb.setSpacing(10)

        projects_btn = QPushButton(theme_icon("folder-open"), "Projects")
        projects_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        projects_btn.clicked.connect(self._open_launcher)
        hb.addWidget(projects_btn)

        self.project_title_lbl = QLabel()
        self.project_title_lbl.setObjectName("SectionTitle")
        hb.addWidget(self.project_title_lbl)

        hb.addStretch()

        # Workflow Switcher
        self.tab_organize = QPushButton(theme_icon("view-grid", "folder-pictures"), "1. Organize && Caption")
        self.tab_organize.setObjectName("NavTab")
        self.tab_organize.setCheckable(True)
        self.tab_organize.setChecked(True)
        self.tab_organize.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tab_organize.clicked.connect(lambda: self.switch_workflow(0))

        self.tab_book = QPushButton(theme_icon("view-pages-facing", "x-office-document"), "2. Book Layout")
        self.tab_book.setObjectName("NavTab")
        self.tab_book.setCheckable(True)
        self.tab_book.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tab_book.clicked.connect(lambda: self.switch_workflow(1))

        hb.addWidget(self.tab_organize)
        hb.addWidget(self.tab_book)

        hb.addStretch()

        self.save_status_lbl = QLabel("Saved")
        self.save_status_lbl.setObjectName("MutedLabel")
        hb.addWidget(self.save_status_lbl)

        save_btn = QPushButton(theme_icon("document-save"), "Save")
        save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        save_btn.clicked.connect(self.save_project)
        hb.addWidget(save_btn)

        publish_btn = QPushButton(theme_icon("document-export", "application-pdf"), "Publish PDF")
        publish_btn.setObjectName("PrimaryButton")
        publish_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        publish_btn.clicked.connect(self.open_export_dialog)
        hb.addWidget(publish_btn)

        root.addWidget(header)

        # Workflow Pages Stack
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        self.organize_view = OrganizeView(self.image_cache)
        self.organize_view.project_changed.connect(self._on_project_mutated)
        self.organize_view.proceed_to_book.connect(lambda: self.switch_workflow(1))
        self.organize_view.rescan_requested.connect(self.start_folder_scan)
        self.organize_view.external_files_dropped.connect(self.import_external_files)
        self.organize_view.drop_feedback.connect(self._show_drop_feedback)
        self.organize_view.collaborative_drop_notice.connect(self._show_collaborative_drop_notice)
        self.organize_view.fix_paths_requested.connect(self.open_path_fixer_dialog)
        self.stack.addWidget(self.organize_view)

        self.book_view = BookView(self.image_cache)
        self.book_view.project_changed.connect(self._on_project_mutated)
        self.book_view.open_format_requested.connect(self.open_format_dialog)
        self.book_view.open_family_requested.connect(self.open_family_dialog)
        self.book_view.export_pdf_requested.connect(self.open_export_dialog)
        self.book_view.external_files_dropped.connect(self.import_external_files)
        self.book_view.external_files_dropped_on_slot.connect(
            lambda slot_idx, paths: self.import_external_files(paths, target_slot=(slot_idx if slot_idx >= 0 else None))
        )
        self.book_view.drop_feedback.connect(self._show_drop_feedback)
        self.book_view.collaborative_drop_notice.connect(self._show_collaborative_drop_notice)
        self.stack.addWidget(self.book_view)

        # Status bar with live activity label, progress bar, and missing-files indicator
        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self.status_label = QLabel("Ready")
        sb.addWidget(self.status_label, 1)

        self.missing_status_btn = QPushButton()
        self.missing_status_btn.setFlat(True)
        self.missing_status_btn.setStyleSheet("color: #D9822B; font-weight: 600; padding: 0 8px;")
        self.missing_status_btn.setToolTip("Open the Smart Path Fixer to relink moved or renamed photos")
        self.missing_status_btn.setVisible(False)
        self.missing_status_btn.clicked.connect(self.open_path_fixer_dialog)
        sb.addPermanentWidget(self.missing_status_btn)

        self.status_progress = QProgressBar()
        self.status_progress.setFixedWidth(180)
        self.status_progress.setFixedHeight(14)
        self.status_progress.setTextVisible(False)
        self.status_progress.setVisible(False)
        sb.addPermanentWidget(self.status_progress)

    def load_project(self, project: AlbumProject) -> None:
        self._stop_scanner()
        self._project = project
        self._dirty = False
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._last_snapshot = project.snapshot_dict()
        self.image_cache.clear()
        self.organize_view.set_project(project)
        self.book_view.set_project(project)
        self.recent_store.record_project(project)
        self._update_window_chrome()
        self._update_undo_actions()
        self.switch_workflow(0)
        self._update_idle_status()

        # Collaborative mode: watch project folder live & run non-blocking startup check for new photos
        self._setup_folder_watcher()
        if not project.is_solo_mode:
            self.start_folder_scan(quiet=bool(project.photos))

    def _clear_folder_watcher(self) -> None:
        self._watch_rescan_timer.stop()
        watched = self._folder_watcher.directories()
        if watched:
            self._folder_watcher.removePaths(watched)

    def _setup_folder_watcher(self) -> None:
        self._clear_folder_watcher()
        if self._project.is_solo_mode:
            return
        root = self._project.root_dir
        if not root.is_dir():
            return
        dirs: list[str] = [str(root)]
        try:
            for p in root.rglob("*"):
                if p.is_dir():
                    rel_parts = p.relative_to(root).parts
                    if not any(part.startswith(".") for part in rel_parts):
                        dirs.append(str(p))
                        if len(dirs) >= 120:
                            break
        except OSError:
            pass
        if dirs:
            self._folder_watcher.addPaths(dirs)

    def _on_watched_dir_changed(self, _path: str) -> None:
        if self._project.is_solo_mode or self._scan_active:
            return
        self._watch_rescan_timer.start()

    def _on_watch_rescan_triggered(self) -> None:
        if self._project.is_solo_mode or self._scan_active:
            return
        self._setup_folder_watcher()
        self.start_folder_scan(quiet=True)

    def import_external_files(
        self,
        paths: list[Path],
        target_slot: int | None = None,
    ) -> None:
        """
        Import external image files/folders (filtering out non-images).
        - Solo mode: links files in place via absolute paths (never copies).
        - Portable mode: copies images into project root_dir next to PhotoBook.json and stores relative paths.
        """
        if not paths:
            return

        is_collab = not self._project.is_solo_mode
        has_dir = any(Path(p).is_dir() for p in paths)
        if not has_dir and len(paths) <= 5:
            # Pause watcher briefly while copying so we don't trigger a redundant rescan
            if is_collab:
                self._watch_rescan_timer.stop()
            linked, added = self._project.add_external_files(paths, recursive=True)
            if linked:
                self.organize_view.refresh_from_project()
                self.book_view.refresh_from_project()
                if target_slot is not None and target_slot >= 0:
                    self.book_view.canvas.place_photo_in_slot(target_slot, linked[0].rel_path)
                elif added > 0:
                    self._on_project_mutated()
                self._update_idle_status()
                if added > 0:
                    verb = "Copied" if is_collab else "Linked"
                    self.status_label.setText(f"{verb} {added} photo(s) (original files untouched).")
            else:
                self.status_label.setText("No supported image files found in dropped selection.")
            return

        if self._scan_active:
            if self._scanner is not None and self._importer is None:
                # Cancel a background folder scan so the user's drop is handled immediately
                self._stop_scanner()
            else:
                self.status_label.setText("Still importing previous photos — please wait a moment and drop again.")
                return
        self._scan_active = True
        self._watch_rescan_timer.stop()
        self._import_target_slot = target_slot if (target_slot is not None and target_slot >= 0) else None
        self.status_label.setText(
            "Copying dropped photos into project folder…" if is_collab else "Linking dropped photos…"
        )
        self.status_progress.setRange(0, 0)
        self.status_progress.setVisible(True)

        existing = {p.rel_path for p in self._project.photos}
        worker = ExternalImportWorker(
            paths,
            existing,
            copy_to_dir=(self._project.root_dir if is_collab else None),
            recursive=True,
            parent=self,
        )
        worker.phase_changed.connect(self._on_scan_phase)
        worker.progress.connect(self._on_import_progress)
        worker.batch_ready.connect(self._on_scan_batch)
        worker.import_finished.connect(self._on_import_finished)
        self._importer = worker
        worker.start()

    def _on_import_progress(self, done: int, total: int, filename: str) -> None:
        self.status_progress.setRange(0, max(1, total))
        self.status_progress.setValue(done)
        verb = "Copying" if not self._project.is_solo_mode else "Linking"
        self.status_label.setText(f"{verb} photos… {done} / {total} ({filename})")

    def _on_import_finished(self, total_added: int, ordered_keys: list[str]) -> None:
        self._scan_active = False
        target_slot = self._import_target_slot
        self._import_target_slot = None
        if self._importer is not None:
            self._importer.deleteLater()
            self._importer = None

        self.organize_view.refresh_from_project()
        self.book_view.refresh_from_project()
        if target_slot is not None and ordered_keys:
            self.book_view.canvas.place_photo_in_slot(target_slot, ordered_keys[0])
        elif total_added > 0:
            self._on_project_mutated()
        self._update_idle_status()
        if total_added > 0 and self.image_cache.pending_count() == 0:
            verb = "Copied" if not self._project.is_solo_mode else "Linked"
            self.status_label.setText(f"{verb} {total_added} photo(s) into photobook.")
        elif total_added == 0 and not ordered_keys:
            self.status_label.setText("No supported image files found in dropped folder.")

    def _show_drop_feedback(self, message: str) -> None:
        self.status_label.setText(message)

    def _show_collaborative_drop_notice(self) -> None:
        self.status_label.setText(
            "Portable projects keep photos inside their project folder — dropped photos are copied next to PhotoBook.json."
        )

    def open_path_fixer_dialog(self) -> None:
        missing = self._project.missing_photos()
        if not missing:
            QMessageBox.information(
                self,
                "All Photo Paths Valid",
                "Every photo in this photobook was found on disk — there are no broken paths to fix.",
            )
            return
        dlg = PathFixerDialog(self._project, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and (dlg.applied_relinks > 0 or dlg.applied_removals > 0):
            self.image_cache.clear()
            self.organize_view.refresh_from_project()
            self.book_view.refresh_from_project()
            self._on_project_mutated()
            self._update_idle_status()
            self.status_label.setText(
                f"Path Fixer applied: {dlg.applied_relinks} relinked, {dlg.applied_removals} removed."
            )

    def start_folder_scan(self, *, quiet: bool = False) -> None:
        """Scan project folder in a background QThread so the UI never freezes."""
        if self._scan_active or self._project.is_solo_mode:
            return
        self._scan_active = True
        self._scan_quiet = quiet
        self.organize_view.rescan_btn.setEnabled(False)
        if not quiet:
            self.status_label.setText("Scanning folder for photos…")
            self.status_progress.setRange(0, 0)  # indeterminate until file count is discovered
            self.status_progress.setVisible(True)

        existing = {p.rel_path for p in self._project.photos}
        worker = FolderScannerWorker(self._project.root_dir, existing, recursive=True, parent=self)
        worker.phase_changed.connect(self._on_scan_phase)
        worker.progress.connect(self._on_scan_progress)
        worker.batch_ready.connect(self._on_scan_batch)
        worker.scan_finished.connect(self._on_scan_finished)
        self._scanner = worker
        worker.start()

    def _stop_scanner(self) -> None:
        if self._scanner is not None:
            self._scanner.cancel()
            if self._scanner.isRunning():
                self._scanner.wait(3000)
            self._scanner.deleteLater()
            self._scanner = None
        if self._importer is not None:
            self._importer.cancel()
            if self._importer.isRunning():
                self._importer.wait(3000)
            self._importer.deleteLater()
            self._importer = None
        self._scan_active = False
        if hasattr(self, "organize_view"):
            self.organize_view.rescan_btn.setEnabled(True)

    def _on_scan_phase(self, msg: str) -> None:
        if not self._scan_quiet:
            self.status_label.setText(msg)

    def _on_scan_progress(self, done: int, total: int, filename: str) -> None:
        self._scan_quiet = False
        self.status_progress.setVisible(True)
        self.status_progress.setRange(0, max(1, total))
        self.status_progress.setValue(done)
        self.status_label.setText(f"Scanning photos… {done} / {total} ({filename})")

    def _on_scan_batch(self, items: list[PhotoItem]) -> None:
        added = self._project.merge_scanned_photos(items)
        if added > 0:
            self.organize_view.refresh_from_project()
            if self.stack.currentIndex() == 1:
                self.book_view.refresh_from_project()

    def _on_scan_finished(self, total_added: int) -> None:
        was_quiet = self._scan_quiet
        self._scan_active = False
        self._scan_quiet = False
        self.organize_view.rescan_btn.setEnabled(True)
        if self._scanner is not None:
            self._scanner.deleteLater()
            self._scanner = None

        if total_added > 0 or not was_quiet:
            self.organize_view.refresh_from_project()
            self.book_view.refresh_from_project()
        if total_added > 0:
            self._last_snapshot = self._project.snapshot_dict()
            self.save_project()

        self._update_idle_status()
        if total_added > 0 and self.image_cache.pending_count() == 0:
            self.status_label.setText(f"Detected {total_added} new photo(s) in project folder.")

    def _on_thumbnail_queue_changed(self, done: int, total: int) -> None:
        if self._scan_active:
            return
        if total > 0 and done < total:
            self.status_progress.setRange(0, total)
            self.status_progress.setValue(done)
            self.status_progress.setVisible(True)
            self.status_label.setText(f"Loading thumbnails… {done} / {total}")
        else:
            self._update_idle_status()

    def _update_idle_status(self) -> None:
        missing = self._project.missing_photos()
        if missing:
            self.missing_status_btn.setText(f"⚠ {len(missing)} missing photo(s)")
            self.missing_status_btn.setVisible(True)
        else:
            self.missing_status_btn.setVisible(False)
        if self._scan_active:
            return
        if self.image_cache.pending_count() > 0:
            return
        self.status_progress.setVisible(False)
        total = len(self._project.photos)
        included = sum(1 for p in self._project.photos if p.included)
        self.status_label.setText(f"Ready — {total} photos ({included} included)  •  {len(self._project.pages)} pages")

    def _jump_to_missing_photos(self) -> None:
        self.switch_workflow(0)
        self.organize_view.show_missing_filter()

    def switch_workflow(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.tab_organize.setChecked(index == 0)
        self.tab_book.setChecked(index == 1)
        if index == 0:
            self.organize_view.refresh_from_project()
            self.organize_view.focus_active_photo_view()
        else:
            self.book_view.refresh_from_project()
            self.book_view.canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, obj, event) -> bool:
        """Handle Organize navigation/shortcuts and global R rotate hotkey unless typing in a text field."""
        if event.type() != _KEY_PRESS:
            return False
        if (
            self.isVisible()
            and QApplication.activeModalWidget() is None
            and QApplication.activePopupWidget() is None
        ):
            # Only intercept events targeted at widgets inside this MainWindow
            if isinstance(obj, QWidget) and (obj is self or self.isAncestorOf(obj)):
                focus = QApplication.focusWidget()
                typing_widgets = (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)
                is_typing = isinstance(focus, typing_widgets) or isinstance(obj, typing_widgets)
                if not is_typing:
                    key = event.key()
                    mods = event.modifiers()
                    if mods == Qt.KeyboardModifier.NoModifier:
                        if self.stack.currentIndex() == 0:
                            if key == Qt.Key.Key_Left:
                                self.organize_view.navigate_photos(-1)
                                return True
                            if key in (Qt.Key.Key_Right, Qt.Key.Key_Tab):
                                self.organize_view.navigate_photos(1)
                                return True
                            if key == Qt.Key.Key_Up:
                                self.organize_view.navigate_grid_vertical(-1)
                                return True
                            if key == Qt.Key.Key_Down:
                                self.organize_view.navigate_grid_vertical(1)
                                return True
                            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.organize_view.current_view_mode() == "grid":
                                if self.organize_view.selected_photos():
                                    self.organize_view.set_view_mode("filmstrip")
                                    return True
                            if key == Qt.Key.Key_X:
                                self.organize_view.toggle_selected_included()
                                return True
                            if key == Qt.Key.Key_R:
                                if self.organize_view.rotate_selected_photos(90) > 0:
                                    return True
                            if key == Qt.Key.Key_C:
                                if self.organize_view.focus_caption_editor():
                                    return True
                            if key == Qt.Key.Key_G:
                                self.organize_view.set_view_mode("grid")
                                return True
                            if key == Qt.Key.Key_E:
                                self.organize_view.set_view_mode("filmstrip")
                                return True
                            if key == Qt.Key.Key_Delete and self._project.is_solo_mode:
                                if self.organize_view.selected_photos():
                                    self.organize_view.remove_selected_photos()
                                    return True
                        elif self.stack.currentIndex() == 1:
                            if key in (Qt.Key.Key_Up, Qt.Key.Key_Left):
                                self.book_view.navigate_pages(-1)
                                return True
                            if key in (Qt.Key.Key_Down, Qt.Key.Key_Right):
                                self.book_view.navigate_pages(1)
                                return True
                            if key == Qt.Key.Key_R:
                                if self.book_view.rotate_active_photo(90):
                                    return True
                            if key == Qt.Key.Key_C:
                                if self.book_view.focus_caption_editor():
                                    return True
                    elif key == Qt.Key.Key_Backtab and self.stack.currentIndex() == 0:
                        self.organize_view.navigate_photos(-1)
                        return True
        return super().eventFilter(obj, event)

    def _on_project_mutated(self) -> None:
        new_snap = self._project.snapshot_dict()
        if new_snap != self._last_snapshot:
            self._undo_stack.append(copy.deepcopy(self._last_snapshot))
            if len(self._undo_stack) > self.MAX_UNDO:
                self._undo_stack.pop(0)
            self._redo_stack.clear()
            self._last_snapshot = new_snap
        self._dirty = True
        self._update_window_chrome()
        self._update_undo_actions()
        self._update_idle_status()
        self._autosave_timer.start()

    def _update_undo_actions(self) -> None:
        self.undo_act.setEnabled(len(self._undo_stack) > 0)
        self.redo_act.setEnabled(len(self._redo_stack) > 0)

    def undo(self) -> None:
        if not self._undo_stack:
            return
        self._redo_stack.append(copy.deepcopy(self._last_snapshot))
        prev = self._undo_stack.pop()
        self._project.restore_from_snapshot(prev)
        self._last_snapshot = self._project.snapshot_dict()
        self._dirty = True
        self.organize_view.refresh_from_project()
        self.book_view.refresh_from_project()
        self._update_window_chrome()
        self._update_undo_actions()
        self._autosave_timer.start()

    def redo(self) -> None:
        if not self._redo_stack:
            return
        self._undo_stack.append(copy.deepcopy(self._last_snapshot))
        nxt = self._redo_stack.pop()
        self._project.restore_from_snapshot(nxt)
        self._last_snapshot = self._project.snapshot_dict()
        self._dirty = True
        self.organize_view.refresh_from_project()
        self.book_view.refresh_from_project()
        self._update_window_chrome()
        self._update_undo_actions()
        self._autosave_timer.start()

    def _update_window_chrome(self) -> None:
        marker = " *" if self._dirty else ""
        self.setWindowTitle(f"{self._project.name}{marker} — Photobook")
        self.project_title_lbl.setText(f"{self._project.name}  •  {self._project.storage_mode_label}")
        if self._project.project_file is not None:
            self.project_title_lbl.setToolTip(str(self._project.project_file))
        self.save_status_lbl.setText("Unsaved changes" if self._dirty else "Saved")
        if hasattr(self, "save_as_act"):
            is_solo = self._project.is_solo_mode
            self.save_as_act.setEnabled(is_solo)
            self.save_as_act.setToolTip(
                "Save a new version of this solo photobook project file"
                if is_solo
                else "Save As is only available in Solo (This PC Only) mode — portable projects have a fixed folder location"
            )

    def save_project(self) -> bool:
        try:
            self._project.save()
            self.recent_store.record_project(self._project)
            self._dirty = False
            self._update_window_chrome()
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", f"Could not save {DEFAULT_PROJECT_FILENAME}:\n{exc}")
            return False

    def save_project_as(self, target_path: Path | None = None) -> bool:
        """Save a Solo (This PC Only) photobook under a new filename/location for versioning."""
        if not self._project.is_solo_mode:
            return False

        if target_path is None:
            suggested = (
                str(self._project.project_file)
                if self._project.project_file is not None
                else str(self._project.root_dir / f"{self._project.name}.PhotoBook.json")
            )
            chosen, _ = QFileDialog.getSaveFileName(
                self,
                "Save Photobook As",
                suggested,
                "Photobook Project (*.json)",
            )
            if not chosen:
                return False
            target_path = Path(chosen)

        if target_path.suffix.lower() != ".json":
            target_path = target_path.with_name(f"{target_path.name}.json")

        try:
            saved_path = self._project.save(target_path)
            self.recent_store.record_project(self._project)
            self._dirty = False
            self._update_window_chrome()
            self.status_label.setText(f"Saved project as {saved_path.name}")
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Save As Failed", f"Could not save project to:\n{target_path}\n\n{exc}")
            return False

    def _autosave_if_dirty(self) -> None:
        if self._dirty and self._project.project_file is not None:
            self.save_project()

    def open_format_dialog(self) -> None:
        dlg = BookFormatDialog(self._project.book_format, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._project.book_format = dlg.result_format()
            self.book_view.refresh_from_project()
            self._on_project_mutated()

    def open_cover_dialog(self) -> None:
        self.switch_workflow(1)
        self.book_view.select_cover_mode()

    def import_settings_from_project(
        self,
        source_path: Path | None = None,
        *,
        confirm_dialog: bool = True,
    ) -> bool:
        """Import book format, cover specs, family members, and custom tags from another PhotoBook.json."""
        if source_path is None:
            start_dir = str(self._project.root_dir) if self._project.project_file else str(Path.home())
            chosen, _ = QFileDialog.getOpenFileName(
                self,
                "Import Book Settings from Project",
                start_dir,
                "Photobook Project (*.json)",
            )
            if not chosen:
                return False
            source_path = Path(chosen)

        try:
            bundle = extract_project_settings(source_path)
        except Exception as exc:
            QMessageBox.warning(self, "Import Settings Failed", f"Could not read settings from:\n{source_path}\n\n{exc}")
            return False

        inc_fmt = True
        inc_cov = True
        inc_ppl = True
        inc_tags = True
        if confirm_dialog:
            dlg = ImportSettingsDialog(bundle, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            inc_fmt = dlg.format_chk.isChecked()
            inc_cov = dlg.cover_chk.isChecked()
            inc_ppl = dlg.people_chk.isChecked()
            inc_tags = dlg.tags_chk.isChecked()
            if not (inc_fmt or inc_cov or inc_ppl or inc_tags):
                return False

        stats = self._project.apply_imported_settings(
            bundle,
            include_format=inc_fmt,
            include_cover_settings=inc_cov,
            include_people=inc_ppl,
            include_tags=inc_tags,
            apply_cover_templates=False,
        )
        self.organize_view.refresh_from_project()
        self.book_view.refresh_from_project()
        self._on_project_mutated()
        parts: list[str] = []
        if stats["format"]:
            parts.append("book format")
        if stats["cover"]:
            parts.append("cover/spine specs")
        if stats["people_added"]:
            parts.append(f"{stats['people_added']} family member(s)")
        if stats["tags_added"]:
            parts.append(f"{stats['tags_added']} tag(s)")
        summary = ", ".join(parts) if parts else "settings"
        self.status_label.setText(f"Imported {summary} from “{bundle.source_name}” (Undo with Ctrl+Z).")
        return True

    def open_family_dialog(self) -> None:
        dlg = FamilyDialog(self._project.people, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._project.people = dlg.result_members()
            self.book_view.refresh_from_project()
            self._on_project_mutated()

    def open_export_dialog(self) -> None:
        if self._dirty:
            self.save_project()
        dlg = ExportPdfDialog(self._project, self)
        dlg.exec()

    def open_help_dialog(self) -> None:
        dlg = HelpDialog(self)
        dlg.exec()

    def _new_project(self) -> None:
        if self._dirty:
            self.save_project()
        dlg = NewProjectDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.created_project is not None:
            self.load_project(dlg.created_project)

    def _open_project_file(self) -> None:
        if self._dirty:
            self.save_project()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Photobook Project",
            str(self._project.root_dir),
            "Photobook Album (*.json)",
        )
        if path:
            try:
                proj = AlbumProject.load(Path(path))
                self.load_project(proj)
            except Exception as exc:
                QMessageBox.critical(self, "Open Failed", f"Could not open project:\n{exc}")

    def _open_launcher(self) -> None:
        if self._dirty:
            self.save_project()
        dlg = ProjectLauncherDialog(self.recent_store, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_project is not None:
            self.load_project(dlg.selected_project)

    def dragEnterEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if has_external_file_mime(event.mimeData()):
            accept_external_drop_event(event)
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        md = event.mimeData()
        res = extract_dropped_paths(md)
        if res.valid_paths:
            self.import_external_files(res.valid_paths)
            accept_external_drop_event(event)
            return
        if has_external_file_mime(md):
            self.status_label.setText(res.feedback_message())
            accept_external_drop_event(event)
            return
        event.ignore()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            app = QApplication.instance()
            if isinstance(app, QApplication):
                apply_app_stylesheet(app)
            self.book_view.refresh_theme_icons()

    def closeEvent(self, event) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._clear_folder_watcher()
        self._stop_scanner()
        if self._dirty:
            self.save_project()
        super().closeEvent(event)
