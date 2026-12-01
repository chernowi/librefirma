#!/usr/bin/env bash
# Build the LibreFirma .deb for one architecture.
#   packaging/build-deb.sh amd64|arm64 [output-dir]
# Needs: python3 with pip (any version), dpkg-deb, internet access for the wheels.
set -euo pipefail

ARCH="${1:?usage: build-deb.sh amd64|arm64 [outdir]}"
OUT="${2:-dist}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$ROOT/librefirma/__init__.py")"
APP_ID="io.github.chernowi.LibreFirma"
MAINTAINER="${DEB_MAINTAINER:-LibreFirma <chernowi@users.noreply.github.com>}"
PIP="${PIP:-python3 -m pip}"

case "$ARCH" in
    amd64) PLATFORMS=(manylinux_2_28_x86_64 manylinux_2_17_x86_64 manylinux2014_x86_64) ;;
    arm64) PLATFORMS=(manylinux_2_28_aarch64 manylinux_2_17_aarch64 manylinux2014_aarch64) ;;
    *) echo "unknown arch $ARCH" >&2; exit 1 ;;
esac

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/pkg"
LIB="$PKG/usr/lib/librefirma"
mkdir -p "$LIB/vendor" "$PKG/DEBIAN" "$PKG/usr/bin"

# Wheels for the target platform; abi3/pure only, so the target's Python
# version doesn't matter (3.11 is the oldest we support).
platform_args=()
for p in "${PLATFORMS[@]}"; do platform_args+=(--platform "$p"); done
$PIP download --quiet --disable-pip-version-check --only-binary=:all: --no-deps \
    --python-version 3.11 --implementation cp "${platform_args[@]}" \
    -d "$WORK/wheels" -r "$ROOT/packaging/vendor-requirements.txt"
for whl in "$WORK"/wheels/*.whl; do
    python3 -m zipfile -e "$whl" "$LIB/vendor/"
done
# Trim what we never use at run time.
rm -rf "$LIB"/vendor/*.dist-info/RECORD "$LIB"/vendor/uharfbuzz/_harfbuzz_test* \
       "$LIB"/vendor/bin
find "$LIB/vendor" -name '__pycache__' -prune -exec rm -rf {} +

cp -r "$ROOT/librefirma" "$LIB/librefirma"
find "$LIB/librefirma" -name '__pycache__' -prune -exec rm -rf {} +
install -m755 "$ROOT/packaging/librefirma.sh" "$PKG/usr/bin/librefirma"

install -Dm644 "$ROOT/data/$APP_ID.desktop" "$PKG/usr/share/applications/$APP_ID.desktop"
install -Dm644 "$ROOT/data/$APP_ID.metainfo.xml" "$PKG/usr/share/metainfo/$APP_ID.metainfo.xml"
install -Dm644 "$ROOT/data/$APP_ID.svg" "$PKG/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"
install -Dm644 "$ROOT/packaging/debian/copyright" "$PKG/usr/share/doc/librefirma/copyright"
gzip -9n -c "$ROOT/packaging/debian/changelog" > "$WORK/changelog.Debian.gz"
install -Dm644 "$WORK/changelog.Debian.gz" "$PKG/usr/share/doc/librefirma/changelog.Debian.gz"

install -m755 "$ROOT/packaging/debian/postinst" "$PKG/DEBIAN/postinst"
install -m755 "$ROOT/packaging/debian/prerm" "$PKG/DEBIAN/prerm"

SIZE="$(du -sk "$PKG/usr" | cut -f1)"
sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" -e "s/@SIZE@/$SIZE/" \
    -e "s/@MAINTAINER@/$MAINTAINER/" \
    "$ROOT/packaging/debian/control" > "$PKG/DEBIAN/control"

find "$PKG" -type d -exec chmod 755 {} +
find "$PKG/usr" -type f ! -perm -u+x -exec chmod 644 {} +
mkdir -p "$OUT"
DEB="$OUT/librefirma_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$DEB" >/dev/null
echo "$DEB"
