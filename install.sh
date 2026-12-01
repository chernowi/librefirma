#!/usr/bin/env bash
# Install LibreFirma for the current user, without root, on distros where the
# APT repository isn't an option (Fedora, Arch, ...). On Ubuntu/Debian prefer:
#   https://chernowi.github.io/librefirma/
#
#   ./install.sh              install or update
#   ./install.sh --uninstall
set -euo pipefail

APP_ID="io.github.chernowi.LibreFirma"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/librefirma-app"
BIN_DIR="$HOME/.local/bin"
BIN="$BIN_DIR/librefirma"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

refresh_caches() {
    command -v update-desktop-database >/dev/null && update-desktop-database -q "$DATA_HOME/applications" || true
    command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" || true
}

remove_sello() {
    # LibreFirma was first called Sello; clean up that install if present.
    rm -rf "$DATA_HOME/sello"
    rm -f "$BIN_DIR/sello" "$DATA_HOME/applications/io.github.sello.Sello.desktop" \
          "$DATA_HOME/icons/hicolor/scalable/apps/io.github.sello.Sello.svg"
}

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -rf "$APP_DIR"
    rm -f "$BIN" "$DATA_HOME/applications/$APP_ID.desktop" \
          "$DATA_HOME/icons/hicolor/scalable/apps/$APP_ID.svg"
    refresh_caches
    echo "LibreFirma removed. Your certificates and settings remain in"
    echo "  $DATA_HOME/librefirma and ~/.config/librefirma"
    exit 0
fi

# The GTK bindings come from the system, so use the system Python
# (a conda/pyenv python on PATH usually lacks them).
PY=""
for candidate in /usr/bin/python3 "$(command -v python3 || true)"; do
    [[ -x "$candidate" ]] || continue
    if "$candidate" - <<'PYCHECK' 2>/dev/null; then
import sys, gi, cairo
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw
assert sys.version_info >= (3, 11)
assert (Adw.MAJOR_VERSION, Adw.MINOR_VERSION) >= (1, 5)
PYCHECK
        PY="$candidate"; break
    fi
done

if [[ -z "$PY" ]]; then
    cat >&2 <<'MSG'
LibreFirma needs Python 3.11+ with GTK 4, libadwaita 1.5+ and pycairo bindings.
Install them with your package manager, then run this script again:

  Fedora:  sudo dnf install python3-gobject gtk4 libadwaita libsecret
  Arch:    sudo pacman -S python-gobject python-cairo gtk4 libadwaita libsecret
  Debian/Ubuntu: needs Ubuntu 24.04+ or Debian 13+, which use the APT repository.
MSG
    exit 1
fi

echo "Using $PY"
mkdir -p "$APP_DIR"
if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
    "$PY" -m venv --system-site-packages "$APP_DIR/venv"
fi
echo "Installing libraries (pyHanko, pdfium)…"
"$APP_DIR/venv/bin/python" -m pip install --quiet --disable-pip-version-check \
    --upgrade -r "$SRC/requirements.txt"

rm -rf "$APP_DIR/librefirma"
cp -r "$SRC/librefirma" "$APP_DIR/librefirma"
find "$APP_DIR/librefirma" -name '__pycache__' -prune -exec rm -rf {} +

mkdir -p "$BIN_DIR"
cat > "$BIN" <<LAUNCH
#!/bin/sh
PYTHONPATH="$APP_DIR" exec "$APP_DIR/venv/bin/python" -m librefirma "\$@"
LAUNCH
chmod +x "$BIN"

install -Dm644 "$SRC/data/$APP_ID.svg" "$DATA_HOME/icons/hicolor/scalable/apps/$APP_ID.svg"
mkdir -p "$DATA_HOME/applications"
sed "s|^Exec=librefirma|Exec=$BIN|" "$SRC/data/$APP_ID.desktop" > "$DATA_HOME/applications/$APP_ID.desktop"
remove_sello
refresh_caches

echo
echo "LibreFirma installed. Find it in your app grid, or run: librefirma"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "(Add $BIN_DIR to PATH to run it from a terminal.)";; esac
