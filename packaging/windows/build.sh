#!/usr/bin/env bash
# Build the Windows installer. Run in an MSYS2 UCRT64 shell, from the top of
# the repository:
#
#   packaging/windows/build.sh            -> dist/LibreFirma-<version>-setup.exe
#
# Needs Inno Setup 6 (ISCC.exe) on PATH or in its default folder; without it
# only the app folder (build/windows/LibreFirma) is made.
set -euo pipefail
[[ "${MSYSTEM:-}" == UCRT64 ]] || { echo "Run this in an MSYS2 UCRT64 shell" >&2; exit 1; }

P=mingw-w64-ucrt-x86_64
PACKAGES="$P-gtk4 $P-libadwaita $P-adwaita-icon-theme $P-librsvg $P-python $P-python-pip
  $P-python-gobject $P-python-cairo $P-python-cryptography $P-python-lxml $P-python-yaml
  $P-python-fonttools $P-python-uharfbuzz $P-gcc"
pacman -S --noconfirm --needed $PACKAGES

PYPDFIUM=$(sed -n 's/^pypdfium2==//p' packaging/vendor-requirements.txt)
VENV=build/windows/venv
if [[ ! -x $VENV/bin/python ]]; then
    python -m venv --system-site-packages "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
    -r packaging/windows/requirements-windows.txt
"$VENV/bin/python" -m pip download --quiet --disable-pip-version-check --no-deps \
    --only-binary=:all: --platform win_amd64 "pypdfium2==$PYPDFIUM" -d build/windows/wheels
SITE=$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
"$VENV/bin/python" -m zipfile -e build/windows/wheels/pypdfium2-"$PYPDFIUM"-*.whl "$SITE"

"$VENV/bin/python" packaging/windows/build.py build/windows/LibreFirma

# Check the bundle works on its own: no MSYS2 on PATH, isolated Python.
APPDIR=$(cygpath -m "$PWD/build/windows/LibreFirma")  # C:/... (what Windows programs read)
(cd build/windows/LibreFirma && PATH=/c/Windows/System32:/c/Windows \
    GI_TYPELIB_PATH="$APPDIR/lib/girepository-1.0" XDG_DATA_DIRS="$APPDIR/share" \
    OPENSSL_MODULES="$APPDIR/lib/ossl-modules" \
    ./bin/python.exe -I -W "error:OpenSSL 3" ../../../packaging/smoke-test.py)

VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' librefirma/__init__.py)
ISCC=$(command -v ISCC.exe || true)
LOCAL=$(cygpath -F 28)  # %LOCALAPPDATA%, where a per-user Inno Setup goes
for c in "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" "/c/Program Files/Inno Setup 6/ISCC.exe" \
         "$LOCAL/Programs/Inno Setup 6/ISCC.exe"; do
    [[ -z "$ISCC" && -x "$c" ]] && ISCC=$c
done
if [[ -z "$ISCC" ]]; then
    echo "Inno Setup not found: the app is in build/windows/LibreFirma, no installer made."
    exit 0
fi
mkdir -p dist
"$ISCC" -Q "-DVersion=$VERSION" "-DSourceDir=$(cygpath -w "$PWD/build/windows/LibreFirma")" \
    "-DOutputDir=$(cygpath -w "$PWD/dist")" packaging/windows/librefirma.iss
ls -l dist/LibreFirma-*-setup.exe
