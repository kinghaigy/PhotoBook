"""Reusable custom KDE-palette-aware widgets (sliding toggle switch, etc.)."""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, pyqtProperty
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import QAbstractButton, QWidget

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
