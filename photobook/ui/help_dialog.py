"""Help & Keyboard Shortcuts dialog accessible via View -> Help (F1)."""

from __future__ import annotations

import html

from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .theme import blend_colors, is_dark_palette, theme_icon

# Canonical shortcut reference maintained alongside MainWindow / OrganizeView / BookView handlers
KEYBOARD_SHORTCUTS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Project & Window",
        [
            ("Ctrl+N", "Create a new photobook project (with optional Import Settings from PhotoBook.json)"),
            ("Ctrl+O", "Open an existing PhotoBook.json project"),
            ("Ctrl+S", "Save project now (changes also auto-save automatically)"),
            ("Ctrl+Shift+S", "Save As… — save a new version (Solo — This PC Only mode)"),
            ("Ctrl+Shift+E", "Publish print-ready PDFs (Interior, Front Cover, Back Cover, Spine)"),
            ("Ctrl+Z / Ctrl+Shift+Z", "Undo / Redo"),
            ("Ctrl+1", "Switch to 1. Organize & Caption"),
            ("Ctrl+2", "Switch to 2. Book Layout"),
            ("F1", "Open this Help & Keyboard Shortcuts window"),
            ("Ctrl+Q", "Quit Photobook"),
        ],
    ),
    (
        "1. Organize & Caption",
        [
            ("← / → / ↑ / ↓", "Navigate photos in Gallery Grid or Filmstrip View"),
            ("Tab / Shift+Tab", "Next / previous photo in Gallery Grid or Filmstrip View"),
            ("Enter", "Open selected photo in Filmstrip View (from Gallery Grid)"),
            ("G", "Switch to Gallery Grid view"),
            ("E", "Switch to Filmstrip / Loupe view"),
            ("X", "Toggle Include / Exclude photo in book"),
            ("R", "Rotate selected photo(s) 90° clockwise (non-destructive metadata)"),
            ("C", "Focus the Caption / Description box"),
            ("Ctrl+B / Ctrl+I / Ctrl+U", "Bold, Italic, or Underline selected text in Captions & Story boxes"),
            ("Enter (in Caption)", "Finish typing and return focus to photos for arrow navigation"),
            ("Shift+Enter (in Caption)", "Insert a new line inside a photo caption"),
            ("Esc (in text fields)", "Leave Caption, Tag, or Search box so shortcuts work again"),
            ("Delete", "Remove selected photo(s) from project list (Solo mode only; originals untouched)"),
        ],
    ),
    (
        "2. Book Layout",
        [
            ("↑ / ←", "Go to previous page (in Spread View, steps back to Unfolded Cover from Page 1)"),
            ("↓ / →", "Go to next page / spread"),
            ("Double-click (in Pages / Spread)", "Open that page or Cover & Spine in single-page edit mode"),
            ("R", "Rotate selected or hovered photo 90° clockwise (including Cover photos)"),
            ("C", "Focus the Caption box for the active photo slot (or Story text box)"),
            ("Ctrl+B / Ctrl+I / Ctrl+U", "Bold, Italic, or Underline text inside Photo Captions & Story boxes"),
            ("Enter (in Photo Caption)", "Finish typing and return focus to page (Shift+Enter for new line)"),
            ("Shift + Drag (on photo)", "Enter crop mode, pan image, and reveal resize handles (works on Cover photos too)"),
            ("Shift + Mouse Wheel", "Zoom photo crop in or out inside its slot or Cover zone"),
            ("Double-click (on slot)", "Enter crop mode on a photo, or jump into Story text editing"),
            ("Esc / Enter (crop mode)", "Exit crop mode"),
        ],
    ),
    (
        "Startup Launcher",
        [
            ("↑ / ↓", "Select a recent project"),
            ("Enter", "Open the selected (default: most recent) project"),
        ],
    ),
]

