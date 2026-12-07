"""Book 5-color background palette picker dialog with curated print-friendly palettes & custom swatch editing."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import (
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..models.book_format import (
    COLOR_PALETTE_PRESETS,
    ColorPalettePreset,
    is_dark_hex_color,
    normalize_palette_colors,
)
from .theme import theme_icon


def make_swatch_button_stylesheet(hex_color: str, *, active: bool, accent_hex: str) -> str:
    """Clean rounded color swatch stylesheet with crisp border and active highlight ring."""
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#FFFFFF")
    dark = is_dark_hex_color(c.name())
    idle_border = "#6E7681" if dark else "#A8B0BA"
    if active:
        return (
            f"QPushButton {{ background-color: {c.name()}; border: 2px solid {accent_hex}; "
            f"border-radius: 5px; padding: 0px; }}"
        )
    return (
        f"QPushButton {{ background-color: {c.name()}; border: 1px solid {idle_border}; "
        f"border-radius: 5px; padding: 0px; }}"
        f"QPushButton:hover {{ border: 2px solid {accent_hex}; }}"
    )


class _PaletteRowCard(QFrame):
    """Clickable row displaying a named 5-color palette preset."""

    selected = pyqtSignal(object)  # ColorPalettePreset

    def __init__(self, preset: ColorPalettePreset, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.preset = preset
        self.setObjectName("ModeCard")
        self.setProperty("selected", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 7, 10, 7)
        row.setSpacing(8)

        name_lbl = QLabel(preset.name)
        name_lbl.setStyleSheet("font-weight: 600;")
        row.addWidget(name_lbl, 1)

        for hex_col in preset.colors:
            sw = QLabel()
            sw.setFixedSize(26, 22)
            sw.setToolTip(hex_col)
            border = "#6E7681" if is_dark_hex_color(hex_col) else "#AEB6C0"
            sw.setStyleSheet(
                f"background-color: {hex_col}; border: 1px solid {border}; border-radius: 4px;"
            )
            row.addWidget(sw)

    def set_selected(self, is_selected: bool) -> None:
        self.setProperty("selected", is_selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.preset)
        super().mousePressEvent(event)


class PalettePickerDialog(QDialog):
    """Choose a 5-color book palette from popular presets or customize individual swatches."""

    def __init__(
        self,
        current_name: str,
        current_colors: list[str] | tuple[str, ...],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Book Color Palette (5 Colors)")
        self.resize(520, 560)
        self.setMinimumSize(460, 480)

        self._palette_name: str = current_name or "Custom"
        self._colors: list[str] = normalize_palette_colors(current_colors)
        self.one_off_page_color: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        title = QLabel("Choose a 5-Color Page Palette")
        title.setObjectName("HeroTitle")
        root.addWidget(title)

        sub = QLabel(
            "These 5 colors appear alongside White and Black as 1-click background swatches at the top of "
            "Book Layout. Text contrast adapts automatically to light or dark backgrounds."
        )
        sub.setObjectName("MutedLabel")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Scrollable list of popular curated palettes
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        list_wrap = QWidget()
        list_lay = QVBoxLayout(list_wrap)
        list_lay.setContentsMargins(2, 2, 6, 2)
        list_lay.setSpacing(6)
        self._preset_cards: list[_PaletteRowCard] = []
        for preset in COLOR_PALETTE_PRESETS:
            card = _PaletteRowCard(preset)
            card.selected.connect(self._on_preset_selected)
            self._preset_cards.append(card)
            list_lay.addWidget(card)
        list_lay.addStretch()
        scroll.setWidget(list_wrap)
        root.addWidget(scroll, 1)

        # Active 5-color editor strip
        active_card = QFrame()
        active_card.setObjectName("Card")
        ac_lay = QVBoxLayout(active_card)
        ac_lay.setContentsMargins(12, 10, 12, 10)
        ac_lay.setSpacing(8)

        ac_hdr = QHBoxLayout()
        self.active_name_lbl = QLabel()
        self.active_name_lbl.setObjectName("SectionTitle")
        ac_hdr.addWidget(self.active_name_lbl)
        ac_hdr.addStretch()
        tip = QLabel("Click any swatch to customize")
        tip.setObjectName("MutedLabel")
        ac_hdr.addWidget(tip)
        ac_lay.addLayout(ac_hdr)

        sw_row = QHBoxLayout()
        sw_row.setSpacing(10)
        self._edit_btns: list[QPushButton] = []
        self._edit_hex_lbls: list[QLabel] = []
        for i in range(5):
            col_w = QWidget()
            col_l = QVBoxLayout(col_w)
            col_l.setContentsMargins(0, 0, 0, 0)
            col_l.setSpacing(3)
            btn = QPushButton()
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, idx=i: self._edit_swatch(idx))
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setObjectName("MutedLabel")
            lbl.setStyleSheet("font-size: 10px; font-family: monospace;")
            col_l.addWidget(btn)
            col_l.addWidget(lbl)
            self._edit_btns.append(btn)
            self._edit_hex_lbls.append(lbl)
            sw_row.addWidget(col_w, 1)
        ac_lay.addLayout(sw_row)
        root.addWidget(active_card)

        # Bottom row: one-off page color + OK/Cancel
        bot_row = QHBoxLayout()
        custom_page_btn = QPushButton(theme_icon("color-picker", "fill-color"), "Custom Color for This Page Only…")
        custom_page_btn.clicked.connect(self._pick_one_off_page_color)
        bot_row.addWidget(custom_page_btn)
        bot_row.addStretch()

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("Use Palette")
        ok_btn.setObjectName("PrimaryButton")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        bot_row.addWidget(btns)
        root.addLayout(bot_row)

        self._refresh_active_swatches()

    def result_palette(self) -> tuple[str, list[str]]:
        return (self._palette_name, list(self._colors))

    def _on_preset_selected(self, preset: ColorPalettePreset) -> None:
        self._palette_name = preset.name
        self._colors = list(preset.colors)
        self._refresh_active_swatches()

    def _edit_swatch(self, idx: int) -> None:
        col = QColorDialog.getColor(QColor(self._colors[idx]), self, f"Customize Palette Color {idx + 1}")
        if col.isValid():
            self._colors[idx] = col.name().upper()
            self._palette_name = "Custom"
            self._refresh_active_swatches()

    def _pick_one_off_page_color(self) -> None:
        col = QColorDialog.getColor(QColor(self._colors[0]), self, "Custom Background Color (This Page Only)")
        if col.isValid():
            self.one_off_page_color = col.name().upper()
            self.accept()

    def _refresh_active_swatches(self) -> None:
        accent_hex = self.palette().color(QPalette.ColorRole.Highlight).name()
        self.active_name_lbl.setText(f"Active Palette: {self._palette_name}")
        cur_tuple = tuple(c.upper() for c in self._colors)
        for card in self._preset_cards:
            card.set_selected(tuple(c.upper() for c in card.preset.colors) == cur_tuple)
        for i, hex_col in enumerate(self._colors):
            self._edit_btns[i].setStyleSheet(
                make_swatch_button_stylesheet(hex_col, active=False, accent_hex=accent_hex)
            )
            self._edit_hex_lbls[i].setText(hex_col)
