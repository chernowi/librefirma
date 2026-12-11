#!/bin/sh
# One-command installer for LibreFirma.
#
#   curl -fsSL @BASE@/install.sh | sh
#   curl -fsSL @BASE@/install.sh | sh -s -- --uninstall
#
# How it installs, in order of preference:
#   1. Debian, Ubuntu and derivatives with libadwaita 1.5+ (Ubuntu 24.04+,
#      Debian 13+, Mint 22+...): the signed APT repository and the .deb, so
#      updates arrive with the rest of the system.
#   2. Anything else (Ubuntu 22.04 and 23.x, Debian 12, Fedora, Arch...): the
#      Flatpak, which brings its own GTK and libadwaita. flatpak itself is
#      installed with the system package manager if missing. Updates arrive
#      through `flatpak update` and the software center.
# Ubuntu releases past their end of life have their packages moved to
# old-releases.ubuntu.com; the installer offers to point APT there first.
#
# On macOS it puts LibreFirma.app (Apple Silicon) in /Applications,
# or ~/Applications if that isn't writable. Run it again to update.
#
# Options: --flatpak (skip APT), --user (per-user install from source with
# the system's own GTK, no root), --uninstall, --yes (don't ask).
#
# Everything is inside functions and main runs on the last line, so a
# download cut short does nothing.
set -eu

BASE="@BASE@"
REPO="@REPO@"
VERSION="@VERSION@"

APP_ID=io.github.chernowi.LibreFirma
KEYRING=/etc/apt/keyrings/librefirma.gpg
SOURCES=/etc/apt/sources.list.d/librefirma.sources
FLATHUB=https://dl.flathub.org/repo/flathub.flatpakrepo
ASSUME_YES=""

say() { printf '%s\n' "$*"; }
die() { printf 'librefirma: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

fetch() { # fetch URL FILE
    if have curl; then curl -fsSL --retry 3 -o "$2" "$1"
    elif have wget; then wget -q -O "$2" "$1"
    else die "needs curl or wget"; fi
}

url_exists() {
    if have curl; then curl -fsIL --max-time 20 -o /dev/null "$1"
    else wget -q --spider --timeout=20 "$1"; fi
}

as_root() {
    if [ "$(id -u)" -eq 0 ]; then "$@"
    elif have sudo; then sudo "$@"
    else die "needs root for: $*  (or run with --user)"; fi
}

# Ask a yes/no question on the terminal (stdin is this script when piped).
confirm() {
    [ -n "$ASSUME_YES" ] && return 0
    # A subshell, because a failed redirection would end the script in sh.
    (exec </dev/tty) 2>/dev/null || return 1
    printf '%s [Y/n] ' "$1" >/dev/tty
    read -r answer </dev/tty || answer=n
    case "$answer" in ""|y|Y|yes|Yes|s|S|si|Si) return 0;; *) return 1;; esac
}

os_field() { # os_field KEY  -> value from /etc/os-release
    [ -r /etc/os-release ] || return 0
    sed -n "s/^$1=//p" /etc/os-release | tr -d '"' | head -n 1
}

# ---- Ubuntu past end of life -------------------------------------------

# When an Ubuntu release reaches end of life its archive moves from
# archive.ubuntu.com to old-releases.ubuntu.com, and apt-get update fails
# until sources point there. Offer to make that change.
fix_eol_ubuntu() {
    [ "$(os_field ID)" = ubuntu ] || return 0
    codename=$(os_field VERSION_CODENAME)
    [ -n "$codename" ] || return 0
    url_exists "http://archive.ubuntu.com/ubuntu/dists/$codename/Release" && return 0
    url_exists "http://old-releases.ubuntu.com/ubuntu/dists/$codename/Release" || return 0

    files=$(grep -lsE '(archive|security)\.ubuntu\.com' /etc/apt/sources.list \
                /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources || true)
    [ -n "$files" ] || return 0

    say "$(os_field PRETTY_NAME) has reached its end of life: its packages moved to"
    say "old-releases.ubuntu.com, so APT can't download anything until it points there."
    say "(Upgrading to a supported release is the long-term fix.)"
    if ! confirm "Point APT at old-releases.ubuntu.com now? The old files are kept in /var/backups/librefirma."; then
        die "not changed. Run this again with '| sh -s -- --yes' to allow it, or replace archive.ubuntu.com and security.ubuntu.com with old-releases.ubuntu.com yourself in: $files"
    fi
    as_root mkdir -p /var/backups/librefirma
    for f in $files; do
        as_root cp -p "$f" "/var/backups/librefirma/$(basename "$f").$(date +%Y%m%d%H%M%S)"
        as_root sed -i -E 's#https?://([a-z0-9-]+\.)?(archive|security)\.ubuntu\.com/ubuntu#http://old-releases.ubuntu.com/ubuntu#g' "$f"
    done
    say "APT now uses old-releases.ubuntu.com."
}