USER_GUIDE_HTML = """
<h2>Welcome to Photobook</h2>
<p>
Photobook is a non-destructive Linux/KDE studio for organizing photos, writing captions and stories,
laying out print pages, and exporting print-ready PDFs.
</p>
<p>
<b>Your original photos are never modified, renamed, or deleted.</b>
All rotations, crops, tags, captions, dates, family ages, and page layouts are saved strictly inside
your <code>PhotoBook.json</code> project file.
</p>

<h3>Project Modes: Portable vs. Solo (This PC Only)</h3>
<ul>
  <li>
    <b>Portable — Project Folder (Relative Paths):</b>
    Keeps all photos and <code>PhotoBook.json</code> together inside one self-contained folder using
    relative file paths. Any photos or folders you drag and drop (or add via <i>Add Photos…</i>) are
    safely copied next to <code>PhotoBook.json</code>, and the folder is automatically watched so new
    photos placed into it appear automatically.
    <br/>
    <b>Using Portable mode collaboratively on a shared drive:</b>
    Place your Portable project folder on a shared or synced drive (such as <b>Synology Drive</b>,
    <b>Nextcloud</b>, a local <b>NAS</b>, or a shared USB drive). Because all photo paths are relative,
    anyone with access to that folder can open <code>PhotoBook.json</code> on their own computer and see
    every photo and page identically. To avoid conflicting saves, take turns editing — save and close
    Photobook (and let the folder finish syncing) before the next person opens it.
  </li>
  <li>
    <b>Solo — This PC Only (Absolute Paths):</b>
    Saves the photobook JSON file anywhere on your computer and links photos directly from where they
    already live on disk without copying them. Drag and drop individual photos, groups, or entire folders
    (non-image files are automatically filtered out). Includes <b>File → Save As…</b> for keeping multiple
    versions, <b>Remove</b> / <b>Remove Excluded</b> to clean up your project list, and
    <b>Edit → Fix Broken Photo Paths…</b> to automatically relink photos if folders are moved or renamed later.
  </li>
</ul>

<h3>Step 1: Organize &amp; Caption</h3>
<ul>
  <li>Switch between <b>Gallery Grid (G)</b> for fast overview and <b>Filmstrip View (E)</b> for large previews.</li>
  <li>Select one or many photos (Ctrl/Shift-click) to batch-add tags, toggle <b>Include in Book (X)</b>, or rotate (<b>R</b> or hover ↺/↻ buttons).</li>
  <li>Press <b>C</b> to jump straight into the <b>Caption / Description</b> box, format emphasis with the <b>B</b> / <i>I</i> / <u>U</u> buttons (or <b>Ctrl+B</b>, <b>Ctrl+I</b>, <b>Ctrl+U</b>), and press <b>Enter</b> to leave the box so arrow keys or <b>Tab</b> immediately advance to the next photo.</li>
  <li>Photos with tags show a green <b>T</b> badge; photos with captions show a blue <b>C</b> badge.</li>
</ul>

<h3>Step 2: Book Layout</h3>
<ul>
  <li><b>Add &amp; swap photos:</b> Drag photos from the chronological bottom strip onto any page slot (or double-click a photo in the strip to place it into the next empty slot). Drag one slot onto another to swap them, or drag a photo back down onto the bottom strip to remove it from the page.</li>
  <li><b>Flip pages:</b> Use <b>↑ / ←</b> (previous page) and <b>↓ / →</b> (next page), click pages in the left sidebar, or drag pages up/down in the sidebar to reorder them.</li>
  <li><b>Crop &amp; rotate:</b> Hold <b>Shift</b> and drag a photo (or double-click it) to pan and resize its crop inside the frame. Hover any placed photo for quick <b>Rotate (↺/↻)</b>, <b>Date (DD-MM-YYYY)</b>, and <b>Family age</b> checkboxes.</li>
  <li><b>Family ages:</b> Manage family birthdates under <b>Edit → Family (Ages)…</b>. Ages are computed automatically from each photo's date — showing years and months up to 5 years old, and whole years from 5 onwards.</li>
  <li><b>Title, Blank &amp; Story pages:</b> Pick <b>Title Page</b>, <b>Blank Page</b>, or a <i>Story &amp; Title</i> template for front-matter, clean breaks, and written memories. Page numbers follow traditional book pagination and can be toggled on or off per page via the <b>Page #</b> checkbox (automatically off on Title, Blank, Chapter, and Full Bleed pages).</li>
</ul>

<h3>Step 3: Cover &amp; Spine, Spread View &amp; Publish for Print</h3>
<ul>
  <li><b>Unified Cover &amp; Spine Editor:</b> Click <b>Front Cover</b>, <b>Spine (12 mm)</b>, or <b>Back Cover</b> at the top of the Pages sidebar to design them with the exact same page editor, templates, rich text, drag-and-drop photos, crop/zoom, and <b>Page BG</b> color picker as interior pages. On the Spine, text automatically renders vertically along the spine and you can adjust the spine width (starting at 12 mm) right in the top bar.</li>
  <li><b>Print Guides &amp; Spread View:</b> <b>Print Guides</b> are enabled by default so you can always see bleed, trim, and quiet-area safe zones (5 mm outer / 12 mm inner spine). Toggle <b>Spread View</b> to preview <b>Back Cover | Spine | Front Cover</b> together whenever a cover or spine is selected, or facing interior spreads (with clean white inside covers/endpapers). Double-click any section in the sidebar or spread preview to jump straight back to single-page editing.</li>
  <li><b>Import Settings from Another Project:</b> Reuse your page size, margins, typography, cover/spine specs, family birthdates, and custom tags across books — without copying any photos or pages — from the <b>New Project</b> wizard or <b>File → Import Settings from Project…</b>.</li>
  <li><b>Page Background Palette &amp; Smart Text Contrast:</b> Use the 1-click <b>BG</b> swatch buttons at the top of Book Layout (<b>White</b>, <b>Black</b>, and your book's <b>5-color palette</b>) to color any page, cover, or spine instantly. Click <b>Palette…</b> to choose from 10 curated 5-color print palettes or customize swatches. Font colors automatically switch between dark and light ink for high contrast on every background, with a 1-click <b>Text: Auto / Dark / Light</b> override right beside the swatches.</li>
  <li><b>No Padding (Full Bleed) &amp; Overlay Captions:</b> Check <b>No Padding</b> next to <i>Photo Layouts</i> to remove all margins and photo gutters on any layout so photos fill the page edge-to-edge and extend into the print bleed. When enabled, photo captions render in a clean rectangular box in the lower-left corner of each photo (toggleable between <b>Dark</b> with white text and <b>Light</b> with dark text, for the whole page or per photo). Page numbers automatically hide on No-Padding pages (or appear in a matching corner badge if you re-enable <b>Page #</b>).</li>
  <li><b>Full Bleed &amp; Live DPI:</b> Watch the live <b>Print resolution (DPI)</b> badge on selected photos to verify 300+ DPI at full-bleed print size.</li>
  <li><b>Publish PDF (Ctrl+Shift+E):</b> Export print-ready <b>Interior</b>, <b>Front Cover</b>, <b>Back Cover</b>, and separate <b>Spine</b> PDFs (plus an optional Combined Cover Wrap PDF) in one click — with preflight checks (300 DPI, quiet margins, spine width, multiple-of-4 page count), optional automatic blank-page padding to a multiple of 4, and exact PDF <code>TrimBox</code> and <code>BleedBox</code> metadata.</li>
</ul>
"""


