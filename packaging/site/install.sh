#!/bin/sh
# One-command installer for LibreFirma.
#
#   curl -fsSL @BASE@/install.sh | sh
#   curl -fsSL @BASE@/install.sh | sh -s -- --user        per-user, no root
#   curl -fsSL @BASE@/install.sh | sh -s -- --uninstall
#
# On Debian, Ubuntu and their derivatives with libadwaita 1.5+ (Ubuntu 24.04+,
# Debian 13+) it adds the signed APT repository and installs the package, so
# updates arrive with the rest of the system. Anywhere else it downloads the
# source of this release and runs its install.sh, which installs for the
# current user in ~/.local/share/librefirma-app.
#
# Everything is inside functions and main runs on the last line, so a
# download cut short does nothing.
set -eu

BASE="@BASE@"
REPO="@REPO@"
VERSION="@VERSION@"

KEYRING=/etc/apt/keyrings/librefirma.gpg
SOURCES=/etc/apt/sources.list.d/librefirma.sources

say() { printf '%s\n' "$*"; }
die() { printf 'librefirma: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

fetch() { # fetch URL FILE
    if have curl; then curl -fsSL --retry 3 -o "$2" "$1"
    elif have wget; then wget -q -O "$2" "$1"
    else die "needs curl or wget"; fi
}

as_root() {
    if [ "$(id -u)" -eq 0 ]; then "$@"
    elif have sudo; then sudo "$@"
    else die "needs root for: $*  (or run with --user)"; fi
}

# True when this system can take the .deb: dpkg-based, a supported
# architecture, and a libadwaita new enough in its repositories.
apt_ok() {
    have apt-get && have dpkg && have apt-cache || return 1
    case "$(dpkg --print-architecture)" in amd64|arm64) ;; *) return 1;; esac
    adw=$(apt-cache policy gir1.2-adw-1 2>/dev/null | sed -n 's/^ *Candidate: *//p')
    [ -n "$adw" ] && [ "$adw" != "(none)" ] && dpkg --compare-versions "$adw" ge 1.5
}

# A per-user install puts librefirma in ~/.local/bin and its .desktop file in
# ~/.local/share/applications, both of which take precedence over the
# package's, so remove it once the package is in.
remove_user_install() {
    data="${XDG_DATA_HOME:-$HOME/.local/share}"
    [ -d "$data/librefirma-app" ] || return 0
    rm -rf "$data/librefirma-app"
    rm -f "$HOME/.local/bin/librefirma" \
          "$data/applications/io.github.chernowi.LibreFirma.desktop" \
          "$data/icons/hicolor/scalable/apps/io.github.chernowi.LibreFirma.svg"
    say "Removed the older per-user copy in $data/librefirma-app (settings kept)."
}

install_apt() {
    say "Adding the LibreFirma APT repository (you may be asked for your password)…"
    fetch "$BASE/librefirma.gpg" "$TMP/librefirma.gpg"
    printf 'Types: deb\nURIs: %s\nSuites: stable\nComponents: main\nSigned-By: %s\n' \
        "$BASE" "$KEYRING" > "$TMP/librefirma.sources"
    as_root install -d -m 0755 /etc/apt/keyrings
    as_root install -m 0644 "$TMP/librefirma.gpg" "$KEYRING"
    as_root install -m 0644 "$TMP/librefirma.sources" "$SOURCES"
    as_root apt-get update </dev/null
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y librefirma </dev/null
    remove_user_install
    say ""
    say "LibreFirma $(dpkg-query -W -f '${Version}' librefirma) installed."
    say "Find it in your app grid, or run: librefirma"
    say "Updates come with your normal system updates."
}

# Download this release's source and run its own installer.
run_source_installer() {
    have tar || die "needs tar"
    have bash || die "needs bash"
    say "Downloading LibreFirma $VERSION…"
    fetch "https://github.com/$REPO/archive/refs/tags/v$VERSION.tar.gz" "$TMP/src.tar.gz"
    tar -xzf "$TMP/src.tar.gz" -C "$TMP"
    bash "$TMP/librefirma-$VERSION/install.sh" "$@" </dev/null
}

uninstall() {
    found=""
    if have dpkg-query && dpkg-query -W -f '${Status}' librefirma 2>/dev/null | grep -q 'ok installed'; then
        found=1
        say "Removing the librefirma package…"
        as_root apt-get remove -y librefirma </dev/null
    fi
    if [ -e "$SOURCES" ] || [ -e "$KEYRING" ]; then
        found=1
        as_root rm -f "$SOURCES" "$KEYRING"
        say "Removed the APT repository."
    fi
    if [ -d "${XDG_DATA_HOME:-$HOME/.local/share}/librefirma-app" ]; then
        found=1
        run_source_installer --uninstall
    fi
    [ -n "$found" ] || say "LibreFirma is not installed."
}

main() {
    mode=auto
    for arg in "$@"; do
        case "$arg" in
            --user) mode=user ;;
            --uninstall) mode=uninstall ;;
            -h|--help) sed -n '2,15p' "$0" 2>/dev/null || true; say "See $BASE"; exit 0 ;;
            *) die "unknown option: $arg" ;;
        esac
    done
    [ "$(uname -s)" = Linux ] || die "LibreFirma runs on Linux only"

    TMP=$(mktemp -d)
    trap 'rm -rf "$TMP"' EXIT INT TERM

    case "$mode" in
        uninstall) uninstall ;;
        user) run_source_installer ;;
        auto)
            if apt_ok; then install_apt
            else
                have apt-get && say "No libadwaita 1.5+ package here, installing for this user instead."
                run_source_installer
            fi ;;
    esac
}

main "$@"
