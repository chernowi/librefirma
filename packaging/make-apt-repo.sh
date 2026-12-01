#!/usr/bin/env bash
# Turn a folder of .debs into a signed APT repository.
#   packaging/make-apt-repo.sh <debs-dir> <out-dir> <gpg-key-id>
# The output is static files: host them anywhere (we use GitHub Pages).
set -euo pipefail

DEBS="${1:?debs dir}"; OUT="${2:?output dir}"; KEY="${3:?gpg key id}"
SUITE="stable"; COMPONENT="main"; ARCHES="amd64 arm64"

rm -rf "$OUT/dists" "$OUT/pool"
mkdir -p "$OUT/pool/$COMPONENT/l/librefirma"
cp "$DEBS"/*.deb "$OUT/pool/$COMPONENT/l/librefirma/"

cd "$OUT"
for arch in $ARCHES; do
    dir="dists/$SUITE/$COMPONENT/binary-$arch"
    mkdir -p "$dir"
    apt-ftparchive --arch "$arch" packages pool > "$dir/Packages"
    gzip -9nk "$dir/Packages"
done

apt-ftparchive \
    -o APT::FTPArchive::Release::Origin="LibreFirma" \
    -o APT::FTPArchive::Release::Label="LibreFirma" \
    -o APT::FTPArchive::Release::Suite="$SUITE" \
    -o APT::FTPArchive::Release::Codename="$SUITE" \
    -o APT::FTPArchive::Release::Architectures="$ARCHES" \
    -o APT::FTPArchive::Release::Components="$COMPONENT" \
    -o APT::FTPArchive::Release::Description="LibreFirma PDF signer" \
    release "dists/$SUITE" > "dists/$SUITE/Release"

gpg --batch --yes --local-user "$KEY" --clearsign -o "dists/$SUITE/InRelease" "dists/$SUITE/Release"
gpg --batch --yes --local-user "$KEY" -abs -o "dists/$SUITE/Release.gpg" "dists/$SUITE/Release"
gpg --batch --yes --export "$KEY" > librefirma.gpg
gpg --batch --yes --armor --export "$KEY" > librefirma.asc
echo "APT repository written to $OUT"
