"""Entry point for the KDE-native Photobook application."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog

from . import __app_name__, __version__
from .models.album import DEFAULT_PROJECT_FILENAME, AlbumProject
from .models.recent_projects import RecentProjectsStore
from .ui.launcher_dialog import ProjectLauncherDialog
from .ui.main_window import MainWindow
from .ui.theme import apply_app_stylesheet, configure_kde_style


def _load_app_icon() -> QIcon:
    asset_icon = Path(__file__).resolve().parent / "assets" / "photobook.svg"
    if asset_icon.is_file():
        icon = QIcon(str(asset_icon))
        if not icon.isNull():
            return icon
    icon = QIcon.fromTheme("photobook")
    if not icon.isNull():
        return icon
    return QIcon.fromTheme("folder-pictures")


def create_application(argv: list[str] | None = None) -> QApplication:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(__app_name__)
    app.setApplicationDisplayName(__app_name__)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Photobook")
    app.setDesktopFileName("photobook")
    app.setWindowIcon(_load_app_icon())
    configure_kde_style(app)

    # React dynamically when KDE Plasma switches between Light and Dark mode!
    hints = app.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        hints.colorSchemeChanged.connect(lambda _scheme: apply_app_stylesheet(app))

    return app


def main(argv: list[str] | None = None) -> int:
    args = list(argv) if argv is not None else sys.argv[1:]
    app = create_application([sys.argv[0], *args])
    recent_store = RecentProjectsStore()

    project: AlbumProject | None = None
    if args:
        candidate = Path(args[0])
        if candidate.is_dir():
            if (candidate / DEFAULT_PROJECT_FILENAME).is_file():
                candidate = candidate / DEFAULT_PROJECT_FILENAME
            elif (candidate / "album.json").is_file():
                candidate = candidate / "album.json"
        if candidate.is_file():
            project = AlbumProject.load(candidate)
            recent_store.record_project(project)

    if project is None:
        launcher = ProjectLauncherDialog(recent_store)
        if launcher.exec() != QDialog.DialogCode.Accepted or launcher.selected_project is None:
            return 0
        project = launcher.selected_project

    window = MainWindow(project, recent_store)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