class HelpDialog(QDialog):
    """Tabbed Help & Keyboard Shortcuts reference dialog."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Photobook — Help & Keyboard Shortcuts")
        self.setWindowIcon(theme_icon("help-contents", "help-about"))
        self.resize(740, 580)
        self.setMinimumSize(620, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_shortcuts_tab(), theme_icon("configure-shortcuts", "input-keyboard"), "Keyboard Shortcuts")
        tabs.addTab(self._build_guide_tab(), theme_icon("help-contents", "document-properties"), "How Photobook Works")
        root.addWidget(tabs, 1)
        self.tabs = tabs

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.accept)
        btns.accepted.connect(self.accept)
        root.addWidget(btns)

    def _build_shortcuts_tab(self) -> QWidget:
        wrapper = QWidget()
        lay = QVBoxLayout(wrapper)
        lay.setContentsMargins(6, 6, 6, 6)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setFrameShape(QFrame.Shape.NoFrame)
        self.shortcuts_browser = browser
        self._render_shortcuts_html()
        lay.addWidget(browser, 1)
        return wrapper

    def _render_shortcuts_html(self) -> None:
        pal = self.palette()
        dark = is_dark_palette(pal)
        base = pal.color(QPalette.ColorRole.Base)
        text = pal.color(QPalette.ColorRole.WindowText)
        accent = pal.color(QPalette.ColorRole.Highlight)
        muted = blend_colors(text, base, 0.40)
        border = blend_colors(base, text, 0.18 if dark else 0.14)
        key_bg = blend_colors(base, text, 0.14 if dark else 0.07)
        key_border = blend_colors(base, text, 0.30 if dark else 0.24)
        row_alt = blend_colors(base, text, 0.05 if dark else 0.03)

        parts: list[str] = [
            f"""
            <style>
              body {{ color: {text.name()}; line-height: 1.45; }}
              p.intro {{ color: {muted.name()}; margin: 4px 0 14px 0; }}
              h3 {{ color: {accent.name()}; margin: 16px 0 6px 0; padding-bottom: 4px; border-bottom: 1px solid {border.name()}; }}
              table.sc {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; }}
              table.sc td {{ padding: 6px 8px; vertical-align: middle; border-bottom: 1px solid {border.name()}; }}
              table.sc tr.alt td {{ background-color: {row_alt.name()}; }}
              td.keycol {{ width: 34%; white-space: nowrap; }}
              span.kbd {{
                font-family: monospace;
                font-weight: 700;
                background-color: {key_bg.name()};
                border: 1px solid {key_border.name()};
                padding: 2px 6px;
              }}
            </style>
            <p class="intro">
              Single-key shortcuts (<b>X</b>, <b>R</b>, <b>C</b>, <b>G</b>, <b>E</b>, arrows) work whenever you are
              not actively typing in a text box. Press <b>Esc</b> (or <b>Enter</b> in a caption box) to return to
              keyboard navigation.
            </p>
            """
        ]

        for section_title, items in KEYBOARD_SHORTCUTS:
            parts.append(f"<h3>{html.escape(section_title)}</h3>")
            parts.append('<table class="sc">')
            for idx, (keys, desc) in enumerate(items):
                row_cls = ' class="alt"' if idx % 2 == 1 else ""
                parts.append(
                    f"<tr{row_cls}>"
                    f'<td class="keycol"><span class="kbd">{html.escape(keys)}</span></td>'
                    f"<td>{html.escape(desc)}</td>"
                    f"</tr>"
                )
            parts.append("</table>")

        self.shortcuts_browser.setHtml("".join(parts))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if hasattr(self, "shortcuts_browser") and event.type() in (
            event.Type.PaletteChange,
            event.Type.ApplicationPaletteChange,
        ):
            self._render_shortcuts_html()

    def _build_guide_tab(self) -> QWidget:
        wrapper = QWidget()
        lay = QVBoxLayout(wrapper)
        lay.setContentsMargins(6, 6, 6, 6)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setFrameShape(QFrame.Shape.NoFrame)
        browser.setHtml(USER_GUIDE_HTML)
        lay.addWidget(browser, 1)
        self.guide_browser = browser
        return wrapper