# ---- APT ---------------------------------------------------------------

adw_candidate() {
    apt-cache policy gir1.2-adw-1 2>/dev/null | sed -n 's/^ *Candidate: *//p'
}

# True when this system can take the .deb: dpkg-based, a supported
# architecture, and a libadwaita new enough in its repositories.
apt_ok() {
    have apt-get && have dpkg && have apt-cache || return 1
    case "$(dpkg --print-architecture)" in amd64|arm64) ;; *) return 1;; esac
    adw=$(adw_candidate)
    if [ -z "$adw" ]; then  # package lists never downloaded (fresh system)
        as_root apt-get update -qq </dev/null || return 1
        adw=$(adw_candidate)
    fi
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
          "$data/applications/$APP_ID.desktop" \
          "$data/icons/hicolor/scalable/apps/$APP_ID.svg"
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

# ---- Flatpak -----------------------------------------------------------

ensure_flatpak() {
    have flatpak && return 0
    say "Installing Flatpak (you may be asked for your password)…"
    if have apt-get; then
        as_root apt-get update -qq </dev/null
        as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y flatpak </dev/null
    elif have dnf; then as_root dnf install -y flatpak </dev/null
    elif have pacman; then as_root pacman -S --needed --noconfirm flatpak </dev/null
    elif have zypper; then as_root zypper --non-interactive install flatpak </dev/null
    else return 1; fi
    have flatpak
}

install_flatpak() {
    ensure_flatpak || die "couldn't install flatpak. Install it with your package manager and run this again, or use --user."
    flatpak remote-add --user --if-not-exists flathub "$FLATHUB"
    if flatpak info --user "$APP_ID" >/dev/null 2>&1; then
        say "Updating the LibreFirma Flatpak…"
        flatpak update --user --noninteractive -y "$APP_ID" </dev/null
    else
        say "Installing the LibreFirma Flatpak (the first time also downloads the GNOME runtime, a few hundred MB)…"
        flatpak install --user --noninteractive -y --from "$BASE/librefirma.flatpakref" </dev/null
    fi
    remove_user_install
    say ""
    say "LibreFirma $(flatpak info --user "$APP_ID" 2>/dev/null | sed -n 's/^ *Version: *//p') installed (Flatpak)."
    exports="${XDG_DATA_HOME:-$HOME/.local/share}/flatpak/exports/share"
    case ":${XDG_DATA_DIRS:-}:" in
        *":$exports:"*|*":$exports/:"*) say "Find it in your app grid." ;;
        *) say "It shows in your app grid after you log out and back in."
           say "Until then, run: flatpak run $APP_ID" ;;
    esac
    say "Updates come with 'flatpak update' and your software center."
}

# ---- per-user install from source --------------------------------------

# Download this release's source and run its own installer.
run_source_installer() {
    have tar || die "needs tar"
    have bash || die "needs bash"
    say "Downloading LibreFirma $VERSION…"
    fetch "https://github.com/$REPO/archive/refs/tags/v$VERSION.tar.gz" "$TMP/src.tar.gz"
    tar -xzf "$TMP/src.tar.gz" -C "$TMP"
    bash "$TMP/librefirma-$VERSION/install.sh" "$@" </dev/null
}

# ---- macOS -------------------------------------------------------------

# The oldest macOS the app runs on (that of the Homebrew GTK it bundles).
MAC_MIN=15

mac_apps_dir() {
    if [ -w /Applications ]; then echo /Applications; else echo "$HOME/Applications"; fi
}

