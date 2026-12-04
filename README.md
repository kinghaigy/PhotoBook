# Photobook

> **Notice:** This application was vibed entirely with **Antigravity**.

A Linux / KDE native photobook creation application built with **PyQt6 (Qt 6 + KDE Breeze)** that automatically follows your system light and dark mode settings and publishes print-ready PDFs.

**Your original photos are never modified, renamed, or deleted.** All rotations, crops, tags, captions, dates, family ages, and page layouts are stored strictly inside your `PhotoBook.json` project file.

## Key Features

- **Two Project Modes**:
  - **Portable — Project Folder (Relative Paths)**: Keeps photos and `PhotoBook.json` together inside one self-contained folder using relative paths. Dropped or added photos are safely copied next to `PhotoBook.json`, and the folder is watched automatically for newly added photos. Put the folder on a shared drive (e.g. Synology Drive, Nextcloud, NAS, or USB drive) to take turns editing collaboratively across computers.
  - **Solo — This PC Only (Absolute Paths)**: Save the photobook JSON file anywhere and link (without copying) photos or entire folders from where they live on disk. Includes **File → Save As…** for keeping multiple versions, **Remove** / **Remove Excluded** to clean up the project list, and **Edit → Fix Broken Photo Paths…** to automatically relink moved or renamed photos.
- **Startup Project Launcher**: Lists recent projects with storage mode badge, page size, photo/page counts, and timestamps, with focus on your most recent project so pressing **Enter** jumps straight back in.
- **Reusable Book Format Presets (JSON)**: Save and load standalone JSON presets for page size (shown in both **metric mm** and **imperial inches**), margins, photo spacing, title/caption/story fonts, page numbers, and print colors.
- **Lightroom-Style Organize & Caption Workflow**:
  - **Gallery Grid (`G`)** and **Filmstrip + Loupe View (`E`)** with drag-and-drop import of photos and folders (automatically filtering out non-images).
  - Multi-selection for batch tagging, sliding **Include in Book** switch (`X`), non-destructive rotation (`R` or mouse-over `↺`/`↻` buttons), and quick captioning (`C` to focus, `Enter` to finish and resume arrow/Tab navigation).
- **Interactive Book Layout Designer**:
  - **10 photo layout templates** plus **5 Story & Title page templates** (centered horizontally and vertically by default), with drag-and-drop page reordering and arrow-key page navigation (`↑`/`←` previous, `↓`/`→` next).
  - **Chronological, Tag-Filtered Photo Tray**: Sorted oldest-first with tag filter buttons, faded thumbnails with usage badges (`×1`, `×2`, …), **Hide Used** toggle, and drag-back-to-tray removal.
  - **Direct Manipulation**: Drag photos onto slots, drag slot-to-slot to swap, **Shift + drag** (or double-click) to pan/resize crop inside a slot, and hover any photo for quick **Rotate**, **Date (`DD-MM-YYYY`)**, and **Family Ages** checkboxes (shows years & months up to 5 years old, and whole years from 5 onwards).
- **Built-in Help & Keyboard Shortcuts (`View → Help & Shortcuts…` / `F1`)**: Always-up-to-date shortcut reference and workflow guide.
- **Print-Ready PDF Export (`Ctrl+Shift+E`)**: Shared WYSIWYG renderer exporting 150 / 300 / 600 DPI PDFs with optional bleed and crop marks.

## Requirements

- Python 3.10+
- PyQt6 (`>=6.5`)
- Pillow (`>=10.0`)

On Ubuntu / Kubuntu / Debian:

```bash
sudo apt install python3-pyqt6 python3-pil
```

Or via pip:

```bash
pip install -e .
```

## Running

```bash
python3 run_photobook.py
```

Or open an existing project directly:

```bash
python3 run_photobook.py /path/to/PhotoBook.json
```

### KDE / Wayland Taskbar Icon & Application Launcher

To install the custom Photobook SVG icon and desktop launcher entry into `~/.local/share/`:

```bash
./install_desktop.sh
```

## Running Tests

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```
