"""KDE/Breeze-native light & dark mode theme helpers driven purely by system QPalette."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QStyleFactory

from ..models.templates import PageTemplate, compute_slot_rect


def is_dark_palette(palette: QPalette) -> bool:
    return palette.color(QPalette.ColorRole.Window).lightness() < 128


def blend_colors(c1: QColor, c2: QColor, ratio: float) -> QColor:
    """Blend c1 toward c2 by ratio in [0.0, 1.0]."""
    inv = 1.0 - ratio
    return QColor(
        int(round(c1.red() * inv + c2.red() * ratio)),
        int(round(c1.green() * inv + c2.green() * ratio)),
        int(round(c1.blue() * inv + c2.blue() * ratio)),
        int(round(c1.alpha() * inv + c2.alpha() * ratio)),
    )


def theme_icon(name: str, fallback: str | None = None) -> QIcon:
    """Load a KDE/freedesktop theme icon (Breeze / Breeze-Dark) with graceful fallback."""
    icon = QIcon.fromTheme(name)
    if not icon.isNull():
        return icon
    if fallback:
        icon = QIcon.fromTheme(fallback)
        if not icon.isNull():
            return icon
    return QIcon()


def configure_kde_style(app: QApplication) -> None:
    """Respect native KDE Plasma style (Breeze) on desktop while staying safe in offscreen mode."""
    if app.platformName().lower() not in ("offscreen", "minimal"):
        available = {k.lower(): k for k in QStyleFactory.keys()}
        current = app.style().objectName().lower()
        if current in ("windows", "fusion") and "breeze" in available:
            app.setStyle(available["breeze"])
    apply_app_stylesheet(app)


def build_app_stylesheet(palette: QPalette) -> str:
    """Generate minimal modern QSS layered cleanly over Breeze/Fusion using live QPalette colors."""
    dark = is_dark_palette(palette)
    win = palette.color(QPalette.ColorRole.Window)
    base = palette.color(QPalette.ColorRole.Base)
    text = palette.color(QPalette.ColorRole.WindowText)
    accent = palette.color(QPalette.ColorRole.Highlight)
    accent_text = palette.color(QPalette.ColorRole.HighlightedText)

    border = blend_colors(win, text, 0.16 if dark else 0.14)
    subtle_bg = blend_colors(win, base, 0.55)
    card_bg = blend_colors(base, win, 0.18 if dark else 0.05)
    hover_bg = blend_colors(win, accent, 0.16 if dark else 0.11)
    muted_text = blend_colors(text, win, 0.42)
    pill_bg = blend_colors(win, text, 0.10 if dark else 0.07)

    return f"""
    /* Subtle modern refinements that preserve native KDE Breeze controls & palette */
    QFrame#HeaderBar {{
        background-color: {subtle_bg.name()};
        border-bottom: 1px solid {border.name()};
    }}
    QFrame#SidebarPanel, QFrame#InspectorPanel, QFrame#TrayPanel {{
        background-color: {subtle_bg.name()};
        border: 1px solid {border.name()};
    }}
    QFrame#Card {{
        background-color: {card_bg.name()};
        border: 1px solid {border.name()};
        border-radius: 8px;
    }}
    QFrame#ModeCard {{
        background-color: {card_bg.name()};
        border: 1px solid {border.name()};
        border-radius: 10px;
    }}
    QFrame#ModeCard[selected="true"] {{
        background-color: {hover_bg.name()};
        border: 2px solid {accent.name()};
        border-radius: 10px;
    }}
    QLabel#MutedLabel {{
        color: {muted_text.name()};
    }}
    QLabel#SectionTitle {{
        font-weight: 600;
        font-size: 13px;
    }}
    QLabel#HeroTitle {{
        font-weight: 700;
        font-size: 20px;
    }}
    QPushButton#NavTab {{
        padding: 6px 14px;
        border-radius: 6px;
        border: 1px solid transparent;
        background: transparent;
        font-weight: 600;
    }}
    QPushButton#NavTab:hover {{
        background-color: {hover_bg.name()};
    }}
    QPushButton#NavTab:checked {{
        background-color: {accent.name()};
        color: {accent_text.name()};
    }}
    QPushButton#PrimaryButton {{
        background-color: {accent.name()};
        color: {accent_text.name()};
        border: 1px solid {accent.name()};
        border-radius: 6px;
        padding: 6px 14px;
        font-weight: 600;
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: {accent.lighter(110).name()};
    }}
    QPushButton#TagChip {{
        background-color: {pill_bg.name()};
        border: 1px solid {border.name()};
        border-radius: 12px;
        padding: 3px 10px;
        font-size: 12px;
    }}
    QPushButton#TagChip:hover {{
        background-color: {hover_bg.name()};
        border-color: {accent.name()};
    }}
    QPushButton#TagChip:checked {{
        background-color: {accent.name()};
        color: {accent_text.name()};
        border-color: {accent.name()};
    }}
    QToolButton#TemplateButton {{
        border: 1px solid {border.name()};
        border-radius: 6px;
        padding: 4px 2px;
        font-size: 11px;
        background-color: {card_bg.name()};
    }}
    QToolButton#TemplateButton:hover {{
        border-color: {accent.name()};
        background-color: {hover_bg.name()};
    }}
    QToolButton#TemplateButton:checked {{
        border: 2px solid {accent.name()};
        background-color: {hover_bg.name()};
    }}
    QListWidget#RecentProjectsList::item:selected {{
        background-color: {hover_bg.name()};
        border: 1px solid {accent.name()};
        border-radius: 6px;
    }}
    QScrollArea#TagScrollArea, QWidget#TagBarWidget {{
        background: transparent;
    }}
    """


def apply_app_stylesheet(app: QApplication) -> None:
    qss = build_app_stylesheet(app.palette())
    if app.styleSheet() != qss:
        app.setStyleSheet(qss)


def make_template_icon(template: PageTemplate, palette: QPalette, size: QSize = QSize(56, 42)) -> QIcon:
    """Render a crisp vector thumbnail icon of a page layout template."""
    pm = QPixmap(size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    dark = is_dark_palette(palette)
    text = palette.color(QPalette.ColorRole.WindowText)
    base = palette.color(QPalette.ColorRole.Base)
    accent = palette.color(QPalette.ColorRole.Highlight)

    paper_bg = blend_colors(base, text, 0.06 if dark else 0.02)
    paper_border = blend_colors(base, text, 0.35)
    slot_fill = blend_colors(accent, base, 0.55 if dark else 0.62)
    slot_border = blend_colors(accent, text, 0.25)

    page_rect = QRectF(2.5, 2.5, size.width() - 5.0, size.height() - 5.0)
    painter.setBrush(paper_bg)
    painter.setPen(QPen(paper_border, 1.1))
    painter.drawRoundedRect(page_rect, 2.5, 2.5)

    margin = 0.0 if getattr(template, "full_bleed", False) else 4.5
    content_x = page_rect.x() + margin
    content_y = page_rect.y() + margin
    content_w = page_rect.width() - 2 * margin
    content_h = page_rect.height() - 2 * margin

    if not template.slots:
        # Clean blank page icon with subtle dashed interior rectangle
        blank_pen = QPen(blend_colors(paper_border, paper_bg, 0.35), 0.9, Qt.PenStyle.DashLine)
        painter.setPen(blank_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(content_x, content_y, content_w, content_h), 1.2, 1.2)

    for spec in template.slots:
        sx, sy, sw, sh = compute_slot_rect(
            content_x,
            content_y,
            content_w,
            content_h,
            spec,
            gutter=2.2,
            inset_fraction=template.inset_fraction,
        )
        r = QRectF(sx, sy, sw, sh)
        if spec.kind == "text":
            text_bg = blend_colors(paper_bg, text, 0.08)
            painter.setBrush(text_bg)
            painter.setPen(QPen(paper_border, 0.8))
            painter.drawRoundedRect(r, 1.2, 1.2)
            # Miniature text lines inside text slot icon
            line_pen = QPen(blend_colors(text, paper_bg, 0.45), 1.1)
            painter.setPen(line_pen)
            pad_x = max(2.2, sw * 0.14)
            lines = 3 if spec.valign == "center" else 4
            start_y = r.center().y() - (lines - 1) * 2.2 if spec.valign == "center" else r.top() + 4.0
            for i in range(lines):
                ly = start_y + i * 4.2
                if ly > r.bottom() - 2.5:
                    break
                frac = 0.72 if i == lines - 1 else (0.6 if (i == 0 and spec.valign == "center") else 1.0)
                lw = max(4.0, (sw - 2 * pad_x) * frac)
                lx = r.center().x() - lw * 0.5 if spec.valign == "center" else r.left() + pad_x
                painter.drawLine(int(round(lx)), int(round(ly)), int(round(lx + lw)), int(round(ly)))
        else:
            painter.setBrush(slot_fill)
            painter.setPen(QPen(slot_border, 0.9))
            painter.drawRoundedRect(r, 1.2, 1.2)

    painter.end()
    return QIcon(pm)
