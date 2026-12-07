"""Reusable custom KDE-palette-aware widgets (sliding toggle switch, etc.)."""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, pyqtProperty
from PyQt6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QTextCharFormat
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QPushButton, QTextEdit, QWidget

from ..models.rich_text import document_to_rich_text, rich_text_to_html
from .theme import blend_colors, is_dark_palette


class ToggleSwitch(QAbstractButton):
    """Modern sliding pill toggle switch that adapts to KDE Light/Dark QPalette and supports mixed state."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 24)
        self._mixed = False
        self._thumb_pos = 0.0
        self._anim = QPropertyAnimation(self, b"thumb_pos", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._on_toggled)

    def sizeHint(self) -> QSize:
        return QSize(46, 24)

    @pyqtProperty(float)
    def thumb_pos(self) -> float:
        return self._thumb_pos

    @thumb_pos.setter
    def thumb_pos(self, value: float) -> None:
        self._thumb_pos = float(value)
        self.update()

    def is_mixed(self) -> bool:
        return self._mixed

    def set_state(self, checked: bool, *, mixed: bool = False, animate: bool = False) -> None:
        """Programmatically set toggle state without firing toggled signals."""
        self._mixed = mixed
        self.blockSignals(True)
        self.setChecked(checked and not mixed)
        self.blockSignals(False)
        target = 0.5 if mixed else (1.0 if checked else 0.0)
        if animate:
            self._animate_to(target)
        else:
            self._anim.stop()
            self._thumb_pos = target
            self.update()

    def _on_toggled(self, checked: bool) -> None:
        self._mixed = False
        self._animate_to(1.0 if checked else 0.0)

    def _animate_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._thumb_pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pal = self.palette()
        dark = is_dark_palette(pal)
        win = pal.color(QPalette.ColorRole.Window)
        text = pal.color(QPalette.ColorRole.WindowText)
        accent = pal.color(QPalette.ColorRole.Highlight)

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = rect.height() * 0.5

        off_track = blend_colors(win, text, 0.24 if dark else 0.22)
        if not self.isEnabled():
            track_col = blend_colors(win, text, 0.14)
        elif self._mixed:
            track_col = blend_colors(off_track, accent, 0.55)
        else:
            track_col = blend_colors(off_track, accent, self._thumb_pos)

        painter.setBrush(track_col)
        border_col = accent if self.hasFocus() else blend_colors(track_col, text, 0.18)
        painter.setPen(QPen(border_col, 1.5 if self.hasFocus() else 1.0))
        painter.drawRoundedRect(rect, radius, radius)

        # Thumb circle
        margin = 3.0
        diam = rect.height() - 2.0 * margin
        min_x = rect.left() + margin
        max_x = rect.right() - margin - diam
        cx = min_x + (max_x - min_x) * self._thumb_pos
        thumb_rect = QRectF(cx, rect.top() + margin, diam, diam)

        thumb_col = QColor("#FFFFFF") if self.isEnabled() else blend_colors(win, QColor("#FFFFFF"), 0.5)
        painter.setBrush(thumb_col)
        painter.setPen(QPen(QColor(0, 0, 0, 45), 0.8))
        painter.drawEllipse(thumb_rect)

        painter.end()


class RichTextEdit(QTextEdit):
    """QTextEdit supporting clean inline Bold (Ctrl+B), Italic (Ctrl+I), and Underline (Ctrl+U)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._toolbar: RichTextToolbar | None = None
        self.setAcceptRichText(True)
        self.setTabChangesFocus(True)

    def attach_toolbar(self, toolbar: RichTextToolbar) -> None:
        self._toolbar = toolbar
        toolbar.setEnabled(self.isEnabled())

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        if self._toolbar is not None:
            self._toolbar.setEnabled(enabled)

    def to_rich_text(self) -> str:
        """Serialize content to minimal inline markup (<b>, <i>, <u>) or plain text when unformatted."""
        return document_to_rich_text(self.document())

    def set_rich_text(self, value: str) -> None:
        """Load stored plain or inline-formatted text without leaving stale character formats."""
        value = value or ""
        if self.to_rich_text() == value:
            return
        prev = self.blockSignals(True)
        self.clear()
        self.setCurrentCharFormat(QTextCharFormat())
        if value:
            self.setHtml(rich_text_to_html(value))
        self.blockSignals(prev)
        if self._toolbar is not None:
            self._toolbar.sync_from_editor()

    def is_bold(self) -> bool:
        return self.currentCharFormat().fontWeight() >= QFont.Weight.Bold

    def is_italic(self) -> bool:
        return self.currentCharFormat().fontItalic()

    def is_underline(self) -> bool:
        return self.currentCharFormat().fontUnderline()

    def _apply_char_format(self, fmt: QTextCharFormat) -> None:
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.mergeCharFormat(fmt)
            self.setTextCursor(cursor)
        self.mergeCurrentCharFormat(fmt)
        if self._toolbar is not None:
            self._toolbar.sync_from_editor()

    def toggle_bold(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontWeight(QFont.Weight.Normal if self.is_bold() else QFont.Weight.Bold)
        self._apply_char_format(fmt)

    def toggle_italic(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontItalic(not self.is_italic())
        self._apply_char_format(fmt)

    def toggle_underline(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontUnderline(not self.is_underline())
        self._apply_char_format(fmt)

    def insertFromMimeData(self, source) -> None:
        """Strip external fonts/colors when pasting from other apps so book styling stays consistent."""
        if source is not None and source.hasText():
            self.insertPlainText(source.text())
        else:
            super().insertFromMimeData(source)

    def keyPressEvent(self, event) -> None:
        mods = event.modifiers()
        ctrl_only = mods == Qt.KeyboardModifier.ControlModifier
        if ctrl_only:
            key = event.key()
            if key == Qt.Key.Key_B:
                self.toggle_bold()
                event.accept()
                return
            if key == Qt.Key.Key_I:
                self.toggle_italic()
                event.accept()
                return
            if key == Qt.Key.Key_U:
                self.toggle_underline()
                event.accept()
                return
        super().keyPressEvent(event)


class RichTextToolbar(QWidget):
    """Compact B / I / U formatting strip attached to a RichTextEdit."""

    def __init__(self, editor: RichTextEdit, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editor = editor
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.bold_btn = self._make_btn("B", "Bold (Ctrl+B)", bold=True)
        self.bold_btn.clicked.connect(editor.toggle_bold)

        self.italic_btn = self._make_btn("I", "Italic (Ctrl+I)", italic=True)
        self.italic_btn.clicked.connect(editor.toggle_italic)

        self.underline_btn = self._make_btn("U", "Underline (Ctrl+U)", underline=True)
        self.underline_btn.clicked.connect(editor.toggle_underline)

        lay.addWidget(self.bold_btn)
        lay.addWidget(self.italic_btn)
        lay.addWidget(self.underline_btn)
        lay.addStretch()

        editor.attach_toolbar(self)
        editor.currentCharFormatChanged.connect(lambda _fmt: self.sync_from_editor())
        editor.cursorPositionChanged.connect(self.sync_from_editor)
        editor.selectionChanged.connect(self.sync_from_editor)
        self.sync_from_editor()

    def _make_btn(
        self,
        text: str,
        tooltip: str,
        *,
        bold: bool = False,
        italic: bool = False,
        underline: bool = False,
    ) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setCheckable(True)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setFixedSize(26, 22)
        btn.setToolTip(tooltip)
        f = QFont(btn.font())
        f.setBold(bold)
        f.setItalic(italic)
        f.setUnderline(underline)
        btn.setFont(f)
        return btn

    def sync_from_editor(self) -> None:
        for btn, state in (
            (self.bold_btn, self._editor.is_bold()),
            (self.italic_btn, self._editor.is_italic()),
            (self.underline_btn, self._editor.is_underline()),
        ):
            btn.blockSignals(True)
            btn.setChecked(state)
            btn.blockSignals(False)