install_macos() {
    arch=$(uname -m)
    # A shell under Rosetta reports x86_64 on Apple Silicon.
    if [ "$arch" != arm64 ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ]; then arch=arm64; fi
    [ "$arch" = arm64 ] || die "LibreFirma for macOS needs a Mac with Apple Silicon (M1 or later); Intel Macs aren't supported"
    os=$(sw_vers -productVersion)
    [ "${os%%.*}" -ge "$MAC_MIN" ] || die "LibreFirma needs macOS $MAC_MIN or later (this Mac has $os)"
    say "Downloading LibreFirma for macOS ($arch)…"
    fetch "https://github.com/$REPO/releases/latest/download/LibreFirma-macos-$arch.dmg" "$TMP/LibreFirma.dmg"
    mkdir "$TMP/mnt"
    hdiutil attach -quiet -nobrowse -readonly -mountpoint "$TMP/mnt" "$TMP/LibreFirma.dmg"
    dest=$(mac_apps_dir)
    mkdir -p "$dest"
    if pgrep -xq LibreFirma; then
        say "Closing the running LibreFirma…"
        osascript -e 'quit app "LibreFirma"' >/dev/null 2>&1 || pkill -x LibreFirma || true
        sleep 2
    fi
    rm -rf "$dest/LibreFirma.app"
    ditto "$TMP/mnt/LibreFirma.app" "$dest/LibreFirma.app"
    hdiutil detach -quiet "$TMP/mnt"
    # Downloaded with curl, so not quarantined; clear it anyway in case.
    xattr -dr com.apple.quarantine "$dest/LibreFirma.app" 2>/dev/null || true
    say "LibreFirma $(defaults read "$dest/LibreFirma.app/Contents/Info" CFBundleShortVersionString 2>/dev/null) is in $dest."
    say "Open it from Launchpad or Spotlight. Run this command again to update it."
}

uninstall_macos() {
    found=""
    for d in /Applications "$HOME/Applications"; do
        if [ -d "$d/LibreFirma.app" ]; then
            found=1
            rm -rf "$d/LibreFirma.app"
            say "Removed $d/LibreFirma.app."
        fi
    done
    [ -n "$found" ] || say "LibreFirma is not installed."
    say "Your settings and certificates stay in ~/Library/Application Support/LibreFirma."
}

# ---- uninstall ---------------------------------------------------------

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
    if have flatpak && flatpak info --user "$APP_ID" >/dev/null 2>&1; then
        found=1
        say "Removing the LibreFirma Flatpak…"
        flatpak uninstall --user --noninteractive -y "$APP_ID" </dev/null
        flatpak remote-delete --user --force librefirma 2>/dev/null || true
        say "(The GNOME runtime stays; 'flatpak uninstall --unused' removes it if nothing else uses it.)"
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
            --flatpak) mode=flatpak ;;
            --uninstall) mode=uninstall ;;
            -y|--yes) ASSUME_YES=1 ;;
            -h|--help) say "Usage: curl -fsSL $BASE/install.sh | sh -s -- [--flatpak|--user|--uninstall] [--yes]"; exit 0 ;;
            *) die "unknown option: $arg" ;;
        esac
    done
    TMP=$(mktemp -d)

    if [ "$(uname -s)" = Darwin ]; then
        trap 'hdiutil detach -quiet "$TMP/mnt" 2>/dev/null; rm -rf "$TMP"' EXIT INT TERM
        case "$mode" in
            uninstall) uninstall_macos ;;
            auto) install_macos ;;
            *) die "--user and --flatpak are for Linux" ;;
        esac
        return
    fi
    [ "$(uname -s)" = Linux ] || die "LibreFirma runs on Linux, macOS and Windows (see $BASE)"

    trap 'rm -rf "$TMP"' EXIT INT TERM

    case "$mode" in
        uninstall) uninstall ;;
        user) run_source_installer ;;
        flatpak) fix_eol_ubuntu; install_flatpak ;;
        auto)
            fix_eol_ubuntu
            if apt_ok; then
                install_apt
            else
                have apt-get && say "This system's libadwaita is older than 1.5, so LibreFirma comes as a Flatpak."
                install_flatpak
            fi ;;
    esac
}

main "$@"
