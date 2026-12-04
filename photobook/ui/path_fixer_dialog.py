"""Interactive Smart Broken Path Fixer dialog with folder relink, fingerprint scan, and preview."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..models.album import AlbumProject, PhotoItem
from ..services.image_cache import load_oriented_image
from ..services.path_fixer import (
    PathMatchProposal,
    PathScanWorker,
    find_folder_relinks,
    find_prefix_relinks,
    group_missing_by_folder,
    infer_prefix_mapping,
)
from .theme import theme_icon


class PathFixerDialog(QDialog):
    """Repairs broken photo paths via folder-group relinking, smart fingerprint scanning, or manual locate."""

    def __init__(self, project: AlbumProject, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Fix Broken Photo Paths")
        self.setMinimumSize(860, 580)
        self._project = project
        self._missing_items: list[PhotoItem] = project.missing_photos()
        self._proposals: dict[str, PathMatchProposal] = {
            item.rel_path: PathMatchProposal(old_rel_path=item.rel_path)
            for item in self._missing_items
        }
        self._removed_paths: set[str] = set()
        self._worker: PathScanWorker | None = None
        self.applied_relinks: int = 0
        self.applied_removals: int = 0

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Header
        hdr_row = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(2)
        title = QLabel("Fix Broken Photo Paths")
        title.setObjectName("HeroTitle")
        hdr_col.addWidget(title)
        self.subtitle_lbl = QLabel()
        self.subtitle_lbl.setObjectName("MutedLabel")
        hdr_col.addWidget(self.subtitle_lbl)
        hdr_row.addLayout(hdr_col, 1)

        self.smart_scan_btn = QPushButton(theme_icon("edit-find"), "Smart Scan Folder…")
        self.smart_scan_btn.setObjectName("PrimaryButton")
        self.smart_scan_btn.setToolTip(
            "Recursively search a folder (e.g. ~/Pictures) and match moved or renamed photos automatically"
        )
        self.smart_scan_btn.clicked.connect(self._start_smart_scan)
        hdr_row.addWidget(self.smart_scan_btn)
        root.addLayout(hdr_row)

        # Progress bar (visible while scanning)
        prog_row = QHBoxLayout()
        self.scan_status_lbl = QLabel("")
        self.scan_status_lbl.setObjectName("MutedLabel")
        self.scan_progress = QProgressBar()
        self.scan_progress.setRange(0, 0)
        self.scan_progress.setFixedWidth(180)
        self.scan_progress.setFixedHeight(14)
        self.scan_progress.setTextVisible(False)
        self.cancel_scan_btn = QPushButton("Stop")
        self.cancel_scan_btn.clicked.connect(self._stop_scan)
        prog_row.addWidget(self.scan_status_lbl, 1)
        prog_row.addWidget(self.scan_progress)
        prog_row.addWidget(self.cancel_scan_btn)
        self.prog_frame = QWidget()
        self.prog_frame.setLayout(prog_row)
        self.prog_frame.setVisible(False)
        root.addWidget(self.prog_frame)

        # Broken Folders Quick-Relink Group Box
        self.folders_group = QGroupBox("Moved or Renamed Folders (One-Click Bulk Relink)")
        self.folders_layout = QVBoxLayout(self.folders_group)
        self.folders_layout.setSpacing(4)
        root.addWidget(self.folders_group)

        # Main splitter: Left Missing Photos Table | Right Live Preview & Manual Actions
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Photo", "Old Path", "Proposed New Path", "Status"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(self._on_row_selected)
        splitter.addWidget(self.table)

        # Right Preview & Action Panel
        right_panel = QFrame()
        right_panel.setObjectName("InspectorPanel")
        right_panel.setMinimumWidth(230)
        right_panel.setMaximumWidth(280)
        rl = QVBoxLayout(right_panel)
        rl.setContentsMargins(10, 10, 10, 10)
        rl.setSpacing(8)

        prev_hdr = QLabel("Selected Photo")
        prev_hdr.setObjectName("SectionTitle")
        rl.addWidget(prev_hdr)

        self.preview_lbl = QLabel("Select a row to inspect or locate it.")
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setMinimumHeight(150)
        self.preview_lbl.setWordWrap(True)
        self.preview_lbl.setObjectName("MutedLabel")
        rl.addWidget(self.preview_lbl)

        self.candidate_lbl = QLabel("Choose matching file:")
        self.candidate_lbl.setVisible(False)
        rl.addWidget(self.candidate_lbl)

        self.candidate_combo = QComboBox()
        self.candidate_combo.setVisible(False)
        self.candidate_combo.currentIndexChanged.connect(self._on_candidate_picked)
        rl.addWidget(self.candidate_combo)

        self.row_detail_lbl = QLabel("")
        self.row_detail_lbl.setObjectName("MutedLabel")
        self.row_detail_lbl.setWordWrap(True)
        rl.addWidget(self.row_detail_lbl)

        self.locate_file_btn = QPushButton(theme_icon("document-open"), "Locate File…")
        self.locate_file_btn.setToolTip("Locate this photo manually (also auto-fixes sibling photos in the same moved folder)")
        self.locate_file_btn.clicked.connect(self._locate_selected_file)
        rl.addWidget(self.locate_file_btn)

        self.mark_remove_btn = QPushButton(theme_icon("edit-delete"), "Mark for Removal")
        self.mark_remove_btn.setToolTip("Remove this photo from the photobook project (original files are never deleted)")
        self.mark_remove_btn.clicked.connect(self._toggle_mark_removed)
        rl.addWidget(self.mark_remove_btn)

        rl.addStretch()
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)

        # Bottom notice + action buttons
        safety = QLabel("Original image files on disk are never modified, moved, or deleted.")
        safety.setObjectName("MutedLabel")
        root.addWidget(safety)

        btn_row = QHBoxLayout()
        self.remove_unresolved_btn = QPushButton(theme_icon("edit-delete"), "Mark All Unresolved for Removal")
        self.remove_unresolved_btn.clicked.connect(self._mark_all_unresolved_removed)
        btn_row.addWidget(self.remove_unresolved_btn)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self.apply_btn = QPushButton(theme_icon("dialog-ok-apply"), "Apply Fixes")
        self.apply_btn.setObjectName("PrimaryButton")
        self.apply_btn.clicked.connect(self._apply_changes)
        btn_row.addWidget(self.apply_btn)
        root.addLayout(btn_row)

        self._rebuild_folders_section()
        self._rebuild_table()
        if self.table.rowCount() > 0:
            self.table.selectRow(0)
        self._update_summary()

    def _rebuild_folders_section(self) -> None:
        while self.folders_layout.count():
            item = self.folders_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        unresolved_items = [
            it for it in self._missing_items
            if it.rel_path not in self._removed_paths and not self._proposals[it.rel_path].is_resolved
        ]
        groups = group_missing_by_folder(self._project, unresolved_items)
        self.folders_group.setVisible(len(groups) > 0)
        for folder_str, items in groups[:4]:
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(2, 2, 2, 2)
            lbl = QLabel(f"{folder_str}  ({len(items)} photo{'s' if len(items) != 1 else ''})")
            lbl.setWordWrap(False)
            rl.addWidget(lbl, 1)
            btn = QPushButton(theme_icon("folder-open"), "Locate Folder…")
            btn.clicked.connect(lambda _c=False, f=folder_str: self._locate_folder_group(f))
            rl.addWidget(btn)
            self.folders_layout.addWidget(row_w)

    def _rebuild_table(self) -> None:
        prev_row = self.table.currentRow()
        self.table.setRowCount(len(self._missing_items))
        for row, item in enumerate(self._missing_items):
            prop = self._proposals[item.rel_path]
            marked_removed = item.rel_path in self._removed_paths

            name_it = QTableWidgetItem(item.filename)
            old_it = QTableWidgetItem(item.rel_path)

            if marked_removed:
                new_it = QTableWidgetItem("(Will be removed from project)")
                status_it = QTableWidgetItem("Remove")
                status_it.setForeground(QColor("#D9534F"))
            elif prop.best_path is not None and prop.confidence != "ambiguous":
                new_it = QTableWidgetItem(str(prop.best_path))
                status_it = QTableWidgetItem(prop.badge_label)
                status_it.setForeground(QColor("#2E9E5B") if prop.confidence in ("exact", "meta", "prefix", "manual") else QColor("#3DAEE9"))
            elif prop.confidence == "ambiguous":
                new_it = QTableWidgetItem(f"{len(prop.candidates)} candidates — select row to choose")
                status_it = QTableWidgetItem(prop.badge_label)
                status_it.setForeground(QColor("#D9822B"))
            else:
                new_it = QTableWidgetItem("—")
                status_it = QTableWidgetItem("Not found")
                status_it.setForeground(QColor("#D9822B"))

            self.table.setItem(row, 0, name_it)
            self.table.setItem(row, 1, old_it)
            self.table.setItem(row, 2, new_it)
            self.table.setItem(row, 3, status_it)

        if 0 <= prev_row < self.table.rowCount():
            self.table.selectRow(prev_row)
            self._on_row_selected(prev_row, 0, -1, -1)

    def _update_summary(self) -> None:
        total = len(self._missing_items)
        resolved = sum(
            1 for it in self._missing_items
            if it.rel_path not in self._removed_paths and self._proposals[it.rel_path].is_resolved
        )
        removed = len(self._removed_paths)
        remaining = total - resolved - removed
        if total == 0:
            self.subtitle_lbl.setText("All photo paths in this project are valid!")
        else:
            self.subtitle_lbl.setText(
                f"{total} missing photo(s): {resolved} ready to relink, {removed} marked to remove, {remaining} unresolved."
            )
        changes = resolved + removed
        self.apply_btn.setEnabled(changes > 0)
        self.apply_btn.setText(f"Apply Fixes ({changes})" if changes > 0 else "Apply Fixes")
        self.remove_unresolved_btn.setEnabled(remaining > 0)

    def _current_item(self) -> PhotoItem | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._missing_items):
            return self._missing_items[row]
        return None

    def _on_row_selected(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if not (0 <= row < len(self._missing_items)):
            self.locate_file_btn.setEnabled(False)
            self.mark_remove_btn.setEnabled(False)
            return

        item = self._missing_items[row]
        prop = self._proposals[item.rel_path]
        marked_removed = item.rel_path in self._removed_paths

        self.locate_file_btn.setEnabled(True)
        self.mark_remove_btn.setEnabled(True)
        self.mark_remove_btn.setText("Undo Removal Mark" if marked_removed else "Mark for Removal")

        self.candidate_combo.blockSignals(True)
        self.candidate_combo.clear()
        if prop.confidence == "ambiguous" and len(prop.candidates) > 1 and not marked_removed:
            self.candidate_lbl.setVisible(True)
            self.candidate_combo.setVisible(True)
            self.candidate_combo.addItem("Choose matching file…", None)
            for cand in prop.candidates:
                self.candidate_combo.addItem(str(cand), cand)
        else:
            self.candidate_lbl.setVisible(False)
            self.candidate_combo.setVisible(False)
        self.candidate_combo.blockSignals(False)

        self.row_detail_lbl.setText(
            f"Old: {item.rel_path}\n{prop.reason or 'Click Locate File… or Smart Scan Folder…'}"
        )

        # Render live thumbnail preview if a candidate path exists
        preview_path = prop.best_path if (prop.best_path and not marked_removed) else None
        if preview_path is not None and preview_path.is_file():
            img = load_oriented_image(preview_path, max_dim=220)
            if not img.isNull():
                pm = QPixmap.fromImage(img).scaled(
                    210, 150, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
                self.preview_lbl.setPixmap(pm)
                return
        self.preview_lbl.setPixmap(QPixmap())
        self.preview_lbl.setText("No preview yet")

    def _on_candidate_picked(self, index: int) -> None:
        item = self._current_item()
        if item is None or index <= 0:
            return
        chosen: Path | None = self.candidate_combo.itemData(index)
        if chosen is None:
            return
        self._apply_manual_match_and_infer_siblings(item, chosen)

    def _locate_folder_group(self, old_folder_str: str) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            f"Locate New Folder for {Path(old_folder_str).name}",
            str(Path.home()),
        )
        if not chosen:
            return
        new_folder = Path(chosen).resolve()
        matches = find_folder_relinks(self._project, self._missing_items, Path(old_folder_str), new_folder)
        if not matches:
            QMessageBox.information(
                self,
                "No Matching Photos Found",
                f"No missing photos from {old_folder_str} were found directly under:\n{new_folder}\n\n"
                "Try 'Smart Scan Folder…' if files were reorganized into different subfolders.",
            )
            return
        for old_key, new_path in matches.items():
            self._removed_paths.discard(old_key)
            self._proposals[old_key] = PathMatchProposal(
                old_rel_path=old_key,
                candidates=[new_path],
                confidence="prefix",
                reason="Relinked via moved folder",
            )
        self._rebuild_folders_section()
        self._rebuild_table()
        self._update_summary()

    def _locate_selected_file(self) -> None:
        item = self._current_item()
        if item is None:
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            f"Locate {item.filename}",
            str(Path.home()),
            "Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.heic *.heif *.avif *.jxl *.gif);;All Files (*)",
        )
        if not path_str:
            return
        self._apply_manual_match_and_infer_siblings(item, Path(path_str).resolve())

    def _apply_manual_match_and_infer_siblings(self, item: PhotoItem, new_path: Path) -> None:
        self._removed_paths.discard(item.rel_path)
        self._proposals[item.rel_path] = PathMatchProposal(
            old_rel_path=item.rel_path,
            candidates=[new_path],
            confidence="manual",
            reason="Located manually",
        )
        # Clever sibling prefix inference: locating 1 photo fixes all moved siblings in one step!
        old_abs = self._project.resolve_photo_path(item.rel_path)
        inferred = infer_prefix_mapping(old_abs, new_path)
        if inferred is not None:
            old_prefix, new_prefix = inferred
            unresolved = [
                it for it in self._missing_items
                if it.rel_path != item.rel_path
                and it.rel_path not in self._removed_paths
                and not self._proposals[it.rel_path].is_resolved
            ]
            sib_matches = find_prefix_relinks(self._project, unresolved, old_prefix, new_prefix)
            for old_key, sib_path in sib_matches.items():
                self._proposals[old_key] = PathMatchProposal(
                    old_rel_path=old_key,
                    candidates=[sib_path],
                    confidence="prefix",
                    reason=f"Auto-matched via moved folder ({old_prefix.name} → {new_prefix.name})",
                )
        self._rebuild_folders_section()
        self._rebuild_table()
        self._update_summary()

    def _toggle_mark_removed(self) -> None:
        item = self._current_item()
        if item is None:
            return
        if item.rel_path in self._removed_paths:
            self._removed_paths.discard(item.rel_path)
        else:
            self._removed_paths.add(item.rel_path)
        self._rebuild_folders_section()
        self._rebuild_table()
        self._update_summary()

    def _mark_all_unresolved_removed(self) -> None:
        for item in self._missing_items:
            if not self._proposals[item.rel_path].is_resolved:
                self._removed_paths.add(item.rel_path)
        self._rebuild_folders_section()
        self._rebuild_table()
        self._update_summary()

    def _start_smart_scan(self) -> None:
        search_dir = QFileDialog.getExistingDirectory(
            self,
            "Choose Root Folder to Search for Missing Photos",
            str(Path.home() / "Pictures" if (Path.home() / "Pictures").is_dir() else Path.home()),
        )
        if not search_dir:
            return
        self.start_smart_scan_on(Path(search_dir))

    def start_smart_scan_on(self, search_dir: Path) -> None:
        """Start asynchronous fingerprint & metadata matching under search_dir."""
        self._stop_scan()
        unresolved = [
            it for it in self._missing_items
            if it.rel_path not in self._removed_paths and not self._proposals[it.rel_path].is_resolved
        ]
        if not unresolved:
            return
        self.smart_scan_btn.setEnabled(False)
        self.prog_frame.setVisible(True)
        self.scan_status_lbl.setText(f"Scanning {search_dir}…")
        worker = PathScanWorker(self._project, unresolved, search_dir, parent=self)
        worker.progress.connect(self._on_scan_progress)
        worker.scan_finished.connect(self._on_scan_finished)
        self._worker = worker
        worker.start()

    def _stop_scan(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            if self._worker.isRunning():
                self._worker.wait(3000)
            self._worker.deleteLater()
            self._worker = None
        self.prog_frame.setVisible(False)
        self.smart_scan_btn.setEnabled(True)

    def _on_scan_progress(self, scanned: int, matched: int, cur_dir: str) -> None:
        self.scan_status_lbl.setText(f"Scanned {scanned:,} images ({matched} matched) — {Path(cur_dir).name}")

    def _on_scan_finished(self, results: dict[str, PathMatchProposal]) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self.prog_frame.setVisible(False)
        self.smart_scan_btn.setEnabled(True)
        for old_key, prop in results.items():
            if prop.candidates:
                self._proposals[old_key] = prop
        self._rebuild_folders_section()
        self._rebuild_table()
        self._update_summary()

    def _apply_changes(self) -> None:
        self._stop_scan()
        relinked = 0
        for item in list(self._missing_items):
            if item.rel_path in self._removed_paths:
                continue
            prop = self._proposals[item.rel_path]
            if prop.is_resolved and prop.best_path is not None and prop.best_path.is_file():
                self._project.relink_photo(item.rel_path, prop.best_path)
                relinked += 1
        removed = self._project.remove_photos(self._removed_paths)
        self.applied_relinks = relinked
        self.applied_removals = removed
        self.accept()

    def closeEvent(self, event) -> None:
        self._stop_scan()
        super().closeEvent(event)
