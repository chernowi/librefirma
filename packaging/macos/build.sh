#!/usr/bin/env bash
# Build LibreFirma.app and a .dmg on macOS (Apple Silicon or Intel), from the
# top of the repository:
#
#   packaging/macos/build.sh        -> dist/LibreFirma-<version>-macos-<arch>.dmg
#
# Needs Homebrew. GTK 4, libadwaita and PyGObject come from Homebrew; the
# Python packages from PyPI (into a venv that sees Homebrew's PyGObject).
# The app is ad-hoc signed, not notarized: install.sh downloads it with curl,
# which doesn't mark it as quarantined, so Gatekeeper lets it run.
set -euo pipefail
[[ "$(uname -s)" == Darwin ]] || { echo "Run this on macOS" >&2; exit 1; }

brew install --quiet gtk4 libadwaita pygobject3 py3cairo adwaita-icon-theme \
    gobject-introspection librsvg

BREW=$(brew --prefix)
PY=""
for v in 3.14 3.13 3.12; do  # the Python Homebrew's PyGObject is built for
    c="$BREW/bin/python$v"
    if [[ -x $c ]] && "$c" -c 'import gi; gi.require_version("Gtk", "4.0")' 2>/dev/null; then
        PY=$c; break
    fi
done
[[ -n $PY ]] || { echo "No Homebrew Python with PyGObject found" >&2; exit 1; }
echo "Using $PY"

VENV=build/macos/venv
[[ -x $VENV/bin/python ]] || "$PY" -m venv --system-site-packages "$VENV"
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
    -r packaging/macos/requirements-macos.txt

# The icon: the SVG rendered at the sizes macOS wants, packed with iconutil.
ICONSET=build/macos/LibreFirma.iconset
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
    rsvg-convert -w $s -h $s data/io.github.chernowi.LibreFirma.svg -o "$ICONSET/icon_${s}x${s}.png"
    rsvg-convert -w $((s * 2)) -h $((s * 2)) data/io.github.chernowi.LibreFirma.svg \
        -o "$ICONSET/icon_${s}x${s}@2x.png"
done
iconutil -c icns "$ICONSET" -o build/macos/LibreFirma.icns

rm -rf build/macos/dist
"$VENV/bin/pyinstaller" --noconfirm --log-level WARN \
    --distpath build/macos/dist --workpath build/macos/work packaging/macos/LibreFirma.spec
APP=build/macos/dist/LibreFirma.app
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

# Check the bundle works on its own.
"$APP/Contents/MacOS/LibreFirma" --smoke-test

VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' librefirma/__init__.py)
ARCH=$(uname -m)  # arm64 or x86_64
mkdir -p dist
STAGE=build/macos/dmg
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="dist/LibreFirma-$VERSION-macos-$ARCH.dmg"
rm -f "$DMG"
hdiutil create -quiet -volname LibreFirma -srcfolder "$STAGE" -fs HFS+ -format UDZO "$DMG"
cp "$DMG" "dist/LibreFirma-macos-$ARCH.dmg"  # stable name for releases/latest/download
du -sh "$APP" "$DMG"
