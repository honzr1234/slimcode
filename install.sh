#!/usr/bin/env bash
# Install slimcode for the current user (no root needed):  ./install.sh
#   ./install.sh --deps        also install the system dependencies (asks for sudo)
#   ./install.sh --uninstall   remove it
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
SHARE="$PREFIX/share"
APP="$SHARE/slimcode"
APP_ID="dev.slimcode.App"

install_deps() {
  . /etc/os-release 2>/dev/null || true
  case "${ID:-} ${ID_LIKE:-}" in
    *arch*)   sudo pacman -S --needed python python-gobject gtk4 gtksourceview5 python-httpx python-textual python-rich git ;;
    *debian*|*ubuntu*) sudo apt install -y python3 python3-gi gir1.2-gtk-4.0 gir1.2-gtksource-5 python3-httpx python3-textual python3-rich git ;;
    *fedora*) sudo dnf install -y python3 python3-gobject gtk4 gtksourceview5 python3-httpx python3-textual python3-rich git ;;
    *suse*)   sudo zypper install -y python3 python3-gobject gtk4 typelib-1_0-GtkSource-5 python3-httpx git ;;
    *) echo "Unknown distro. Install: Python 3.10+, PyGObject, GTK4, (GtkSourceView 5), httpx, (textual, rich)." ;;
  esac
}

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -rf "$APP" "$PREFIX/bin/slimcode" "$SHARE/applications/$APP_ID.desktop" "$SHARE/icons/hicolor/scalable/apps/$APP_ID.svg"
  command -v update-desktop-database >/dev/null && update-desktop-database "$SHARE/applications" || true
  echo "slimcode removed (your settings stay in ~/.config/slimcode)."
  exit 0
fi

[[ "${1:-}" == "--deps" ]] && install_deps

python3 - <<'PY' || { echo "Missing dependencies. Run: ./install.sh --deps"; exit 1; }
import httpx, gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
PY

rm -rf "$APP"
mkdir -p "$APP" "$PREFIX/bin" "$SHARE/applications" "$SHARE/icons/hicolor/scalable/apps"
cp -r "$HERE/slimcode" "$APP/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +

cat > "$PREFIX/bin/slimcode" <<LAUNCH
#!/usr/bin/env bash
exec env PYTHONPATH="$APP\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m slimcode "\$@"
LAUNCH
chmod +x "$PREFIX/bin/slimcode"

install -Dm644 "$HERE/data/$APP_ID.desktop" "$SHARE/applications/$APP_ID.desktop"
sed -i "s|^Exec=.*|Exec=$PREFIX/bin/slimcode|" "$SHARE/applications/$APP_ID.desktop"
install -Dm644 "$HERE/data/$APP_ID.svg" "$SHARE/icons/hicolor/scalable/apps/$APP_ID.svg"
command -v update-desktop-database >/dev/null && update-desktop-database "$SHARE/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "$SHARE/icons/hicolor" 2>/dev/null || true

echo "Installed. Launch 'Slim Code' from your app menu, or run: slimcode"
case ":$PATH:" in *":$PREFIX/bin:"*) ;; *) echo "Note: add $PREFIX/bin to your PATH (e.g. in ~/.zshrc)." ;; esac
