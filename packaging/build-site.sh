#!/usr/bin/env bash
# Build the whole GitHub Pages site: the web page, install.sh, the signed APT
# repository and the signed Flatpak repository.
#   packaging/build-site.sh <debs-dir> <flatpaks-dir> <site-dir> <gpg-key-id> <base-url> <owner/repo> <version>
# Run from the top of the repository, with GNUPGHOME holding the signing key.
# Used by the Release workflow (fresh packages) and the Site workflow (the
# latest release's packages, to update the page without a new release).
set -euo pipefail

DEBS="${1:?debs dir}"; FLATPAKS="${2:?flatpaks dir}"; SITE="${3:?site dir}"; KEY="${4:?gpg key id}"
BASE="${5:?base url}"; REPO="${6:?owner/repo}"; VERSION="${7:?version}"

packaging/make-apt-repo.sh "$DEBS" "$SITE" "$KEY"

fill() { # fill TEMPLATE [extra sed args] -> stdout
    local template=$1; shift
    sed -e "s|@BASE@|$BASE|g" -e "s|@REPO@|$REPO|g" -e "s|@VERSION@|$VERSION|g" "$@" "packaging/site/$template"
}
# install.sh first: the page shows its checksum.
fill install.sh > "$SITE/install.sh"
fill install.ps1 > "$SITE/install.ps1"
INSTALL_SHA256=$(sha256sum "$SITE/install.sh" | cut -d' ' -f1)
fill index.html -e "s|@INSTALL_SHA256@|$INSTALL_SHA256|g" > "$SITE/index.html"
if grep -n '@[A-Z0-9_]*@' "$SITE/install.sh" "$SITE/install.ps1" "$SITE/index.html"; then echo 'unfilled placeholder' >&2; exit 1; fi
(cd "$SITE" && sha256sum install.sh > SHA256SUMS)
cp data/screenshot.png "$SITE/"
cp data/io.github.chernowi.LibreFirma.svg "$SITE/icon.svg"

# Flatpak: one OSTree repository with both architectures, signed with the
# same key, plus the .flatpakref the installer points at.
rm -rf "$SITE/flatpak"
ostree init --mode=archive-z2 --repo="$SITE/flatpak"
for b in "$FLATPAKS"/*.flatpak; do
    flatpak build-import-bundle --gpg-sign="$KEY" --gpg-homedir="$GNUPGHOME" "$SITE/flatpak" "$b"
done
flatpak build-update-repo --gpg-sign="$KEY" --gpg-homedir="$GNUPGHOME" \
    --title=LibreFirma --default-branch=stable --generate-static-deltas "$SITE/flatpak"
GPGKEY=$(gpg --export "$KEY" | base64 -w0)
printf '%s\n' '[Flatpak Ref]' 'Name=io.github.chernowi.LibreFirma' 'Branch=stable' 'Title=LibreFirma' \
    "Url=$BASE/flatpak/" 'SuggestRemoteName=librefirma' 'IsRuntime=false' \
    'RuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo' "GPGKey=$GPGKEY" > "$SITE/librefirma.flatpakref"
printf '%s\n' '[Flatpak Repo]' 'Title=LibreFirma' "Url=$BASE/flatpak/" \
    "Homepage=$BASE/" "GPGKey=$GPGKEY" > "$SITE/librefirma.flatpakrepo"
