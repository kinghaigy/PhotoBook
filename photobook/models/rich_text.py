"""Minimal inline rich-text helpers supporting bold (<b>), italic (<i>), and underline (<u>)."""

from __future__ import annotations

import html
import re

from PyQt6.QtGui import QFont, QTextDocument

_INLINE_TAG_RE = re.compile(r"</?(?:b|strong|i|em|u)\b[^>]*>|<br\s*/?>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def has_inline_markup(text: str) -> bool:
    """Return True if text contains supported inline formatting tags (<b>, <i>, <u>, <br>)."""
    return bool(text and _INLINE_TAG_RE.search(text))


def rich_text_to_plain(text: str) -> str:
    """Return plain unformatted text for searching, tooltips, and non-empty checks."""
    if not text:
        return ""
    if not has_inline_markup(text):
        return text
    s = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    s = _ANY_TAG_RE.sub("", s)
    return html.unescape(s)


def rich_text_to_html(text: str, *, single_line: bool = False) -> str:
    """Convert stored plain or minimal-markup text into clean HTML for QTextDocument / QTextEdit."""
    if not text:
        return ""
    if has_inline_markup(text):
        s = text
        if single_line:
            s = re.sub(r"<br\s*/?>", " ", s, flags=re.IGNORECASE)
            s = s.replace("\r\n", " ").replace("\n", " ")
        else:
            s = s.replace("\r\n", "\n").replace("\n", "<br/>")
        return s

    escaped = html.escape(text)
    if single_line:
        return escaped.replace("\r\n", " ").replace("\n", " ")
    return escaped.replace("\r\n", "\n").replace("\n", "<br/>")


def document_to_rich_text(doc: QTextDocument) -> str:
    """
    Serialize a QTextDocument into clean minimal inline markup (<b>, <i>, <u>, newlines).

    Returns plain unescaped text when no bold/italic/underline formatting is present so
    plain captions and stories remain 100% clean in PhotoBook.json.
    """
    plain_lines: list[str] = []
    html_lines: list[str] = []
    any_format = False

    block = doc.begin()
    while block.isValid():
        plain_parts: list[str] = []
        html_parts: list[str] = []

        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid():
                raw_text = frag.text().replace("\u2028", "\n")
                fmt = frag.charFormat()
                is_bold = fmt.fontWeight() >= QFont.Weight.Bold
                is_italic = fmt.fontItalic()
                is_underline = fmt.fontUnderline()

                plain_parts.append(raw_text)
                seg = html.escape(raw_text)
                if is_bold or is_italic or is_underline:
                    any_format = True
                    if is_underline:
                        seg = f"<u>{seg}</u>"
                    if is_italic:
                        seg = f"<i>{seg}</i>"
                    if is_bold:
                        seg = f"<b>{seg}</b>"
                html_parts.append(seg)
            it += 1

        plain_lines.append("".join(plain_parts))
        html_lines.append("".join(html_parts))
        block = block.next()

    if not any_format:
        return "\n".join(plain_lines)
    return "\n".join(html_lines)
