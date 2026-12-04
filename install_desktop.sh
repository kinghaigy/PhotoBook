#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

mkdir -p "$APP_DIR" "$ICON_DIR"

# 1. Install scalable SVG application icon
cp "$REPO_DIR/photobook/assets/photobook.svg" "$ICON_DIR/photobook.svg"

# 2. Install photobook.desktop pointing to this repository's launcher
sed "s|/home/harrison/Projects/photobook|$REPO_DIR|g" \
    "$REPO_DIR/photobook.desktop" > "$APP_DIR/photobook.desktop"
chmod +x "$APP_DIR/photobook.desktop"

# 3. Refresh KDE Plasma / desktop icon & application caches
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APP_DIR" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true
fi
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6 2>/dev/null || true
fi

echo "Installed Photobook icon to: $ICON_DIR/photobook.svg"
echo "Installed desktop entry to:  $APP_DIR/photobook.desktop"
echo "Relaunch Photobook to see the icon in your KDE taskbar and Application Launcher."
